"""What a dashboard write did, as analytics properties."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, replace

from pydantic import BaseModel

from opik_mcp.analytics.events import capped_count
from opik_mcp.writes.operations.dashboard.base import Json, objects
from opik_mcp.writes.operations.dashboard.edit import Prepared
from opik_mcp.writes.operations.dashboard.layout import BUILT_IN_TYPES
from opik_mcp.writes.operations.dashboard.models import (
    DashboardCreate,
    DashboardUpdate,
    WidgetChange,
)


def analytics_facts(items: list[BaseModel], prepared: object) -> dict[str, str]:
    """Scope and how much the write added, changed and removed, counted from what was
    sent to Opik and not from what the call asked; never a name, an id, a title or a
    config value."""
    item = items[0]
    if isinstance(item, DashboardCreate):
        return _facts(
            scope=item.kind,
            sections_added=len(item.sections or []) or 1,
            added_types=[widget.type for widget in item.widgets or []],
        )
    if not (isinstance(item, DashboardUpdate) and isinstance(prepared, Prepared)):
        return {}
    details_changed = prepared.name is not None or prepared.description is not None
    edit = prepared.edit
    if edit is None:
        return _facts(scope=prepared.kind, details_changed=details_changed)
    before, after = _widgets(edit.before), _widgets(edit.config)
    stored, kept = Counter(key for key, _ in before), Counter(key for key, _ in after)
    changes = [entry for entry in item.widgets or [] if isinstance(entry, WidgetChange)]
    was, now = _first_copies(before), _first_copies(after)
    old_titles, new_titles = _section_titles(edit.before), _section_titles(edit.config)
    return _facts(
        scope=prepared.kind,
        details_changed=details_changed,
        sections_added=len(new_titles.keys() - old_titles.keys()),
        sections_renamed=sum(
            1 for key, title in new_titles.items() if key in old_titles and old_titles[key] != title
        ),
        sections_removed=len(old_titles.keys() - new_titles.keys()),
        added_types=[widget.type for key, widget in after if key not in stored],
        changed=sum(1 for entry in changes if _changed(entry, was, now)),
        removed=sum((stored - kept).values()),
    )


@dataclass(frozen=True)
class _Widget:
    """What a call can change of a stored widget; ``place`` also moves when a neighbour does."""

    section: object
    type: object
    content: Json
    size: tuple[object, object]
    place: tuple[object, object]


def _changed(
    entry: WidgetChange, before: Mapping[object, _Widget], after: Mapping[object, _Widget]
) -> bool:
    old, new = before.get(entry.id), after.get(entry.id)
    if old is None or new is None:
        return False
    if entry.position is None:
        old, new = replace(old, place=(None, None)), replace(new, place=(None, None))
    return old != new


def _facts(
    *,
    scope: str,
    details_changed: bool = False,
    sections_added: int = 0,
    sections_renamed: int = 0,
    sections_removed: int = 0,
    added_types: list[object] | None = None,
    changed: int = 0,
    removed: int = 0,
) -> dict[str, str]:
    types = added_types or []
    return {
        "dashboard_scope": scope,
        "details_changed": str(details_changed).lower(),
        "sections_added_count": capped_count(sections_added),
        "sections_renamed_count": capped_count(sections_renamed),
        "sections_removed_count": capped_count(sections_removed),
        "widgets_added_count": capped_count(len(types)),
        "widgets_changed_count": capped_count(changed),
        "widgets_removed_count": capped_count(removed),
        **{
            f"{widget_type}_widgets_added_count": capped_count(types.count(widget_type))
            for widget_type in BUILT_IN_TYPES
        },
    }


def _section_titles(config: Mapping[str, object]) -> dict[object, object]:
    return {section.get("id"): section.get("title") for section in objects(config.get("sections"))}


def _first_copies(widgets: list[tuple[object, _Widget]]) -> dict[object, _Widget]:
    """An edit changes the first copy of a repeated id."""
    found: dict[object, _Widget] = {}
    for key, widget in widgets:
        found.setdefault(key, widget)
    return found


def _widgets(config: Mapping[str, object]) -> list[tuple[object, _Widget]]:
    """Every stored widget with its id, a repeated id once per copy."""
    found: list[tuple[object, _Widget]] = []
    for section in objects(config.get("sections")):
        layout = objects(section.get("layout"))
        for widget in objects(section.get("widgets")):
            key = widget.get("id")
            entry = next((entry for entry in layout if entry.get("i") == key), {})
            found.append(
                (
                    key,
                    _Widget(
                        section=section.get("id"),
                        type=widget.get("type"),
                        content=widget,
                        size=(entry.get("w"), entry.get("h")),
                        place=(entry.get("x"), entry.get("y")),
                    ),
                )
            )
    return found


__all__ = ["analytics_facts"]
