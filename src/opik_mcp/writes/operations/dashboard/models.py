"""The input models of ``dashboard.create`` and ``dashboard.update``, kept apart from the
strictly typed hooks."""

from __future__ import annotations

import json
from typing import Annotated, Final, Literal, get_args
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    GetJsonSchemaHandler,
    ModelWrapValidatorHandler,
    Tag,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.config import JsonDict
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema, ErrorDetails

from opik_mcp.client.protocols import DashboardKind
from opik_mcp.writes.models import _ProjectMixin, _StrictBase
from opik_mcp.writes.operations.dashboard.entry_kind import widget_entry_kind
from opik_mcp.writes.operations.dashboard.layout import BUILT_IN_TYPES, size_minimums


def _untitled(schema: JsonDict, _model: type[BaseModel]) -> None:
    """Drop the titles pydantic derives from class and field names: they repeat the keys."""
    schema.pop("title", None)
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for field_schema in properties.values():
            if isinstance(field_schema, dict):
                field_schema.pop("title", None)


class _Dashboard(_StrictBase):
    model_config = ConfigDict(json_schema_extra=_untitled)


DashboardName = Annotated[str, Field(min_length=1, max_length=120)]
DashboardDescription = Annotated[str | None, Field(default=None, max_length=1000)]
SectionTitle = Annotated[str, Field(min_length=1, max_length=200)]
GridOffset = Annotated[int, Field(ge=0)]


_BOUND_ERRORS = frozenset({"less_than_equal", "greater_than_equal"})


def _off_the_grid(error: ValidationError) -> bool:
    return any(line["type"] in _BOUND_ERRORS for line in error.errors())


_ECHO_LIMIT = 64


def _as_sent(value: object) -> str:
    """The value as the caller sent it, cut short so a refusal stays small."""
    sent = json.dumps(value, default=str)
    return sent if len(sent) <= _ECHO_LIMIT else f"{sent[:_ECHO_LIMIT]}…"


def _a(word: str) -> str:
    return f"an {word}" if word[:1] in "aeiou" else f"a {word}"


def _size_schema(schema: JsonDict, model: type[BaseModel]) -> None:
    _untitled(schema, model)
    schema["description"] = size_minimums()


class Size(_Dashboard):
    model_config = ConfigDict(json_schema_extra=_size_schema)

    w: int = Field(ge=1, le=6, description="Columns, 1-6.")
    h: int = Field(ge=1, le=12, description="Rows, 1-12.")

    @model_validator(mode="wrap")
    @classmethod
    def _on_the_grid(cls, value: object, handler: ModelWrapValidatorHandler[Size]) -> Size:
        try:
            return handler(value)
        except ValidationError as error:
            if not _off_the_grid(error):
                raise
            raise ValueError(
                f"size_out_of_range: w is 1-6 columns and h 1-12 rows; got {_as_sent(value)}."
            ) from None


class Position(_Dashboard):
    x: GridOffset = Field(le=5, description="Column, 0-5.")
    y: GridOffset = Field(description="Row from the section's top.")

    @model_validator(mode="wrap")
    @classmethod
    def _on_the_grid(cls, value: object, handler: ModelWrapValidatorHandler[Position]) -> Position:
        try:
            return handler(value)
        except ValidationError as error:
            if not _off_the_grid(error):
                raise
            raise ValueError(
                f"position_out_of_range: x is a column, 0-5, and y counts from 0; got "
                f"{_as_sent(value)}."
            ) from None


FilterOperator = Literal[
    "=",
    ">",
    ">=",
    "<",
    "<=",
    "contains",
    "not_contains",
    "starts_with",
    "ends_with",
    "is_empty",
    "is_not_empty",
    "in",
]
MetricType = Literal[
    "TRACE_COUNT",
    "DURATION",
    "TOKEN_USAGE",
    "COST",
    "FEEDBACK_SCORES",
    "GUARDRAILS_FAILED_COUNT",
    "THREAD_COUNT",
    "THREAD_COST",
    "THREAD_DURATION",
    "THREAD_FEEDBACK_SCORES",
    "SPAN_COUNT",
    "SPAN_COST",
    "SPAN_DURATION",
    "SPAN_FEEDBACK_SCORES",
    "SPAN_TOKEN_USAGE",
]
BreakdownField = Literal[
    "none",
    "tags",
    "metadata",
    "name",
    "error_info",
    "error_type",
    "model",
    "provider",
    "type",
    "guardrail_name",
]
ExperimentCount = Annotated[int, Field(ge=1, le=100)]
_DUPLICATES_MESSAGE = "config_value_invalid: each pick is named once."


def _distinct(values: list[str] | None) -> list[str] | None:
    if values is not None and len(set(values)) != len(values):
        raise ValueError(_DUPLICATES_MESSAGE)
    return values


Names = Annotated[
    list[Annotated[str, Field(min_length=1)]] | None,
    Field(default=None),
    AfterValidator(_distinct),
]


_AS_READ = "As read; a row sent again is matched to its stored row by content."


def _only_row_keys(value: object, *, row: str, taken: tuple[str, ...]) -> object:
    """A row as read may carry the UI's unsaved ``error``; any other unknown key is named."""
    if not isinstance(value, dict):
        return value
    kept = {key: item for key, item in value.items() if key != "error"}
    unknown: list[object] = sorted(set(kept) - set(taken))
    if unknown:
        raise ValueError(
            f"config_value_invalid: {echoed_names(unknown)} is not taken in a {row} row; a "
            f"{row} row takes {', '.join(taken)}."
        )
    return kept


class FilterSpec(_Dashboard):
    id: str | None = Field(default=None, description=_AS_READ)
    type: str | None = Field(default=None, description=_AS_READ)
    field: str = Field(min_length=1, description="A column of the filtered rows, e.g. name, tags.")
    operator: FilterOperator
    key: str | None = Field(default=None, description="For metadata, feedback_scores, custom.")
    value: str | bool | float | list[str] = Field(
        default="",
        description="Durations in seconds; experiment_ids takes a list of ids with '=' or 'in'.",
    )

    @model_validator(mode="before")
    @classmethod
    def _keys(cls, value: object) -> object:
        return _only_row_keys(
            value, row="filter", taken=("field", "operator", "key", "value", "id", "type")
        )


class GroupSpec(_Dashboard):
    id: str | None = Field(default=None, description=_AS_READ)
    type: str | None = Field(default=None, description=_AS_READ)
    field: Literal["dataset_id", "tags", "metadata"]
    key: str | None = Field(default=None, description="The metadata key, for metadata.")
    direction: Literal["ASC", "DESC", ""] | None = None

    @model_validator(mode="before")
    @classmethod
    def _keys(cls, value: object) -> object:
        return _only_row_keys(value, row="group", taken=("field", "key", "direction", "id", "type"))


class SortSpec(_Dashboard):
    id: str = Field(min_length=1, description="A column id.")
    desc: bool = False

    @model_validator(mode="before")
    @classmethod
    def _keys(cls, value: object) -> object:
        return _only_row_keys(value, row="sort", taken=("id", "desc"))


class Breakdown(_Dashboard):
    field: BreakdownField
    metadataKey: str | None = None
    aggregateTotal: bool | None = None

    @model_validator(mode="after")
    def _metadata_needs_a_key(self) -> Breakdown:
        if self.field == "metadata" and not (self.metadataKey or "").strip():
            raise ValueError("breakdown_key_missing: a metadata breakdown needs metadataKey.")
        return self


class _WidgetConfig(_Dashboard):
    """A widget's config: any refusal in it answers with the code an edit of that config gets."""

    @model_validator(mode="wrap")
    @classmethod
    def _one_code(
        cls, value: object, handler: ModelWrapValidatorHandler[_WidgetConfig]
    ) -> _WidgetConfig:
        try:
            return handler(value)
        except ValidationError as error:
            code, message = _config_refusal(cls, error)
            raise ValueError(f"{code}: {message}") from None


def _config_refusal(model: type[BaseModel], error: ValidationError) -> tuple[str, str]:
    first = error.errors()[0]
    if not first["loc"]:
        widget_type = _type_of(model)
        return (
            "config_value_invalid",
            f"{_a(widget_type).capitalize()} widget's config is an object of its fields; got "
            f"{_as_sent(first['input'])}.",
        )
    code, _, message = capped(problem_lines(model, error))
    return code, message


def _type_of(model: type[BaseModel]) -> str:
    return next((name for name, config in _CONFIG_BY_TYPE.items() if config is model), "")


_PROBLEMS_SHOWN: Final = 5
_PROJECT_KEYS: Final = ("projectId", "projectIds")
#: The tags Pydantic adds to a location for each member of a union it tried.
_UNION_MEMBERS: Final = frozenset({"str", "bool", "int", "float", "list[str]"})


def cut(value: object) -> str:
    """Caller text as a refusal repeats it: at most the echo limit."""
    text = str(value)
    return text if len(text) <= _ECHO_LIMIT else f"{text[:_ECHO_LIMIT]}…"


def echoed_names(names: list[object]) -> str:
    """Names the caller sent, each cut, at most five, as a refusal lists them."""
    shown = ", ".join(repr(cut(name)) for name in names[:_PROBLEMS_SHOWN])
    more = len(names) - _PROBLEMS_SHOWN
    return f"{shown} and {more} more" if more > 0 else shown


def _nested_model(annotation: object) -> type[BaseModel] | None:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for argument in get_args(annotation):
        found = _nested_model(argument)
        if found is not None:
            return found
    return None


def _fields_at(model: type[BaseModel], loc: tuple[int | str, ...]) -> tuple[str, ...]:
    """The fields of the object at ``loc`` in ``model``, or none when it is not a model."""
    current: type[BaseModel] | None = model
    for part in loc:
        if isinstance(part, int) or current is None:
            continue
        field = current.model_fields.get(part)
        current = _nested_model(field.annotation) if field is not None else None
    return tuple(current.model_fields) if current is not None else ()


def _dotted(loc: tuple[int | str, ...]) -> str:
    return "".join(f"[{part}]" if isinstance(part, int) else f".{cut(part)}" for part in loc)[1:]


def _one_problem(model: type[BaseModel], line: ErrorDetails, loc: tuple[int | str, ...]) -> str:
    path = _dotted(loc)
    if line["type"] == "extra_forbidden":
        allowed = _fields_at(model, loc[:-1])
        return f"{path} is not a field here; the fields are: {', '.join(allowed)}."
    if line["type"].startswith("uuid") and loc and loc[0] in _PROJECT_KEYS:
        return (
            f"{path} is a project's id, a UUID, not its name; list('project') shows them; "
            f"got {_as_sent(line['input'])}."
        )
    message = str(line["msg"]).removeprefix("Value error, ")
    _, sep, rest = message.partition(": ")
    return f"{path}: {rest if sep and _rule_code(message) else message.rstrip('.') + '.'}"


def _rule_code(message: str) -> str | None:
    code, sep, _ = message.removeprefix("Value error, ").partition(": ")
    return code if sep and code.replace("_", "").isalnum() and code.islower() else None


def problem_lines(
    model: type[BaseModel], error: ValidationError, prefix: tuple[int | str, ...] = ()
) -> list[tuple[str, str, str]]:
    """Each independent problem of a config as (code, path, sentence): the members of a union
    the value failed are one problem, and the unknown top-level fields are one."""
    found: list[tuple[str, str, str]] = []
    unknown: list[object] = []
    unions: set[tuple[int | str, ...]] = set()
    for line in error.errors():
        loc = (*prefix, *line["loc"])
        if loc and isinstance(loc[-1], str) and loc[-1] in _UNION_MEMBERS:
            if loc[:-1] in unions:
                continue
            unions.add(loc[:-1])
            found.append(
                (
                    "config_value_invalid",
                    _dotted(loc[:-1]),
                    f"{_dotted(loc[:-1])}: not a value it takes; got {_as_sent(line['input'])}.",
                )
            )
            continue
        if line["type"] == "extra_forbidden" and len(loc) == 1:
            unknown.append(loc[0])
            continue
        code = _rule_code(str(line["msg"])) or "config_value_invalid"
        found.append((code, _dotted(loc), _one_problem(model, line, loc)))
    if unknown:
        found.insert(
            0,
            (
                "config_field_unknown",
                cut(unknown[0]),
                f"{_a(_type_of(model) or 'this').capitalize()} widget has no config field "
                f"{echoed_names(unknown)}; its fields are: {', '.join(model.model_fields)}.",
            ),
        )
    return found


def capped(problems: list[tuple[str, str, str]]) -> tuple[str, str, str]:
    """The first problem's code and path, and up to five problems' sentences, so one retry
    can fix them all and the answer stays small."""
    shown = problems[:_PROBLEMS_SHOWN]
    more = len(problems) - len(shown)
    tail = f" And {more} more." if more > 0 else ""
    return shown[0][0], shown[0][1], " ".join(sentence for *_, sentence in shown) + tail


class _ProjectChoice(_WidgetConfig):
    projectId: UUID | None = Field(default=None, description="One project.")
    projectIds: list[UUID] | None = Field(default=None, max_length=100)
    allProjects: bool | None = Field(default=None, description="Every project, as they change.")


class ProjectMetricsConfig(_ProjectChoice):
    metricType: MetricType = "TRACE_COUNT"
    chartType: Literal["line", "bar"] = "line"
    traceFilters: list[FilterSpec] | None = None
    threadFilters: list[FilterSpec] | None = None
    spanFilters: list[FilterSpec] | None = None
    feedbackScores: Names = Field(
        default=None, description="Score names; read('project', …) lists the project's."
    )
    durationMetrics: Annotated[
        list[Literal["p50", "p90", "p99"]] | None, AfterValidator(_distinct)
    ] = None
    usageMetrics: Names = Field(
        default=None, description="Usage keys, e.g. total_tokens; read('project', …) lists them."
    )
    breakdown: Breakdown | None = None


class ProjectStatsCardConfig(_ProjectChoice):
    source: Literal["traces", "spans"] = "traces"
    metric: str = Field(
        default="trace_count",
        min_length=1,
        description=(
            "trace_count, thread_count, span_count, llm_span_count, error_count, "
            "duration.p50/p90/p99, total_estimated_cost, total_estimated_cost_sum, "
            "usage.total_tokens/prompt_tokens/completion_tokens, input, output, metadata, "
            "tags, guardrails_failed_count, feedback_scores.<name> (read('project', …) lists "
            "the names), or SPAN_TOKEN_USAGE. total_estimated_cost, usage.*, tags and "
            "feedback_scores.<name> are averages per trace, or per span with source spans, and "
            "with source traces span_count and llm_span_count are averages per trace; "
            "total_estimated_cost_sum and the other counts are totals. SPAN_TOKEN_USAGE totals "
            "one usageMetric over spans and is the only metric across several projects."
        ),
    )
    usageMetric: str | None = Field(
        default=None, description="With SPAN_TOKEN_USAGE, the usage key, e.g. total_tokens."
    )
    traceFilters: list[FilterSpec] | None = None
    spanFilters: list[FilterSpec] | None = None


class TextMarkdownConfig(_WidgetConfig):
    content: str = Field(min_length=1, max_length=50_000)


class ExperimentsFeedbackScoresConfig(_WidgetConfig):
    filters: list[FilterSpec] | None = None
    groups: list[GroupSpec] | None = Field(default=None, max_length=5)
    chartType: Literal["line", "bar", "radar"] = "bar"
    feedbackScores: Names = None
    maxExperimentsCount: ExperimentCount = 10


def _a_score_column(value: str) -> str:
    # The editor ranks by a score column only (``dynamicScoresColumns``).
    prefix, dot, name = value.partition(".")
    if value and not (dot and prefix in ("feedback_scores", "experiment_scores") and name.strip()):
        raise ValueError(
            "rankingMetric is a score column: feedback_scores.<name> or experiment_scores.<name>."
        )
    return value


RankingMetric = Annotated[str, AfterValidator(_a_score_column)]

#: The leaderboard's fixed columns, from its editor; scores and metadata columns are dynamic.
LEADERBOARD_COLUMNS: Final = (
    "id",
    "dataset_id",
    "tags",
    "created_at",
    "created_by",
    "duration.p50",
    "duration.p90",
    "duration.p99",
    "prompt",
    "trace_count",
    "total_estimated_cost",
    "total_estimated_cost_avg",
    "pass_rate",
)
_DYNAMIC_COLUMNS: Final = ("feedback_scores.", "experiment_scores.", "metadata.")


def _leaderboard_columns(values: list[str]) -> list[str]:
    unknown = [
        value
        for value in values
        if value not in LEADERBOARD_COLUMNS
        and not (value.startswith(_DYNAMIC_COLUMNS) and value.partition(".")[2].strip())
    ]
    if unknown:
        raise ValueError(
            f"{echoed_names(list(unknown))} is not a leaderboard column; the columns are "
            f"{', '.join(LEADERBOARD_COLUMNS)}, feedback_scores.<name>, "
            "experiment_scores.<name> and metadata.<key>."
        )
    return values


class ExperimentLeaderboardConfig(_WidgetConfig):
    filters: list[FilterSpec] | None = None
    selectedColumns: Annotated[list[str], AfterValidator(_leaderboard_columns)] = Field(
        default_factory=lambda: ["dataset_id", "created_at", "duration.p50", "pass_rate"],
        max_length=100,
        description="Fixed columns, feedback_scores.<name>, experiment_scores.<name> or "
        "metadata.<key>; read('project', …) and list('experiment') show the names.",
    )
    enableRanking: bool = False
    rankingMetric: RankingMetric | None = Field(
        default=None, description="feedback_scores.<name> or experiment_scores.<name>."
    )
    rankingDirection: bool | None = Field(default=None, description="True ranks high first.")
    columnsOrder: list[str] | None = None
    scoresColumnsOrder: list[str] | None = None
    metadataColumnsOrder: list[str] | None = None
    # The table's resize stores a width rounded to two decimals.
    columnsWidth: dict[str, int | float] | None = None
    maxRows: ExperimentCount = 10
    sorting: list[SortSpec] | None = None


WidgetTitle = Annotated[str, Field(min_length=1, max_length=200)]


class _NewWidget(_Dashboard):
    title: WidgetTitle
    subtitle: str | None = Field(default=None, max_length=500)
    section: str | None = Field(
        default=None, description="Section id or title; default the first section."
    )
    size: Size | None = Field(default=None, description="Default: the UI's size for the type.")
    position: Position | None = Field(
        default=None,
        description="Default: where the Opik UI adds a widget (lowest, then leftmost).",
    )


class NewProjectMetrics(_NewWidget):
    type: Literal["project_metrics"]
    config: ProjectMetricsConfig = Field(default_factory=ProjectMetricsConfig)


class NewProjectStatsCard(_NewWidget):
    type: Literal["project_stats_card"]
    config: ProjectStatsCardConfig = Field(default_factory=ProjectStatsCardConfig)


class NewTextMarkdown(_NewWidget):
    type: Literal["text_markdown"]
    config: TextMarkdownConfig


class NewExperimentsFeedbackScores(_NewWidget):
    type: Literal["experiments_feedback_scores"]
    config: ExperimentsFeedbackScoresConfig = Field(default_factory=ExperimentsFeedbackScoresConfig)


class NewExperimentLeaderboard(_NewWidget):
    type: Literal["experiment_leaderboard"]
    config: ExperimentLeaderboardConfig = Field(default_factory=ExperimentLeaderboardConfig)


# A custom widget asked for, taken in so that the refusal can say why.
class CustomWidgetRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    type: Literal["view", "ollie_chart"]


_CONFIG_BY_TYPE: dict[str, type[BaseModel]] = {
    "project_metrics": ProjectMetricsConfig,
    "project_stats_card": ProjectStatsCardConfig,
    "text_markdown": TextMarkdownConfig,
    "experiments_feedback_scores": ExperimentsFeedbackScoresConfig,
    "experiment_leaderboard": ExperimentLeaderboardConfig,
}


# What schema() shows for a new built-in widget: one shape, with ``allOf`` naming the config
# each type takes; the per-type models below do the checking.
class BuiltInWidget(_NewWidget):
    type: Literal[
        "project_metrics",
        "project_stats_card",
        "text_markdown",
        "experiments_feedback_scores",
        "experiment_leaderboard",
    ]
    config: dict[str, object] | None = Field(
        default=None, description="The config its type takes (allOf); text_markdown needs one."
    )


class _AsOneShape:
    """Validates as the per-type union and prints as ``BuiltInWidget``."""

    def __get_pydantic_json_schema__(
        self, _core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        built_in = handler(BuiltInWidget.__pydantic_core_schema__)
        handler.resolve_ref_schema(built_in)["allOf"] = [
            {
                "if": {"properties": {"type": {"const": widget_type}}},
                "then": {"properties": {"config": handler(config.__pydantic_core_schema__)}},
            }
            for widget_type, config in _CONFIG_BY_TYPE.items()
        ]
        # A custom widget is taken in only to be refused with the reason, so the schema
        # does not offer it.
        return built_in


def _names_its_type(value: object) -> object:
    if isinstance(value, dict) and "type" not in value:
        raise ValueError(
            "widget_type_missing: a new widget names its type, one of "
            f"{', '.join(BUILT_IN_TYPES)}; an existing widget is named by its id."
        )
    return value


NewWidget = Annotated[
    NewProjectMetrics
    | NewProjectStatsCard
    | NewTextMarkdown
    | NewExperimentsFeedbackScores
    | NewExperimentLeaderboard
    | CustomWidgetRequest,
    Field(discriminator="type"),
    _AsOneShape(),
    BeforeValidator(_names_its_type),
]


class NewSection(_Dashboard):
    title: SectionTitle


class SectionChange(_Dashboard):
    id: str | None = Field(
        default=None,
        description="An existing section's id or unique title: rename it. Without: a new section.",
    )
    title: SectionTitle


class WidgetChange(_Dashboard):
    id: str = Field(min_length=1, description="An existing widget's id.")
    section: str | None = Field(
        default=None,
        description="Move it to this section, by id or title; a new section of this call by title.",
    )
    size: Size | None = None
    position: Position | None = Field(
        default=None,
        description="Exact place; refused when it covers another widget, moved up to where "
        "the grid packs it when below the others.",
    )
    title: WidgetTitle | None = None
    subtitle: str | None = Field(default=None, max_length=500)
    config: dict[str, object] | None = Field(
        default=None,
        description="Only the config fields to change, as for a new widget of its type.",
    )

    @field_validator("config", mode="before")
    @classmethod
    def _an_object(cls, value: object) -> object:
        if value is not None and not isinstance(value, dict):
            raise ValueError(
                "config_value_invalid: a widget's config is an object of the fields to "
                f"change; got {_as_sent(value)}."
            )
        return value

    type: str | None = Field(
        default=None, description="Its stored type, as a read returns it; it cannot change."
    )

    @model_validator(mode="after")
    def _changes_something(self) -> WidgetChange:
        values = (self.section, self.size, self.position, self.title, self.subtitle)
        if all(value is None for value in values) and self.config is None:
            if self.type is not None:
                raise ValueError(
                    "widget_type_fixed: a type sent alone changes nothing, and a widget's type "
                    "cannot change; send section, size, position, title, subtitle or config."
                )
            raise ValueError(
                "widget_change_empty: name what to change for this widget: section, size, "
                "position, title, subtitle or config."
            )
        return self


WidgetEntry = Annotated[
    Annotated[NewWidget, Tag("new")] | Annotated[WidgetChange, Tag("change")],
    Discriminator(widget_entry_kind),
]


class DashboardCreate(_ProjectMixin, _Dashboard):
    name: DashboardName
    description: DashboardDescription
    workspace: bool = Field(
        default=False, description="True for a workspace dashboard, outside any project."
    )
    sections: list[NewSection] | None = Field(
        default=None,
        max_length=50,
        description="Section titles, in order. Default: one section, Overview.",
    )
    widgets: list[NewWidget] | None = Field(default=None, max_length=200)

    @property
    def kind(self) -> DashboardKind:
        return "workspace" if self.workspace else "project"

    @model_validator(mode="after")
    def _distinct_sections(self) -> DashboardCreate:
        titles = [section.title for section in self.sections or []]
        if len(titles) != len(set(titles)):
            raise ValueError(
                "section_exists: two sections share a title; a widget names its section by "
                "title, so give each its own."
            )
        return self

    @model_validator(mode="after")
    def _one_place(self) -> DashboardCreate:
        has_project = self.project_id is not None or self.project_name is not None
        if has_project and self.workspace:
            raise ValueError(
                "place_conflict: a dashboard is a project's or the workspace's; "
                "drop workspace or the project."
            )
        if not has_project and not self.workspace:
            raise ValueError(
                "place_missing: say where it goes: project_name (or project_id) for a "
                "project's dashboard, or workspace=true. Ask the user if it is not clear."
            )
        return self


ONE_CALL_PER_DASHBOARD: Final = (
    "Send every change to one dashboard in one call: two calls on the same dashboard at once "
    "both read it, and the second overwrites the first."
)


def _update_schema(schema: JsonDict, model: type[BaseModel]) -> None:
    _untitled(schema, model)
    schema["description"] = ONE_CALL_PER_DASHBOARD


class DashboardUpdate(_Dashboard):
    model_config = ConfigDict(json_schema_extra=_update_schema)

    id: UUID = Field(description="The dashboard's id, from read('dashboard') or list('dashboard').")
    name: DashboardName | None = None
    description: DashboardDescription
    sections: list[SectionChange] | None = Field(default=None, max_length=50)
    widgets: list[WidgetEntry] | None = Field(
        default=None,
        max_length=200,
        description="With id: change that widget. Without: a new widget of a type.",
    )
    remove_widgets: list[str] | None = Field(
        default=None, max_length=200, description="Widget ids; any widget type."
    )
    remove_sections: list[str] | None = Field(
        default=None, max_length=50, description="Section ids; their widgets go with them."
    )

    @field_validator("id", mode="before")
    @classmethod
    def _an_id(cls, value: object) -> object:
        try:
            UUID(str(value))
        except ValueError:
            raise ValueError(
                "dashboard_id_invalid: id is the dashboard's UUID. For a name, link or "
                "opik:// URI, find it with read('dashboard', <name or link>) first."
            ) from None
        return value

    @model_validator(mode="after")
    def _changes_something(self) -> DashboardUpdate:
        # An empty description is a change (it clears one); an empty list is not.
        lists = (self.sections, self.widgets, self.remove_widgets, self.remove_sections)
        if self.name is None and self.description is None and not any(lists):
            raise ValueError(
                "update_empty: pass at least one of name, description, sections, widgets, "
                "remove_widgets, remove_sections, with something in it."
            )
        return self

    @property
    def touches_config(self) -> bool:
        return bool(self.sections or self.widgets or self.remove_widgets or self.remove_sections)


__all__ = [
    "DashboardCreate",
    "DashboardUpdate",
    "NewSection",
    "Position",
    "SectionChange",
    "Size",
    "WidgetChange",
]
