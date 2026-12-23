"""Every dashboard refusal through the dispatcher, the door a caller uses: the
issue's code and field, and that nothing was sent."""

from __future__ import annotations

import copy
import json
import pathlib
from typing import cast, get_args

import httpx
import pytest
import respx
from pydantic_core.core_schema import ErrorType

from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import ValidationFailedError
from opik_mcp.writes.operations.dashboard.layout import BUILT_IN_TYPES
from opik_mcp.writes.schema_tool import run_schema

OPIK_BASE = "https://opik.test"
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
MISSING_PROJECT = "0193a300-0000-7000-8000-00000000b404"
EXPERIMENT_ID = "0193a300-0000-7000-8000-00000000e404"
SETTINGS = Settings(opik_api_key="k", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")

Json = dict[str, object]

FIXTURES = pathlib.Path(__file__).parent / "fixtures"

#: Pydantic's own codes for a value of the wrong type or shape; no operation lists them.
PYDANTIC_CODES = frozenset(get_args(ErrorType))


def _stored() -> Json:
    data = json.loads((FIXTURES / "dashboard_with_each_widget_type.json").read_text())
    return cast("Json", data)


def _filter(field: str, operator: str = "=", value: object = "a", key: str | None = None) -> Json:
    row: Json = {"field": field, "operator": operator, "value": value}
    if key is not None:
        row["key"] = key
    return row


def _new(widget_type: str, config: Json, **extra: object) -> Json:
    return {"type": widget_type, "title": "New", "config": config, **extra}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _refusal(operation: str, data: Json) -> Json:
    """The single issue of a refused write, after checking that nothing was written."""
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json={"id": DASHBOARD_ID, "config": _stored()})
        )
        mock.get(f"/v1/private/projects/{PROJECT_ID}").mock(
            return_value=httpx.Response(200, json={"id": PROJECT_ID})
        )
        mock.get(f"/v1/private/projects/{MISSING_PROJECT}").mock(return_value=httpx.Response(404))
        mock.get("/v1/private/experiments").mock(
            return_value=httpx.Response(200, json={"content": [], "total": 0})
        )
        mock.get("/v1/private/projects").mock(
            return_value=httpx.Response(200, json={"content": [], "total": 0})
        )
        writes = [
            mock.patch(url__regex=r".*/v1/private/(dashboards|insights-views)/.*"),
            mock.post(url__regex=r".*/v1/private/(dashboards|insights-views)$"),
        ]
        client = OpikClient(base_url=OPIK_BASE, api_key="k", workspace="ws")
        with pytest.raises(ValidationFailedError) as refusal:
            await run_write(
                operation=operation, data=copy.deepcopy(data), client=client, settings=SETTINGS
            )
    assert not any(route.called for route in writes), "a refused write sent something"
    issues = cast("list[Json]", refusal.value.to_dict()["issues"])
    assert len(issues) == 1, issues
    code = issues[0]["code"]
    assert code in run_schema(operation)["failure_modes"] or code in PYDANTIC_CODES, (
        f"{operation} answered {code!r}: neither schema('{operation}') lists it nor is it "
        "one of Pydantic's own codes"
    )
    return issues[0]


def _update(**fields: object) -> Json:
    return {"id": DASHBOARD_ID, **fields}


def _create(**fields: object) -> Json:
    return {"name": "d", "workspace": True, **fields}


UPDATE_REFUSALS: list[tuple[str, Json, str, str]] = [
    (
        "a widget's own type alone",
        _update(widgets=[{"id": "w1", "type": "text_markdown"}]),
        "widget_type_fixed",
        "widgets",
    ),
    (
        "a type and a null title",
        _update(widgets=[{"id": "w1", "type": "text_markdown", "title": None}]),
        "widget_type_fixed",
        "widgets",
    ),
    (
        "a size past the grid beside a bad height",
        _update(widgets=[{"id": "w1", "size": {"w": 7, "h": "a"}}]),
        "size_out_of_range",
        "widgets",
    ),
    (
        "a size past the grid beside an unknown key",
        _update(widgets=[{"id": "w1", "size": {"w": 7, "h": 4, "z": 1}}]),
        "size_out_of_range",
        "widgets",
    ),
    (
        "a place above the grid beside a bad column",
        _update(widgets=[{"id": "w1", "position": {"x": "a", "y": -1}}]),
        "position_out_of_range",
        "widgets",
    ),
    (
        "a size that is not an object",
        _update(widgets=[{"id": "w1", "size": 5}]),
        "model_type",
        "widgets",
    ),
    (
        "a config that is not an object",
        _update(widgets=[{"id": "w1", "config": "x"}]),
        "config_value_invalid",
        "widgets",
    ),
    ("widgets that are not a list", _update(widgets="x"), "list_type", "widgets"),
    (
        "an id that is not text",
        _update(widgets=[{"id": 5, "title": "t"}]),
        "string_type",
        "widgets",
    ),
    (
        "an empty widget title",
        _update(widgets=[{"id": "w1", "title": ""}]),
        "string_too_short",
        "widgets",
    ),
    ("too many removals", _update(remove_widgets=["w1"] * 201), "too_long", "remove_widgets"),
    ("widget not found", _update(remove_widgets=["nope"]), "widget_not_found", "remove_widgets[0]"),
    (
        "section not found",
        _update(remove_sections=["nope"]),
        "section_not_found",
        "remove_sections[0]",
    ),
    ("last section", _update(remove_sections=["s1", "s2"]), "last_section", "remove_sections"),
    (
        "unknown target section",
        _update(widgets=[{"id": "w1", "section": "Z"}]),
        "section_not_found",
        "widgets[0].section",
    ),
    (
        "section named twice",
        _update(sections=[{"id": "s2", "title": "C"}, {"id": "s2", "title": "D"}]),
        "section_repeated",
        "sections[1].id",
    ),
    ("new section title taken", _update(sections=[{"title": "B"}]), "section_exists", "sections"),
    (
        "rename to a taken title",
        _update(sections=[{"id": "s2", "title": "A"}]),
        "section_exists",
        "sections",
    ),
    (
        "same widget twice",
        _update(widgets=[{"id": "w1", "title": "X"}, {"id": "w1", "title": "Y"}]),
        "widget_repeated",
        "widgets[1].id",
    ),
    (
        "changed and removed",
        _update(widgets=[{"id": "w1", "title": "X"}], remove_widgets=["w1"]),
        "widget_repeated",
        "widgets[0].id",
    ),
    ("nothing in an entry", _update(widgets=[{"id": "w1"}]), "widget_change_empty", "widgets"),
    (
        "type changed",
        _update(widgets=[{"id": "w1", "type": "view", "title": "X"}]),
        "widget_type_fixed",
        "widgets",
    ),
    ("nothing at all", _update(widgets=[]), "update_empty", ""),
    (
        "values already stored",
        _update(widgets=[{"id": "w1", "title": "Notes"}]),
        "update_empty",
        "id",
    ),
    (
        "size below minimum",
        _update(widgets=[{"id": "w2", "size": {"w": 1, "h": 4}}]),
        "size_out_of_range",
        "widgets[0].size",
    ),
    (
        "past the right edge",
        _update(widgets=[{"id": "w1", "position": {"x": 5, "y": 0}}]),
        "position_out_of_range",
        "widgets[0].position",
    ),
    (
        "covers a widget",
        _update(widgets=[{"id": "w3", "position": {"x": 0, "y": 0}}]),
        "widgets_overlap",
        "widgets[0].position",
    ),
    (
        "custom widget created",
        _update(widgets=[_new("view", {})]),
        "custom_widget_content",
        "widgets[0].type",
    ),
    (
        "custom widget config",
        _update(widgets=[{"id": "wv", "config": {"view_id": "w"}}]),
        "custom_widget_content",
        "widgets[0].config",
    ),
    (
        "unknown config field",
        _update(widgets=[{"id": "w1", "config": {"colour": 1}}]),
        "config_field_unknown",
        "widgets[0].config.colour",
    ),
    (
        "invalid config value",
        _update(widgets=[{"id": "w2", "config": {"metricType": "NOPE"}}]),
        "config_value_invalid",
        "widgets[0].config.metricType",
    ),
    (
        "over a limit",
        _update(widgets=[{"id": "wl", "config": {"maxRows": 0}}]),
        "config_value_invalid",
        "widgets[0].config.maxRows",
    ),
    (
        "breakdown key missing",
        _update(widgets=[{"id": "w2", "config": {"breakdown": {"field": "metadata"}}}]),
        "breakdown_key_missing",
        "widgets[0].config.breakdown",
    ),
    (
        "breakdown not for metric",
        _update(widgets=[{"id": "w2", "config": {"breakdown": {"field": "model"}}}]),
        "breakdown_not_for_metric",
        "widgets[0].config.breakdown.field",
    ),
    (
        "filters for another entity",
        _update(widgets=[{"id": "w2", "config": {"spanFilters": [_filter("name")]}}]),
        "filters_not_for_metric",
        "widgets[0].config.spanFilters",
    ),
    (
        "option for another metric",
        _update(widgets=[{"id": "w2", "config": {"durationMetrics": ["p50"]}}]),
        "option_not_for_metric",
        "widgets[0].config.durationMetrics",
    ),
    (
        "metric not for source",
        _update(widgets=[{"id": "w3", "config": {"source": "spans", "metric": "llm_span_count"}}]),
        "metric_not_for_source",
        "widgets[0].config.metric",
    ),
    (
        "no project choice left",
        _update(widgets=[{"id": "w2", "config": {"projectIds": []}}]),
        "project_choice_missing",
        "widgets[0].config",
    ),
    (
        "missing project",
        _update(widgets=[{"id": "w2", "config": {"projectIds": [MISSING_PROJECT]}}]),
        "project_not_found",
        "widgets[0].config",
    ),
    (
        "ranking without metric",
        _update(widgets=[{"id": "wl", "config": {"enableRanking": True}}]),
        "ranking_metric_missing",
        "widgets[0].config.rankingMetric",
    ),
    (
        "runs and groups",
        _update(
            widgets=[
                {
                    "id": "ws",
                    "config": {
                        "filters": [_filter("experiment_ids", value=["e"])],
                        "groups": [{"field": "tags"}],
                    },
                }
            ]
        ),
        "groups_with_experiment_ids",
        "widgets[0].config.groups",
    ),
    (
        "unknown filter field",
        _update(
            widgets=[
                _new(
                    "project_metrics", {"projectId": PROJECT_ID, "traceFilters": [_filter("nope")]}
                )
            ]
        ),
        "filter_field_unknown",
        "widgets[0].config.traceFilters[0].field",
    ),
    (
        "filter key missing",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {"projectId": PROJECT_ID, "traceFilters": [_filter("metadata")]},
                )
            ]
        ),
        "filter_key_missing",
        "widgets[0].config.traceFilters[0].key",
    ),
    (
        "filter value missing",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {"projectId": PROJECT_ID, "traceFilters": [_filter("name", value="")]},
                )
            ]
        ),
        "filter_value_missing",
        "widgets[0].config.traceFilters[0].value",
    ),
    (
        "dataset filter operator",
        _update(
            widgets=[_new("experiment_leaderboard", {"filters": [_filter("dataset_id", ">")]})]
        ),
        "filter_operator_invalid",
        "widgets[0].config.filters[0].operator",
    ),
    (
        "missing experiment",
        _update(
            widgets=[
                _new(
                    "experiment_leaderboard",
                    {"filters": [_filter("experiment_ids", value=[EXPERIMENT_ID])]},
                )
            ]
        ),
        "experiment_not_found",
        "widgets[0].config",
    ),
    (
        "all projects, trace metric",
        _update(widgets=[_new("project_metrics", {"allProjects": True})]),
        "metric_not_for_projects",
        "widgets[0].config.metricType",
    ),
    (
        "all projects, no usage key",
        _update(
            widgets=[
                _new("project_stats_card", {"allProjects": True, "metric": "SPAN_TOKEN_USAGE"})
            ]
        ),
        "usage_metric_missing",
        "widgets[0].config.usageMetric",
    ),
    (
        "two project choices",
        _update(widgets=[_new("project_metrics", {"projectId": PROJECT_ID, "allProjects": True})]),
        "project_choice_conflict",
        "widgets[0].config.allProjects",
    ),
    (
        "a duration pick the editor does not offer",
        _update(widgets=[{"id": "w2", "config": {"durationMetrics": ["p75"]}}]),
        "config_value_invalid",
        "widgets[0].config.durationMetrics",
    ),
    (
        "an operator the column does not offer",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {"projectId": PROJECT_ID, "traceFilters": [_filter("name", ">")]},
                )
            ]
        ),
        "filter_operator_invalid",
        "widgets[0].config.traceFilters[0].operator",
    ),
    (
        "a duration that is not a number",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {"projectId": PROJECT_ID, "traceFilters": [_filter("duration", ">", "abc")]},
                )
            ]
        ),
        "filter_value_invalid",
        "widgets[0].config.traceFilters[0].value",
    ),
    (
        "a widget removed twice",
        _update(remove_widgets=["w1", "w1"]),
        "widget_repeated",
        "remove_widgets",
    ),
    (
        "an empty config for a custom widget",
        _update(widgets=[{"id": "wv", "title": "T", "config": {}}]),
        "custom_widget_content",
        "widgets[0].config",
    ),
    (
        "a ranking metric that is not a score column",
        _update(widgets=[{"id": "wl", "config": {"rankingMetric": "accuracy"}}]),
        "config_value_invalid",
        "widgets[0].config.rankingMetric",
    ),
    (
        "a breakdown beside several duration picks",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {
                        "projectId": PROJECT_ID,
                        "metricType": "DURATION",
                        "durationMetrics": ["p50", "p99"],
                        "breakdown": {"field": "tags"},
                    },
                )
            ]
        ),
        "breakdown_needs_one_pick",
        "widgets[0].config.breakdown.field",
    ),
    (
        "a score breakdown with no score picked",
        _update(widgets=[{"id": "w2", "config": {"breakdown": {"field": "name"}}}]),
        "breakdown_needs_one_pick",
        "widgets[0].config.breakdown.field",
    ),
    (
        "a whitespace filter value",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {"projectId": PROJECT_ID, "traceFilters": [_filter("name", value="  ")]},
                )
            ]
        ),
        "filter_value_missing",
        "widgets[0].config.traceFilters[0].value",
    ),
    (
        "a time that is not one",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {
                        "projectId": PROJECT_ID,
                        "traceFilters": [_filter("start_time", ">", "yesterday")],
                    },
                )
            ]
        ),
        "filter_value_invalid",
        "widgets[0].config.traceFilters[0].value",
    ),
    (
        "a number that is not finite",
        _update(
            widgets=[
                _new(
                    "project_metrics",
                    {"projectId": PROJECT_ID, "traceFilters": [_filter("duration", ">", "nan")]},
                )
            ]
        ),
        "filter_value_invalid",
        "widgets[0].config.traceFilters[0].value",
    ),
    (
        "a pick named twice",
        _update(widgets=[{"id": "w2", "config": {"feedbackScores": ["acc", "acc"]}}]),
        "config_value_invalid",
        "widgets[0].config.feedbackScores",
    ),
    (
        "a ranking score with no name",
        _update(widgets=[{"id": "wl", "config": {"rankingMetric": "feedback_scores."}}]),
        "config_value_invalid",
        "widgets[0].config.rankingMetric",
    ),
    (
        "an unknown key on a group row",
        _update(widgets=[{"id": "ws", "config": {"groups": [{"field": "tags", "xRow": 1}]}}]),
        "config_value_invalid",
        "widgets[0].config.groups",
    ),
    (
        "an empty config alone for a custom widget",
        _update(widgets=[{"id": "wv", "config": {}}]),
        "custom_widget_content",
        "widgets[0].config",
    ),
]

CREATE_REFUSALS: list[tuple[str, Json, str, str]] = [
    (
        "a new widget with no type",
        _create(widgets=[{"title": "t", "config": {"content": "x"}}]),
        "widget_type_missing",
        "widgets",
    ),
    ("a workspace flag that is not one", _create(workspace="maybe"), "bool_parsing", "workspace"),
    ("a name that is not text", {"name": 5, "workspace": True}, "string_type", "name"),
    (
        "an unknown widget type",
        _create(widgets=[{"type": "nope", "title": "t"}]),
        "union_tag_invalid",
        "widgets",
    ),
    ("no place", {"name": "d"}, "place_missing", ""),
    (
        "two places",
        {"name": "d", "workspace": True, "project_id": PROJECT_ID},
        "place_conflict",
        "",
    ),
    (
        "two project spellings",
        {"name": "d", "project_id": PROJECT_ID, "project_name": "p"},
        "project_xor",
        "",
    ),
    (
        "unknown project name",
        {"name": "d", "project_name": "nope"},
        "project_scope_missing",
        "project_name",
    ),
    (
        "two sections, one title",
        _create(sections=[{"title": "A"}, {"title": "A"}]),
        "section_exists",
        "",
    ),
    (
        "a section the create lacks",
        _create(widgets=[_new("text_markdown", {"content": "x"}, section="Z")]),
        "section_not_found",
        "widgets[0].section",
    ),
    (
        "past the right edge",
        _create(widgets=[_new("text_markdown", {"content": "x"}, position={"x": 5, "y": 0})]),
        "position_out_of_range",
        "widgets[0].position",
    ),
    (
        "two at one place",
        _create(
            widgets=[
                _new("text_markdown", {"content": "x"}, position={"x": 0, "y": 0}),
                _new("text_markdown", {"content": "y"}, position={"x": 0, "y": 0}),
            ]
        ),
        "widgets_overlap",
        "widgets[1].position",
    ),
    (
        "below the minimum",
        _create(
            widgets=[_new("project_metrics", {"projectId": PROJECT_ID}, size={"w": 1, "h": 4})]
        ),
        "size_out_of_range",
        "widgets[0].size",
    ),
    (
        "breakdown key missing",
        _create(
            widgets=[
                _new(
                    "project_metrics", {"projectId": PROJECT_ID, "breakdown": {"field": "metadata"}}
                )
            ]
        ),
        "breakdown_key_missing",
        "widgets",
    ),
    (
        "ranking without metric",
        _create(widgets=[_new("experiment_leaderboard", {"enableRanking": True})]),
        "ranking_metric_missing",
        "widgets",
    ),
    (
        "missing project",
        _create(widgets=[_new("project_metrics", {"projectId": MISSING_PROJECT})]),
        "project_not_found",
        "widgets[0].config",
    ),
    (
        "custom widget",
        _create(widgets=[_new("ollie_chart", {})]),
        "custom_widget_content",
        "widgets[0].type",
    ),
    (
        "metadata group without a key",
        _create(widgets=[_new("experiments_feedback_scores", {"groups": [{"field": "metadata"}]})]),
        "group_key_missing",
        "widgets[0].config.groups[0].key",
    ),
    (
        "an unknown key on a new widget's sort row",
        _create(widgets=[_new("experiment_leaderboard", {"sorting": [{"id": "name", "xRow": 1}]})]),
        "config_value_invalid",
        "widgets",
    ),
]


@pytest.mark.parametrize(
    ("data", "code", "field"),
    [(data, code, field) for _, data, code, field in UPDATE_REFUSALS],
    ids=[case[0] for case in UPDATE_REFUSALS],
)
@pytest.mark.anyio
async def test_an_update_that_cannot_apply_is_refused_and_sends_nothing(
    data: Json, code: str, field: str
) -> None:
    issue = await _refusal("dashboard.update", data)

    assert issue["code"] == code
    assert str(issue["field"]).startswith(field), issue


@pytest.mark.parametrize(
    ("data", "code", "field"),
    [(data, code, field) for _, data, code, field in CREATE_REFUSALS],
    ids=[case[0] for case in CREATE_REFUSALS],
)
@pytest.mark.anyio
async def test_a_create_that_cannot_apply_is_refused_and_sends_nothing(
    data: Json, code: str, field: str
) -> None:
    issue = await _refusal("dashboard.create", data)

    assert issue["code"] == code
    assert str(issue["field"]).startswith(field), issue


#: A bad config for each stored widget of ``dashboard_with_each_widget_type.json``.
BAD_CONFIGS: list[tuple[str, str, Json]] = [
    ("w2", "project_metrics", {"chartType": "pie"}),
    ("w2", "project_metrics", {"durationMetrics": ["p75"]}),
    ("w2", "project_metrics", {"projectId": "not-a-uuid"}),
    ("w2", "project_metrics", {"nope": 1}),
    (
        "w2",
        "project_metrics",
        {"traceFilters": [{"field": "name", "operator": "=", "value": "a", "xRow": 1}]},
    ),
    ("w3", "project_stats_card", {"metric": ""}),
    ("w1", "text_markdown", {"content": ""}),
    ("w1", "text_markdown", {"content": "x" * 50_001}),
    ("ws", "experiments_feedback_scores", {"maxExperimentsCount": 0}),
    ("ws", "experiments_feedback_scores", {"groups": [{"field": "tags"}] * 6}),
    ("wl", "experiment_leaderboard", {"maxRows": 101}),
    ("wl", "experiment_leaderboard", {"rankingMetric": "name"}),
]


@pytest.mark.parametrize(
    ("widget_id", "widget_type", "config"),
    BAD_CONFIGS,
    ids=[f"{t}-{next(iter(c))}" for _, t, c in BAD_CONFIGS],
)
@pytest.mark.anyio
async def test_a_bad_config_gets_one_code_whether_new_or_edited(
    widget_id: str, widget_type: str, config: Json
) -> None:
    edited = await _refusal(
        "dashboard.update", _update(widgets=[{"id": widget_id, "config": config}])
    )
    added = await _refusal(
        "dashboard.update",
        _update(widgets=[{"type": widget_type, "title": "New", "config": config}]),
    )
    created = await _refusal(
        "dashboard.create",
        _create(widgets=[{"type": widget_type, "title": "New", "config": config}]),
    )

    assert added["code"] == created["code"] == edited["code"], (edited, added, created)


@pytest.mark.parametrize(
    ("entry", "code"),
    [
        ({"size": {"w": 7, "h": 4}}, "size_out_of_range"),
        ({"size": {"w": 2, "h": 13}}, "size_out_of_range"),
        ({"position": {"x": -1, "y": 0}}, "position_out_of_range"),
    ],
    ids=["too wide", "too tall", "left of the grid"],
)
@pytest.mark.anyio
async def test_a_size_or_place_off_the_grid_is_refused_by_its_own_code(
    entry: Json, code: str
) -> None:
    edited = await _refusal("dashboard.update", _update(widgets=[{"id": "w1", **entry}]))
    added = await _refusal(
        "dashboard.update",
        _update(
            widgets=[{"type": "text_markdown", "title": "N", "config": {"content": "x"}, **entry}]
        ),
    )

    assert (edited["code"], added["code"]) == (code, code)


@pytest.mark.parametrize(
    ("widget_id", "sent_type"),
    [("w3", "project_metrics"), ("wv", "text_markdown"), ("w1", "view"), ("w1", "ollie_chart")],
)
@pytest.mark.anyio
async def test_a_type_change_sent_alone_is_refused_as_fixed(widget_id: str, sent_type: str) -> None:
    issue = await _refusal(
        "dashboard.update", _update(widgets=[{"id": widget_id, "type": sent_type}])
    )

    assert issue["code"] == "widget_type_fixed"


async def _dry_refusal(data: Json) -> Json:
    with pytest.raises(ValidationFailedError) as refusal:
        await run_write(
            operation="dashboard.update",
            data=copy.deepcopy(data),
            client=OpikClient(base_url=OPIK_BASE, api_key="k", workspace="ws"),
            settings=SETTINGS,
            dry_run=True,
        )
    issues = cast("list[Json]", refusal.value.to_dict()["issues"])
    return issues[0]


@pytest.mark.parametrize(
    "entry",
    [
        {"id": "w1", "type": "text_markdown"},
        {"id": "w1", "type": "view"},
        {"id": "w1", "type": "text_markdown", "title": None},
        {
            "type": "text_markdown",
            "title": "N",
            "config": {"content": "x"},
            "position": {"x": 6, "y": 0},
        },
        {
            "type": "text_markdown",
            "title": "N",
            "config": {"content": "x"},
            "size": {"w": 4, "h": 4},
            "position": {"x": 3, "y": 0},
        },
        {"id": "w1", "position": {"x": 6, "y": 0}},
    ],
    ids=[
        "own type alone",
        "other type alone",
        "type and null title",
        "column 6",
        "past the right edge",
        "an existing widget at column 6",
    ],
)
@pytest.mark.anyio
async def test_a_dry_run_refuses_what_the_live_call_refuses_without_reading(entry: Json) -> None:
    data = _update(widgets=[entry])

    live = await _refusal("dashboard.update", data)
    dry = await _dry_refusal(data)

    assert dry["code"] == live["code"], (dry, live)


@pytest.mark.anyio
async def test_a_new_widget_with_no_type_is_told_the_five_types() -> None:
    issue = await _refusal("dashboard.create", _create(widgets=[{"title": "t"}]))

    message = str(issue["message"])
    assert issue["code"] == "widget_type_missing"
    assert all(widget_type in message for widget_type in BUILT_IN_TYPES)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("operation", "data"),
    [
        (
            "dashboard.create",
            _create(widgets=[{"type": "project_metrics", "title": "t", "config": "x"}]),
        ),
        ("dashboard.update", _update(widgets=[{"id": "w2", "config": "x"}])),
    ],
    ids=["new widget", "edit"],
)
async def test_a_config_that_is_not_an_object_is_refused_by_name_with_what_was_sent(
    operation: str, data: Json
) -> None:
    issue = await _refusal(operation, data)

    assert issue["code"] == "config_value_invalid"
    assert '"x"' in str(issue["message"])
    assert "config" in str(issue["message"])


@pytest.mark.anyio
async def test_a_size_refusal_repeats_the_size_as_json() -> None:
    issue = await _refusal(
        "dashboard.update", _update(widgets=[{"id": "w1", "size": {"w": 7, "h": 4}}])
    )

    assert '{"w": 7, "h": 4}' in str(issue["message"])


@pytest.mark.parametrize(
    "entry",
    [
        {"id": "w1", "size": {"w": 7, "h": "a" * 50_000}},
        {"id": "w1", "size": {"w": 7, "h": 4, "note": "a" * 50_000}},
        {"id": "w1", "position": {"x": -1, "y": "a" * 50_000}},
        {"type": "project_metrics", "title": "t", "config": "a" * 50_000},
        {"id": "w2", "config": "a" * 50_000},
    ],
    ids=["size", "size key", "position", "new config", "edited config"],
)
@pytest.mark.anyio
async def test_a_refusal_echoes_at_most_a_short_part_of_what_was_sent(entry: Json) -> None:
    issue = await _refusal("dashboard.update", _update(widgets=[entry]))

    assert len(str(issue["message"])) < 400, issue["message"]


@pytest.mark.parametrize("widget_id", ["w1", "nope"])
@pytest.mark.anyio
async def test_a_type_sent_alone_is_never_told_to_add_another_type(widget_id: str) -> None:
    issue = await _refusal(
        "dashboard.update", _update(widgets=[{"id": widget_id, "type": "text_markdown"}])
    )

    assert issue["code"] == "widget_type_fixed"
    assert "other type" not in str(issue["message"])
    assert "add" not in str(issue["message"]).lower()


@pytest.mark.anyio
async def test_a_widget_type_starting_with_a_vowel_takes_an() -> None:
    issue = await _refusal(
        "dashboard.create",
        _create(widgets=[{"type": "experiments_feedback_scores", "title": "t", "config": "x"}]),
    )

    assert "An experiments_feedback_scores widget" in str(issue["message"])
