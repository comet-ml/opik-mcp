"""The input models of ``dashboard.create`` and ``dashboard.update``, kept apart from the
strictly typed hooks."""

from __future__ import annotations

import json
from typing import Annotated, Final
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.config import JsonDict

from opik_mcp.client.protocols import DashboardKind
from opik_mcp.writes.models import _ProjectMixin, _StrictBase
from opik_mcp.writes.operations.dashboard.layout import size_minimums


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


WidgetTitle = Annotated[str, Field(min_length=1, max_length=200)]
WIDGET_CONTENT_NOT_YET: Final = (
    "Adding widgets and editing a widget's type or config are not available yet: a widget "
    "entry names an existing widget's id and changes its section, size, position, title or "
    "subtitle."
)


def _no_widget_content(value: object) -> object:
    if isinstance(value, dict) and ("id" not in value or {"type", "config"} & set(value)):
        raise ValueError(WIDGET_CONTENT_NOT_YET)
    return value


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

    @model_validator(mode="before")
    @classmethod
    def _no_content(cls, value: object) -> object:
        return _no_widget_content(value)

    @model_validator(mode="after")
    def _changes_something(self) -> WidgetChange:
        values = (self.section, self.size, self.position, self.title, self.subtitle)
        if all(value is None for value in values):
            raise ValueError(
                "widget_change_empty: name what to change for this widget: section, size, "
                "position, title or subtitle."
            )
        return self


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

    @model_validator(mode="before")
    @classmethod
    def _no_widgets(cls, value: object) -> object:
        if isinstance(value, dict) and "widgets" in value:
            raise ValueError(WIDGET_CONTENT_NOT_YET)
        return value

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
    widgets: list[WidgetChange] | None = Field(
        default=None, max_length=200, description="Existing widgets to change, by id."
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
