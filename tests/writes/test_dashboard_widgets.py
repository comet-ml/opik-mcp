"""The five built-in widgets through ``dashboard.create`` and ``.update``: what
is stored for each, what is checked, and what is refused for custom widgets."""

from __future__ import annotations

import copy
import json
import pathlib
from typing import cast

import httpx
import pytest
import respx

from opik_mcp.client.opik import OpikClient
from opik_mcp.client.protocols import DashboardKind
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import ValidationFailedError
from opik_mcp.writes.operations.dashboard.edit import (
    EditRefused,
    apply_update,
    describe_changes,
    new_config,
)
from opik_mcp.writes.operations.dashboard.layout import BUILT_IN_TYPES, size_minimums, size_rule
from opik_mcp.writes.operations.dashboard.models import (
    DashboardCreate,
    DashboardUpdate,
)
from opik_mcp.writes.schema_tool import run_schema

OPIK_BASE = "https://opik.test"
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
EXPERIMENT_ID = "0193a300-0000-7000-8000-00000000e001"
SETTINGS = Settings(opik_api_key="key-abc", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")

Json = dict[str, object]

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _built(*widgets: Json, kind: DashboardKind = "project") -> Json:
    create = DashboardCreate.model_validate(
        {
            "name": "d",
            "workspace": kind == "workspace",
            "project_id": None if kind == "workspace" else PROJECT_ID,
            "widgets": list(widgets),
        }
    )
    return new_config(["Overview"], list(create.widgets or []), kind=kind).config


def _widgets(config: Json) -> list[Json]:
    sections = cast("list[Json]", config["sections"])
    return [w for s in sections for w in cast("list[Json]", s["widgets"])]


def _layout(config: Json) -> list[Json]:
    sections = cast("list[Json]", config["sections"])
    return [e for s in sections for e in cast("list[Json]", s["layout"])]


def test_each_type_is_stored_with_the_uis_defaults_and_size() -> None:
    config = _built(
        {"type": "project_metrics", "title": "Traces"},
        {"type": "project_stats_card", "title": "Count"},
        {"type": "text_markdown", "title": "Notes", "config": {"content": "Hello"}},
        {"type": "experiments_feedback_scores", "title": "Scores"},
        {"type": "experiment_leaderboard", "title": "Leaders"},
    )

    widgets = _widgets(config)
    assert [w["type"] for w in widgets] == [
        "project_metrics",
        "project_stats_card",
        "text_markdown",
        "experiments_feedback_scores",
        "experiment_leaderboard",
    ]
    assert widgets[0]["config"] == {"metricType": "TRACE_COUNT", "chartType": "line"}
    assert widgets[1]["config"] == {"source": "traces", "metric": "trace_count"}
    assert widgets[3]["config"] == {"chartType": "bar", "maxExperimentsCount": 10}
    assert cast(Json, widgets[4]["config"])["selectedColumns"] == [
        "dataset_id",
        "created_at",
        "duration.p50",
        "pass_rate",
    ]
    assert all(w["subtitle"] == "" and w["generatedTitle"] == "" for w in widgets)
    sizes = [(e["w"], e["h"]) for e in _layout(config)]
    assert sizes == [(2, 4), (1, 2), (2, 4), (2, 4), (6, 6)]


def test_widgets_are_placed_without_overlap_in_the_uis_order() -> None:
    config = _built(
        {"type": "project_metrics", "title": "A"},
        {"type": "project_metrics", "title": "B"},
        {"type": "project_metrics", "title": "C"},
        {"type": "project_metrics", "title": "D"},
    )

    assert [(e["x"], e["y"]) for e in _layout(config)] == [(0, 0), (2, 0), (4, 0), (0, 4)]


def test_a_filter_is_stored_with_an_id_and_its_columns_type() -> None:
    config = _built(
        {
            "type": "project_metrics",
            "title": "Slow",
            "config": {
                "traceFilters": [
                    {"field": "duration", "operator": ">", "value": 2},
                    {
                        "field": "feedback_scores",
                        "key": "correctness",
                        "operator": "<",
                        "value": 0.5,
                    },
                ]
            },
        }
    )

    stored = cast("list[Json]", cast(Json, _widgets(config)[0]["config"])["traceFilters"])
    assert [(f["field"], f["type"], f["key"], f["value"]) for f in stored] == [
        ("duration", "duration", "", "2"),
        ("feedback_scores", "feedback_scores_number", "correctness", "0.5"),
    ]
    assert all(isinstance(f["id"], str) and f["id"] for f in stored)


def test_experiment_ids_are_stored_comma_separated_and_groups_get_their_type() -> None:
    config = _built(
        {
            "type": "experiments_feedback_scores",
            "title": "Runs",
            "config": {
                "filters": [{"field": "experiment_ids", "operator": "=", "value": ["e1", "e2"]}]
            },
        },
        {
            "type": "experiments_feedback_scores",
            "title": "Grouped",
            "config": {"groups": [{"field": "metadata", "key": "model"}]},
        },
    )

    runs, grouped = (cast(Json, w["config"]) for w in _widgets(config))
    (row,) = cast("list[Json]", runs["filters"])
    assert row["value"] == "e1,e2"
    (group,) = cast("list[Json]", grouped["groups"])
    assert (group["field"], group["type"], group["key"], group["direction"]) == (
        "metadata",
        "dictionary",
        "model",
        "",
    )


@pytest.mark.parametrize(
    ("widget", "code"),
    [
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"traceFilters": [{"field": "nope", "operator": "=", "value": "1"}]},
            },
            "filter_field_unknown",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"spanFilters": [{"field": "metadata", "operator": "=", "value": "1"}]},
            },
            "filter_key_missing",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"traceFilters": [{"field": "name", "operator": "="}]},
            },
            "filter_value_missing",
        ),
    ],
)
def test_a_filter_the_ui_could_not_run_is_refused(widget: Json, code: str) -> None:
    with pytest.raises(EditRefused) as refusal:
        _built(widget)

    assert refusal.value.code == code
    assert refusal.value.field_path.startswith("widgets[0].config.")


def test_a_project_widget_on_a_workspace_dashboard_must_name_its_projects() -> None:
    with pytest.raises(EditRefused) as refusal:
        _built({"type": "project_stats_card", "title": "x"}, kind="workspace")
    assert refusal.value.code == "project_choice_missing"

    config = _built(
        {
            "type": "project_stats_card",
            "title": "x",
            "config": {
                "allProjects": True,
                "metric": "SPAN_TOKEN_USAGE",
                "usageMetric": "total_tokens",
            },
        },
        kind="workspace",
    )
    assert cast(Json, _widgets(config)[0]["config"])["allProjects"] is True


def _stored() -> Json:
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-1",
                "title": "Overview",
                "widgets": [
                    {
                        "id": "w-m",
                        "type": "project_metrics",
                        "title": "Cost",
                        "config": {"metricType": "COST", "chartType": "line", "uiOnly": 1},
                    },
                    {"id": "w-v", "type": "view", "title": "Custom", "config": {"view_id": "v"}},
                ],
                "layout": [
                    {"i": "w-m", "x": 0, "y": 0, "w": 2, "h": 4},
                    {"i": "w-v", "x": 2, "y": 0, "w": 2, "h": 4},
                ],
            }
        ],
    }


def _update(*widgets: Json) -> DashboardUpdate:
    return DashboardUpdate.model_validate({"id": DASHBOARD_ID, "widgets": list(widgets)})


def test_a_config_change_replaces_only_the_fields_sent() -> None:
    result = apply_update(
        _stored(),
        _update({"id": "w-m", "title": "Daily cost", "config": {"chartType": "bar"}}),
        kind="project",
    )

    widget = _widgets(result.config)[0]
    assert widget["title"] == "Daily cost"
    assert widget["config"] == {"metricType": "COST", "chartType": "bar", "uiOnly": 1}


@pytest.mark.parametrize(
    ("config", "code"),
    [
        ({"colour": "red"}, "config_field_unknown"),
        ({"metricType": "NOPE"}, "config_value_invalid"),
    ],
)
def test_a_config_change_the_type_does_not_take_is_refused(config: Json, code: str) -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(_stored(), _update({"id": "w-m", "config": config}), kind="project")

    assert refusal.value.code == code


def test_a_custom_widgets_config_is_refused() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(), _update({"id": "w-v", "config": {"view_id": "other"}}), kind="project"
        )

    assert refusal.value.code == "custom_widget_content"


@pytest.mark.parametrize("custom_type", ["view", "ollie_chart"])
def test_a_custom_widgets_title_and_subtitle_change_and_the_rest_stays(custom_type: str) -> None:
    stored = _stored()
    sections = cast("list[Json]", stored["sections"])
    custom = cast("list[Json]", sections[0]["widgets"])[1]
    custom.update({"type": custom_type, "view_state": {"version": 2, "state": {"k": 1}}})
    before = copy.deepcopy(custom)

    result = apply_update(
        stored,
        _update({"id": "w-v", "title": "Renamed", "subtitle": "Now with a subtitle"}),
        kind="project",
    )

    after = _widgets(result.config)[1]
    assert (after["title"], after["subtitle"]) == ("Renamed", "Now with a subtitle")
    assert {k: v for k, v in after.items() if k not in ("title", "subtitle")} == {
        k: v for k, v in before.items() if k not in ("title", "subtitle")
    }


def test_a_new_widget_lands_in_a_section_added_by_the_same_update() -> None:
    update = DashboardUpdate.model_validate(
        {
            "id": DASHBOARD_ID,
            "sections": [{"title": "Notes"}],
            "widgets": [
                {
                    "type": "text_markdown",
                    "title": "Read me",
                    "section": "Notes",
                    "config": {"content": "Hi"},
                }
            ],
        }
    )
    result = apply_update(_stored(), update, kind="project")

    sections = cast("list[Json]", result.config["sections"])
    assert [w["title"] for w in cast("list[Json]", sections[1]["widgets"])] == ["Read me"]


def _client() -> OpikClient:
    return OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws")


@pytest.mark.anyio
async def test_an_experiment_a_widget_names_must_exist() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        post = mock.post("/v1/private/dashboards")
        mock.get(f"/v1/private/projects/{PROJECT_ID}").mock(
            return_value=httpx.Response(200, json={"id": PROJECT_ID})
        )
        mock.get("/v1/private/experiments").mock(
            return_value=httpx.Response(200, json={"content": [], "total": 0})
        )
        with pytest.raises(ValidationFailedError) as refusal:
            await run_write(
                operation="dashboard.create",
                data={
                    "name": "Runs",
                    "workspace": True,
                    "widgets": [
                        {
                            "type": "project_metrics",
                            "title": "Traces",
                            "config": {"projectId": PROJECT_ID},
                        },
                        {
                            "type": "experiment_leaderboard",
                            "title": "Leaders",
                            "config": {
                                "filters": [
                                    {
                                        "field": "experiment_ids",
                                        "operator": "=",
                                        "value": [EXPERIMENT_ID],
                                    }
                                ]
                            },
                        },
                    ],
                },
                client=_client(),
                settings=SETTINGS,
            )

    assert not post.called
    assert "experiment_not_found" in json.dumps(refusal.value.to_dict())


@pytest.mark.parametrize(
    ("widget", "kind", "code"),
    [
        (
            {
                "type": "project_stats_card",
                "title": "x",
                "config": {"source": "spans", "metric": "llm_span_count"},
            },
            "project",
            "metric_not_for_source",
        ),
        (
            {
                "type": "project_stats_card",
                "title": "x",
                "config": {
                    "source": "traces",
                    "spanFilters": [{"field": "name", "operator": "=", "value": "a"}],
                },
            },
            "project",
            "filters_not_for_metric",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"metricType": "TRACE_COUNT", "breakdown": {"field": "model"}},
            },
            "project",
            "breakdown_not_for_metric",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"metricType": "THREAD_COST", "breakdown": {"field": "tags"}},
            },
            "project",
            "breakdown_not_for_metric",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {
                    "metricType": "SPAN_COUNT",
                    "traceFilters": [{"field": "name", "operator": "=", "value": "a"}],
                },
            },
            "project",
            "filters_not_for_metric",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"metricType": "COST", "feedbackScores": ["correctness"]},
            },
            "project",
            "option_not_for_metric",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"metricType": "DURATION", "usageMetrics": ["total_tokens"]},
            },
            "project",
            "option_not_for_metric",
        ),
        (
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"metricType": "TRACE_COUNT", "allProjects": True},
            },
            "workspace",
            "metric_not_for_projects",
        ),
        (
            {
                "type": "project_stats_card",
                "title": "x",
                "config": {"metric": "trace_count", "allProjects": True},
            },
            "workspace",
            "metric_not_for_projects",
        ),
    ],
)
def test_a_pairing_the_ui_editor_never_produces_is_refused(
    widget: Json, kind: DashboardKind, code: str
) -> None:
    with pytest.raises(EditRefused) as refusal:
        _built(widget, kind=kind)

    assert refusal.value.code == code


@pytest.mark.parametrize(
    "widget",
    [
        {
            "type": "project_stats_card",
            "title": "x",
            "config": {"source": "traces", "metric": "llm_span_count"},
        },
        {
            "type": "project_stats_card",
            "title": "x",
            "config": {"source": "spans", "metric": "feedback_scores.helpful"},
        },
        {
            "type": "project_metrics",
            "title": "x",
            "config": {"metricType": "SPAN_COUNT", "breakdown": {"field": "model"}},
        },
        {
            "type": "project_metrics",
            "title": "x",
            "config": {"metricType": "DURATION", "durationMetrics": ["p50", "p99"]},
        },
    ],
)
def test_a_pairing_the_ui_editor_offers_is_stored(widget: Json) -> None:
    assert _widgets(_built(widget))[0]["type"] == widget["type"]


def test_a_stats_card_across_projects_takes_the_span_token_usage_total() -> None:
    config = _built(
        {
            "type": "project_stats_card",
            "title": "x",
            "config": {
                "metric": "SPAN_TOKEN_USAGE",
                "usageMetric": "total_tokens",
                "allProjects": True,
            },
        },
        kind="workspace",
    )

    assert cast(Json, _widgets(config)[0]["config"])["metric"] == "SPAN_TOKEN_USAGE"


def test_a_partial_change_is_checked_against_the_merged_config() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(),
            _update({"id": "w-m", "config": {"breakdown": {"field": "model"}}}),
            kind="project",
        )

    assert refusal.value.code == "breakdown_not_for_metric"


def test_a_cost_breakdown_by_model_is_pointed_to_span_cost() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(),
            _update(
                {"id": "w-m", "config": {"metricType": "COST", "breakdown": {"field": "model"}}}
            ),
            kind="project",
        )

    assert refusal.value.code == "breakdown_not_for_metric"
    assert "SPAN_COST" in refusal.value.message


@pytest.mark.parametrize("custom_type", ["view", "ollie_chart"])
@pytest.mark.anyio
async def test_creating_a_custom_widget_says_it_is_coming_soon(custom_type: str) -> None:
    with pytest.raises(ValidationFailedError) as refusal:
        await run_write(
            operation="dashboard.create",
            data={"name": "d", "workspace": True, "widgets": [{"type": custom_type, "title": "x"}]},
            client=_client(),
            settings=SETTINGS,
            dry_run=True,
        )

    # The one test of the exact sentence, which Andrii fixed; the others assert its code.
    assert refusal.value.to_dict()["message"] == (
        "Custom widgets are coming soon to Opik MCP. For now, create and edit them with Ollie "
        "in Opik."
    )


@pytest.mark.anyio
async def test_an_unknown_widget_type_still_lists_the_five_types() -> None:
    with pytest.raises(ValidationFailedError) as refusal:
        await run_write(
            operation="dashboard.update",
            data={"id": DASHBOARD_ID, "widgets": [{"type": "pie", "title": "x"}]},
            client=_client(),
            settings=SETTINGS,
            dry_run=True,
        )

    answer = refusal.value.to_dict()
    assert "custom_widget_content" not in json.dumps(answer)
    assert "experiment_leaderboard" in json.dumps(answer)


@pytest.mark.anyio
async def test_a_custom_widgets_config_through_the_dispatcher_is_refused() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json={"id": DASHBOARD_ID, "config": _stored()})
        )
        patch = mock.patch(f"/v1/private/dashboards/{DASHBOARD_ID}")
        with pytest.raises(ValidationFailedError) as refusal:
            await run_write(
                operation="dashboard.update",
                data={"id": DASHBOARD_ID, "widgets": [{"id": "w-v", "config": {"view_id": "v2"}}]},
                client=_client(),
                settings=SETTINGS,
            )

    assert not patch.called
    issues = cast("list[Json]", refusal.value.to_dict()["issues"])
    assert issues[0]["code"] == "custom_widget_content"


def test_the_size_schema_allows_no_width_past_the_six_columns() -> None:
    schema = DashboardUpdate.model_json_schema()
    size = schema["$defs"]["Size"]["properties"]

    assert (size["w"]["maximum"], size["h"]["maximum"]) == (6, 12)


@pytest.mark.parametrize("widget_type", sorted(BUILT_IN_TYPES))
def test_each_built_in_type_takes_its_minimum_size_and_nothing_below(widget_type: str) -> None:
    rule = size_rule(widget_type)
    widget: Json = {
        "type": widget_type,
        "title": "W",
        "config": {"content": "x"} if widget_type == "text_markdown" else {},
    }
    below = (rule.min_w, rule.min_h - 1) if rule.min_h > 1 else (rule.min_w - 1, rule.min_h)

    at_minimum = _built({**widget, "size": {"w": rule.min_w, "h": rule.min_h}})
    with pytest.raises(EditRefused) as refusal:
        _built({**widget, "size": {"w": below[0], "h": below[1]}})

    placed = cast("list[Json]", cast("list[Json]", at_minimum["sections"])[0]["layout"])[0]
    assert (placed["w"], placed["h"]) == (rule.min_w, rule.min_h)
    assert refusal.value.code == "size_out_of_range"


def test_experiment_ids_with_in_are_stored_as_the_uis_equals() -> None:
    config = _built(
        {
            "type": "experiment_leaderboard",
            "title": "x",
            "config": {"filters": [{"field": "experiment_ids", "operator": "in", "value": ["e1"]}]},
        }
    )

    (row,) = cast("list[Json]", cast(Json, _widgets(config)[0]["config"])["filters"])
    assert (row["operator"], row["value"]) == ("=", "e1")


def test_an_overlap_names_a_new_widget_by_its_title() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(),
            _update(
                {
                    "type": "text_markdown",
                    "title": "Read me",
                    "position": {"x": 0, "y": 0},
                    "config": {"content": "x"},
                }
            ),
            kind="project",
        )

    assert refusal.value.code == "widgets_overlap"
    assert "'Read me'" in refusal.value.message


def test_a_resize_to_the_same_size_is_not_reported_as_a_change() -> None:
    result = apply_update(
        _stored(), _update({"id": "w-m", "size": {"w": 2, "h": 4}}), kind="project"
    )

    assert result.changed == []


@pytest.mark.anyio
async def test_a_create_says_what_it_added() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post("/v1/private/dashboards").mock(
            return_value=httpx.Response(201, json={"id": DASHBOARD_ID, "name": "d"})
        )
        out = await run_write(
            operation="dashboard.create",
            data={
                "name": "d",
                "workspace": True,
                "widgets": [
                    {"type": "text_markdown", "title": "Read me", "config": {"content": "x"}}
                ],
            },
            client=_client(),
            settings=SETTINGS,
        )

    sent = json.loads(post.calls.last.request.content)
    widget_id = sent["config"]["sections"][0]["widgets"][0]["id"]
    assert out["changed"] == [
        f"widget 'Read me' (text_markdown, id {widget_id}) added to 'Overview' at x 0, y 0"
    ]


def test_a_place_below_the_others_is_held_where_compaction_puts_it_and_said_so() -> None:
    result = apply_update(
        _stored(), _update({"id": "w-v", "position": {"x": 4, "y": 8}}), kind="project"
    )

    assert any("asked for y 8" in line for line in result.notes)


def _leaderboard_and_note() -> Json:
    data = json.loads((FIXTURES / "dashboard_leaderboard_and_note.json").read_text())
    return cast("Json", data)


@pytest.mark.parametrize(
    ("widget_id", "config"),
    [
        ("w-l", {"maxRows": 0}),
        ("w-l", {"maxRows": 100_000}),
        ("w-t", {"content": ""}),
        ("w-s", {"groups": [{"field": "tags"}] * 6}),
        ("w-s", {"maxExperimentsCount": 101}),
    ],
)
@pytest.mark.anyio
async def test_a_config_change_keeps_the_limits_a_create_has(widget_id: str, config: Json) -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(
                200, json={"id": DASHBOARD_ID, "config": _leaderboard_and_note()}
            )
        )
        patch = mock.patch(f"/v1/private/dashboards/{DASHBOARD_ID}")
        with pytest.raises(ValidationFailedError) as refusal:
            await run_write(
                operation="dashboard.update",
                data={"id": DASHBOARD_ID, "widgets": [{"id": widget_id, "config": config}]},
                client=_client(),
                settings=SETTINGS,
            )

    assert not patch.called
    assert "config_value_invalid" in json.dumps(refusal.value.to_dict())


def _metrics_stored_with(choice: Json) -> Json:
    stored = _stored()
    widget = _widgets(stored)[0]
    widget["config"] = {"metricType": "COST", "chartType": "line", **choice}
    return stored


@pytest.mark.parametrize(
    ("stored", "sent", "expected"),
    [
        (
            {"projectIds": ["A"], "allProjects": False},
            {"projectId": PROJECT_ID},
            {"projectIds": [PROJECT_ID], "allProjects": False},
        ),
        (
            {"projectIds": []},
            {"projectId": PROJECT_ID},
            {"projectIds": [PROJECT_ID], "allProjects": False},
        ),
        ({"projectId": "A"}, {"allProjects": True}, {"projectIds": [], "allProjects": True}),
        (
            {"allProjects": True, "projectIds": []},
            {"projectIds": [PROJECT_ID]},
            {"projectIds": [PROJECT_ID], "allProjects": False},
        ),
    ],
)
def test_a_project_choice_replaces_the_other_two_as_the_editor_does(
    stored: Json, sent: Json, expected: Json
) -> None:
    result = apply_update(
        _metrics_stored_with(stored), _update({"id": "w-m", "config": sent}), kind="project"
    )

    config = cast(Json, _widgets(result.config)[0]["config"])
    assert {k: config.get(k) for k in ("projectId", "projectIds", "allProjects")} == {
        "projectId": None,
        **expected,
    }


def test_two_project_choices_at_once_are_refused() -> None:
    with pytest.raises(EditRefused) as refusal:
        _built(
            {
                "type": "project_metrics",
                "title": "x",
                "config": {"projectId": PROJECT_ID, "allProjects": True},
            }
        )

    assert refusal.value.code == "project_choice_conflict"


_TRACE_FILTER = {
    "id": "f1",
    "field": "name",
    "type": "string",
    "operator": "=",
    "key": "",
    "value": "a",
}


def test_a_stats_card_saved_with_the_other_sources_filters_still_takes_an_edit() -> None:
    stored = _stored()
    _widgets(stored)[0].update(
        {
            "type": "project_stats_card",
            "config": {"source": "spans", "metric": "span_count", "traceFilters": [_TRACE_FILTER]},
        }
    )

    result = apply_update(
        stored, _update({"id": "w-m", "config": {"metric": "duration.p50"}}), kind="project"
    )

    assert cast(Json, _widgets(result.config)[0]["config"])["metric"] == "duration.p50"


def test_a_filter_list_sent_for_the_wrong_entity_is_still_refused() -> None:
    stored = _metrics_stored_with({})
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            stored,
            _update(
                {
                    "id": "w-m",
                    "config": {"spanFilters": [{"field": "name", "operator": "=", "value": "a"}]},
                }
            ),
            kind="project",
        )

    assert refusal.value.code == "filters_not_for_metric"


def test_a_dataset_filter_takes_only_equals() -> None:
    with pytest.raises(EditRefused) as refusal:
        _built(
            {
                "type": "experiment_leaderboard",
                "title": "x",
                "config": {"filters": [{"field": "dataset_id", "operator": ">", "value": "d"}]},
            }
        )

    assert refusal.value.code == "filter_operator_invalid"


def test_runs_and_groups_together_are_refused() -> None:
    with pytest.raises(EditRefused) as refusal:
        _built(
            {
                "type": "experiments_feedback_scores",
                "title": "x",
                "config": {
                    "filters": [{"field": "experiment_ids", "operator": "=", "value": ["e1"]}],
                    "groups": [{"field": "tags"}],
                },
            }
        )

    assert refusal.value.code == "groups_with_experiment_ids"


def test_picking_runs_drops_stored_groups_as_the_editor_does() -> None:
    stored = _stored()
    _widgets(stored)[0].update(
        {
            "type": "experiments_feedback_scores",
            "config": {
                "groups": [{"id": "g", "field": "tags", "type": "list", "direction": "", "key": ""}]
            },
        }
    )

    result = apply_update(
        stored,
        _update(
            {
                "id": "w-m",
                "config": {
                    "filters": [{"field": "experiment_ids", "operator": "=", "value": ["e1"]}]
                },
            }
        ),
        kind="project",
    )

    assert cast(Json, _widgets(result.config)[0]["config"])["groups"] == []
    assert any("groups" in line for line in result.changed)


def _leaderboard(config: Json) -> Json:
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-1",
                "title": "Overview",
                "widgets": [
                    {"id": "w-l", "type": "experiment_leaderboard", "title": "L", "config": config}
                ],
                "layout": [{"i": "w-l", "x": 0, "y": 0, "w": 6, "h": 6}],
            }
        ],
    }


def test_a_value_sent_for_a_key_stored_without_one_is_a_change() -> None:
    to_lower = apply_update(
        _leaderboard({"enableRanking": True, "rankingMetric": "duration"}),
        _update({"id": "w-l", "config": {"rankingDirection": False}}),
        kind="project",
    )
    same = apply_update(
        _leaderboard({"enableRanking": True, "rankingMetric": "duration"}),
        _update({"id": "w-l", "config": {"rankingDirection": True}}),
        kind="project",
    )

    assert to_lower.changed == ["widget 'L': config rankingDirection changed"]
    assert same.changed == ["widget 'L': config rankingDirection changed"]


def _scores(groups: list[Json], filters: list[Json] | None = None) -> Json:
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-1",
                "title": "Overview",
                "widgets": [
                    {
                        "id": "w-s",
                        "type": "experiments_feedback_scores",
                        "title": "S",
                        "config": {"groups": groups, "filters": filters or []},
                    }
                ],
                "layout": [{"i": "w-s", "x": 0, "y": 0, "w": 2, "h": 4}],
            }
        ],
    }


def _ui_group(row_id: str, field: str) -> Json:
    return {"id": row_id, "field": field, "type": "string", "direction": "ASC", "key": "", "x": 1}


def test_a_ui_made_group_sent_again_is_no_change() -> None:
    stored = _scores([_ui_group("g1", "dataset_id")])
    result = apply_update(
        stored,
        _update({"id": "w-s", "config": {"groups": [{"field": "dataset_id"}]}}),
        kind="workspace",
    )

    assert result.changed == []
    assert result.config["sections"] == stored["sections"]


def test_a_new_group_gets_the_empty_direction_the_ui_writes() -> None:
    result = apply_update(
        _scores([]),
        _update({"id": "w-s", "config": {"groups": [{"field": "dataset_id"}]}}),
        kind="workspace",
    )

    widget = cast("list[Json]", cast("list[Json]", result.config["sections"])[0]["widgets"])[0]
    assert cast("list[Json]", cast("Json", widget["config"])["groups"])[0]["direction"] == ""


def _metrics(rows: list[Json]) -> Json:
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-1",
                "title": "Overview",
                "widgets": [
                    {
                        "id": "w-m",
                        "type": "project_metrics",
                        "title": "M",
                        "config": {"metricType": "TRACE_COUNT", "traceFilters": rows},
                    }
                ],
                "layout": [{"i": "w-m", "x": 0, "y": 0, "w": 2, "h": 4}],
            }
        ],
    }


def _row(row_id: str, value: object, **extra: object) -> Json:
    return {
        "id": row_id,
        "field": "tags",
        "type": "list",
        "operator": "contains",
        "key": "",
        "value": value,
        **extra,
    }


@pytest.mark.parametrize(
    ("stored", "sent"),
    [
        ([_row("a", "x"), _row("b", "x")], ["x", "x"]),
        ([_row("a", "x", extra=1)], ["x"]),
        ([{k: v for k, v in _row("a", "x").items() if k != "key"}], ["x"]),
        ([_row("a", "2")], [2]),
    ],
    ids=[
        "two identical rows",
        "a key the server does not model",
        "no key",
        "a number stored as text",
    ],
)
def test_ui_made_filter_rows_sent_again_are_no_change(
    stored: list[Json], sent: list[object]
) -> None:
    config = _metrics(stored)
    result = apply_update(
        config,
        _update(
            {
                "id": "w-m",
                "config": {
                    "traceFilters": [
                        {"field": "tags", "operator": "contains", "value": v} for v in sent
                    ]
                },
            }
        ),
        kind="project",
    )

    assert result.changed == []
    assert result.config["sections"] == config["sections"]


def test_runs_and_groups_the_widget_already_had_are_not_refused_when_sent_again() -> None:
    runs: Json = {
        "id": "f1",
        "field": "experiment_ids",
        "type": "string",
        "operator": "=",
        "key": "",
        "value": "e1",
    }
    stored = _scores([_ui_group("g1", "dataset_id")], [runs])
    result = apply_update(
        stored,
        _update(
            {
                "id": "w-s",
                "config": {
                    "filters": [{"field": "experiment_ids", "operator": "=", "value": ["e1"]}],
                    "groups": [{"field": "dataset_id"}],
                },
            }
        ),
        kind="workspace",
    )

    assert result.changed == []


def _card(config: Json) -> Json:
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-1",
                "title": "Overview",
                "widgets": [
                    {"id": "w-c", "type": "project_stats_card", "title": "C", "config": config}
                ],
                "layout": [{"i": "w-c", "x": 0, "y": 0, "w": 1, "h": 2}],
            }
        ],
    }


@pytest.mark.parametrize(
    "stored",
    [
        {"source": "traces", "metric": "trace_count", "projectId": ""},
        {"source": "traces", "metric": "trace_count", "projectId": PROJECT_ID},
        {
            "source": "traces",
            "metric": "trace_count",
            "traceFilters": [_row("a", "x")],
        },
    ],
    ids=["a project dashboard's empty projectId", "an older bare projectId", "a row as read"],
)
def test_a_config_sent_back_as_read_is_no_change(stored: Json) -> None:
    result = apply_update(
        _card(stored), _update({"id": "w-c", "config": copy.deepcopy(stored)}), kind="project"
    )

    assert result.changed == []


def _one(widget_type: str, config: Json) -> Json:
    return {
        "version": 4,
        "sections": [
            {
                "id": "s-1",
                "title": "A",
                "widgets": [{"id": "W", "type": widget_type, "title": "W", "config": config}],
                "layout": [{"i": "W", "x": 0, "y": 0, "w": 2, "h": 4}],
            }
        ],
    }


def _config_of(result_config: Json) -> Json:
    return cast("Json", _widgets(result_config)[0]["config"])


@pytest.mark.parametrize(
    "stored",
    [
        {"metricType": "SPAN_TOKEN_USAGE", "projectIds": [PROJECT_ID], "allProjects": False},
        {"metricType": "SPAN_TOKEN_USAGE", "projectIds": [], "allProjects": True},
    ],
    ids=["from one project", "from all projects"],
)
def test_a_null_project_choice_on_a_workspace_dashboard_is_refused(stored: Json) -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_metrics", stored),
            _update({"id": "W", "config": {"projectId": None}}),
            kind="workspace",
        )

    assert refusal.value.code == "project_choice_missing"


def test_a_field_sent_as_stored_with_a_new_metric_is_kept_not_reset() -> None:
    stored: Json = {"metricType": "SPAN_TOKEN_USAGE", "breakdown": {"field": "model"}}

    result = apply_update(
        _one("project_metrics", stored),
        _update(
            {"id": "W", "config": {"metricType": "SPAN_COST", "breakdown": {"field": "model"}}}
        ),
        kind="project",
    )

    assert _config_of(result.config)["breakdown"] == {"field": "model"}


def test_text_that_only_looks_like_the_same_number_is_a_change() -> None:
    sent: Json = {"traceFilters": [{"field": "tags", "operator": "contains", "value": "2"}]}

    result = apply_update(
        _metrics([_row("a", "02")]), _update({"id": "w-m", "config": sent}), kind="project"
    )

    assert result.changed == ["widget 'M': config traceFilters changed"]


def test_a_group_direction_the_call_gives_is_stored() -> None:
    result = apply_update(
        _scores([_ui_group("g1", "tags")]),
        _update({"id": "w-s", "config": {"groups": [{"field": "tags", "direction": "DESC"}]}}),
        kind="workspace",
    )

    group = cast("list[Json]", cast("Json", _widgets(result.config)[0]["config"])["groups"])[0]
    assert group["direction"] == "DESC"


def test_a_breakdown_sent_without_its_aggregate_total_replaces_the_stored_one() -> None:
    stored: Json = {
        "metricType": "TRACE_COUNT",
        "breakdown": {"field": "tags", "aggregateTotal": False},
    }

    result = apply_update(
        _one("project_metrics", stored),
        _update({"id": "W", "config": {"breakdown": {"field": "tags"}}}),
        kind="project",
    )

    assert result.changed == ["widget 'W': config breakdown changed"]
    assert _config_of(result.config)["breakdown"] == {"field": "tags"}


@pytest.mark.parametrize(
    ("stored", "change", "code"),
    [
        (
            {"metric": "SPAN_TOKEN_USAGE", "usageMetric": "total_tokens", "allProjects": True},
            {"usageMetric": None},
            "usage_metric_missing",
        ),
        (
            {
                "source": "spans",
                "metric": "thread_count",
                "projectIds": [PROJECT_ID, EXPERIMENT_ID],
            },
            {"projectId": PROJECT_ID},
            "metric_not_for_source",
        ),
        (
            {"metric": "SPAN_TOKEN_USAGE", "usageMetric": "total_tokens", "allProjects": True},
            {"spanFilters": [{"field": "name", "operator": "=", "value": "x"}]},
            None,
        ),
    ],
    ids=[
        "usage key removed across projects",
        "one project left for a spans metric",
        "span filters across projects",
    ],
)
def test_a_card_edit_is_held_to_the_rules_its_projects_decide(
    stored: Json, change: Json, code: str | None
) -> None:
    def edit() -> object:
        return apply_update(
            _one("project_stats_card", stored),
            _update({"id": "W", "config": change}),
            kind="workspace",
        )

    if code is None:
        edit()
        return
    with pytest.raises(EditRefused) as refusal:
        edit()
    assert refusal.value.code == code


def _rows_of(result_config: Json, key: str) -> list[Json]:
    return cast("list[Json]", _config_of(result_config).get(key))


def test_a_source_change_keeps_the_other_sources_filters_and_says_so() -> None:
    stored: Json = {
        "source": "spans",
        "metric": "span_count",
        "spanFilters": [
            {"id": "f", "field": "name", "type": "string", "operator": "=", "key": "", "value": "x"}
        ],
    }

    result = apply_update(
        _one("project_stats_card", stored),
        _update({"id": "W", "config": {"source": "traces", "metric": "trace_count"}}),
        kind="project",
    )

    assert _rows_of(result.config, "spanFilters")[0]["id"] == "f"
    assert result.changed == [
        "widget 'W': config metric, source changed, "
        "config spanFilters kept but not used by the card, as in Opik"
    ]


def test_a_filter_list_the_call_sends_is_still_held_to_the_cards_source() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_stats_card", {"source": "traces", "metric": "trace_count"}),
            _update(
                {
                    "id": "W",
                    "config": {"spanFilters": [{"field": "name", "operator": "=", "value": "x"}]},
                }
            ),
            kind="project",
        )

    assert refusal.value.code == "filters_not_for_metric"


def test_a_first_group_gets_the_uis_direction() -> None:
    result = apply_update(
        _one("experiments_feedback_scores", {}),
        _update({"id": "W", "config": {"groups": [{"field": "tags"}]}}),
        kind="project",
    )

    assert _rows_of(result.config, "groups")[0]["direction"] == ""


def test_a_call_that_rewrites_a_breakdown_leftover_owns_it_and_is_refused() -> None:
    stored: Json = {
        "metricType": "TRACE_COUNT",
        "breakdown": {"field": "model", "aggregateTotal": False},
    }

    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_metrics", stored),
            _update({"id": "W", "config": {"breakdown": {"field": "provider"}}}),
            kind="project",
        )

    assert refusal.value.code == "breakdown_not_for_metric"
    assert '"field": "none"' in refusal.value.message


@pytest.mark.parametrize("direction", ["", None])
def test_an_empty_group_direction_keeps_the_stored_one(direction: str | None) -> None:
    group: Json = {"id": "g", "field": "tags", "type": "list", "direction": "DESC", "key": ""}
    sent: Json = {"field": "tags", **({"direction": direction} if direction is not None else {})}

    result = apply_update(
        _one("experiments_feedback_scores", {"groups": [group]}),
        _update({"id": "W", "config": {"groups": [sent]}}),
        kind="project",
    )

    assert _rows_of(result.config, "groups") == [group]


def _runs_and_groups() -> Json:
    return {
        "filters": [
            {
                "id": "f",
                "field": "experiment_ids",
                "type": "string",
                "operator": "=",
                "key": "",
                "value": "e1",
            }
        ],
        "groups": [{"id": "g", "field": "tags", "type": "list", "direction": "ASC", "key": ""}],
    }


def test_filters_sent_back_unchanged_do_not_clear_groups() -> None:
    stored = _runs_and_groups()

    result = apply_update(
        _one("experiments_feedback_scores", stored),
        _update({"id": "W", "config": {"filters": stored["filters"], "chartType": "radar"}}),
        kind="project",
    )

    assert _rows_of(result.config, "groups") == stored["groups"]


def test_a_call_that_changes_groups_beside_picked_runs_is_refused() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("experiments_feedback_scores", _runs_and_groups()),
            _update({"id": "W", "config": {"groups": [{"field": "tags", "direction": "DESC"}]}}),
            kind="project",
        )

    assert refusal.value.code == "groups_with_experiment_ids"


def test_two_project_choices_the_call_changes_conflict() -> None:
    stored: Json = {
        "metricType": "SPAN_TOKEN_USAGE",
        "projectIds": [PROJECT_ID],
        "allProjects": False,
    }

    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_metrics", stored),
            _update({"id": "W", "config": {"projectId": EXPERIMENT_ID, "allProjects": True}}),
            kind="workspace",
        )

    assert refusal.value.code == "project_choice_conflict"


@pytest.mark.parametrize(
    ("stored", "sent"),
    [
        (
            {"metricType": "COST", "projectIds": [PROJECT_ID], "allProjects": False},
            {"metricType": "COST", "projectIds": [EXPERIMENT_ID], "allProjects": False},
        ),
        (
            {"metricType": "SPAN_TOKEN_USAGE", "projectIds": [], "allProjects": True},
            {"metricType": "SPAN_TOKEN_USAGE", "projectIds": [PROJECT_ID], "allProjects": True},
        ),
    ],
    ids=["one project for another", "all projects for one, sent in the UI's form"],
)
def test_a_read_configs_project_can_be_edited_and_sent_back(stored: Json, sent: Json) -> None:
    result = apply_update(
        _one("project_metrics", stored), _update({"id": "W", "config": sent}), kind="workspace"
    )

    config = _config_of(result.config)
    assert config["projectIds"] == sent["projectIds"]
    assert config["allProjects"] is False


def test_a_ranking_leftover_does_not_block_an_unrelated_edit() -> None:
    stored: Json = {"enableRanking": True, "rankingMetric": "", "maxRows": 10}

    result = apply_update(
        _one("experiment_leaderboard", stored),
        _update({"id": "W", "config": {"maxRows": 20}}),
        kind="project",
    )

    assert _config_of(result.config)["maxRows"] == 20


@pytest.mark.parametrize(("value", "stored"), [(True, "true"), (2, "2"), (2.5, "2.5")])
def test_a_filter_value_is_stored_as_the_ui_stores_it(value: object, stored: str) -> None:
    config = _built(
        {
            "type": "project_metrics",
            "title": "T",
            "config": {"traceFilters": [{"field": "name", "operator": "=", "value": value}]},
        }
    )

    rows = cast("list[Json]", cast("Json", _widgets(config)[0]["config"])["traceFilters"])
    assert rows[0]["value"] == stored


def test_a_leaderboards_sorting_is_replaced_by_the_one_sent() -> None:
    stored: Json = {"sorting": [{"id": "created_at", "desc": True}], "maxRows": 10}

    result = apply_update(
        _one("experiment_leaderboard", stored),
        _update({"id": "W", "config": {"sorting": [{"id": "duration.p50", "desc": False}]}}),
        kind="project",
    )

    assert _config_of(result.config)["sorting"] == [{"id": "duration.p50", "desc": False}]
    assert result.changed == ["widget 'W': config sorting changed"]


def test_a_changed_filter_list_is_written_from_the_rows_sent() -> None:
    stored_rows = [_row("a", "x", extra=1), _row("b", "y")]
    sent = [{"field": "tags", "operator": "contains", "value": v} for v in ("x", "z")]

    result = apply_update(
        _metrics(stored_rows),
        _update({"id": "w-m", "config": {"traceFilters": sent}}),
        kind="project",
    )

    rows = _rows_of(result.config, "traceFilters")
    assert [row["value"] for row in rows] == ["x", "z"]
    assert all("extra" not in row for row in rows)
    assert result.changed == ["widget 'M': config traceFilters changed"]


@pytest.mark.parametrize(
    ("widget_type", "stored", "change", "kind", "code"),
    [
        (
            "project_metrics",
            {"metricType": "TRACE_COUNT", "breakdown": {"field": "model"}},
            {"breakdown": {"field": "provider"}},
            "project",
            "breakdown_not_for_metric",
        ),
        (
            "project_stats_card",
            {"source": "spans", "metric": "trace_count"},
            {"metric": "thread_count"},
            "project",
            "metric_not_for_source",
        ),
        (
            "project_metrics",
            {"metricType": "SPAN_COUNT", "traceFilters": [_row("a", "x")]},
            {"traceFilters": [{"field": "tags", "operator": "contains", "value": "y"}]},
            "project",
            "filters_not_for_metric",
        ),
        (
            "experiment_leaderboard",
            {"enableRanking": True},
            {"rankingMetric": ""},
            "project",
            "ranking_metric_missing",
        ),
        (
            "project_metrics",
            {"metricType": "TRACE_COUNT", "durationMetrics": ["p50"]},
            {"durationMetrics": ["p99"]},
            "project",
            "option_not_for_metric",
        ),
        (
            "project_metrics",
            {"metricType": "TRACE_COUNT", "allProjects": True},
            {"metricType": "SPAN_COUNT"},
            "workspace",
            "metric_not_for_projects",
        ),
        (
            "project_metrics",
            {"metricType": "TRACE_COUNT"},
            {"projectIds": []},
            "workspace",
            "project_choice_missing",
        ),
    ],
    ids=[
        "breakdown",
        "card metric",
        "filter list",
        "ranking",
        "duration pick",
        "across projects",
        "no project",
    ],
)
def test_a_bad_value_sent_over_a_stored_bad_value_is_refused(
    widget_type: str, stored: Json, change: Json, kind: DashboardKind, code: str
) -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(_one(widget_type, stored), _update({"id": "W", "config": change}), kind=kind)

    assert refusal.value.code == code


def test_reading_a_config_changing_its_metric_and_sending_it_all_is_refused() -> None:
    stored: Json = {
        "metricType": "SPAN_COUNT",
        "traceFilters": [_row("a", "x")],
    }

    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_metrics", stored),
            _update({"id": "W", "config": {**stored, "metricType": "THREAD_COUNT"}}),
            kind="project",
        )

    assert refusal.value.code == "filters_not_for_metric"
    assert "traceFilters: []" in refusal.value.message


def test_a_stats_card_list_it_does_not_use_is_refused_when_the_call_changes_it() -> None:
    stored: Json = {"source": "traces", "metric": "trace_count", "spanFilters": [_row("a", "x")]}

    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_stats_card", stored),
            _update(
                {
                    "id": "W",
                    "config": {"spanFilters": [{"field": "name", "operator": "=", "value": "y"}]},
                }
            ),
            kind="project",
        )

    assert refusal.value.code == "filters_not_for_metric"


@pytest.mark.parametrize("stored_subtitle", [None, ""])
def test_an_empty_subtitle_over_an_empty_one_is_no_change(stored_subtitle: str | None) -> None:
    config = _one("text_markdown", {"content": "x"})
    _widgets(config)[0]["subtitle"] = stored_subtitle

    result = apply_update(config, _update({"id": "W", "subtitle": ""}), kind="project")

    assert result.changed == []
    assert _widgets(result.config)[0]["subtitle"] == stored_subtitle


def _with_type_rules(node: object) -> Json | None:
    """The schema object whose ``allOf`` ties each widget type to its config."""
    if isinstance(node, dict):
        rules = node.get("allOf")
        if isinstance(rules, list) and rules and isinstance(rules[0], dict) and "if" in rules[0]:
            return cast("Json", node)
        children: list[object] = list(node.values())
    elif isinstance(node, list):
        children = list(node)
    else:
        return None
    for child in children:
        found = _with_type_rules(child)
        if found is not None:
            return found
    return None


def _required_only(schema: Json, defs: Json) -> Json:
    """A config with only the fields the schema requires, each given a plain value."""
    if "$ref" in schema:
        schema = cast("Json", defs[str(schema["$ref"]).rsplit("/", 1)[-1]])
    properties = cast("Json", schema.get("properties", {}))
    return {
        name: "x" for name in cast("list[str]", schema.get("required", [])) if name in properties
    }


@pytest.mark.parametrize("operation", ["dashboard.create", "dashboard.update"])
@pytest.mark.anyio
async def test_each_type_takes_the_config_its_schema_names(operation: str) -> None:
    schema = cast("Json", run_schema(operation)["schema"])
    defs = cast("Json", schema["$defs"])
    built_in = _with_type_rules(schema)
    assert built_in is not None, "the schema names no config per widget type"
    rules = cast("list[Json]", built_in["allOf"])
    by_type: dict[str, Json] = {}
    for rule in rules:
        if_type = cast("Json", cast("Json", cast("Json", rule["if"])["properties"])["type"])
        then = cast("Json", cast("Json", rule["then"])["properties"])
        by_type[str(if_type["const"])] = cast("Json", then["config"])

    assert sorted(by_type) == sorted(BUILT_IN_TYPES)
    for widget_type, config_schema in by_type.items():
        config = _required_only(config_schema, defs)
        out = await run_write(
            operation="dashboard.create",
            data={
                "name": "d",
                "project_id": PROJECT_ID,
                "widgets": [{"type": widget_type, "title": "W", "config": config}],
            },
            client=_client(),
            settings=SETTINGS,
            dry_run=True,
        )
        assert out["dry_run"] is True, widget_type


@pytest.mark.parametrize(
    ("kind", "stored", "change"),
    [
        (
            "project",
            {"projectId": "", "source": "traces", "metric": "bogus"},
            {"projectId": EXPERIMENT_ID},
        ),
        (
            "workspace",
            {
                "projectIds": [PROJECT_ID],
                "allProjects": False,
                "source": "traces",
                "metric": "bogus",
            },
            {"projectId": EXPERIMENT_ID},
        ),
        (
            "workspace",
            {
                "projectIds": [PROJECT_ID, EXPERIMENT_ID],
                "allProjects": False,
                "source": "traces",
                "metric": "SPAN_TOKEN_USAGE",
            },
            {"allProjects": True},
        ),
    ],
    ids=["project dashboard", "one project for another", "one form of all for another"],
)
def test_a_project_change_that_keeps_the_span_reopens_no_project_rule(
    kind: DashboardKind, stored: Json, change: Json
) -> None:
    apply_update(
        _one("project_stats_card", stored), _update({"id": "W", "config": change}), kind=kind
    )


@pytest.mark.parametrize(
    ("widget_type", "stored", "expected"),
    [
        (
            "project_stats_card",
            {
                "source": "traces",
                "metric": "trace_count",
                "projectIds": [PROJECT_ID],
                "traceFilters": [_row("a", "x")],
            },
            {
                "metric": "SPAN_TOKEN_USAGE",
                "usageMetric": "total_tokens",
                "traceFilters": [],
                "spanFilters": [],
            },
        ),
        (
            "project_metrics",
            {"metricType": "COST", "projectIds": [PROJECT_ID]},
            {"metricType": "SPAN_TOKEN_USAGE", "usageMetrics": [], "breakdown": {"field": "none"}},
        ),
    ],
    ids=["stats card", "chart"],
)
def test_going_across_projects_resets_what_the_editor_resets(
    widget_type: str, stored: Json, expected: Json
) -> None:
    result = apply_update(
        _one(widget_type, stored),
        _update({"id": "W", "config": {"projectIds": [PROJECT_ID, EXPERIMENT_ID]}}),
        kind="workspace",
    )

    config = _config_of(result.config)
    assert {key: config.get(key) for key in expected} == expected
    assert "reset, as the Opik editor does" in result.changed[0]


def test_a_card_back_on_one_project_says_the_projects_are_why() -> None:
    stored: Json = {
        "metric": "SPAN_TOKEN_USAGE",
        "usageMetric": "total_tokens",
        "allProjects": True,
    }

    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_stats_card", stored),
            _update({"id": "W", "config": {"projectId": PROJECT_ID}}),
            kind="workspace",
        )

    assert refusal.value.code == "metric_not_for_source"
    assert "across several projects" in refusal.value.message


def test_a_project_choice_refusal_offers_only_what_the_metric_allows() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _one("project_metrics", {"metricType": "COST", "projectIds": [PROJECT_ID]}),
            _update({"id": "W", "config": {"projectIds": []}}),
            kind="workspace",
        )

    assert refusal.value.code == "project_choice_missing"
    assert "allProjects=true." not in refusal.value.message


def test_a_new_widget_asked_for_below_the_others_is_told_the_row_it_takes() -> None:
    create = DashboardCreate.model_validate(
        {
            "name": "d",
            "project_id": PROJECT_ID,
            "widgets": [
                {
                    "type": "text_markdown",
                    "title": "a",
                    "config": {"content": "x"},
                    "position": {"x": 0, "y": 4},
                },
                {
                    "type": "text_markdown",
                    "title": "b",
                    "config": {"content": "y"},
                    "size": {"w": 6, "h": 4},
                },
            ],
        }
    )
    result = new_config(["Overview"], list(create.widgets or []), kind="project")

    said = [line for line in result.notes if "asked for y 4" in line]
    assert len(said) == 1
    assert "y 0" in said[0]


def _titles(node: object) -> int:
    """Schema ``title`` annotations: a string under ``title``, not a property named title."""
    if isinstance(node, dict):
        own = isinstance(node.get("title"), str)
        return own + sum(_titles(value) for value in node.values())
    if isinstance(node, list):
        return sum(_titles(item) for item in node)
    return 0


def _described_shapes(node: object) -> list[str]:
    """The descriptions of object shapes (anything with properties), wherever they sit."""
    found: list[str] = []
    if isinstance(node, dict):
        if "properties" in node and isinstance(node.get("description"), str):
            found.append(node["description"])
        for value in node.values():
            found += _described_shapes(value)
    elif isinstance(node, list):
        for item in node:
            found += _described_shapes(item)
    return found


@pytest.mark.parametrize("operation", ["dashboard.create", "dashboard.update"])
def test_the_schema_carries_no_titles_and_describes_only_the_size_model(operation: str) -> None:
    schema = run_schema(operation)["schema"]
    below_the_operation = {key: value for key, value in schema.items() if key != "description"}

    assert _titles(schema) == 0
    assert set(_described_shapes(below_the_operation)) == {size_minimums()}


def _stored_with(config: Json) -> Json:
    stored = _stored()
    widgets = cast("list[Json]", cast("list[Json]", stored["sections"])[0]["widgets"])
    widgets[0]["config"] = config
    return stored


@pytest.mark.anyio
async def test_a_project_the_change_does_not_name_is_not_looked_up() -> None:
    deleted_project = "0193a300-0000-7000-8000-00000000b0ff"
    stored = {
        "id": DASHBOARD_ID,
        "name": "d",
        "config": _stored_with({"metricType": "COST", "projectId": deleted_project}),
    }
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=stored)
        )
        lookup = mock.get(f"/v1/private/projects/{deleted_project}").mock(
            return_value=httpx.Response(404)
        )
        mock.patch(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        out = await run_write(
            operation="dashboard.update",
            data={"id": DASHBOARD_ID, "widgets": [{"id": "w-m", "config": {"chartType": "bar"}}]},
            client=_client(),
            settings=SETTINGS,
        )

    assert out["ok"] is True
    assert not lookup.called


@pytest.mark.anyio
async def test_the_experiments_a_widget_names_are_looked_up_in_one_call() -> None:
    known = EXPERIMENT_ID
    missing = "0193a300-0000-7000-8000-00000000e0ff"
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        post = mock.post("/v1/private/dashboards")
        lookup = mock.get("/v1/private/experiments").mock(
            return_value=httpx.Response(200, json={"content": [{"id": known}], "total": 1})
        )
        with pytest.raises(ValidationFailedError) as refusal:
            await run_write(
                operation="dashboard.create",
                data={
                    "name": "Runs",
                    "workspace": True,
                    "widgets": [
                        {
                            "type": "experiment_leaderboard",
                            "title": "Leaders",
                            "config": {
                                "filters": [
                                    {
                                        "field": "experiment_ids",
                                        "operator": "=",
                                        "value": [known, missing],
                                    }
                                ]
                            },
                        }
                    ],
                },
                client=_client(),
                settings=SETTINGS,
            )

    assert lookup.call_count == 1
    assert not post.called
    answer = json.dumps(refusal.value.to_dict())
    assert "experiment_not_found" in answer
    assert missing in answer
    assert known not in answer


def test_a_project_name_sent_as_its_id_is_told_where_the_id_is() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(),
            _update({"id": "w-m", "config": {"projectId": "support-bot"}}),
            kind="project",
        )

    assert "list('project')" in refusal.value.message


def test_an_unknown_nested_key_is_told_the_fields_it_may_use() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(),
            _update({"id": "w-m", "config": {"breakdown": {"field": "tags", "colour": "red"}}}),
            kind="project",
        )

    assert "metadataKey" in refusal.value.message
    assert "breakdown.colour" in refusal.value.message


def test_independent_config_problems_of_an_edit_come_back_together() -> None:
    config: Json = {"metricType": "NOPE", "chartType": "pie"}
    with pytest.raises(EditRefused) as refusal:
        apply_update(_stored(), _update({"id": "w-m", "config": config}), kind="project")

    assert "metricType" in refusal.value.message
    assert "chartType" in refusal.value.message


def test_independent_config_problems_of_a_new_widget_come_back_together() -> None:
    config: Json = {"metricType": "NOPE", "chartType": "pie"}
    with pytest.raises(ValueError, match="metricType") as refusal:
        _built({"type": "project_metrics", "title": "x", "config": config})

    assert "chartType" in str(refusal.value)


def test_a_project_named_twice_is_one_project() -> None:
    config = _built(
        {
            "type": "project_metrics",
            "title": "Cost",
            "config": {"metricType": "COST", "projectIds": [PROJECT_ID, PROJECT_ID]},
        },
        kind="workspace",
    )

    stored = cast(Json, _widgets(config)[0]["config"])
    assert stored["projectIds"] == [PROJECT_ID]
    assert stored["metricType"] == "COST"


def test_a_duration_chart_broken_down_without_a_percentile_is_kept_and_said_to_wait() -> None:
    create = DashboardCreate.model_validate(
        {
            "name": "d",
            "project_id": PROJECT_ID,
            "widgets": [
                {
                    "type": "project_metrics",
                    "title": "Trace duration",
                    "config": {"metricType": "DURATION", "breakdown": {"field": "name"}},
                }
            ],
        }
    )
    result = new_config(["Overview"], list(create.widgets or []), kind="project")

    config = cast(Json, _widgets(result.config)[0]["config"])
    assert cast(Json, config["breakdown"])["field"] == "name"
    assert any("percentile" in line for line in result.notes)


def test_a_score_chart_broken_down_without_one_score_is_still_refused() -> None:
    with pytest.raises(EditRefused) as refusal:
        _built(
            {
                "type": "project_metrics",
                "title": "Scores",
                "config": {"metricType": "FEEDBACK_SCORES", "breakdown": {"field": "tags"}},
            }
        )

    assert refusal.value.code == "breakdown_needs_one_pick"


@pytest.mark.parametrize("key", ["input.message", "output[0].text", "$.input.a"])
def test_a_custom_filter_key_on_the_input_or_output_is_taken(key: str) -> None:
    _built(
        {
            "type": "project_metrics",
            "title": "x",
            "config": {
                "metricType": "TRACE_COUNT",
                "traceFilters": [{"field": "custom", "key": key, "operator": "=", "value": "y"}],
            },
        }
    )


@pytest.mark.parametrize("key", ["metadata.model", "message", "input..x"])
def test_a_custom_filter_key_the_ui_refuses_is_refused(key: str) -> None:
    with pytest.raises(EditRefused) as refusal:
        _built(
            {
                "type": "project_metrics",
                "title": "x",
                "config": {
                    "metricType": "TRACE_COUNT",
                    "traceFilters": [
                        {"field": "custom", "key": key, "operator": "=", "value": "y"}
                    ],
                },
            }
        )

    assert refusal.value.code == "filter_key_invalid"


@pytest.mark.parametrize(("value", "taken"), [("llm", True), ("guardrail", True), ("agent", False)])
def test_a_span_type_filter_takes_the_types_the_ui_offers(value: str, taken: bool) -> None:
    widget: Json = {
        "type": "project_metrics",
        "title": "x",
        "config": {
            "metricType": "SPAN_COUNT",
            "spanFilters": [{"field": "type", "operator": "=", "value": value}],
        },
    }
    if taken:
        _built(widget)
        return
    with pytest.raises(EditRefused) as refusal:
        _built(widget)
    assert refusal.value.code == "filter_value_invalid"


@pytest.mark.parametrize("operation", ["dashboard.create", "dashboard.update"])
def test_the_schema_offers_only_the_built_in_widget_types(operation: str) -> None:
    printed = json.dumps(run_schema(operation)["schema"])

    assert "ollie_chart" not in printed
    assert '"view"' not in printed


def test_a_leaderboard_column_outside_the_fixed_scores_and_metadata_is_refused() -> None:
    with pytest.raises(ValueError, match="'colour' is not a leaderboard column"):
        _built(
            {
                "type": "experiment_leaderboard",
                "title": "x",
                "config": {"selectedColumns": ["dataset_id", "colour"]},
            }
        )
    _built(
        {
            "type": "experiment_leaderboard",
            "title": "x",
            "config": {"selectedColumns": ["pass_rate", "feedback_scores.accuracy", "metadata.m"]},
        }
    )


def test_a_stored_sub_metric_survives_an_update_that_leaves_the_breakdown_alone() -> None:
    breakdown = {"field": "name", "subMetric": "p50"}
    stored = _stored_with(
        {"metricType": "DURATION", "durationMetrics": ["p50"], "breakdown": breakdown}
    )
    result = apply_update(stored, _update({"id": "w-m", "title": "Latency"}), kind="project")

    assert cast(Json, _widgets(result.config)[0]["config"])["breakdown"] == breakdown


def test_a_sub_metric_is_not_taken_from_the_caller() -> None:
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(),
            _update({"id": "w-m", "config": {"breakdown": {"field": "tags", "subMetric": "x"}}}),
            kind="project",
        )

    assert "subMetric" in refusal.value.message


@pytest.mark.anyio
async def test_an_update_dry_run_says_kind_dependent_rules_wait_for_the_send() -> None:
    out = await run_write(
        operation="dashboard.update",
        data={
            "id": DASHBOARD_ID,
            "widgets": [
                {"type": "project_metrics", "title": "Cost", "config": {"metricType": "COST"}}
            ],
        },
        dry_run=True,
        settings=SETTINGS,
    )

    note = str(cast(Json, out["would_call"])["note"])
    assert "workspace or project" in note


_WAITING_DURATION: Json = {
    "metricType": "DURATION",
    "chartType": "line",
    "breakdown": {"field": "name"},
}


def test_a_waiting_duration_chart_sent_back_unchanged_changes_nothing() -> None:
    result = apply_update(
        _stored_with(dict(_WAITING_DURATION)),
        _update({"id": "w-m", "config": dict(_WAITING_DURATION)}),
        kind="project",
    )

    assert result.changed == []
    assert result.notes == []


def test_a_waiting_duration_chart_is_noted_only_when_its_breakdown_or_metric_changes() -> None:
    stored = _stored_with(dict(_WAITING_DURATION))
    restyled = apply_update(
        stored, _update({"id": "w-m", "config": {"chartType": "bar"}}), kind="project"
    )
    rebroken = apply_update(
        stored, _update({"id": "w-m", "config": {"breakdown": {"field": "tags"}}}), kind="project"
    )

    assert restyled.notes == []
    assert any("percentile" in line for line in rebroken.notes)


@pytest.mark.anyio
async def test_a_waiting_duration_chart_sent_back_unchanged_sends_nothing() -> None:
    stored = {"id": DASHBOARD_ID, "name": "d", "config": _stored_with(dict(_WAITING_DURATION))}
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=stored)
        )
        patch = mock.patch(f"/v1/private/dashboards/{DASHBOARD_ID}")
        with pytest.raises(ValidationFailedError) as refusal:
            await run_write(
                operation="dashboard.update",
                data={
                    "id": DASHBOARD_ID,
                    "widgets": [{"id": "w-m", "config": dict(_WAITING_DURATION)}],
                },
                client=_client(),
                settings=SETTINGS,
            )

    assert not patch.called
    assert refusal.value.to_dict()["issues"][0]["code"] == "update_empty"


_OLD_SPAN_ROW: Json = {"field": "type", "type": "category", "operator": "=", "value": "agent"}


@pytest.mark.parametrize(
    "sent_rows",
    [
        [{"field": "type", "operator": "=", "value": "agent"}],
        [
            {"field": "type", "operator": "=", "value": "agent"},
            {"field": "name", "operator": "=", "value": "x"},
        ],
    ],
    ids=["sent back without id and type", "with a row appended"],
)
def test_a_stored_span_type_row_sent_back_unchanged_is_kept_whatever_its_value(
    sent_rows: list[Json],
) -> None:
    stored = _stored_with(
        {"metricType": "SPAN_COUNT", "spanFilters": [{**_OLD_SPAN_ROW, "id": "r1", "key": ""}]}
    )
    result = apply_update(
        stored, _update({"id": "w-m", "config": {"spanFilters": sent_rows}}), kind="project"
    )

    rows = cast("list[Json]", cast(Json, _widgets(result.config)[0]["config"])["spanFilters"])
    assert rows[0]["value"] == "agent"


def test_a_span_type_row_the_call_changes_takes_only_the_types_the_ui_offers() -> None:
    stored = _stored_with(
        {"metricType": "SPAN_COUNT", "spanFilters": [{**_OLD_SPAN_ROW, "id": "r1", "key": ""}]}
    )
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            stored,
            _update(
                {
                    "id": "w-m",
                    "config": {"spanFilters": [{"field": "type", "operator": "=", "value": "bot"}]},
                }
            ),
            kind="project",
        )

    assert refusal.value.code == "filter_value_invalid"


def test_an_edit_with_many_problems_lists_five_and_counts_the_rest() -> None:
    config: Json = {
        "metricType": "NOPE",
        "chartType": "pie",
        "projectId": "support-bot",
        "projectIds": list("abcdefg"),
        "feedbackScores": list(range(7)),
        "durationMetrics": [f"p{n}" for n in range(1, 7)],
        "breakdown": {"field": "zzz"},
    }
    with pytest.raises(EditRefused) as refusal:
        apply_update(_stored(), _update({"id": "w-m", "config": config}), kind="project")

    message = refusal.value.message
    assert message.count(" And ") == 1
    assert message.count(".") < 20
    assert len(message) < 1_500


_LONG = "x" * 5000


@pytest.mark.parametrize(
    "config",
    [
        {"selectedColumns": [_LONG, _LONG + "y", _LONG + "z"]},
        {"columnsWidth": {_LONG: "wide"}},
        {"filters": [{"field": "name", "operator": "=", "value": "a", _LONG: 1}]},
        {_LONG: 1, _LONG + "y": 2},
    ],
    ids=["leaderboard columns", "a dict key", "a row key", "unknown fields"],
)
def test_a_refusal_repeats_no_more_than_64_characters_of_what_was_sent(config: Json) -> None:
    widget: Json = {"type": "experiment_leaderboard", "title": "x", "config": config}
    with pytest.raises(ValueError, match=r"leaderboard|field|row|not") as created:
        _built(widget)
    stored = _stored()
    widgets = cast("list[Json]", cast("list[Json]", stored["sections"])[0]["widgets"])
    widgets.append({"id": "w-l", "type": "experiment_leaderboard", "title": "L", "config": {}})
    with pytest.raises(EditRefused) as edited:
        apply_update(stored, _update({"id": "w-l", "config": config}), kind="project")

    for answer in (str(created.value), edited.value.message, edited.value.field_path):
        assert "x" * 65 not in answer
        assert len(answer) < 2_000


@pytest.mark.parametrize(
    "config",
    [
        {"breakdown": {"field": "tags", _LONG: 1}},
        {"projectId": _LONG},
    ],
    ids=["a nested key", "a project name"],
)
def test_a_project_widget_refusal_repeats_no_more_than_64_characters(config: Json) -> None:
    with pytest.raises(EditRefused) as edited:
        apply_update(_stored(), _update({"id": "w-m", "config": config}), kind="project")

    assert "x" * 65 not in edited.value.message
    assert "x" * 65 not in edited.value.field_path


def test_a_refused_filter_row_is_named_by_its_place_in_the_list() -> None:
    rows = [
        {"field": "name", "operator": "=", "value": "a"},
        {"field": "name", "operator": "=", "value": "a", "foo": 1},
    ]
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(), _update({"id": "w-m", "config": {"traceFilters": rows}}), kind="project"
        )

    assert "traceFilters[1]" in refusal.value.message
    assert refusal.value.field_path.endswith("traceFilters[1]")


def test_a_filter_value_of_no_type_it_takes_is_one_problem() -> None:
    rows = [{"field": "name", "operator": "=", "value": {"a": 1}}]
    with pytest.raises(EditRefused) as refusal:
        apply_update(
            _stored(), _update({"id": "w-m", "config": {"traceFilters": rows}}), kind="project"
        )

    assert refusal.value.message.count("traceFilters[0].value") == 1


def test_a_project_named_twice_in_an_edit_is_one_project() -> None:
    stored = _stored_with({"metricType": "COST", "projectIds": [PROJECT_ID]})
    result = apply_update(
        stored,
        _update({"id": "w-m", "config": {"projectIds": [PROJECT_ID, PROJECT_ID]}}),
        kind="workspace",
    )

    config = cast(Json, _widgets(result.config)[0]["config"])
    assert config["projectIds"] == [PROJECT_ID]
    assert config["metricType"] == "COST"


@pytest.mark.anyio
async def test_an_experiment_the_stored_filter_names_is_not_looked_up_again() -> None:
    deleted = "0193a300-0000-7000-8000-00000000e0ff"
    filters = [{"field": "experiment_ids", "type": "string", "operator": "=", "value": deleted}]
    config = _stored()
    widgets = cast("list[Json]", cast("list[Json]", config["sections"])[0]["widgets"])
    widgets.append(
        {
            "id": "w-l",
            "type": "experiment_leaderboard",
            "title": "L",
            "config": {"filters": filters},
        }
    )
    stored = {"id": DASHBOARD_ID, "name": "d", "config": config}
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=stored)
        )
        lookup = mock.get("/v1/private/experiments")
        mock.patch(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        out = await run_write(
            operation="dashboard.update",
            data={"id": DASHBOARD_ID, "widgets": [{"id": "w-l", "config": {"maxRows": 5}}]},
            client=_client(),
            settings=SETTINGS,
        )

    assert out["ok"] is True
    assert not lookup.called


def test_the_stat_card_schema_says_which_metrics_are_averages_and_which_totals() -> None:
    printed = json.dumps(run_schema("dashboard.create")["schema"])

    assert "averages per trace" in printed
    assert "total_estimated_cost_sum and the other counts are totals" in printed
    assert "only metric across several projects" in printed


def test_a_leaderboard_takes_the_decimal_column_widths_the_ui_stores() -> None:
    config = _built(
        {
            "type": "experiment_leaderboard",
            "title": "x",
            "config": {"columnsWidth": {"id": 120.5, "pass_rate": 90}},
        }
    )
    stored = cast(Json, _widgets(config)[0]["config"])
    assert stored["columnsWidth"] == {"id": 120.5, "pass_rate": 90}

    board = _stored()
    widgets = cast("list[Json]", cast("list[Json]", board["sections"])[0]["widgets"])
    widgets.append(
        {
            "id": "w-l",
            "type": "experiment_leaderboard",
            "title": "L",
            "config": {"columnsWidth": {"id": 80.25}},
        }
    )
    renamed = apply_update(board, _update({"id": "w-l", "title": "Leaders"}), kind="project")
    widened = apply_update(
        board, _update({"id": "w-l", "config": {"columnsWidth": {"id": 99.75}}}), kind="project"
    )

    assert cast(Json, _widgets(renamed.config)[2]["config"])["columnsWidth"] == {"id": 80.25}
    assert cast(Json, _widgets(widened.config)[2]["config"])["columnsWidth"] == {"id": 99.75}


def test_an_untitled_new_widget_is_named_by_its_id_on_its_added_line() -> None:
    create = DashboardCreate.model_validate(
        {
            "name": "d",
            "project_id": PROJECT_ID,
            "widgets": [{"type": "text_markdown", "title": "t", "config": {"content": "x"}}],
        }
    )
    result = new_config(["Overview"], list(create.widgets or []), kind="project")
    sections = cast("list[Json]", result.config["sections"])
    widget = cast("list[Json]", sections[0]["widgets"])[0]
    widget["title"] = ""
    lines = describe_changes({"sections": []}, after=result.config, kind="project")

    assert not any("None" in line or "''" in line for line in lines)
    assert any(f"'{widget['id']}'" in line for line in lines)
