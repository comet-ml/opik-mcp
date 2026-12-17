"""``dashboard.update`` applied to a stored config: what changes, what is kept
exactly, and what is refused before anything is sent."""

from __future__ import annotations

import copy
import json
import pathlib
from typing import cast

import pytest

from opik_mcp.writes.operations.dashboard.edit import EditRefused, apply_update
from opik_mcp.writes.operations.dashboard.layout import compact, first_free_place
from opik_mcp.writes.operations.dashboard.models import DashboardUpdate

DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def _config() -> dict[str, object]:
    data = json.loads((FIXTURES / "dashboard_two_sections.json").read_text())
    return cast("dict[str, object]", data)


def _update(**fields: object) -> DashboardUpdate:
    return DashboardUpdate.model_validate({"id": DASHBOARD_ID, **fields})


def _section(config: dict[str, object], section_id: str) -> dict[str, object]:
    sections = config["sections"]
    assert isinstance(sections, list)
    return next(s for s in sections if s["id"] == section_id)


def _items(value: object) -> list[dict[str, object]]:
    assert isinstance(value, list)
    return cast("list[dict[str, object]]", value)


def _place(config: dict[str, object], widget_id: str) -> dict[str, object]:
    sections = config["sections"]
    assert isinstance(sections, list)
    return next(e for s in sections for e in s["layout"] if e["i"] == widget_id)


def test_unknown_fields_and_untouched_sections_come_back_exactly() -> None:
    stored = _config()
    result = apply_update(stored, _update(remove_widgets=["w-card"]), kind="project")

    assert result.config["futureField"] == {"kept": True}
    assert _section(result.config, "s-2") == _section(stored, "s-2")
    assert _section(result.config, "s-1")["collapsed"] is False
    assert stored == _config()


def test_a_removed_widget_comes_back_with_its_full_settings() -> None:
    result = apply_update(_config(), _update(remove_widgets=["w-cost"]), kind="project")

    assert result.removed_widgets == [
        {
            "section": "Overview",
            "widget": {
                "id": "w-cost",
                "type": "project_metrics",
                "title": "Cost",
                "config": {"a": 1},
            },
            "layout": {"i": "w-cost", "x": 0, "y": 0, "w": 2, "h": 4, "minW": 2},
        }
    ]
    assert "w-cost" not in [w["id"] for w in _items(_section(result.config, "s-1")["widgets"])]


def test_removing_a_section_lists_its_widgets_by_id_type_and_title() -> None:
    result = apply_update(_config(), _update(remove_sections=["s-2"]), kind="project")

    assert result.removed_widgets == [
        {"section": "Notes", "id": "w-text", "type": "text_markdown", "title": "Notes"}
    ]
    assert result.removed_sections == [{"id": "s-2", "title": "Notes"}]


def test_a_custom_widget_can_be_moved_into_a_new_section_by_its_title() -> None:
    result = apply_update(
        _config(),
        _update(sections=[{"title": "Custom"}], widgets=[{"id": "w-view", "section": "Custom"}]),
        kind="project",
    )

    sections = result.config["sections"]
    assert isinstance(sections, list)
    moved_to = next(s for s in sections if s["title"] == "Custom")
    assert [w["id"] for w in moved_to["widgets"]] == ["w-view"]
    assert moved_to["layout"][0]["i"] == "w-view"
    assert (moved_to["layout"][0]["x"], moved_to["layout"][0]["y"]) == (0, 0)
    assert "w-view" not in [e["i"] for e in _items(_section(result.config, "s-1")["layout"])]


def test_a_resize_keeps_the_place_and_pushes_a_covered_neighbour_down() -> None:
    result = apply_update(
        _config(), _update(widgets=[{"id": "w-cost", "size": {"w": 3, "h": 4}}]), kind="project"
    )

    assert _place(result.config, "w-cost") == {
        "i": "w-cost",
        "x": 0,
        "y": 0,
        "w": 3,
        "h": 4,
        "minW": 2,
    }
    assert cast(int, _place(result.config, "w-card")["y"]) >= 4


def test_a_size_below_the_widgets_minimum_is_refused_with_its_limits() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _config(), _update(widgets=[{"id": "w-cost", "size": {"w": 1, "h": 4}}]), kind="project"
        )

    assert refusal.value.code == "size_out_of_range"
    assert "w 2-6" in refusal.value.message


def test_an_exact_place_over_another_widget_is_refused_and_names_it() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _config(),
            _update(widgets=[{"id": "w-card", "position": {"x": 4, "y": 0}}]),
            kind="project",
        )

    assert refusal.value.code == "widgets_overlap"
    assert "w-view" in refusal.value.message


@pytest.mark.parametrize(
    ("update", "code"),
    [
        ({"remove_widgets": ["w-missing"]}, "widget_not_found"),
        ({"remove_sections": ["s-missing"]}, "section_not_found"),
        ({"remove_sections": ["s-1", "s-2"]}, "last_section"),
        ({"widgets": [{"id": "w-cost", "section": "Elsewhere"}]}, "section_not_found"),
        ({"sections": [{"title": "Notes"}]}, "section_exists"),
        (
            {
                "widgets": [
                    {"id": "w-cost", "section": "Notes"},
                    {"id": "w-cost", "size": {"w": 2, "h": 4}},
                ]
            },
            "widget_repeated",
        ),
        ({"widgets": [{"id": "w-cost", "position": {"x": 5, "y": 0}}]}, "position_out_of_range"),
    ],
)
def test_an_update_that_cannot_apply_is_refused_with_its_code(
    update: dict[str, object], code: str
) -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(_config(), _update(**update), kind="project")

    assert refusal.value.code == code


def test_a_section_title_two_sections_share_must_be_named_by_id() -> None:
    stored = _config()
    _section(stored, "s-2")["title"] = "Overview"

    with pytest.raises(EditRefused) as refusal:
        apply_update(
            stored, _update(widgets=[{"id": "w-card", "section": "Overview"}]), kind="project"
        )

    assert refusal.value.code == "section_ambiguous"
    assert "s-1" in refusal.value.message
    assert "s-2" in refusal.value.message


def test_a_section_is_renamed_by_its_unique_title() -> None:
    result = apply_update(
        _config(), _update(sections=[{"id": "Notes", "title": "Remarks"}]), kind="project"
    )

    assert _section(result.config, "s-2")["title"] == "Remarks"
    assert result.changed == ["section 'Notes' renamed 'Remarks'"]


def test_a_rename_by_a_title_two_sections_share_is_refused_with_their_ids() -> None:
    stored = _config()
    _section(stored, "s-2")["title"] = "Overview"
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            stored, _update(sections=[{"id": "Overview", "title": "Remarks"}]), kind="project"
        )

    assert refusal.value.code == "section_ambiguous"
    assert "s-1" in refusal.value.message
    assert "s-2" in refusal.value.message


def test_a_section_is_renamed_by_its_id() -> None:
    result = apply_update(
        _config(), _update(sections=[{"id": "s-2", "title": "Remarks"}]), kind="project"
    )

    assert _section(result.config, "s-2")["title"] == "Remarks"
    assert result.changed == ["section 'Notes' renamed 'Remarks'"]


def test_compaction_closes_gaps_without_jumping_a_widget_past_another() -> None:
    layout = [
        {"i": "top", "x": 0, "y": 3, "w": 6, "h": 2},
        {"i": "below", "x": 0, "y": 9, "w": 2, "h": 2},
    ]

    assert [(e["i"], e["y"]) for e in compact(copy.deepcopy(layout))] == [("top", 0), ("below", 2)]


def test_a_new_place_is_the_lowest_leftmost_run_of_columns() -> None:
    layout = [
        {"i": "a", "x": 0, "y": 0, "w": 2, "h": 4},
        {"i": "b", "x": 2, "y": 0, "w": 2, "h": 2},
    ]

    assert first_free_place(layout, w=2) == (4, 0)
    assert first_free_place(layout, w=4) == (2, 2)


def test_widgets_move_out_of_a_section_the_same_call_removes() -> None:
    result = apply_update(
        _config(),
        _update(
            sections=[{"title": "Spend"}],
            widgets=[{"id": "w-text", "section": "Spend"}],
            remove_sections=["s-2"],
        ),
        kind="project",
    )

    sections = _items(result.config["sections"])
    assert [s["title"] for s in sections] == ["Overview", "Spend"]
    assert [w["id"] for w in _items(sections[1]["widgets"])] == ["w-text"]
    assert result.removed_widgets == []


def test_the_only_section_can_go_when_the_same_call_adds_one() -> None:
    stored = _config()
    stored["sections"] = [_section(stored, "s-2")]

    result = apply_update(
        stored, _update(sections=[{"title": "New"}], remove_sections=["s-2"]), kind="project"
    )

    assert [s["title"] for s in _items(result.config["sections"])] == ["New"]


@pytest.mark.parametrize(
    "fields",
    [
        {"widgets": []},
        {"remove_widgets": []},
        {"description": None},
        {"sections": [], "remove_sections": []},
    ],
)
def test_an_update_that_changes_nothing_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="update_empty"):
        _update(**fields)


def test_a_section_cannot_be_renamed_to_another_sections_title() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _config(), _update(sections=[{"id": "s-2", "title": "Overview"}]), kind="project"
        )

    assert refusal.value.code == "section_exists"


def test_a_new_dashboard_cannot_have_two_sections_of_one_title() -> None:
    from opik_mcp.writes.operations.dashboard.models import DashboardCreate

    with pytest.raises(ValueError, match="section_exists"):
        DashboardCreate.model_validate(
            {"name": "d", "workspace": True, "sections": [{"title": "A"}, {"title": "A"}]}
        )


def _board(*widgets: tuple[str, int, int, int, int]) -> dict[str, object]:
    """One section of text widgets at the given places."""
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-1",
                "title": "A",
                "widgets": [
                    {"id": i, "type": "text_markdown", "title": i.upper(), "config": {"content": i}}
                    for i, *_ in widgets
                ],
                "layout": [{"i": i, "x": x, "y": y, "w": w, "h": h} for i, x, y, w, h in widgets],
            }
        ],
    }


def _layout_by_title(config: dict[str, object]) -> list[tuple[object, ...]]:
    section = _section(config, "s-1")
    titles = {w["id"]: w["title"] for w in _items(section["widgets"])}
    return sorted(
        (titles[e["i"]], e["x"], e["y"], e["w"], e["h"]) for e in _items(section["layout"])
    )


def _note(title: str, **extra: object) -> dict[str, object]:
    return {"type": "text_markdown", "title": title, "config": {"content": "x"}, **extra}


def test_a_resize_is_seen_by_new_widgets_whatever_the_entry_order() -> None:
    entries = [_note("N"), {"id": "w2", "size": {"w": 4, "h": 4}}]
    results = [
        _layout_by_title(
            apply_update(
                _board(("w1", 0, 0, 2, 4), ("w2", 2, 0, 2, 4)),
                _update(widgets=order),
                kind="project",
            ).config
        )
        for order in (entries, entries[::-1])
    ]

    assert results[0] == results[1]


@pytest.mark.parametrize("reverse", [False, True])
def test_an_exact_place_a_resize_grows_into_is_refused(reverse: bool) -> None:
    entries = [{"id": "w1", "size": {"w": 4, "h": 4}}, _note("New", position={"x": 2, "y": 0})]

    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _board(("w1", 0, 0, 2, 4)),
            _update(widgets=entries[::-1] if reverse else entries),
            kind="project",
        )

    assert refusal.value.code == "widgets_overlap"


def test_two_new_widgets_at_one_place_are_named_by_title_and_entry() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _board(("w1", 0, 0, 2, 4)),
            _update(
                widgets=[
                    _note("N1", position={"x": 2, "y": 0}),
                    _note("N2", position={"x": 2, "y": 0}),
                ]
            ),
            kind="project",
        )

    assert refusal.value.code == "widgets_overlap"
    assert "N1" in refusal.value.message
    assert "widgets[0]" in refusal.value.message


def test_an_exact_place_below_the_others_is_held_where_the_grid_packs_it_and_said_so() -> None:
    result = apply_update(
        _board(("w1", 0, 0, 2, 4)),
        _update(widgets=[{"id": "w1", "position": {"x": 4, "y": 8}}]),
        kind="project",
    )

    assert (_place(result.config, "w1")["x"], _place(result.config, "w1")["y"]) == (4, 0)
    said = [line for line in result.notes if "y 8" in line]
    assert len(said) == 1
    assert "y 0" in said[0]


def test_a_section_sent_with_its_own_title_on_a_board_with_twin_titles_is_no_rename() -> None:
    config = _config()
    _section(config, "s-2")["title"] = "Overview"

    result = apply_update(
        config,
        _update(
            sections=[{"id": "s-1", "title": "Overview"}], widgets=[{"id": "w-cost", "title": "C"}]
        ),
        kind="project",
    )

    assert result.changed == ["widget 'C': retitled 'C'"]


def test_a_widget_stored_without_a_place_is_said_to_be_given_one() -> None:
    config = _config()
    section = _section(config, "s-2")
    section["layout"] = []

    result = apply_update(
        config, _update(widgets=[{"id": "w-text", "size": {"w": 3, "h": 4}}]), kind="project"
    )

    assert result.changed == ["widget 'Notes': given a place at x 0, y 0, w 3, h 4"]


def test_an_emptied_subtitle_is_said_to_be_cleared() -> None:
    config = _config()
    _items(_section(config, "s-1")["widgets"])[0]["subtitle"] = "old"

    result = apply_update(
        config, _update(widgets=[{"id": "w-cost", "subtitle": ""}]), kind="project"
    )

    assert result.changed == ["widget 'Cost': subtitle cleared"]


def test_widgets_that_share_a_title_are_told_apart_by_id() -> None:
    config = _config()
    _items(_section(config, "s-2")["widgets"])[0]["title"] = "Cost"

    result = apply_update(config, _update(remove_widgets=["w-text"]), kind="project")

    assert result.changed == ["widget 'Cost' (w-text) removed"]


def test_fields_a_new_metric_resets_are_told_apart_from_fields_sent() -> None:
    config = _config()
    _items(_section(config, "s-1")["widgets"])[0]["config"] = {
        "metricType": "TRACE_COUNT",
        "traceFilters": [
            {
                "id": "f",
                "field": "tags",
                "type": "list",
                "operator": "contains",
                "key": "",
                "value": "x",
            }
        ],
    }

    result = apply_update(
        config,
        _update(widgets=[{"id": "w-cost", "config": {"metricType": "COST"}}]),
        kind="project",
    )

    assert result.changed == [
        "widget 'Cost': config metricType changed, "
        "config traceFilters reset, as the Opik editor does"
    ]


def _ui_first_available(layout: list[tuple[int, int, int, int]], w: int) -> tuple[int, int]:
    """``findFirstAvailablePosition`` from the Opik UI's lib/dashboard/layout.ts, copied
    here so the test does not share the code under test: the leftmost run of ``w``
    columns whose tallest column is lowest; a gap under a widget does not count."""
    heights = [0] * 6
    for x, y, width, height in layout:
        for column in range(x, min(x + width, 6)):
            heights[column] = max(heights[column], y + height)
    best_x, best_y = 0, None
    for x in range(0, 6 - w + 1):
        top = max(heights[x : x + w])
        if best_y is None or top < best_y:
            best_x, best_y = x, top
    return best_x, best_y or 0


@pytest.mark.parametrize(
    ("stored", "new_size", "move"),
    [
        # A 1x2 card added where (5, 0) is a gap above a widget in column 5.
        ([("w1", 0, 0, 3, 4), ("w2", 3, 0, 2, 4), ("w3", 5, 2, 1, 2)], (1, 2), False),
        # A 2x4 widget moved into a section where (4, 0) is a gap above a tall widget.
        ([("w1", 0, 0, 4, 6), ("w2", 4, 4, 2, 6)], (2, 4), True),
    ],
    ids=["card into a section with a gap", "widget moved into a section with a gap"],
)
def test_a_widget_without_a_position_goes_where_the_opik_ui_puts_it(
    stored: list[tuple[str, int, int, int, int]], new_size: tuple[int, int], move: bool
) -> None:
    config = _board(*stored)
    sections = config["sections"]
    assert isinstance(sections, list)
    other = {
        "id": "s-2",
        "title": "B",
        "widgets": [{"id": "m", "type": "text_markdown", "title": "M", "config": {"content": "m"}}],
        "layout": [{"i": "m", "x": 0, "y": 0, "w": new_size[0], "h": new_size[1]}],
    }
    sections.append(other)
    entry = (
        {"id": "m", "section": "s-1"}
        if move
        else {
            "type": "project_stats_card",
            "title": "Card",
            "size": {"w": new_size[0], "h": new_size[1]},
            "config": {},
        }
    )

    result = apply_update(config, _update(widgets=[entry]), kind="project")

    expected = _ui_first_available([(x, y, w, h) for _, x, y, w, h in stored], new_size[0])
    placed = [
        e
        for e in _items(_section(result.config, "s-1")["layout"])
        if e["i"] not in {s[0] for s in stored}
    ]
    assert (placed[0]["x"], placed[0]["y"]) == expected


Json = dict[str, object]


def _ending_config() -> Json:
    """A dashboard whose edits are resolved against the state the call ends in."""
    data = json.loads((FIXTURES / "dashboard_two_widgets_and_an_empty_section.json").read_text())
    return cast("Json", data)


def _apply(**fields: object) -> list[str]:
    return apply_update(
        _ending_config(),
        DashboardUpdate.model_validate({"id": DASHBOARD_ID, **fields}),
        kind="project",
    ).changed


def _refused(**fields: object) -> EditRefused:
    with pytest.raises(EditRefused) as refusal:
        _apply(**fields)
    return refusal.value


def test_a_removed_widget_frees_its_place_for_a_new_one() -> None:
    changed = _apply(
        remove_widgets=["w1"],
        widgets=[
            {
                "type": "text_markdown",
                "title": "New",
                "config": {"content": "x"},
                "position": {"x": 0, "y": 0},
            }
        ],
    )

    assert any("'New'" in line and "added" in line for line in changed)


@pytest.mark.parametrize(
    "widget",
    [
        {"type": "text_markdown", "title": "New", "config": {"content": "x"}, "section": "B"},
        {"id": "w1", "section": "B"},
    ],
)
def test_nothing_goes_into_a_section_the_same_call_removes(widget: Json) -> None:
    refusal = _refused(remove_sections=["s2"], widgets=[widget])

    assert refusal.code == "section_not_found"
    assert "removes" in refusal.message


def test_a_removed_sections_title_can_be_used_again() -> None:
    changed = _apply(remove_sections=["s2"], sections=[{"title": "B"}])

    assert "section 'B' added" in changed


def test_two_sections_can_swap_titles() -> None:
    changed = _apply(sections=[{"id": "s1", "title": "B"}, {"id": "s2", "title": "A"}])

    assert sorted(changed) == ["section 'A' renamed 'B'", "section 'B' renamed 'A'"]


def test_a_widget_cannot_be_edited_and_removed_in_one_call() -> None:
    assert (
        _refused(remove_widgets=["w1"], widgets=[{"id": "w1", "title": "X"}]).code
        == "widget_repeated"
    )


@pytest.mark.parametrize(
    "widget",
    [
        {"id": "w1", "title": "Notes"},
        {"id": "w1", "size": {"w": 2, "h": 4}},
        {"id": "w1", "position": {"x": 0, "y": 0}},
        {"id": "w1", "subtitle": ""},
        {"id": "w2", "config": {"metricType": "FEEDBACK_SCORES"}},
    ],
)
def test_an_edit_to_the_values_already_stored_reports_nothing(widget: Json) -> None:
    assert _apply(widgets=[widget]) == []


def test_a_section_renamed_to_its_own_title_reports_nothing() -> None:
    assert _apply(sections=[{"id": "s1", "title": "A"}]) == []


@pytest.mark.parametrize("entry", [{"id": "w1", "title": None}, {"id": "w1", "config": None}])
def test_an_entry_with_nothing_in_it_is_refused(entry: Json) -> None:
    with pytest.raises(ValueError, match="widget_change_empty"):
        DashboardUpdate.model_validate({"id": DASHBOARD_ID, "widgets": [entry]})


def test_a_subtitle_change_is_listed() -> None:
    assert _apply(widgets=[{"id": "w1", "subtitle": "Read first"}]) == [
        "widget 'Notes': subtitle set"
    ]


def test_a_neighbour_pushed_by_a_resize_is_listed_with_its_new_place() -> None:
    changed = _apply(widgets=[{"id": "w1", "size": {"w": 4, "h": 4}}])

    assert "widget 'Notes': resized to w 4, h 4" in changed
    assert "widget 'M': placed at x 2, y 4" in changed


def test_a_metric_change_resets_what_the_editor_resets() -> None:
    result = apply_update(
        _ending_config(),
        DashboardUpdate.model_validate(
            {
                "id": DASHBOARD_ID,
                "widgets": [{"id": "w2", "config": {"metricType": "THREAD_FEEDBACK_SCORES"}}],
            }
        ),
        kind="project",
    )

    sections = cast("list[Json]", result.config["sections"])
    config = cast("list[Json]", sections[0]["widgets"])[1]["config"]
    # The stored score pick and breakdown are reset; keys the widget never stored stay
    # absent, since an absent key already reads as the empty default.
    assert config == {
        "metricType": "THREAD_FEEDBACK_SCORES",
        "feedbackScores": [],
        "breakdown": {"field": "none"},
    }
    assert any("feedbackScores" in line and "breakdown" in line for line in result.changed)


def test_a_nested_refusal_keeps_its_code_on_an_edit() -> None:
    refusal = _refused(widgets=[{"id": "w2", "config": {"breakdown": {"field": "metadata"}}}])

    assert refusal.code == "breakdown_key_missing"
    assert ".." not in refusal.message
    assert "Value error" not in refusal.message


def test_experiment_ids_are_stored_without_spaces() -> None:
    result = apply_update(
        _ending_config(),
        DashboardUpdate.model_validate(
            {
                "id": DASHBOARD_ID,
                "widgets": [
                    {
                        "type": "experiment_leaderboard",
                        "title": "L",
                        "config": {
                            "filters": [
                                {"field": "experiment_ids", "operator": "=", "value": "a, b"}
                            ]
                        },
                    }
                ],
            }
        ),
        kind="project",
    )

    sections = cast("list[Json]", result.config["sections"])
    added = cast("list[Json]", sections[0]["widgets"])[-1]
    (row,) = cast("list[Json]", cast(Json, added["config"])["filters"])
    assert row["value"] == "a,b"


def _with_filter_and_projects() -> Json:
    config = _ending_config()
    sections = cast("list[Json]", config["sections"])
    widget = cast("list[Json]", sections[0]["widgets"])[1]
    widget["config"] = {
        "metricType": "TRACE_COUNT",
        "traceFilters": [
            {
                "id": "f1",
                "field": "tags",
                "type": "list",
                "operator": "contains",
                "key": "",
                "value": "x",
            }
        ],
        "projectIds": ["0193a300-0000-7000-8000-00000000b001"],
    }
    return config


@pytest.mark.parametrize(
    "config",
    [
        {"traceFilters": [{"field": "tags", "operator": "contains", "value": "x"}]},
        {"projectIds": ["0193a300-0000-7000-8000-00000000b001"]},
    ],
)
def test_re_sending_a_widgets_stored_filters_or_projects_changes_nothing(config: Json) -> None:
    result = apply_update(
        _with_filter_and_projects(),
        DashboardUpdate.model_validate(
            {"id": DASHBOARD_ID, "widgets": [{"id": "w2", "config": config}]}
        ),
        kind="project",
    )

    assert result.changed == []


@pytest.mark.parametrize("reverse", [False, True])
def test_an_explicit_place_freed_by_a_move_in_the_same_call_is_taken_in_any_order(
    reverse: bool,
) -> None:
    entries: list[Json] = [
        {
            "type": "text_markdown",
            "title": "New",
            "config": {"content": "x"},
            "section": "A",
            "position": {"x": 0, "y": 0},
        },
        {"id": "w1", "section": "B"},
    ]
    changed = _apply(widgets=list(reversed(entries)) if reverse else entries)

    assert any("'New'" in line and "x 0, y 0" in line for line in changed)


def test_a_place_that_packs_back_to_where_the_widget_is_changes_nothing() -> None:
    result = apply_update(
        _board(("a", 0, 0, 2, 4)),
        _update(widgets=[{"id": "a", "position": {"x": 0, "y": 8}}]),
        kind="project",
    )

    assert result.changed == []


def test_a_low_place_under_another_widget_sits_right_below_it_and_is_said() -> None:
    result = apply_update(
        _board(("top", 0, 0, 2, 4), ("w1", 2, 0, 2, 4)),
        _update(widgets=[{"id": "w1", "position": {"x": 0, "y": 9}}]),
        kind="project",
    )

    assert (_place(result.config, "w1")["x"], _place(result.config, "w1")["y"]) == (0, 4)
    assert any("asked for y 9" in line and "y 4" in line for line in result.notes)


def test_two_low_places_are_each_packed_and_each_said() -> None:
    result = apply_update(
        _board(("w1", 0, 0, 2, 4), ("w2", 2, 0, 2, 4)),
        _update(
            widgets=[
                {"id": "w1", "position": {"x": 4, "y": 6}},
                {"id": "w2", "position": {"x": 4, "y": 20}},
            ]
        ),
        kind="project",
    )

    assert _place(result.config, "w1")["y"] == 0
    assert _place(result.config, "w2")["y"] == 4
    assert sum("asked for y" in line for line in result.notes) == 2


def _label(line: str) -> str:
    return line.split(":", 1)[0]


def test_a_widget_sharing_its_title_is_named_with_its_id_in_every_line() -> None:
    config = _board(("w1", 0, 0, 2, 4), ("w2", 2, 0, 2, 4))
    sections = cast("list[dict[str, object]]", config["sections"])
    for widget in cast("list[dict[str, object]]", sections[0]["widgets"]):
        widget["title"] = "Cost"
    result = apply_update(
        config, _update(widgets=[{"id": "w2", "position": {"x": 0, "y": 99}}]), kind="project"
    )

    assert {_label(line) for line in [*result.changed, *result.notes]} == {"widget 'Cost' (w2)"}


def test_an_untitled_widget_is_named_by_its_id_in_every_line() -> None:
    config = _board(("w1", 0, 0, 2, 4), ("w2", 2, 0, 2, 4))
    sections = cast("list[dict[str, object]]", config["sections"])
    del cast("list[dict[str, object]]", sections[0]["widgets"])[1]["title"]
    result = apply_update(
        config, _update(widgets=[{"id": "w2", "position": {"x": 0, "y": 99}}]), kind="project"
    )

    lines = [*result.changed, *result.notes]
    assert {_label(line) for line in lines} == {"widget 'w2'"}
    assert not any("None" in line for line in lines)
