"""The five built-in widgets' configs as the Opik UI stores them."""

# A filter row's ``type`` is not cosmetic: the widget turns a ``duration`` value from
# seconds into milliseconds and widens a ``date_time`` one to the minute, so each
# field's type comes from the editors' own column tables
# (``ProjectWidgetFiltersSection/constants.ts``, ``ExperimentWidgetDataSection``).

from __future__ import annotations

import copy
import math
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Final, cast, get_args

from pydantic import BaseModel, TypeAdapter, ValidationError

from opik_mcp.client.protocols import DashboardKind
from opik_mcp.writes.operations.dashboard.base import EditRefused, Json
from opik_mcp.writes.operations.dashboard.layout import BUILT_IN_TYPES
from opik_mcp.writes.operations.dashboard.models import (
    ExperimentLeaderboardConfig,
    ExperimentsFeedbackScoresConfig,
    FilterSpec,
    GroupSpec,
    MetricType,
    ProjectMetricsConfig,
    ProjectStatsCardConfig,
    TextMarkdownConfig,
    capped,
    cut,
    echoed_names,
    problem_lines,
)

CONFIG_MODELS: Final[dict[str, type[BaseModel]]] = {
    "project_metrics": ProjectMetricsConfig,
    "project_stats_card": ProjectStatsCardConfig,
    "text_markdown": TextMarkdownConfig,
    "experiments_feedback_scores": ExperimentsFeedbackScoresConfig,
    "experiment_leaderboard": ExperimentLeaderboardConfig,
}
if set(CONFIG_MODELS) != set(BUILT_IN_TYPES):  # pragma: no cover - a definition error
    raise RuntimeError("CONFIG_MODELS and layout.BUILT_IN_TYPES name different widget types")


_TRACE_COLUMNS: Final[dict[str, str]] = {
    "id": "string",
    "name": "string",
    "start_time": "date_time",
    "end_time": "date_time",
    "input": "string",
    "output": "string",
    "duration": "duration",
    "metadata": "dictionary",
    "tags": "list",
    "thread_id": "string",
    "error_info": "errors",
    "error_type": "string",
    "feedback_scores": "feedback_scores_number",
    "custom": "dictionary",
}
_SPAN_COLUMNS: Final[dict[str, str]] = {
    **{k: v for k, v in _TRACE_COLUMNS.items() if k != "thread_id"},
    "type": "category",
}
_THREAD_COLUMNS: Final[dict[str, str]] = {
    "id": "string",
    "first_message": "string",
    "last_message": "string",
    "number_of_messages": "number",
    "created_at": "date_time",
    "last_updated_at": "date_time",
    "duration": "duration",
    "tags": "list",
    "start_time": "date_time",
    "end_time": "date_time",
    "feedback_scores": "feedback_scores_number",
}
EXPERIMENT_IDS: Final = "experiment_ids"
_EXPERIMENT_COLUMNS: Final[dict[str, str]] = {
    EXPERIMENT_IDS: "string",
    "dataset_id": "string",
    "tags": "list",
    "metadata": "dictionary",
}
FILTER_COLUMNS: Final[dict[str, dict[str, dict[str, str]]]] = {
    "project_metrics": {
        "traceFilters": _TRACE_COLUMNS,
        "spanFilters": _SPAN_COLUMNS,
        "threadFilters": _THREAD_COLUMNS,
    },
    "project_stats_card": {"traceFilters": _TRACE_COLUMNS, "spanFilters": _SPAN_COLUMNS},
    "experiments_feedback_scores": {"filters": _EXPERIMENT_COLUMNS},
    "experiment_leaderboard": {"filters": _EXPERIMENT_COLUMNS},
}
"""Each widget type's filter lists and the columns of each, from the editors' tables."""
_KEYED: Final = frozenset({"dictionary", "feedback_scores_number"})
_COMPARE: Final = ("=", ">", ">=", "<", "<=")
_TEXT: Final = ("=", "contains", "not_contains", "starts_with", "ends_with")
#: ``OPERATORS_MAP`` in the UI's constants/filters.ts: the operators each column type offers.
_OPERATORS: Final[dict[str, tuple[str, ...]]] = {
    "string": _TEXT,
    "number": _COMPARE,
    "cost": _COMPARE,
    "duration": _COMPARE,
    "list": ("contains",),
    "date_time": _COMPARE,
    "dictionary": (*_TEXT, ">", "<"),
    "feedback_scores_number": (*_COMPARE, "is_empty", "is_not_empty"),
    "category": ("=",),
    "errors": ("is_empty", "is_not_empty"),
}
_NUMERIC: Final = frozenset({"number", "cost", "duration", "feedback_scores_number"})
#: ``CUSTOM_FILTER_VALIDATION_REGEXP`` in the UI's constants/filters.ts.
_CUSTOM_KEY: Final = re.compile(
    r"^((\$\.)?input|\$?input\[\d+\]|(\$\.)?output|\$?output\[\d+\])(\.[^.]+)*"
    r"""(\.(\[(\d+|"([^"\\]|\\.)*"|'([^'\\]|\\.)*')\])+)?$"""
)
#: The span types the UI's filter offers; guardrail shows only with guardrails on.
_SPAN_TYPES: Final = ("general", "tool", "llm", "guardrail")
_PROJECT_WIDGETS: Final = frozenset({"project_metrics", "project_stats_card"})


@dataclass(frozen=True)
class References:
    projects: tuple[str, ...] = ()
    experiments: tuple[str, ...] = ()

    def without(self, stored: References) -> References:
        """The ones a change adds: a stored reference is not checked again, so a widget
        whose stored filter names a deleted record can still be edited."""
        return References(
            projects=tuple(p for p in self.projects if p not in stored.projects),
            experiments=tuple(e for e in self.experiments if e not in stored.experiments),
        )


def is_built_in(widget_type: object) -> bool:
    return isinstance(widget_type, str) and widget_type in CONFIG_MODELS


def _stored_filter(
    spec: FilterSpec, columns: Mapping[str, str], path: str, *, is_kept: bool = False
) -> Json:
    """A filter row as the UI stores it; a row sent back as stored skips the checks the UI's
    editor makes only on a row being typed, so one saved before them can be sent back."""
    column_type = columns.get(spec.field)
    if column_type is None:
        raise EditRefused(
            f"{path}.field",
            message=f"No filter field {spec.field!r} here; the fields are: {', '.join(columns)}.",
            code="filter_field_unknown",
        )
    if column_type in _KEYED and not spec.key:
        raise EditRefused(
            f"{path}.key", message=f"A {spec.field} filter needs a key.", code="filter_key_missing"
        )
    if spec.field == "custom" and not is_kept and not _CUSTOM_KEY.fullmatch(spec.key or ""):
        raise EditRefused(
            f"{path}.key",
            message="A custom filter's key is a path into the input or output, e.g. "
            "input.message or output[0].text.",
            code="filter_key_invalid",
        )
    if (
        spec.field == "type"
        and columns is _SPAN_COLUMNS
        and not is_kept
        and spec.value not in _SPAN_TYPES
    ):
        raise EditRefused(
            f"{path}.value",
            message=f"A span type filter takes {', '.join(_SPAN_TYPES)}.",
            code="filter_value_invalid",
        )
    value: object = ",".join(spec.value) if isinstance(spec.value, list) else _as_text(spec.value)
    if spec.field == EXPERIMENT_IDS:
        value = ",".join(part.strip() for part in str(value).split(",") if part.strip())
    operator: str = spec.operator
    if spec.field == EXPERIMENT_IDS:
        if operator not in ("=", "in"):
            raise EditRefused(
                f"{path}.operator",
                message="experiment_ids takes '=' (or 'in') with a list of ids.",
                code="filter_operator_invalid",
            )
        operator = "="
    if spec.field == "dataset_id" and operator != "=":
        raise EditRefused(
            f"{path}.operator", message="dataset_id takes '=' only.", code="filter_operator_invalid"
        )
    offered = _OPERATORS.get(column_type)
    if offered is not None and operator not in offered:
        raise EditRefused(
            f"{path}.operator",
            message=f"A {spec.field} filter takes {', '.join(map(repr, offered))}.",
            code="filter_operator_invalid",
        )
    takes_value = operator not in ("is_empty", "is_not_empty")
    if takes_value and column_type in _NUMERIC and not _a_number(value):
        raise EditRefused(
            f"{path}.value",
            message=f"A {spec.field} filter takes a number.",
            code="filter_value_invalid",
        )
    if takes_value and column_type == "date_time" and not _a_time(value):
        raise EditRefused(
            f"{path}.value",
            message=f"A {spec.field} filter takes an ISO 8601 time, e.g. 2026-12-01T00:00:00Z.",
            code="filter_value_invalid",
        )
    if takes_value and (value is None or not str(value).strip()):
        raise EditRefused(
            f"{path}.value", message="This filter needs a value.", code="filter_value_missing"
        )
    return {
        "id": str(uuid.uuid4()),
        "field": spec.field,
        "type": column_type,
        "operator": operator,
        "key": spec.key or "",
        "value": value,
    }


def _a_number(value: object) -> bool:
    try:
        return math.isfinite(float(str(value)))
    except ValueError:
        return False


def _a_time(value: object) -> bool:
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _as_text(value: object) -> object:
    """A filter value as the UI stores it: what was typed, as text."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(int(value)) if float(value).is_integer() else str(value)
    return value


def _stored_group(spec: GroupSpec, path: str) -> Json:
    if spec.field == "metadata" and not (spec.key or "").strip():
        raise EditRefused(
            f"{path}.key",
            message="A metadata group needs a key, e.g. model.",
            code="group_key_missing",
        )
    return {
        "id": str(uuid.uuid4()),
        "field": spec.field,
        **({"direction": spec.direction} if spec.direction else {}),
        "type": _EXPERIMENT_COLUMNS[spec.field],
        "key": spec.key or "",
    }


def _stored_value(
    widget_type: str, *, name: str, value: object, path: str, stored_rows: object = None
) -> object:
    """A validated config field as the UI stores it."""
    columns = FILTER_COLUMNS.get(widget_type, {})
    if name in columns and isinstance(value, list):
        kept = (
            [row for row in stored_rows if isinstance(row, Mapping)]
            if isinstance(stored_rows, list)
            else []
        )
        return [
            _stored_filter(
                spec,
                columns[name],
                f"{path}.{name}[{index}]",
                is_kept=any(
                    _same_row(spec.model_dump(exclude_none=True), stored=row, is_group=False)
                    for row in kept
                ),
            )
            for index, spec in enumerate(value)
            if isinstance(spec, FilterSpec)
        ]
    if name == "groups" and isinstance(value, list):
        return [
            _stored_group(spec, f"{path}.{name}[{index}]")
            for index, spec in enumerate(value)
            if isinstance(spec, GroupSpec)
        ]
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=True)
    if name == "projectIds" and isinstance(value, list):
        # A project named twice is one project, not a choice across several.
        return list(dict.fromkeys(str(item) for item in value))
    if isinstance(value, list):
        return [
            item.model_dump(mode="json", exclude_none=True)
            if isinstance(item, BaseModel)
            else str(item)
            if isinstance(item, uuid.UUID)
            else item
            for item in value
        ]
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


_PROJECT_CHOICE: Final = ("projectId", "projectIds", "allProjects")


def _blank_choice(value: object) -> bool:
    """``allProjects: false``, ``projectIds: []`` or ``projectId: ""``: no choice at all."""
    return value in (None, False, "", [])


def project_choice(
    change: Mapping[str, object], *, stored: Mapping[str, object], path: str
) -> str | None:
    """The one project choice a call makes: a key whose value differs from the stored
    one, a blank one counting only when it is the call's only project key; two real
    choices conflict."""
    differing = [
        name
        for name in _PROJECT_CHOICE
        if name in change and (name not in stored or stored[name] != change[name])
    ]
    real = [name for name in differing if not _blank_choice(change[name])]
    if len(real) > 1:
        raise EditRefused(
            f"{path}.{real[1]}",
            message="Send one of projectId, projectIds and allProjects; each replaces the others.",
            code="project_choice_conflict",
        )
    if real:
        return real[0]
    return differing[0] if differing else None


def _settle_projects(config: Json, chosen: str | None) -> None:
    """The chosen project key replaces the other two, as the widget editors do
    (``handleProjectsChange``, ``handleAllProjectsChange``): the UI reads ``allProjects``,
    then ``projectIds`` even when empty, then ``projectId``."""
    if chosen is None:
        return
    if _blank_choice(config.get(chosen)):
        # A cleared choice (null, [], false or "") is no project at all, whichever key cleared it.
        config.pop("projectId", None)
        config["projectIds"] = []
        config["allProjects"] = False
        return
    if chosen == "projectId":
        project_id = config.pop("projectId", None)
        config["projectIds"] = [project_id] if project_id else []
        config["allProjects"] = False
    elif chosen == "projectIds":
        config.pop("projectId", None)
        config["allProjects"] = False
    else:
        config.pop("projectId", None)
        config["projectIds"] = []


def stored_config(widget_type: str, *, model: BaseModel, path: str) -> Json:
    """A new widget's validated config, as the UI stores it."""
    config: Json = {
        name: _stored_value(widget_type, name=name, value=getattr(model, name), path=path)
        for name in type(model).model_fields
        if getattr(model, name) is not None
    }
    sent = {
        field_name: config[field_name]
        for field_name in model.model_fields_set
        if field_name in config
    }
    _settle_projects(config, project_choice(sent, stored={}, path=path))
    if isinstance(config.get("groups"), list):
        config["groups"] = _with_direction(cast("list[object]", config["groups"]))
    return config


def _with_direction(rows: list[object]) -> list[object]:
    """A group row the call gave no direction gets the empty one the UI's Add writes."""
    return [
        {**row, "direction": row.get("direction") or ""} if isinstance(row, dict) else row
        for row in rows
    ]


def _same_row(sent: Mapping[str, object], *, stored: Mapping[str, object], is_group: bool) -> bool:
    """Whether a sent row is the stored row: its id is only the editor's handle on
    the row, and a value compares in the text form the UI stores it in."""
    if (sent.get("field"), sent.get("key") or "") != (stored.get("field"), stored.get("key") or ""):
        return False
    if is_group:
        return not sent.get("direction") or sent.get("direction") == stored.get("direction")
    return sent.get("operator") == stored.get("operator") and _as_text(
        sent.get("value")
    ) == _as_text(stored.get("value"))


def _kept_or_sent(widget_type: str, *, name: str, rows: object, stored_rows: object) -> object:
    """The stored rows whole when the call sends them back unchanged, in any form;
    otherwise the sent rows."""
    row_lists = {*FILTER_COLUMNS.get(widget_type, {}), "groups"}
    if name not in row_lists or not isinstance(rows, list):
        return rows
    is_group = name == "groups"
    if (
        isinstance(stored_rows, list)
        and len(rows) == len(stored_rows)
        and all(
            isinstance(sent, Mapping)
            and isinstance(stored, Mapping)
            and _same_row(sent, stored=stored, is_group=is_group)
            for sent, stored in zip(rows, stored_rows, strict=True)
        )
    ):
        return stored_rows
    return _with_direction(rows) if is_group else rows


def changed_config_keys(before: Mapping[str, object], *, after: Mapping[str, object]) -> list[str]:
    """The config keys the change adds, removes or sets to another value."""
    return sorted(
        key
        for key in {*before, *after}
        if key not in before or key not in after or before[key] != after[key]
    )


def patched_config(
    widget_type: str, *, stored: Mapping[str, object], change: Mapping[str, object], path: str
) -> Json:
    """``stored`` with the fields of ``change`` replaced, each one checked as a new widget's
    would be; a field the type does not have is refused, one the change leaves out is kept."""
    model = CONFIG_MODELS[widget_type]
    fields = model.model_fields
    problems: list[tuple[str, str, str]] = []
    unknown: list[object] = [name for name in change if name not in fields]
    if unknown:
        problems.append(
            (
                "config_field_unknown",
                cut(unknown[0]),
                f"A {widget_type} widget has no config field {echoed_names(unknown)}; its "
                f"fields are: {', '.join(fields)}.",
            )
        )
    merged: Json = dict(stored)
    values: dict[str, object] = {}
    for name, raw in change.items():
        field = fields.get(name)
        if field is None:
            continue
        try:
            # The field's limits (ge, le, max_length) sit in its metadata, which a
            # bare annotation drops; a create checks them, so an edit must too.
            limited = (
                Annotated[field.annotation, *field.metadata] if field.metadata else field.annotation
            )
            adapter: TypeAdapter[object] = TypeAdapter(limited)
            values[name] = adapter.validate_python(raw)
        except ValidationError as error:
            problems += problem_lines(model, error, prefix=(name,))
    if problems:
        code, where, message = capped(problems)
        raise EditRefused(f"{path}.{where}", message=message, code=code)
    for name, value in values.items():
        if value is None:
            merged.pop(name, None)
        else:
            sent = _stored_value(
                widget_type, name=name, value=value, path=path, stored_rows=stored.get(name)
            )
            merged[name] = _kept_or_sent(
                widget_type, name=name, rows=sent, stored_rows=stored.get(name)
            )
    _settle_projects(merged, project_choice(change, stored=stored, path=path))
    return merged


#: What each chart metric counts, as the metrics editor groups them.
_METRIC_ENTITY: Final[dict[str, str]] = {
    "TRACE_COUNT": "trace",
    "DURATION": "trace",
    "TOKEN_USAGE": "trace",
    "COST": "trace",
    "FEEDBACK_SCORES": "trace",
    "GUARDRAILS_FAILED_COUNT": "trace",
    "THREAD_COUNT": "thread",
    "THREAD_DURATION": "thread",
    "THREAD_COST": "thread",
    "THREAD_FEEDBACK_SCORES": "thread",
    "SPAN_COUNT": "span",
    "SPAN_DURATION": "span",
    "SPAN_COST": "span",
    "SPAN_TOKEN_USAGE": "span",
    "SPAN_FEEDBACK_SCORES": "span",
}
if set(_METRIC_ENTITY) != set(get_args(MetricType)):  # pragma: no cover - a definition error
    raise RuntimeError("_METRIC_ENTITY and models.MetricType name different metrics")
_THREAD_METRICS: Final = tuple(m for m, entity in _METRIC_ENTITY.items() if entity == "thread")
_SPAN_METRICS: Final = tuple(m for m, entity in _METRIC_ENTITY.items() if entity == "span")
_TRACE_METRICS: Final = tuple(m for m, entity in _METRIC_ENTITY.items() if entity == "trace")
_METRIC_FILTERS: Final[dict[str, str]] = {
    **dict.fromkeys(_TRACE_METRICS, "traceFilters"),
    **dict.fromkeys(_THREAD_METRICS, "threadFilters"),
    **dict.fromkeys(_SPAN_METRICS, "spanFilters"),
}
_SPANS_GROUPABLE: Final = tuple(m for m in _SPAN_METRICS)
_TRACE_OR_SPAN: Final = (*_TRACE_METRICS, *_SPANS_GROUPABLE)
#: ``BREAKDOWN_FIELD_COMPATIBILITY`` in the UI's ``ProjectMetricsWidget/breakdown.ts``.
_BREAKDOWNS: Final[dict[str, tuple[str, ...]]] = {
    "none": tuple(_METRIC_FILTERS),
    "tags": tuple(m for m in _METRIC_FILTERS if m != "THREAD_COST"),
    "metadata": _TRACE_OR_SPAN,
    "name": _TRACE_OR_SPAN,
    "error_info": _TRACE_OR_SPAN,
    "error_type": _TRACE_OR_SPAN,
    "model": _SPANS_GROUPABLE,
    "provider": _SPANS_GROUPABLE,
    "type": _SPANS_GROUPABLE,
    "guardrail_name": ("GUARDRAILS_FAILED_COUNT",),
}
#: Which metric types each sub-selection belongs to, as the metrics editor shows them.
_METRIC_OPTIONS: Final[dict[str, tuple[str, ...]]] = {
    "feedbackScores": ("FEEDBACK_SCORES", "THREAD_FEEDBACK_SCORES", "SPAN_FEEDBACK_SCORES"),
    "durationMetrics": ("DURATION", "THREAD_DURATION", "SPAN_DURATION"),
    "usageMetrics": ("TOKEN_USAGE", "SPAN_TOKEN_USAGE"),
}
#: ``ProjectStatsCardWidget/metrics.ts``: the metrics a stats card offers per source.
_SHARED_STATS: Final = (
    "duration.p50",
    "duration.p90",
    "duration.p99",
    "input",
    "output",
    "metadata",
    "tags",
    "total_estimated_cost_sum",
    "usage.completion_tokens",
    "usage.prompt_tokens",
    "usage.total_tokens",
    "error_count",
)
_STATS_BY_SOURCE: Final[dict[str, tuple[str, ...]]] = {
    "traces": (
        "trace_count",
        "thread_count",
        "llm_span_count",
        "span_count",
        "total_estimated_cost",
        "guardrails_failed_count",
        *_SHARED_STATS,
    ),
    "spans": ("span_count", "total_estimated_cost", *_SHARED_STATS),
}
#: ``lib/dashboard/workspaceMetrics.ts``: across several projects only span token usage aggregates.
_ACROSS_PROJECTS_METRIC: Final = "SPAN_TOKEN_USAGE"
_FILTER_LISTS: Final = ("traceFilters", "threadFilters", "spanFilters")


ACROSS: Final = "(across several projects)"
"""A deciding fact, not a key: whether the widget spans projects on a workspace dashboard."""


def _spans(config: Mapping[str, object], kind: DashboardKind) -> bool:
    """Whether a project widget spans projects: only on a workspace dashboard, since a
    project's dashboard pins every widget to its project."""
    return kind == "workspace" and _across_projects(config)


def _across_projects(config: Mapping[str, object]) -> bool:
    project_ids = config.get("projectIds")
    return bool(config.get("allProjects")) or (
        isinstance(project_ids, list) and len(project_ids) >= 2
    )


def _filter_violations(
    config: Mapping[str, object],
    *,
    allowed: str,
    reason: str,
    decided_by: tuple[str, ...],
    ignored_when_kept: bool = False,
) -> list[EditRefused]:
    return [
        EditRefused(
            f"config.{name}",
            message=f"{reason} takes {allowed} only, not {name}; send {name}: [] or leave it out.",
            code="filters_not_for_metric",
            deciding=(name, *decided_by),
            ignored_when_kept=ignored_when_kept,
        )
        for name in _FILTER_LISTS
        if name != allowed and config.get(name)
    ]


def _breakdown_field(config: Mapping[str, object]) -> str | None:
    breakdown = config.get("breakdown")
    field = breakdown.get("field") if isinstance(breakdown, Mapping) else None
    return field if isinstance(field, str) else None


def _project_metrics_violations(config: Mapping[str, object], *, across: bool) -> list[EditRefused]:
    metric = str(config.get("metricType"))
    found: list[EditRefused] = []
    if across and metric != _ACROSS_PROJECTS_METRIC:
        found.append(
            EditRefused(
                "config.metricType",
                message=f"Across several projects a project_metrics widget shows "
                f"{_ACROSS_PROJECTS_METRIC} only; pick one project for the other metrics.",
                code="metric_not_for_projects",
                deciding=("metricType", ACROSS),
            )
        )
    found += _filter_violations(
        config,
        allowed=_METRIC_FILTERS.get(metric, "traceFilters"),
        reason=f"metricType {metric}",
        decided_by=("metricType",),
    )
    found += [
        EditRefused(
            f"config.{option}",
            message=f"{option} goes with metricType {', '.join(metrics)}, not {metric}; send "
            f"{option}: [] or leave it out.",
            code="option_not_for_metric",
            deciding=(option, "metricType"),
        )
        for option, metrics in _METRIC_OPTIONS.items()
        if config.get(option) and metric not in metrics
    ]
    field = _breakdown_field(config)
    if field is not None and metric not in _BREAKDOWNS.get(field, ()):
        valid = [name for name, metrics in _BREAKDOWNS.items() if metric in metrics]
        takers = ", ".join(_BREAKDOWNS.get(field, ()))
        found.append(
            EditRefused(
                "config.breakdown.field",
                message=f"metricType {metric} cannot be broken down by {field}; it takes: "
                f"{', '.join(valid) or 'none'}; send one of those, or breakdown "
                '{"field": "none"}.'
                + (f" A {field} breakdown goes with metricType {takers}." if takers else ""),
                code="breakdown_not_for_metric",
                deciding=("breakdown", "metricType"),
            )
        )
    pick = next((option for option, metrics in _METRIC_OPTIONS.items() if metric in metrics), None)
    picks = config.get(pick) if pick is not None else None
    if (
        field not in (None, "none")
        and pick is not None
        and not (isinstance(picks, list) and len(picks) == 1)
        and not waits_for_a_percentile(config)
    ):
        found.append(
            EditRefused(
                "config.breakdown.field",
                message=f"A {metric} chart breaks down one series only: send exactly one "
                f'{pick} with the breakdown, or breakdown {{"field": "none"}}.',
                code="breakdown_needs_one_pick",
                deciding=("breakdown", "metricType", pick),
            )
        )
    return found


def waits_for_a_percentile(config: Mapping[str, object]) -> bool:
    """A duration chart broken down with no percentile picked, as the UI's own Trace duration
    chart is stored: the chart draws without the breakdown until one percentile is picked."""
    picks = config.get("durationMetrics")
    return (
        config.get("metricType") in _METRIC_OPTIONS["durationMetrics"]
        and _breakdown_field(config) not in (None, "none")
        and not picks
    )


def _stats_card_violations(config: Mapping[str, object], *, across: bool) -> list[EditRefused]:
    metric = str(config.get("metric"))
    found: list[EditRefused] = []
    if across:
        if metric != _ACROSS_PROJECTS_METRIC:
            found.append(
                EditRefused(
                    "config.metric",
                    message=f"Across several projects a stats card shows metric "
                    f"{_ACROSS_PROJECTS_METRIC} with a usageMetric (e.g. total_tokens); pick "
                    "one project for the other metrics.",
                    code="metric_not_for_projects",
                    deciding=("metric", ACROSS),
                )
            )
        if not config.get("usageMetric"):
            found.append(
                EditRefused(
                    "config.usageMetric",
                    message=f"{_ACROSS_PROJECTS_METRIC} needs usageMetric, e.g. total_tokens.",
                    code="usage_metric_missing",
                    deciding=("usageMetric", ACROSS),
                )
            )
        allowed, reason = "spanFilters", "A stats card across several projects"
        decided_by: tuple[str, ...] = (ACROSS,)
    else:
        source = str(config.get("source", "traces"))
        offered = _STATS_BY_SOURCE.get(source, ())
        if metric not in offered and not metric.startswith("feedback_scores."):
            found.append(
                EditRefused(
                    "config.metric",
                    message=(
                        f"{metric} counts across several projects; with one project "
                        if metric == _ACROSS_PROJECTS_METRIC
                        else f"A {source} stats card has no metric {metric!r}; "
                    )
                    + f"a {source} stats card takes: {', '.join(offered)}, or "
                    "feedback_scores.<name>.",
                    code="metric_not_for_source",
                    deciding=("metric", "source", ACROSS),
                )
            )
        allowed = "spanFilters" if source == "spans" else "traceFilters"
        reason = f"A {source} stats card"
        decided_by = ("source", ACROSS)
    # The card queries only its own list, and the editor keeps the other one when
    # the source or the projects change (handleSourceChange).
    found += _filter_violations(
        config, allowed=allowed, reason=reason, decided_by=decided_by, ignored_when_kept=True
    )
    return found


def _picks_runs(config: Mapping[str, object]) -> bool:
    filters = config.get("filters")
    return any(
        isinstance(row, Mapping) and row.get("field") == EXPERIMENT_IDS and row.get("value")
        for row in (filters if isinstance(filters, list) else [])
    )


def fit_to_change(
    widget_type: str,
    config: Json,
    stored: Mapping[str, object],
    sent: frozenset[str],
    *,
    kind: DashboardKind,
) -> list[str]:
    """Reset what the editors reset when the edit changes what the rest depends on
    (``handleMetricTypeChange``, picking runs), except keys the call sent; returns the keys
    reset."""
    reset: list[str] = []
    if (
        widget_type == "experiments_feedback_scores"
        and config.get("filters") != stored.get("filters")
        and "groups" not in sent
        and _picks_runs(config)
        and config.get("groups")
    ):
        config["groups"] = []
        reset.append("groups")
    if _spans(config, kind) and not _spans(stored, kind):
        across = _ACROSS_RESETS.get(widget_type, {})
        metric_key = "metricType" if widget_type == "project_metrics" else "metric"
        if across and config.get(metric_key) != _ACROSS_PROJECTS_METRIC:
            # The editors' resetToWorkspaceMetric and enterMultiProjectMetric.
            for name, value in across.items():
                if name not in sent:
                    config[name] = copy.deepcopy(value)
                    reset.append(name)
            return reset
    if (
        widget_type != "project_metrics"
        or "metricType" not in sent
        or config.get("metricType") == stored.get("metricType")
    ):
        return reset
    metric = config.get("metricType")
    resets: dict[str, object] = {
        "traceFilters": [],
        "threadFilters": [],
        "spanFilters": [],
        "feedbackScores": [],
        "durationMetrics": ["p50"] if metric in _METRIC_OPTIONS["durationMetrics"] else [],
        "usageMetrics": ["total_tokens"] if metric in _METRIC_OPTIONS["usageMetrics"] else [],
        "breakdown": {"field": "none"},
    }
    for name, value in resets.items():
        if name in sent:
            continue
        # An absent or empty key already reads as the empty default; writing one
        # would store a change that shows nothing.
        if _is_empty(value) and _is_empty(config.get(name)):
            continue
        config[name] = value
        reset.append(name)
    return reset


#: What the editors set when a selection starts to span projects with a metric that
#: cannot (``resetToWorkspaceMetric``, which leaves ``usageMetrics`` empty on purpose;
#: ``enterMultiProjectMetric``).
_ACROSS_RESETS: Final[dict[str, dict[str, object]]] = {
    "project_metrics": {
        "metricType": "SPAN_TOKEN_USAGE",
        "traceFilters": [],
        "threadFilters": [],
        "spanFilters": [],
        "feedbackScores": [],
        "durationMetrics": [],
        "usageMetrics": [],
        "breakdown": {"field": "none"},
    },
    "project_stats_card": {
        "metric": "SPAN_TOKEN_USAGE",
        "usageMetric": "total_tokens",
        "traceFilters": [],
        "spanFilters": [],
    },
}


def _is_empty(value: object) -> bool:
    return value in (None, [], {}, {"field": "none"})


def violations(
    widget_type: str, config: Mapping[str, object], *, kind: DashboardKind
) -> list[EditRefused]:
    """Every pairing in ``config`` the UI's editors would not produce, each with the keys that
    decide it."""
    found: list[EditRefused] = []
    # The leaderboard reads a missing enableRanking as true (``enableRanking = true``).
    if widget_type == "experiment_leaderboard" and (
        config.get("enableRanking", True) and not config.get("rankingMetric")
    ):
        found.append(
            EditRefused(
                "config.rankingMetric",
                message="enableRanking needs rankingMetric, e.g. feedback_scores.<name>; or send "
                "enableRanking: false.",
                code="ranking_metric_missing",
                deciding=("enableRanking", "rankingMetric"),
            )
        )
    if widget_type == "experiments_feedback_scores" and (
        _picks_runs(config) and config.get("groups")
    ):
        found.append(
            EditRefused(
                "config.groups",
                message="An experiments chart either picks its runs with experiment_ids or groups "
                "them, not both; send groups: [] or drop the experiment_ids filter.",
                code="groups_with_experiment_ids",
                deciding=("groups", "filters"),
            )
        )
    if widget_type not in _PROJECT_WIDGETS:
        return found
    if kind == "workspace" and not (
        config.get("projectId") or config.get("projectIds") or config.get("allProjects")
    ):
        found.append(
            EditRefused(
                "config",
                message=f"A {widget_type} widget on a workspace dashboard needs a project: "
                + (
                    "projectId, projectIds or allProjects=true."
                    if _ACROSS_PROJECTS_METRIC in (config.get("metricType"), config.get("metric"))
                    else "projectId, or projectIds with one id (several projects, or "
                    f"allProjects, take {_ACROSS_PROJECTS_METRIC} only)."
                ),
                code="project_choice_missing",
                deciding=_PROJECT_CHOICE,
            )
        )
    across = _spans(config, kind)
    if widget_type == "project_metrics":
        return found + _project_metrics_violations(config, across=across)
    return found + _stats_card_violations(config, across=across)


def check_rules(
    widget_type: str,
    config: Mapping[str, object],
    *,
    kind: DashboardKind,
    stored: Mapping[str, object] | None = None,
) -> None:
    """Refuse a new widget's first violation, or the first an edit owns: one the stored config
    had is excused while its deciding keys are unchanged."""
    had = (
        {
            (violation.code, violation.field_path)
            for violation in violations(widget_type, stored, kind=kind)
        }
        if stored is not None
        else set()
    )
    for found in violations(widget_type, config, kind=kind):
        if stored is not None and _excused(found, config=config, stored=stored, had=had, kind=kind):
            continue
        raise found


def _excused(
    found: EditRefused,
    *,
    config: Mapping[str, object],
    stored: Mapping[str, object],
    had: set[tuple[str, str]],
    kind: DashboardKind,
) -> bool:
    """A stats card keeps the other source's filter list while it keeps its value;
    any other violation is excused only as stored, with every deciding key unchanged."""

    def unchanged(key: str) -> bool:
        if key == ACROSS:
            return _spans(config, kind) == _spans(stored, kind)
        return (key in config) == (key in stored) and config.get(key) == stored.get(key)

    if found.ignored_when_kept and unchanged(found.field_path.removeprefix("config.")):
        return True
    return (found.code, found.field_path) in had and all(
        unchanged(deciding_key) for deciding_key in found.deciding
    )


def unused_filter_lists(
    widget_type: object, config: Mapping[str, object], *, kind: DashboardKind
) -> set[str]:
    """A stats card's filter lists it does not query, which the UI keeps and the card ignores."""
    if widget_type != "project_stats_card":
        return set()
    if kind == "workspace" and _across_projects(config):
        used = "spanFilters"
    else:
        used = "spanFilters" if config.get("source") == "spans" else "traceFilters"
    return {name for name in ("traceFilters", "spanFilters") if name != used and config.get(name)}


def references(config: Mapping[str, object]) -> References:
    """The projects and experiments a stored config names, which must exist."""
    projects: list[str] = []
    project_id = config.get("projectId")
    if isinstance(project_id, str) and project_id:
        projects.append(project_id)
    project_ids = config.get("projectIds")
    if isinstance(project_ids, list):
        projects += [
            named_project
            for named_project in project_ids
            if isinstance(named_project, str) and named_project
        ]
    experiments: list[str] = []
    filters = config.get("filters")
    for row in filters if isinstance(filters, list) else []:
        if isinstance(row, dict) and row.get("field") == EXPERIMENT_IDS:
            experiments += [
                named_experiment
                for named_experiment in str(row.get("value", "")).split(",")
                if named_experiment
            ]
    return References(projects=tuple(projects), experiments=tuple(experiments))


__all__ = [
    "CONFIG_MODELS",
    "EXPERIMENT_IDS",
    "FILTER_COLUMNS",
    "References",
    "changed_config_keys",
    "check_rules",
    "fit_to_change",
    "is_built_in",
    "patched_config",
    "project_choice",
    "references",
    "stored_config",
    "unused_filter_lists",
    "violations",
    "waits_for_a_percentile",
]
