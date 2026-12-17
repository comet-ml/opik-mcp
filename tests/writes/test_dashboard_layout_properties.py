"""Random sequences of dashboard edits keep the grid valid.

Seeded, so a failure names the seed that reproduces it. After every edit: no
two widgets overlap, no id is used twice, every widget has one layout entry
inside the grid, and a widget the edit did not name is unchanged. Any order of
a call's entries that keeps its new widgets in their listed order gives the
same config or the same refusal, and every asked-for place holds.
"""

from __future__ import annotations

import copy
import itertools
import random
from typing import cast

import pytest

from opik_mcp.writes.operations.dashboard.edit import EditRefused, apply_update
from opik_mcp.writes.operations.dashboard.layout import GRID_COLUMNS, MAX_HEIGHT
from opik_mcp.writes.operations.dashboard.models import DashboardUpdate

Json = dict[str, object]
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
TYPES = ("project_metrics", "project_stats_card", "text_markdown", "view")
STEPS = 40


def _sections(config: Json) -> list[Json]:
    return cast("list[Json]", config["sections"])


def _items(section: Json, key: str) -> list[Json]:
    return cast("list[Json]", section[key])


def _start() -> Json:
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-0",
                "title": "A",
                "widgets": [
                    {"id": "c-view", "type": "view", "title": "V", "config": {"view_id": "v"}},
                    {"id": "c-ollie", "type": "ollie_chart", "title": "O", "config": {"q": 1}},
                ],
                "layout": [
                    {"i": "c-view", "x": 0, "y": 0, "w": 2, "h": 4},
                    {"i": "c-ollie", "x": 2, "y": 0, "w": 2, "h": 4},
                ],
            },
            {"id": "s-1", "title": "B", "widgets": [], "layout": []},
        ],
    }


def _new_widget(rng: random.Random, sections: list[Json]) -> Json:
    widget_type = rng.choice(TYPES[:3])
    config: Json = {"content": "x"} if widget_type == "text_markdown" else {}
    return {
        "type": widget_type,
        "title": f"w{rng.randrange(10_000)}",
        "section": rng.choice(sections)["id"],
        "config": config,
    }


def _one_change(rng: random.Random, widget_id: object, sections: list[Json]) -> Json:
    choice = rng.random()
    if choice < 0.3:
        return {"id": widget_id, "section": rng.choice(sections)["id"]}
    if choice < 0.6:
        return {"id": widget_id, "size": {"w": rng.randint(1, 6), "h": rng.randint(1, 12)}}
    if choice < 0.85:
        return {"id": widget_id, "position": {"x": rng.randint(0, 5), "y": rng.randint(0, 20)}}
    return {"id": widget_id, "title": f"t{rng.randrange(100)}"}


def _random_update(rng: random.Random, config: Json) -> Json:
    """One to three operations in one call: adds, changes, removals and section edits mixed."""
    sections = _sections(config)
    widgets = [w["id"] for s in sections for w in _items(s, "widgets")]
    update: Json = {}
    for _ in range(rng.randint(1, 3)):
        choice = rng.random()
        if not widgets or choice < 0.25:
            cast("list[object]", update.setdefault("widgets", [])).append(
                _new_widget(rng, sections)
            )
        elif choice < 0.45:
            cast("list[object]", update.setdefault("remove_widgets", [])).append(
                rng.choice(widgets)
            )
        elif choice < 0.75:
            cast("list[object]", update.setdefault("widgets", [])).append(
                _one_change(rng, rng.choice(widgets), sections)
            )
        elif choice < 0.85:
            cast("list[object]", update.setdefault("sections", [])).append(
                {"title": f"S{rng.randrange(1000)}"}
            )
        elif choice < 0.93:
            section = rng.choice(sections)
            cast("list[object]", update.setdefault("sections", [])).append(
                {"id": section["id"], "title": f"R{rng.randrange(1000)}"}
            )
        else:
            cast("list[object]", update.setdefault("remove_sections", [])).append(
                rng.choice(sections)["id"]
            )
    return update


def _overlap(a: Json, b: Json) -> bool:
    ax, ay, aw, ah = (cast(int, a[k]) for k in ("x", "y", "w", "h"))
    bx, by, bw, bh = (cast(int, b[k]) for k in ("x", "y", "w", "h"))
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def _assert_valid(config: Json, seed: int, step: int) -> None:
    where = f"seed {seed}, step {step}"
    ids = [w["id"] for s in _sections(config) for w in _items(s, "widgets")]
    assert len(ids) == len(set(ids)), f"{where}: a widget id is used twice: {ids}"
    for section in _sections(config):
        widget_ids = sorted(str(w["id"]) for w in _items(section, "widgets"))
        layout = _items(section, "layout")
        assert sorted(str(e["i"]) for e in layout) == widget_ids, (
            f"{where}: section {section['id']} layout and widgets differ"
        )
        for entry in layout:
            x, w, h = (cast(int, entry[k]) for k in ("x", "w", "h"))
            inside = x >= 0 and x + w <= GRID_COLUMNS and 1 <= h <= MAX_HEIGHT
            assert inside, f"{where}: {entry} is outside the grid"
        for n, a in enumerate(layout):
            for b in layout[n + 1 :]:
                assert not _overlap(a, b), f"{where}: {a['i']} overlaps {b['i']}"


def _named(update: Json, before: Json) -> set[object]:
    """Widgets the call names, or holds in a section it removes."""
    named = set(cast("list[object]", update.get("remove_widgets", [])))
    named |= {w.get("id") for w in cast("list[Json]", update.get("widgets", []))}
    removed = set(cast("list[object]", update.get("remove_sections", [])))
    named |= {
        w["id"] for s in _sections(before) if s["id"] in removed for w in _items(s, "widgets")
    }
    return named


def _widget_settings(config: Json) -> dict[object, Json]:
    return {w["id"]: w for s in _sections(config) for w in _items(s, "widgets")}


@pytest.mark.parametrize("seed", range(25))
def test_random_edits_keep_the_grid_valid_and_untouched_widgets_unchanged(seed: int) -> None:
    rng = random.Random(seed)
    config = _start()
    for step in range(STEPS):
        update = _random_update(rng, config)
        before = copy.deepcopy(config)
        try:
            config = apply_update(
                config,
                DashboardUpdate.model_validate({"id": DASHBOARD_ID, **update}),
                kind="project",
            ).config
        except EditRefused:
            assert config == before, f"seed {seed}, step {step}: a refusal changed the config"
            continue
        _assert_valid(config, seed, step)
        untouched = {
            k: v for k, v in _widget_settings(before).items() if k not in _named(update, before)
        }
        after = _widget_settings(config)
        assert {k: after[k] for k in untouched} == untouched, (
            f"seed {seed}, step {step}: a widget the edit did not name changed"
        )


def _widget_entries(rng: random.Random, config: Json) -> list[Json]:
    """Two to four widget entries for one call: changes to distinct widgets, and new widgets."""
    sections = _sections(config)
    widgets = [w["id"] for s in sections for w in _items(s, "widgets")]
    rng.shuffle(widgets)
    entries: list[Json] = []
    for _ in range(rng.randint(2, 4)):
        if widgets and rng.random() < 0.7:
            entries.append(_one_change(rng, widgets.pop(), sections))
        else:
            entries.append(_new_widget(rng, sections))
    return entries


def _keeps_new_widgets_in_order(entries: tuple[Json, ...], listed: list[Json]) -> bool:
    new = [e for e in listed if "id" not in e]
    return [e for e in entries if "id" not in e] == new


def _outcome(
    config: Json, entries: list[Json], monkeypatch: pytest.MonkeyPatch, *, prefix: str
) -> object:
    """The config the call makes, with new ids numbered in creation order, or its refusal code."""
    counter = itertools.count()
    monkeypatch.setattr(
        "opik_mcp.writes.operations.dashboard.edit.uuid.uuid4",
        lambda: f"{prefix}-{next(counter)}",
    )
    try:
        result = apply_update(
            config,
            DashboardUpdate.model_validate({"id": DASHBOARD_ID, "widgets": entries}),
            kind="project",
        )
    except EditRefused as refusal:
        return refusal.code
    made = copy.deepcopy(result.config)
    made.pop("lastModified", None)
    packed_up = 0
    for entry in entries:
        if "position" in entry:
            asked = cast("Json", entry["position"])
            placed = next(
                e for s in _sections(made) for e in _items(s, "layout") if e["i"] == entry["id"]
            )
            assert placed["x"] == asked["x"], f"{entry['id']} asked for {asked}, ended at {placed}"
            assert cast("int", placed["y"]) <= cast("int", asked["y"]), (
                f"{entry['id']} asked for {asked}, ended at {placed}"
            )
            packed_up += placed["y"] != asked["y"]
    assert len(result.notes) == packed_up, (
        f"{packed_up} asked-for places were packed up, but the answer says {result.notes}"
    )
    return made


@pytest.mark.parametrize("seed", range(20))
def test_the_order_of_a_calls_entries_does_not_change_its_result(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(seed)
    config = _start()
    for step in range(12):
        entries = _widget_entries(rng, config)
        outcomes = [
            _outcome(config, list(order), monkeypatch, prefix=f"s{step}")
            for order in itertools.permutations(entries)
            if _keeps_new_widgets_in_order(order, entries)
        ]
        assert all(o == outcomes[0] for o in outcomes), (
            f"seed {seed}, step {step}: the entries' order changed the result of {entries}"
        )
        made = outcomes[0]
        config = made if isinstance(made, dict) else _grow(rng, config, monkeypatch, step=step)


def _grow(rng: random.Random, config: Json, monkeypatch: pytest.MonkeyPatch, *, step: int) -> Json:
    """The board with one more widget, so a run of refusals still moves on."""
    made = _outcome(config, [_new_widget(rng, _sections(config))], monkeypatch, prefix=f"g{step}")
    return made if isinstance(made, dict) else config
