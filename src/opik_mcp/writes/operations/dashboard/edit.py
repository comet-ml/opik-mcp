"""``dashboard.update`` applied to a stored config, before anything is sent; unknown fields and
untouched sections survive."""

from __future__ import annotations

import copy
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final, cast

from opik_mcp.client.protocols import DashboardKind
from opik_mcp.read_list.entities.dashboard.structure import CURRENT_CONFIG_VERSION
from opik_mcp.writes.operations.dashboard.base import EditRefused, Json, objects
from opik_mcp.writes.operations.dashboard.layout import (
    GRID_COLUMNS,
    compact,
    first_free_place,
    overlapping,
    placed,
    size_problem,
    size_rule,
)
from opik_mcp.writes.operations.dashboard.models import (
    CustomWidgetRequest,
    DashboardUpdate,
    NewWidget,
    WidgetChange,
)
from opik_mcp.writes.operations.dashboard.widgets import (
    References,
    changed_config_keys,
    check_rules,
    fit_to_change,
    is_built_in,
    patched_config,
    references,
    stored_config,
    unused_filter_lists,
    waits_for_a_percentile,
)
from opik_mcp.writes.operations.dashboard.wording import CUSTOM_WIDGETS_COMING_SOON

_DECIDES_THE_WAIT: Final = ("metricType", "breakdown", "durationMetrics")


@dataclass
class EditResult:
    """What an edit makes, filled in as the edit runs."""

    config: Json
    changed: list[str] = field(default_factory=list)
    removed_widgets: list[Json] = field(default_factory=list)
    removed_sections: list[Json] = field(default_factory=list)
    references: list[tuple[str, References]] = field(default_factory=list)
    """What each new or changed config names that must exist, by its field path."""
    resets: dict[object, list[str]] = field(default_factory=dict)
    """Per widget id, the config fields a new metric or run pick reset, as the editor does."""
    notes: list[str] = field(default_factory=list)
    """What the call asked for that took effect differently; never a change by itself."""
    before: Mapping[str, object] = field(default_factory=dict)
    """The config an update started from."""

    def note_waiting_breakdown(
        self,
        title: object,
        config: Mapping[str, object],
        stored: Mapping[str, object] | None = None,
    ) -> None:
        """Said when the call makes the chart wait, not on every later edit of it."""
        if stored is not None and all(
            stored.get(key) == config.get(key) for key in _DECIDES_THE_WAIT
        ):
            return
        if waits_for_a_percentile(config):
            self.notes.append(
                f"widget {title!r}: its breakdown applies once one durationMetrics percentile "
                "is picked; until then the chart shows no breakdown"
            )


@dataclass(frozen=True)
class Created:
    """What ``prepare_create`` found: the project's id (``None`` for a workspace
    dashboard) and the config with every widget placed and checked."""

    project_id: str | None
    built: EditResult


@dataclass(frozen=True)
class Prepared:
    """What the read before an update found: where the dashboard lives, and
    the config the update makes of it when it touches the config."""

    kind: DashboardKind
    project_id: str | None
    edit: EditResult | None = None
    """The config change, or ``None`` when the call makes none."""
    name: str | None = None
    """The new name, or ``None`` when it is not sent or already the stored one."""
    description: str | None = None
    """Likewise for the description."""


class _Board:
    def __init__(self, config: Mapping[str, object]) -> None:
        self.config: Json = copy.deepcopy(dict(config))
        sections = objects(self.config.get("sections"))
        self.config["sections"] = sections
        for section in sections:
            section["widgets"] = objects(section.get("widgets"))
            section["layout"] = objects(section.get("layout"))
        self.sections = sections
        self.touched: set[int] = set()
        self.packed_up: list[tuple[str, int, int]] = []
        """Each widget asked for below the others: its id, the row asked and the row it sits
        at; said in the answer, never a change by itself."""

    def section_by_id(self, section_id: str) -> Json | None:
        return next((section for section in self.sections if section.get("id") == section_id), None)

    def section_for(self, ref: str, *, where: str, removed: frozenset[object]) -> Json:
        """The section ``ref`` names by id or title among those the call keeps."""
        by_id = self.section_by_id(ref)
        by_title = [section for section in self.sections if section.get("title") == ref]
        if (by_id is not None and by_id.get("id") in removed) or (
            by_id is None and by_title and all(section.get("id") in removed for section in by_title)
        ):
            raise EditRefused(
                where,
                message=f"Section {ref!r} is one this call removes; name a section it keeps.",
                code="section_not_found",
            )
        if by_id is not None:
            return by_id
        titled = [section for section in by_title if section.get("id") not in removed]
        if len(titled) == 1:
            return titled[0]
        if titled:
            raise EditRefused(
                where,
                message=f"{len(titled)} sections are titled {ref!r}: "
                f"{', '.join(str(section.get('id')) for section in titled)}; name the section "
                "by its id.",
                code="section_ambiguous",
            )
        raise EditRefused(
            where,
            message=f"No section {ref!r} on this dashboard. Its sections: {self.section_names()}. "
            "A new section is added through sections=[{'title': …}].",
            code="section_not_found",
        )

    def section_names(self) -> str:
        return (
            ", ".join(
                f"{section.get('title')!r} ({section.get('id')})" for section in self.sections
            )
            or "none"
        )

    def widget(self, widget_id: object) -> tuple[Json, Json] | None:
        for section in self.sections:
            for widget in objects(section.get("widgets")):
                if widget.get("id") == widget_id:
                    return section, widget
        return None

    def touch(self, section: Json) -> None:
        self.touched.add(id(section))


def _layout_entry(section: Json, widget_id: object) -> Json | None:
    return next(
        (item for item in objects(section.get("layout")) if item.get("i") == widget_id), None
    )


def _take_widget(section: Json, *, widget: Json) -> Json | None:
    """Remove the widget and its layout entry from the section; return the entry."""
    entry = _layout_entry(section, widget.get("id"))
    section["widgets"] = [w for w in objects(section.get("widgets")) if w is not widget]
    section["layout"] = [item for item in objects(section.get("layout")) if item is not entry]
    return entry


def _removed(section: Json, *, widget: Json, entry: Json | None) -> Json:
    return {"section": section.get("title"), "widget": widget, "layout": entry}


def _end_titles(board: _Board, update: DashboardUpdate, removed: frozenset[object]) -> None:
    """Every section title the call ends with is distinct, so a widget can name its
    section by title: renames and adds counted, sections being removed not."""
    titles: dict[object, object] = {
        section.get("id"): section.get("title")
        for section in board.sections
        if section.get("id") not in removed
    }
    named: set[str] = set()
    for index, change in enumerate(update.sections or []):
        where = f"sections[{index}]"
        if change.id is not None and change.id in named:
            raise EditRefused(
                f"{where}.id",
                message=f"Section {change.id!r} is named twice in this call; merge the entries.",
                code="section_repeated",
            )
        if change.id is not None:
            named.add(change.id)
        if change.id is None:
            titles[("new", index)] = change.title
        elif change.id in removed:
            raise EditRefused(
                f"{where}.id",
                message=f"Section {change.id!r} is one this call removes; it cannot also be "
                "renamed.",
                code="section_not_found",
            )
        else:
            titles[change.id] = change.title
    # Only titles this call sets are held to it: a dashboard the UI saved with two
    # sections of one title stays editable, including a "rename" to the same title.
    set_now = {
        ("new", index) if change.id is None else change.id
        for index, change in enumerate(update.sections or [])
        if change.id is None or _stored_title(board, change.id) != change.title
    }
    for key in set_now:
        title = titles[key]
        if sum(1 for other in titles.values() if other == title) > 1:
            raise EditRefused(
                "sections",
                message=f"This call would leave two sections titled {title!r}; a widget names its "
                "section by title, so give each its own.",
                code="section_exists",
            )


def _stored_title(board: _Board, section_id: str) -> object:
    section = board.section_by_id(section_id)
    return section.get("title") if section is not None else None


def _resolve(board: _Board, update: DashboardUpdate) -> tuple[frozenset[object], frozenset[str]]:
    """The sections and widgets the call removes, after checking that each exists and
    that nothing it removes is also edited."""
    for index, section_id in enumerate(update.remove_sections or []):
        if board.section_by_id(section_id) is None:
            raise EditRefused(
                f"remove_sections[{index}]",
                message=f"No section with id {section_id!r}. Its sections: "
                f"{board.section_names()}.",
                code="section_not_found",
            )
    removed_sections = frozenset[object](update.remove_sections or [])
    for index, widget_id in enumerate(update.remove_widgets or []):
        if board.widget(widget_id) is None:
            raise EditRefused(
                f"remove_widgets[{index}]",
                message=f"No widget with id {widget_id!r} on this dashboard; read('dashboard', id) "
                "lists each widget's id.",
                code="widget_not_found",
            )
    removed_widgets = frozenset(update.remove_widgets or [])
    if len(removed_widgets) != len(update.remove_widgets or []):
        raise EditRefused(
            "remove_widgets",
            message="A widget is named twice in remove_widgets; name each once.",
            code="widget_repeated",
        )
    seen: set[str] = set()
    for index, entry in enumerate(update.widgets or []):
        if not isinstance(entry, WidgetChange):
            continue
        where = f"widgets[{index}].id"
        if entry.id in seen or entry.id in removed_widgets:
            raise EditRefused(
                where,
                message=f"Widget {entry.id!r} is named twice in this call (changed twice, or "
                "changed "
                "and removed); merge the entries.",
                code="widget_repeated",
            )
        seen.add(entry.id)
    _end_titles(board, update, removed_sections)
    return removed_sections, removed_widgets


def _apply_sections(board: _Board, update: DashboardUpdate) -> None:
    for change in update.sections or []:
        if change.id is not None:
            section = board.section_by_id(change.id)
            if section is not None:
                section["title"] = change.title
                board.touch(section)
            continue
        board.sections.append(
            {"id": str(uuid.uuid4()), "title": change.title, "widgets": [], "layout": []}
        )


def _remove_widgets(board: _Board, widget_ids: list[str], result: EditResult) -> None:
    """Every widget stored under each id, so an id the stored config repeats goes whole."""
    for widget_id in widget_ids:
        while (found := board.widget(widget_id)) is not None:
            section, widget = found
            result.removed_widgets.append(
                _removed(section, widget=widget, entry=_take_widget(section, widget=widget))
            )
            board.touch(section)


def _remove_sections(board: _Board, section_ids: list[str], result: EditResult) -> None:
    for section_id in section_ids:
        section = board.section_by_id(section_id)
        if section is None:
            continue
        # Listed, not returned whole: the call named the section, not its widgets,
        # and their configs would make the answer as long as the section.
        result.removed_widgets += [
            {
                "section": section.get("title"),
                "id": widget.get("id"),
                "type": widget.get("type"),
                "title": widget.get("title"),
            }
            for widget in objects(section.get("widgets"))
        ]
        result.removed_sections.append({"id": section.get("id"), "title": section.get("title")})
        board.sections.remove(section)
    if not board.sections:
        raise EditRefused(
            "remove_sections",
            message="That would leave the dashboard with no section; keep one, or add one in "
            "sections.",
            code="last_section",
        )


@dataclass(frozen=True)
class _Placement:
    """A widget to place once every other entry of the call has been applied."""

    target: Json
    widget_id: str
    widget_type: object
    entry: Json | None
    w: int
    h: int
    position: tuple[int, int] | None
    where: str
    label: str
    order: tuple[int, int]
    joining: Json | None = None
    """The widget, when it joins ``target`` with this placement."""

    def named(self) -> str:
        return f"{self.label!r} ({self.where})"

    def entry_at(self, x: int, y: int) -> Json:
        if self.entry is not None:
            return {**self.entry, "x": x, "y": y, "w": self.w, "h": self.h}
        return placed(self.widget_id, self.widget_type, x=x, y=y, w=self.w, h=self.h)


def _names(board: _Board, widget_ids: list[object], placing: Mapping[str, _Placement]) -> str:
    named: list[str] = []
    for widget_id in widget_ids:
        if str(widget_id) in placing:
            named.append(placing[str(widget_id)].named())
            continue
        found = board.widget(str(widget_id))
        title = found[1].get("title") if found else None
        named.append(f"{title!r} ({widget_id})" if title else repr(widget_id))
    return ", ".join(named)


def _settle(board: _Board, placements: list[_Placement]) -> None:
    """Places the widgets of a call in fixed steps, so the order of its entries does
    not matter: asked-for places, then where the Opik UI adds a widget for the rest, then
    compaction, after which an asked-for place must still hold."""
    placing = {placement.widget_id: placement for placement in placements}
    in_order = sorted(placements, key=lambda placement: placement.order)
    for placement in in_order:
        if placement.joining is not None:
            placement.target["widgets"] = [
                *objects(placement.target.get("widgets")),
                placement.joining,
            ]
    asked = [placement for placement in in_order if placement.position is not None]
    _place_asked(board, asked, placing)
    _place_free(board, [placement for placement in in_order if placement.position is None])
    _place_unplaced(board)
    _compact(board)
    _check_asked_held(board, asked, placing)


def _others(placement: _Placement) -> list[Json]:
    return [
        item
        for item in objects(placement.target.get("layout"))
        if item.get("i") != placement.widget_id
    ]


def _place_asked(board: _Board, asked: list[_Placement], placing: Mapping[str, _Placement]) -> None:
    """Each asked-for place, checked against the others and every widget that keeps
    its place at its new size."""
    for placement in asked:
        x, y = cast("tuple[int, int]", placement.position)
        if x + placement.w > GRID_COLUMNS:
            raise EditRefused(
                f"{placement.where}.position",
                message=f"Widget {placement.label!r} at x {x} with w {placement.w} runs past the "
                f"{GRID_COLUMNS} "
                "columns.",
                code="position_out_of_range",
            )
        others = _others(placement)
        new_entry = placement.entry_at(x, y)
        covered = overlapping(new_entry, others)
        if covered:
            raise EditRefused(
                f"{placement.where}.position",
                message=f"Widget {placement.named()} at x {x}, y {y}, w {placement.w}, h "
                f"{placement.h} would cover "
                f"{_names(board, covered, placing)}; move or resize those, or leave position "
                "out to place it where the Opik UI would.",
                code="widgets_overlap",
            )
        placement.target["layout"] = [*others, new_entry]
        board.touch(placement.target)


def _place_free(board: _Board, rest: list[_Placement]) -> None:
    """Where the Opik UI adds a widget, for each: existing widgets in their dashboard order before
    new ones in the order the call lists them."""
    for placement in rest:
        others = _others(placement)
        x, y = first_free_place(others, w=placement.w)
        placement.target["layout"] = [*others, placement.entry_at(x, y)]
        board.touch(placement.target)


def _place_unplaced(board: _Board) -> None:
    """A widget of a touched section stored without a place gets the one the UI's grid
    gives it on load: x 0 below the others, at its type's minimum size."""
    for section in board.sections:
        if id(section) not in board.touched:
            continue
        layout = objects(section.get("layout"))
        placed_ids = {entry.get("i") for entry in layout}
        for widget in objects(section.get("widgets")):
            widget_id = widget.get("id")
            if widget_id in placed_ids or not isinstance(widget_id, str):
                continue
            rule = size_rule(widget.get("type"))
            bottom = max((_bottom(entry) for entry in layout), default=0)
            entry = placed(widget_id, widget.get("type"), x=0, y=bottom, w=rule.min_w, h=rule.min_h)
            layout.append(entry)
            placed_ids.add(widget_id)
        section["layout"] = layout


def _bottom(entry: Json) -> int:
    y, h = entry.get("y"), entry.get("h")
    return (y if isinstance(y, int) else 0) + (h if isinstance(h, int) else 0)


def _check_asked_held(
    board: _Board, asked: list[_Placement], placing: Mapping[str, _Placement]
) -> None:
    """After compaction every asked-for place must still hold, except that a widget asked
    for below the others sits where the grid packs it, and the answer says so; a place
    another change pushes a widget into is refused."""
    for placement in asked:
        x, y = cast("tuple[int, int]", placement.position)
        final = _layout_entry(placement.target, placement.widget_id)
        if final is None or final.get("y") == y:
            continue
        final_y = final.get("y")
        if isinstance(final_y, int) and final_y < y:
            board.packed_up.append((placement.widget_id, y, final_y))
            continue
        in_the_way = overlapping(placement.entry_at(x, y), _others(placement))
        raise EditRefused(
            f"{placement.where}.position",
            message=f"Widget {placement.named()} cannot stay at x {x}, y {y}: the other "
            f"changes in this call push {_names(board, in_the_way, placing)} into that "
            f"place. Ask for y {final_y}, or leave position out.",
            code="widgets_overlap",
        )


def _checked_size(widget_type: object, *, w: int, h: int, where: str, label: str) -> None:
    problem = size_problem(widget_type, w=w, h=h)
    if problem is not None:
        raise EditRefused(
            f"{where}.size", message=f"Widget {label!r}: {problem}.", code="size_out_of_range"
        )


def _apply_content(
    widget: Json, change: WidgetChange, *, kind: DashboardKind, where: str, result: EditResult
) -> None:
    """Title and subtitle change on any widget; a config only on a built-in one,
    since a custom widget's config is Ollie's."""
    if change.config is not None:
        widget_type = widget.get("type")
        if not is_built_in(widget_type):
            raise EditRefused(
                f"{where}.config", message=CUSTOM_WIDGETS_COMING_SOON, code="custom_widget_content"
            )
    stored = widget.get("config")
    stored_config_ = stored if isinstance(stored, dict) else {}
    # ``sent`` (every key the call's config carries, in any form) decides only what a
    # reset keeps. A key sent back exactly as stored is not validated again: the UI may
    # store a form the input models would not make (a project dashboard's projectId "").
    sent = frozenset(change.config or {})
    differing = {
        key: value
        for key, value in (change.config or {}).items()
        if key not in stored_config_ or stored_config_[key] != value
    }
    if sent:
        name = str(widget.get("type"))
        try:
            config = (
                patched_config(name, stored=stored_config_, change=differing, path="config")
                if differing
                else dict(stored_config_)
            )
            resets = fit_to_change(name, config, stored_config_, sent, kind=kind)
            check_rules(name, config, kind=kind, stored=stored_config_)
        except EditRefused as error:
            raise error.under(where) from error
        widget["config"] = config
        result.note_waiting_breakdown(
            change.title or widget.get("title"), config, stored=stored_config_
        )
        if resets:
            result.resets[widget.get("id")] = resets
        result.references.append(
            (f"{where}.config", references(config).without(references(stored_config_)))
        )
    if change.title is not None:
        widget["title"] = change.title
    # A missing, null or empty subtitle all show nothing, so none of them replaces another.
    if change.subtitle is not None and (change.subtitle or widget.get("subtitle")):
        widget["subtitle"] = change.subtitle


def _where_it_goes(
    board: _Board, change: WidgetChange, *, where: str, removed_sections: frozenset[object]
) -> tuple[Json, Json, Json]:
    """The widget's section, the widget, and the section it ends in."""
    found = board.widget(change.id)
    if found is None:
        raise EditRefused(
            f"{where}.id",
            message=f"No widget with id {change.id!r} on this dashboard; read('dashboard', id) "
            "lists each widget's id.",
            code="widget_not_found",
        )
    section, widget = found
    if change.type is not None and change.type != widget.get("type"):
        raise EditRefused(
            f"{where}.type",
            message=f"Widget {change.id!r} is a {widget.get('type')} widget, and a widget's type "
            "cannot "
            "change; send the entry without type, or add a new widget of the other type.",
            code="widget_type_fixed",
        )
    target = (
        board.section_for(change.section, where=f"{where}.section", removed=removed_sections)
        if change.section
        else section
    )
    if target.get("id") in removed_sections:
        raise EditRefused(
            f"{where}.id",
            message=f"Widget {change.id!r} is in a section this call removes; move it to a section "
            "the call keeps, or leave it out.",
            code="section_not_found",
        )
    return section, widget, target


def _new_size(change: WidgetChange, widget_type: object, entry: Json | None) -> tuple[int, int]:
    """The size asked for, else the stored one, else the type's default."""
    if change.size is not None:
        return change.size.w, change.size.h
    rule = size_rule(widget_type)
    stored_w = entry.get("w") if entry is not None else None
    stored_h = entry.get("h") if entry is not None else None
    return (
        stored_w if isinstance(stored_w, int) else rule.w,
        stored_h if isinstance(stored_h, int) else rule.h,
    )


def _apply_widget(
    board: _Board,
    change: WidgetChange,
    *,
    kind: DashboardKind,
    where: str,
    result: EditResult,
    removed_sections: frozenset[object],
    order: tuple[int, int],
) -> _Placement | None:
    section, widget, target = _where_it_goes(
        board, change, where=where, removed_sections=removed_sections
    )
    _apply_content(widget, change, kind=kind, where=where, result=result)
    board.touch(section)
    if change.section is None and change.size is None and change.position is None:
        return None
    entry = _layout_entry(section, change.id)
    widget_type = widget.get("type")
    w, h = _new_size(change, widget_type, entry)
    label = str(widget.get("title") or change.id)
    if change.size is not None:
        _checked_size(widget_type, w=w, h=h, where=where, label=label)
    position = (change.position.x, change.position.y) if change.position else None
    joining = None
    if target is not section:
        entry = _take_widget(section, widget=widget)
        joining = widget
        board.touch(section)
    elif position is not None:
        # Off the grid until it is placed, so its old place is free to others.
        target["layout"] = [item for item in objects(target.get("layout")) if item is not entry]
    elif entry is not None:
        # A resize in place: placements see the new size, whatever the entry order.
        x_now = entry.get("x")
        entry.update(
            w=w, h=h, x=max(0, min(x_now if isinstance(x_now, int) else 0, GRID_COLUMNS - w))
        )
        board.touch(section)
        return None
    return _Placement(
        target=target,
        widget_id=change.id,
        widget_type=widget_type,
        entry=entry,
        w=w,
        h=h,
        position=position,
        where=where,
        label=label,
        order=order,
        joining=joining,
    )


def _add_widget(
    board: _Board,
    new: NewWidget,
    *,
    kind: DashboardKind,
    where: str,
    result: EditResult,
    order: tuple[int, int],
    removed_sections: frozenset[object] = frozenset(),
) -> _Placement:
    if isinstance(new, CustomWidgetRequest):  # pragma: no cover - validate_widgets refuses it
        raise TypeError("a custom widget reached the edit; validate_widgets refuses it first")
    try:
        config = stored_config(new.type, model=new.config, path="config")
        check_rules(new.type, config, kind=kind)
    except EditRefused as error:
        raise error.under(where) from error
    if new.section is not None:
        target = board.section_for(new.section, where=f"{where}.section", removed=removed_sections)
    else:
        kept = [section for section in board.sections if section.get("id") not in removed_sections]
        if not kept:
            raise EditRefused(
                f"{where}.section",
                message="The dashboard keeps no section.",
                code="section_not_found",
            )
        target = kept[0]
    rule = size_rule(new.type)
    w, h = (new.size.w, new.size.h) if new.size else (rule.w, rule.h)
    widget_id = str(uuid.uuid4())
    if new.size is not None:
        _checked_size(new.type, w=w, h=h, where=where, label=new.title)
    widget: Json = {
        "id": widget_id,
        "type": new.type,
        "title": new.title,
        "generatedTitle": "",
        "subtitle": new.subtitle or "",
        "config": config,
    }
    result.references.append((f"{where}.config", references(config)))
    result.note_waiting_breakdown(new.title, config)
    return _Placement(
        target=target,
        widget_id=widget_id,
        widget_type=new.type,
        entry=None,
        w=w,
        h=h,
        position=(new.position.x, new.position.y) if new.position else None,
        where=where,
        label=new.title,
        order=order,
        joining=widget,
    )


def _compact(board: _Board) -> None:
    for section in board.sections:
        if id(section) in board.touched:
            section["layout"] = compact(objects(section.get("layout")))


def _widgets_by_id(config: Mapping[str, object]) -> dict[object, tuple[Json, Json, Json | None]]:
    found: dict[object, tuple[Json, Json, Json | None]] = {}
    for section in objects(config.get("sections")):
        for widget in objects(section.get("widgets")):
            found.setdefault(
                widget.get("id"), (section, widget, _layout_entry(section, widget.get("id")))
            )
    return found


def _widget_changes(
    before: tuple[Json, Json, Json | None],
    *,
    after: tuple[Json, Json, Json | None],
    resets: list[str],
    kind: DashboardKind,
) -> list[str]:
    (old_section, old, old_place), (new_section, new, new_place) = before, after
    parts: list[str] = []
    if old_section.get("id") != new_section.get("id"):
        parts.append(f"moved to {new_section.get('title')!r}")
    if old.get("title") != new.get("title"):
        parts.append(f"retitled {new.get('title')!r}")
    if old.get("subtitle") != new.get("subtitle"):
        parts.append("subtitle set" if new.get("subtitle") else "subtitle cleared")
    old_config, new_config_ = old.get("config"), new.get("config")
    if isinstance(old_config, dict) and isinstance(new_config_, dict):
        keys = changed_config_keys(old_config, after=new_config_)
        sent = [key for key in keys if key not in resets]
        reset = [key for key in keys if key in resets]
        if sent:
            parts.append(f"config {', '.join(sent)} changed")
        if reset:
            parts.append(f"config {', '.join(reset)} reset, as the Opik editor does")
        left = sorted(
            unused_filter_lists(new.get("type"), new_config_, kind=kind)
            - unused_filter_lists(old.get("type"), old_config, kind=kind)
        )
        if left:
            parts.append(f"config {', '.join(left)} kept but not used by the card, as in Opik")
    if new_place is not None and old_place is None:
        parts.append(
            f"given a place at x {new_place.get('x')}, y {new_place.get('y')}, "
            f"w {new_place.get('w')}, h {new_place.get('h')}"
        )
    elif new_place is not None and old_place is not None:
        size_now = (new_place.get("w"), new_place.get("h"))
        size_was = (old_place.get("w"), old_place.get("h"))
        if size_now != size_was:
            parts.append(f"resized to w {size_now[0]}, h {size_now[1]}")
        place_now = (new_place.get("x"), new_place.get("y"))
        place_was = (old_place.get("x"), old_place.get("y"))
        if place_now != place_was:
            parts.append(f"placed at x {place_now[0]}, y {place_now[1]}")
    return parts


def _widget_label(widget: Json, shared_titles: set[object]) -> str:
    """How every line of an answer names a widget: by its title, with its id when another
    widget has that title, and by its id alone when it has none."""
    title = widget.get("title")
    if not title:
        return repr(widget.get("id"))
    return f"{title!r} ({widget.get('id')})" if title in shared_titles else repr(title)


def _shared_titles(before: Mapping[str, object], after: Mapping[str, object]) -> set[object]:
    ids_by_title: dict[object, set[object]] = {}
    for widgets in (_widgets_by_id(before), _widgets_by_id(after)):
        for widget_id, (_, widget, _) in widgets.items():
            ids_by_title.setdefault(widget.get("title"), set()).add(widget_id)
    return {title for title, ids in ids_by_title.items() if len(ids) > 1}


def _packed_up_lines(
    board: _Board, before: Mapping[str, object], after: Mapping[str, object]
) -> list[str]:
    shared = _shared_titles(before, after)
    widgets = _widgets_by_id(after)
    return [
        f"widget {_widget_label(widgets[widget_id][1], shared)}: asked for y {asked}, sits at "
        f"y {sits}, since the grid packs widgets upward"
        for widget_id, asked, sits in board.packed_up
        if widget_id in widgets
    ]


def describe_changes(
    before: Mapping[str, object],
    *,
    after: Mapping[str, object],
    resets: Mapping[object, list[str]] | None = None,
    kind: DashboardKind = "project",
) -> list[str]:
    """Every real difference between two configs, one line per section or widget; a
    title two widgets share is followed by the widget's id."""
    lines: list[str] = []
    old_sections = {
        section_item.get("id"): section_item.get("title")
        for section_item in objects(before.get("sections"))
    }
    new_sections = {
        section_item.get("id"): section_item.get("title")
        for section_item in objects(after.get("sections"))
    }
    for section_id, title in new_sections.items():
        if section_id not in old_sections:
            lines.append(f"section {title!r} added")
        elif old_sections[section_id] != title:
            lines.append(f"section {old_sections[section_id]!r} renamed {title!r}")
    lines += [
        f"section {title!r} removed"
        for sid, title in old_sections.items()
        if sid not in new_sections
    ]
    old_widgets, new_widgets = _widgets_by_id(before), _widgets_by_id(after)
    shared = _shared_titles(before, after)
    for widget_id, now in new_widgets.items():
        section, widget, place = now
        label = _widget_label(widget, shared)
        if widget_id not in old_widgets:
            at = f" at x {place.get('x')}, y {place.get('y')}" if place else ""
            named_by_id = label.endswith(f"{widget_id})") or label == repr(widget_id)
            kind_and_id = (
                widget.get("type") if named_by_id else f"{widget.get('type')}, id {widget_id}"
            )
            lines.append(f"widget {label} ({kind_and_id}) added to {section.get('title')!r}{at}")
            continue
        parts = _widget_changes(
            old_widgets[widget_id],
            after=now,
            resets=list((resets or {}).get(widget_id, [])),
            kind=kind,
        )
        if parts:
            lines.append(f"widget {label}: {', '.join(parts)}")
    lines += [
        f"widget {_widget_label(was[1], shared)} removed"
        for widget_id, was in old_widgets.items()
        if widget_id not in new_widgets
    ]
    return lines


def _sections_by_id(board: _Board, update: DashboardUpdate) -> DashboardUpdate:
    """The update with each renamed section named by its id, whether it was sent by its id or
    by a title one section has."""
    if not update.sections:
        return update
    changes = []
    for index, change in enumerate(update.sections):
        if change.id is not None and board.section_by_id(change.id) is None:
            found = board.section_for(change.id, where=f"sections[{index}].id", removed=frozenset())
            change = change.model_copy(update={"id": found.get("id")})
        changes.append(change)
    return update.model_copy(update={"sections": changes})


def apply_update(
    config: Mapping[str, object], update: DashboardUpdate, *, kind: DashboardKind
) -> EditResult:
    """The config this update makes of ``config``, resolved against the state the call ends in,
    or ``EditRefused``."""
    board = _Board(config)
    result = EditResult(config=board.config, before=config)
    update = _sections_by_id(board, update)
    removed_sections, _ = _resolve(board, update)
    _remove_widgets(board, list(update.remove_widgets or []), result)
    _apply_sections(board, update)
    stored_order = {widget_id: index for index, widget_id in enumerate(_widgets_by_id(config))}
    placements: list[_Placement] = []
    new_count = 0
    for index, entry in enumerate(update.widgets or []):
        where = f"widgets[{index}]"
        placement: _Placement | None
        if isinstance(entry, WidgetChange):
            placement = _apply_widget(
                board,
                entry,
                kind=kind,
                where=where,
                result=result,
                removed_sections=removed_sections,
                order=(0, stored_order.get(entry.id, 0)),
            )
        else:
            placement = _add_widget(
                board,
                entry,
                kind=kind,
                where=where,
                result=result,
                order=(1, new_count),
                removed_sections=removed_sections,
            )
            new_count += 1
        if placement is not None:
            placements.append(placement)
    _remove_sections(board, list(update.remove_sections or []), result)
    _settle(board, placements)
    result.changed.extend(
        describe_changes(config, after=board.config, resets=result.resets, kind=kind)
    )
    result.notes.extend(_packed_up_lines(board, config, board.config))
    board.config["lastModified"] = int(time.time() * 1000)
    return result


def new_config(
    section_titles: list[str], widgets: list[NewWidget], *, kind: DashboardKind
) -> EditResult:
    """A new dashboard's config: the sections in order, then the widgets placed in them."""
    empty: Json = {
        "version": CURRENT_CONFIG_VERSION,
        "sections": [
            {"id": str(uuid.uuid4()), "title": title, "widgets": [], "layout": []}
            for title in section_titles
        ],
    }
    board = _Board(empty)
    result = EditResult(config=board.config)
    _settle(
        board,
        [
            _add_widget(
                board, widget, kind=kind, where=f"widgets[{index}]", result=result, order=(1, index)
            )
            for index, widget in enumerate(widgets)
        ],
    )
    result.changed.extend(describe_changes(empty, after=board.config, kind=kind))
    result.notes.extend(_packed_up_lines(board, empty, board.config))
    board.config["lastModified"] = int(time.time() * 1000)
    return result


__all__ = [
    "Created",
    "EditRefused",
    "EditResult",
    "Prepared",
    "apply_update",
    "describe_changes",
    "new_config",
]
