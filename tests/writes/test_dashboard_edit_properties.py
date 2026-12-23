"""Properties of a widget config edit, over all five built-in types, from stored
configs as the UI leaves them (leftovers included) and from widgets built as a
create builds them.

- ``changed`` is empty exactly when the edit leaves the dashboard as stored.
- An accepted edit changes no key that decides a violation of the merged config,
  apart from a stats card's filter list it keeps and does not use.
- An accepted edit never leaves a config a new widget would be refused for, that
  kept list aside.
- Rows sent as read or in the input form give the same outcome.

Seeded; a failure names the seed and the edit.
"""

from __future__ import annotations

import copy
import random
from typing import cast, get_args

import pytest

from opik_mcp.client.protocols import DashboardKind
from opik_mcp.writes.operations.dashboard.edit import EditRefused, apply_update, new_config
from opik_mcp.writes.operations.dashboard.models import (
    BreakdownField,
    DashboardCreate,
    DashboardUpdate,
    MetricType,
)
from opik_mcp.writes.operations.dashboard.widgets import check_rules, unused_filter_lists

Json = dict[str, object]
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
P1 = "0193a300-0000-7000-8000-0000000000a1"
P2 = "0193a300-0000-7000-8000-0000000000a2"


def _row(field: str, value: object = "x", operator: str = "=", row_id: str = "r") -> Json:
    return {
        "id": row_id,
        "field": field,
        "type": "string",
        "operator": operator,
        "key": "",
        "value": value,
    }


def _input(field: str, value: object = "x", operator: str = "=") -> Json:
    return {"field": field, "operator": operator, "value": value}


#: Stored configs as the UI saves them, each with leftovers a new widget would be refused for.
STORED: dict[str, list[Json]] = {
    "project_metrics": [
        {"metricType": "TRACE_COUNT", "chartType": "line"},
        {"metricType": "TRACE_COUNT", "threadFilters": [_row("id")], "durationMetrics": ["p50"]},
        {"metricType": "TRACE_COUNT", "breakdown": {"field": "model", "aggregateTotal": False}},
        {"metricType": "SPAN_COST", "spanFilters": [_row("name")], "traceFilters": [_row("name")]},
    ],
    "project_stats_card": [
        {"source": "traces", "metric": "trace_count"},
        {"source": "traces", "metric": "trace_count", "spanFilters": [_row("name")]},
        {"source": "spans", "metric": "thread_count", "projectId": ""},
    ],
    "text_markdown": [{"content": "hello"}, {}],
    "experiment_leaderboard": [
        {"maxRows": 10, "selectedColumns": ["name"]},
        {"enableRanking": True, "rankingMetric": "", "maxRows": 10},
        {"sorting": [{"id": "created_at", "desc": True}]},
    ],
    "experiments_feedback_scores": [
        {"filters": [], "groups": []},
        {
            "filters": [_row("experiment_ids", "e1")],
            "groups": [{"id": "g", "field": "tags", "type": "list", "direction": "ASC", "key": ""}],
        },
    ],
}

PROJECTS: dict[str, list[object]] = {
    "projectId": [P1, None],
    "projectIds": [[P1], [P1, P2], []],
    "allProjects": [True, False],
}

EDITS: dict[str, dict[str, list[object]]] = {
    "project_metrics": {
        **PROJECTS,
        "metricType": ["TRACE_COUNT", "DURATION", "SPAN_COST", "SPAN_TOKEN_USAGE", "THREAD_COUNT"],
        "chartType": ["line", "bar"],
        "breakdown": [{"field": "none"}, {"field": "tags"}, {"field": "model"}, None],
        "traceFilters": [[_input("name")], []],
        "spanFilters": [[_input("name")], []],
        "durationMetrics": [["p50"], [], None],
        "usageMetrics": [["total_tokens"], []],
    },
    "project_stats_card": {
        **PROJECTS,
        "source": ["traces", "spans"],
        "metric": ["trace_count", "span_count", "SPAN_TOKEN_USAGE", "duration.p50"],
        "usageMetric": ["total_tokens", None],
        "traceFilters": [[_input("name")], []],
        "spanFilters": [[_input("name")], []],
    },
    "text_markdown": {"content": ["hello", "other"]},
    "experiment_leaderboard": {
        "enableRanking": [True, False],
        "rankingMetric": ["feedback_scores.acc", None],
        "rankingDirection": [True, False],
        "maxRows": [10, 20],
        "selectedColumns": [["name"], ["name", "created_at"]],
        "sorting": [[{"id": "created_at", "desc": True}], []],
    },
    "experiments_feedback_scores": {
        "filters": [[_input("experiment_ids", ["e1"])], [_input("dataset_id", "d1")], []],
        "groups": [[{"field": "tags"}], []],
        "chartType": ["bar", "line", "radar"],
    },
}


def _board(widget_type: str, config: Json) -> Json:
    return {
        "version": 4,
        "lastModified": 1,
        "sections": [
            {
                "id": "s",
                "title": "A",
                "widgets": [
                    {"id": "W", "type": widget_type, "title": "W", "config": copy.deepcopy(config)}
                ],
                "layout": [{"i": "W", "x": 0, "y": 0, "w": 2, "h": 4}],
            }
        ],
    }


def _widget(board: Json) -> Json:
    return cast("list[Json]", cast("list[Json]", board["sections"])[0]["widgets"])[0]


def _violations(widget_type: str, config: Json, kind: DashboardKind) -> set[tuple[str, str]]:
    """Every rule a new widget with this config breaks, as (code, key), found by
    removing each offending key in turn."""
    left = dict(config)
    found: set[tuple[str, str]] = set()
    for _ in range(len(left) + 2):
        try:
            check_rules(widget_type, left, kind=kind)
        except EditRefused as broken:
            path = broken.field_path
            key = path.split(".")[1] if path.startswith("config.") else path
            found.add((broken.code, key))
            if broken.code == "project_choice_missing":
                # Satisfy the choice so the search reaches the rules behind it.
                left["projectId"] = P1
            elif key in left:
                left.pop(key)
            else:
                break
        else:
            break
    return found


_CHOICE = {"projectId", "projectIds", "allProjects"}

#: The keys whose values decide each rule, written here from the editors' rules and
#: not taken from the code under test; the offending key itself always decides too.
DECIDING: dict[str, set[str]] = {
    "breakdown_not_for_metric": {"metricType", "breakdown"},
    # A chart's metric decides its filter list; a stats card's other list is the one
    # the card does not use, which it keeps unless the call changes the list itself.
    "filters_not_for_metric": {"metricType"},
    "option_not_for_metric": {"metricType"},
    # Across several projects is decided by the selection's span, not its raw keys:
    # one project for another, or one form of "all" for another, decides nothing.
    "metric_not_for_projects": {"metricType", "metric", "(across)"},
    "metric_not_for_source": {"metric", "source", "(across)"},
    "usage_metric_missing": {"usageMetric", "(across)"},
    "breakdown_needs_one_pick": {
        "breakdown",
        "metricType",
        "feedbackScores",
        "durationMetrics",
        "usageMetrics",
    },
    "ranking_metric_missing": {"enableRanking", "rankingMetric"},
    "groups_with_experiment_ids": {"groups", "filters"},
    "project_choice_missing": set(_CHOICE),
}


def _spans(config: Json, kind: DashboardKind) -> bool:
    """A selection across several projects, written from the widgets' resolveProjectSelection."""
    ids = config.get("projectIds")
    return kind == "workspace" and (
        bool(config.get("allProjects")) or (isinstance(ids, list) and len(ids) > 1)
    )


def _differs(key: str, before: Json, after: Json, kind: DashboardKind = "project") -> bool:
    if key == "(across)":
        return _spans(before, kind) != _spans(after, kind)
    return (key in before) != (key in after) or before.get(key) != after.get(key)


def _card_ignores(widget_type: str, key: str, config: Json, kind: DashboardKind) -> bool:
    """A stats card's filter list it does not query, written from the widget's rules."""
    if widget_type != "project_stats_card" or key not in ("traceFilters", "spanFilters"):
        return False
    ids = config.get("projectIds")
    across = kind == "workspace" and (
        bool(config.get("allProjects")) or (isinstance(ids, list) and len(ids) > 1)
    )
    used = "spanFilters" if across or config.get("source") == "spans" else "traceFilters"
    return key != used


def _cases(seed: int) -> list[tuple[str, Json, Json, DashboardKind]]:
    rng = random.Random(seed)
    cases = []
    for widget_type, stored_configs in STORED.items():
        for stored in stored_configs:
            for _ in range(8):
                options = EDITS[widget_type]
                keys = rng.sample(sorted(options), k=rng.randint(1, min(3, len(options))))
                edit = {key: copy.deepcopy(rng.choice(options[key])) for key in keys}
                kind: DashboardKind = rng.choice(["workspace", "project"])
                cases.append((widget_type, stored, edit, kind))
    return cases


def _apply(
    widget_type: str, stored: Json, edit: Json, kind: DashboardKind
) -> tuple[Json, Json] | None:
    before = _board(widget_type, stored)
    try:
        result = apply_update(
            copy.deepcopy(before),
            DashboardUpdate.model_validate(
                {"id": DASHBOARD_ID, "widgets": [{"id": "W", "config": edit}]}
            ),
            kind=kind,
        )
    except (EditRefused, ValueError):
        return None
    return before, {**result.config, "changed": result.changed}


def _without_time(board: Json) -> Json:
    return {k: v for k, v in board.items() if k not in ("lastModified", "changed")}


@pytest.mark.parametrize("seed", range(10))
def test_changed_is_empty_exactly_when_the_dashboard_is_left_as_stored(seed: int) -> None:
    for widget_type, stored, edit, kind in _cases(seed):
        outcome = _apply(widget_type, stored, edit, kind)
        if outcome is None:
            continue
        before, after = outcome
        unchanged = _without_time(before) == _without_time(after)
        assert (after["changed"] == []) == unchanged, (
            f"seed {seed}: {widget_type} {stored} edited with {edit} on a {kind} dashboard: "
            f"changed {after['changed']}, stored config became {_widget(after)['config']}"
        )


@pytest.mark.parametrize("seed", range(10))
def test_an_accepted_edit_changes_no_key_that_decides_a_violation(seed: int) -> None:
    for widget_type, stored, edit, kind in _cases(seed):
        outcome = _apply(widget_type, stored, edit, kind)
        if outcome is None:
            continue
        _, after = outcome
        merged = cast(Json, _widget(after)["config"])
        for code, key in _violations(widget_type, merged, kind):
            if _card_ignores(widget_type, key, merged, kind) and not _differs(key, stored, merged):
                continue
            changed = sorted(k for k in DECIDING[code] | {key} if _differs(k, stored, merged, kind))
            assert not changed, (
                f"seed {seed}: {widget_type} {stored} edited with {edit} on a {kind} dashboard "
                f"was accepted as {merged}, though it changed {changed}, which decide {code}"
            )


# Starting from widgets built as a create builds them, with rows in either form.

METRICS = list(get_args(MetricType))
BREAKDOWNS = list(get_args(BreakdownField))
CARD_METRICS = ["trace_count", "span_count", "thread_count", "SPAN_TOKEN_USAGE", "duration.p50"]


def _input_row(field: str, value: object = "x", operator: str = "=") -> Json:
    return {"field": field, "operator": operator, "value": value}


def _choices(widget_type: str) -> dict[str, list[object]]:
    projects: dict[str, list[object]] = {
        "projectId": [P1, None],
        "projectIds": [[P1], [P1, P2], []],
        "allProjects": [True, False],
    }
    if widget_type == "project_metrics":
        return {
            **projects,
            "metricType": cast("list[object]", METRICS),
            "breakdown": [{"field": f} for f in BREAKDOWNS if f != "metadata"],
            "traceFilters": [[_input_row("name")], []],
            "spanFilters": [[_input_row("name")], []],
            "threadFilters": [[_input_row("id")], []],
            "durationMetrics": [["p50"], []],
            "usageMetrics": [["total_tokens"], []],
            "feedbackScores": [["acc"], []],
        }
    if widget_type == "project_stats_card":
        return {
            **projects,
            "source": ["traces", "spans"],
            "metric": cast("list[object]", CARD_METRICS),
            "usageMetric": ["total_tokens", None],
            "traceFilters": [[_input_row("name")], []],
            "spanFilters": [[_input_row("name")], []],
        }
    return {
        "filters": [[_input_row("experiment_ids", ["e1"])], [_input_row("dataset_id", "d1")], []],
        "groups": [[{"field": "tags"}], []],
    }


def _valid_board(rng: random.Random, kind: DashboardKind) -> Json | None:
    widget_type = rng.choice(
        ["project_metrics", "project_stats_card", "experiments_feedback_scores"]
    )
    options = _choices(widget_type)
    config: Json = {}
    for key in rng.sample(sorted(options), k=min(3, len(options))):
        config[key] = copy.deepcopy(rng.choice(options[key]))
    if kind == "workspace" and widget_type != "experiments_feedback_scores":
        config.setdefault("projectId", P1)
    config = {k: v for k, v in config.items() if v is not None}
    try:
        create = DashboardCreate.model_validate(
            {
                "name": "d",
                "workspace": kind == "workspace",
                "project_id": None if kind == "workspace" else P1,
                "widgets": [{"type": widget_type, "title": "W", "config": config}],
            }
        )
        made = new_config(["A"], list(create.widgets or []), kind=kind).config
    except (EditRefused, ValueError):
        return None
    if widget_type == "project_stats_card" and rng.random() < 0.5:
        # A leftover the UI keeps: the other source's list, or traces across projects.
        stored = cast(Json, _only_widget(made)["config"])
        other = "traceFilters" if stored.get("source") == "spans" else "spanFilters"
        if kind == "workspace" and (
            stored.get("allProjects") or len(cast(list[object], stored.get("projectIds") or [])) > 1
        ):
            other = "traceFilters"
        stored[other] = [
            {
                "id": "left",
                "field": "name",
                "type": "string",
                "operator": "=",
                "key": "",
                "value": "x",
            }
        ]
    return made


def _only_widget(config: Json) -> Json:
    sections = cast("list[Json]", config["sections"])
    return cast("list[Json]", sections[0]["widgets"])[0]


def _edit(rng: random.Random, widget: Json) -> Json:
    options = _choices(str(widget["type"]))
    keys = rng.sample(sorted(options), k=rng.randint(1, min(3, len(options))))
    return {key: copy.deepcopy(rng.choice(options[key])) for key in keys}


def _apply_config(config: Json, edit: Json, kind: DashboardKind) -> Json | str:
    widget = _only_widget(config)
    try:
        result = apply_update(
            copy.deepcopy(config),
            DashboardUpdate.model_validate(
                {"id": DASHBOARD_ID, "widgets": [{"id": widget["id"], "config": edit}]}
            ),
            kind=kind,
        )
    except EditRefused as refusal:
        return refusal.code
    except ValueError:
        return "invalid"
    return result.config


@pytest.mark.parametrize("seed", range(30))
@pytest.mark.parametrize("kind", ["workspace", "project"])
def test_an_accepted_config_edit_leaves_a_config_every_rule_accepts(
    seed: int, kind: DashboardKind
) -> None:
    rng = random.Random(seed)
    checked = 0
    while checked < 40:
        config = _valid_board(rng, kind)
        if config is None:
            continue
        for step in range(5):
            widget = _only_widget(config)
            edit = _edit(rng, widget)
            outcome = _apply_config(config, edit, kind)
            if isinstance(outcome, str):
                continue
            after = _only_widget(outcome)
            applied = {
                k: v
                for k, v in cast(Json, after["config"]).items()
                if k
                not in unused_filter_lists(after["type"], cast(Json, after["config"]), kind=kind)
            }
            try:
                check_rules(str(after["type"]), applied, kind=kind)
            except EditRefused as broken:
                pytest.fail(
                    f"seed {seed}, step {step}: {widget['config']} edited with {edit} was "
                    f"accepted as {after['config']}, which a new widget would be refused "
                    f"({broken.code})"
                )
            config = outcome
        checked += 1


def _rows_as_input(edit: Json) -> Json:
    return {
        key: [
            {k: v for k, v in row.items() if k not in ("id", "type")}
            if isinstance(row, dict)
            else row
            for row in value
        ]
        if isinstance(value, list) and value and isinstance(value[0], dict)
        else value
        for key, value in edit.items()
    }


def _without_new_ids(outcome: Json | str) -> object:
    if isinstance(outcome, str):
        return outcome
    config = copy.deepcopy(_only_widget(outcome)["config"])
    for value in cast(Json, config).values():
        if isinstance(value, list):
            for row in value:
                if isinstance(row, dict):
                    row.pop("id", None)
    return config


@pytest.mark.parametrize("seed", range(30))
def test_rows_sent_as_read_or_in_input_form_give_the_same_outcome(seed: int) -> None:
    rng = random.Random(seed)
    kind: DashboardKind = rng.choice(["workspace", "project"])
    compared = 0
    while compared < 30:
        config = _valid_board(rng, kind)
        if config is None:
            continue
        widget = _only_widget(config)
        stored = cast(Json, widget["config"])
        rows = {
            k: v for k, v in stored.items() if isinstance(v, list) and v and isinstance(v[0], dict)
        }
        if not rows:
            continue
        edit = {**copy.deepcopy(rows), **_edit(rng, widget)}
        edit.update({k: copy.deepcopy(v) for k, v in rows.items() if k not in edit})
        as_read = _apply_config(config, edit, kind)
        as_input = _apply_config(config, _rows_as_input(edit), kind)
        assert _without_new_ids(as_read) == _without_new_ids(as_input), (
            f"seed {seed}: {stored} edited with {edit} differs by row form: "
            f"{_without_new_ids(as_read)} vs {_without_new_ids(as_input)}"
        )
        compared += 1
