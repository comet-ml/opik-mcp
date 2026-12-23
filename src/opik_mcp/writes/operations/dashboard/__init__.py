"""Dashboards: create one, and change its name, description, sections and widgets."""

# The backend stores a dashboard's config as one document, checks nothing in it and
# has no per-widget endpoint, so an update reads it, applies the change here and sends
# the whole config back; the last write wins over an open tab's autosave.

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel

from opik_mcp.client.dashboard import DASHBOARD_PATHS
from opik_mcp.client.errors import OpikNotFoundError, OpikValidationError
from opik_mcp.client.opik import OpikClient
from opik_mcp.client.protocols import DashboardKind
from opik_mcp.config import Settings
from opik_mcp.read_list.entities.dashboard import dashboard_links, get_either
from opik_mcp.read_list.entities.dashboard.structure import config_age, config_version
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.paging import page_items
from opik_mcp.read_list.project_scope import resolve_project_id
from opik_mcp.writes.models import example_uuid
from opik_mcp.writes.operations.dashboard import models
from opik_mcp.writes.operations.dashboard.base import Json
from opik_mcp.writes.operations.dashboard.edit import (
    Created,
    EditRefused,
    EditResult,
    Prepared,
    apply_update,
    new_config,
)
from opik_mcp.writes.operations.dashboard.facts import analytics_facts
from opik_mcp.writes.operations.dashboard.models import (
    CustomWidgetRequest,
    DashboardCreate,
    DashboardUpdate,
    Position,
    WidgetChange,
    echoed_names,
)
from opik_mcp.writes.operations.dashboard.wording import CUSTOM_WIDGETS_COMING_SOON
from opik_mcp.writes.wire import BuildContext, WireRequest, refuse

if TYPE_CHECKING:  # pragma: no cover - typing only
    from opik_mcp.writes.registry import WriteOperation

RELOAD_NOTE: Final = (
    "If this dashboard is open in a browser, reload the page before editing it there: "
    "the open page saves its own older copy over this change."
)
UPDATE_PATH_NOTE: Final = (
    "The path shown is a workspace dashboard's; a project's dashboard is saved under its "
    "project's path, which the update learns when it reads the dashboard."
)
UPDATE_CONFIG_NOTE: Final = (
    "The live body also carries the dashboard's whole config with this change applied. "
    "Widget ids, section ids, overlaps, the config fields of existing widgets and the "
    "rules that depend on whether the dashboard is a workspace or project one are checked "
    "when the update is sent; its answer lists what changed, the full settings of each "
    "widget removed by id, and the widgets of a removed section."
)
DEFAULT_SECTION: Final = "Overview"
KINDS: Final[tuple[DashboardKind, ...]] = ("project", "workspace")


DASHBOARD_CREATE_EXAMPLE: Final[dict[str, object]] = {
    "name": "Support quality",
    "description": "Cost and quality of the support bot.",
    "project_name": "support-bot",
    "sections": [{"title": "Overview"}, {"title": "Cost"}],
    "widgets": [
        {"type": "project_stats_card", "title": "Traces", "section": "Overview"},
        {
            "type": "project_metrics",
            "title": "Daily cost",
            "section": "Cost",
            "config": {"metricType": "COST", "chartType": "bar"},
        },
    ],
}

DASHBOARD_UPDATE_EXAMPLE: Final[dict[str, object]] = {
    "id": example_uuid("d001"),
    "name": "Support quality (weekly)",
    "sections": [{"title": "Latency"}],
    "widgets": [
        {"id": "w-cost", "section": "Latency", "config": {"chartType": "line"}},
        {"id": "w-notes", "size": {"w": 4, "h": 4}},
        {
            "type": "project_metrics",
            "title": "p50 latency",
            "section": "Latency",
            "config": {
                "metricType": "DURATION",
                "traceFilters": [{"field": "tags", "operator": "contains", "value": "prod"}],
            },
        },
    ],
    "remove_widgets": ["w-old"],
}


def _summary(
    body: object, *, dashboard_id: object, kind: DashboardKind, project_id: str | None
) -> dict[str, object]:
    """What the answer says about the dashboard in place of the stored record, which
    carries the whole config: its id, kind and project, and only those of its name
    and sections the backend sent back."""
    record = body if isinstance(body, dict) else {}
    summary: dict[str, object] = {"kind": kind}
    found_id = record.get("id") or dashboard_id
    if found_id is not None:
        summary["id"] = str(found_id)
    if project_id is not None:
        summary["project_id"] = project_id
    if isinstance(record.get("name"), str):
        summary["name"] = record["name"]
    config = record.get("config")
    sections = config.get("sections") if isinstance(config, dict) else None
    if isinstance(sections, list):
        summary["sections"] = [
            {"id": section.get("id"), "title": section.get("title")}
            for section in sections
            if isinstance(section, dict)
        ]
    return summary


def _path(kind: DashboardKind, dashboard_id: object = None) -> str:
    """Where a dashboard of this kind lives; the backend keeps the two kinds apart."""
    base = DASHBOARD_PATHS[kind]
    return base if dashboard_id is None else f"{base}/{dashboard_id}"


def _found[T](value: object, kind: type[T]) -> T | None:
    """``value`` as ``kind``: what ``prepare_fn`` found is ``None`` on a dry run."""
    return value if isinstance(value, kind) else None


def _create_item(items: list[BaseModel]) -> DashboardCreate:
    item = _found(items[0], DashboardCreate)
    if item is None:  # pragma: no cover - the registry binds the model
        raise TypeError("dashboard.create got another model")
    return item


def _update_item(items: list[BaseModel]) -> DashboardUpdate:
    item = _found(items[0], DashboardUpdate)
    if item is None:  # pragma: no cover - the registry binds the model
        raise TypeError("dashboard.update got another model")
    return item


# --- dashboard.create ---------------------------------------------------------


def validate_widgets(
    op: WriteOperation, items: list[BaseModel], *, is_batch: bool, example: dict[str, object]
) -> None:
    """A custom widget asked for is refused with the one sentence about it,
    before anything is read or sent."""
    del is_batch, example
    item = items[0]
    widgets = getattr(item, "widgets", None) or []
    for index, widget in enumerate(widgets):
        if isinstance(widget, CustomWidgetRequest):
            raise refuse(
                op, f"widgets[{index}].type", CUSTOM_WIDGETS_COMING_SOON, "custom_widget_content"
            )


def _built(op: WriteOperation, item: DashboardCreate) -> EditResult:
    titles = [section.title for section in item.sections or []] or [DEFAULT_SECTION]
    try:
        return new_config(titles, list(item.widgets or []), kind=item.kind)
    except EditRefused as error:
        raise refuse(op, error.field_path, error.message, error.code) from error


async def _check_references(op: WriteOperation, client: OpikClient, edit: EditResult) -> None:
    """Every project and experiment a new or changed widget adds exists; one that does not is
    refused before the write, since the widget would show nothing. The experiments go in one
    lookup."""
    checked: set[str] = set()
    for path, refs in edit.references:
        for project_id in refs.projects:
            if project_id in checked:
                continue
            checked.add(project_id)
            try:
                await client.get_project(project_id)
            except OpikNotFoundError as error:
                raise refuse(
                    op,
                    path,
                    f"No project {project_id} in this workspace; list('project') shows them.",
                    "project_not_found",
                ) from error
    wanted = {
        experiment_id: path
        for path, refs in reversed(edit.references)
        for experiment_id in refs.experiments
    }
    if not wanted:
        return
    try:
        page = await client.list_experiments(
            experiment_ids=json.dumps(sorted(wanted)), size=len(wanted)
        )
    except OpikValidationError as error:
        path = next(iter(wanted.values()))
        raise refuse(
            op,
            path,
            f"The experiment ids {echoed_names(list(wanted))} are not all ones this workspace "
            "takes; list('experiment') shows them.",
            "experiment_not_found",
        ) from error
    found = {row.get("id") for row in page_items(page)}
    missing = [experiment_id for experiment_id in wanted if experiment_id not in found]
    if missing:
        raise refuse(
            op,
            wanted[missing[0]],
            f"No experiment {', '.join(missing)} in this workspace; list('experiment') shows them.",
            "experiment_not_found",
        )


async def prepare_create(op: WriteOperation, items: list[BaseModel], client: OpikClient) -> Created:
    """The project's id (``None`` for a workspace dashboard) and the config placed and checked;
    a project name is resolved so a misspelled one is refused, not created."""
    item = _create_item(items)
    project: str | None = None
    if item.project_id is not None:
        project = str(item.project_id)
    elif not item.workspace:
        try:
            project = await resolve_project_id(client, str(item.project_name))
        except EntityArgValidationError as error:
            raise refuse(op, "project_name", str(error), "project_scope_missing") from error
    built = _built(op, item)
    await _check_references(op, client, built)
    return Created(project_id=project, built=built)


def build_create(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    item = _create_item(items)
    found = _found(ctx.prepared, Created)
    built = found.built if found is not None else _built(op, item)
    body: dict[str, object] = {"name": item.name, "config": built.config}
    if item.description is not None:
        body["description"] = item.description
    if item.kind == "project":
        project = (found.project_id if found is not None else None) or (
            str(item.project_id) if item.project_id else None
        )
        if project is not None:
            body["project_id"] = project
        else:
            body["project_name"] = item.project_name
    return WireRequest(path=_path(item.kind), body=body)


def decorate_create(
    _op: WriteOperation,
    items: list[BaseModel],
    out: dict[str, object],
    settings: Settings,
    prepared: object,
) -> None:
    item = _create_item(items)
    found = _found(prepared, Created)
    summary = _summary(
        out.get("backend_body"),
        dashboard_id=None,
        kind=item.kind,
        project_id=found.project_id if found is not None else None,
    )
    out["backend_body"] = summary
    out.update(dashboard_links(settings, summary))
    if found is not None:
        out["changed"] = [*found.built.changed, *found.built.notes]


# --- dashboard.update ---------------------------------------------------------


def _editable_config(op: WriteOperation, config: object, *, dashboard_id: str) -> Json:
    """The stored config, when it is one this server changes: Opik's current format."""
    version = config_version(config)
    age = config_age(config)
    if age == "older":
        raise refuse(
            op,
            "id",
            f"This dashboard is stored in an older format (version {version}). Open it "
            f"in Opik once, which upgrades it, then retry; read('dashboard', '{dashboard_id}') "
            "gives its link.",
            "config_outdated",
        )
    if age == "not_object" or not isinstance(config, dict):
        raise refuse(
            op,
            "id",
            "This dashboard's stored config is not an object, so Opik opens it as an empty "
            "dashboard; it is not changed here.",
            "config_unknown",
        )
    if age == "unknown":
        raise refuse(
            op,
            "id",
            f"This dashboard's config (version {version!r}) is a format this server does "
            "not know, so it is not changed here; edit it in Opik.",
            "config_unknown",
        )
    return config


async def prepare_update(
    op: WriteOperation, items: list[BaseModel], client: OpikClient
) -> Prepared:
    """Read the dashboard and apply the update to its config; a change that
    cannot apply is refused here and nothing is sent."""
    item = _update_item(items)
    dashboard_id = str(item.id)
    try:
        record, kind = await get_either(client, dashboard_id)
    except OpikNotFoundError as error:
        raise refuse(
            op,
            "id",
            f"No dashboard {dashboard_id} in this workspace; list('dashboard') lists the "
            "workspace's, list('dashboard', project_name=…) a project's.",
            "dashboard_not_found",
        ) from error
    project_id = record.get("project_id")
    edit = None
    if item.touches_config:
        config = _editable_config(op, record.get("config"), dashboard_id=dashboard_id)
        try:
            edit = apply_update(config, item, kind=kind)
        except EditRefused as error:
            raise refuse(op, error.field_path, error.message, error.code) from error
        if not edit.changed:
            edit = None
        else:
            await _check_references(op, client, edit)
    name = item.name if item.name is not None and item.name != record.get("name") else None
    description = (
        item.description
        if item.description is not None and item.description != (record.get("description") or "")
        else None
    )
    if edit is None and name is None and description is None:
        raise refuse(
            op,
            "id",
            "The dashboard already has these values, so nothing was sent.",
            "update_empty",
        )
    project = project_id if isinstance(project_id, str) else None
    return Prepared(kind=kind, project_id=project, edit=edit, name=name, description=description)


def _check_new_widgets(op: WriteOperation, item: DashboardUpdate) -> None:
    """A dry run reads no dashboard, but a new widget needs none: it is checked as a create
    checks it, on either kind of dashboard, by its config, size and column."""
    for index, entry in enumerate(item.widgets or []):
        if isinstance(entry, WidgetChange | CustomWidgetRequest):
            continue
        # The column range needs no stored widget; the row and overlaps do.
        column = Position(x=entry.position.x, y=0) if entry.position is not None else None
        alone = entry.model_copy(update={"section": None, "position": column})
        refusals: list[EditRefused] = []
        for kind in KINDS:
            try:
                new_config([DEFAULT_SECTION], [alone], kind=kind)
            except EditRefused as error:
                refusals.append(error)
        if len(refusals) == len(KINDS):
            refused = refusals[0]
            path = refused.field_path.replace("widgets[0]", f"widgets[{index}]", 1)
            raise refuse(op, path, refused.message, refused.code)


def build_update(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    item = _update_item(items)
    prepared = _found(ctx.prepared, Prepared)
    if prepared is None:
        _check_new_widgets(op, item)
    # A dry run reads nothing, so it shows what was sent; the live call sends only
    # what differs from the stored dashboard.
    name = prepared.name if prepared is not None else item.name
    description = prepared.description if prepared is not None else item.description
    body: dict[str, object] = {}
    if name is not None:
        body["name"] = name
    if description is not None:
        body["description"] = description
    if prepared is not None and prepared.edit is not None:
        body["config"] = prepared.edit.config
    kind: DashboardKind = prepared.kind if prepared is not None else "workspace"
    return WireRequest(path=_path(kind, item.id), body=body)


def dry_run_note(_op: WriteOperation, items: list[BaseModel], _prepared: object) -> str | None:
    """Said only where the preview differs from the live request."""
    item = items[0]
    if isinstance(item, DashboardUpdate):
        return " ".join([UPDATE_PATH_NOTE, *([UPDATE_CONFIG_NOTE] if item.touches_config else [])])
    if not isinstance(item, DashboardCreate):
        return None
    notes: list[str] = []
    if getattr(item, "project_id", None) is None and getattr(item, "project_name", None):
        notes.append(
            "project_name is resolved to the project's UUID at execution; the live body "
            "will carry that id."
        )
    if item.widgets:
        notes.append("The projects and experiments the widgets name are checked at execution.")
    return " ".join(notes) or None


def decorate_update(
    _op: WriteOperation,
    items: list[BaseModel],
    out: dict[str, object],
    settings: Settings,
    prepared: object,
) -> None:
    item = _update_item(items)
    found = _found(prepared, Prepared)
    if found is None:
        return
    summary = _summary(
        out.get("backend_body"), dashboard_id=item.id, kind=found.kind, project_id=found.project_id
    )
    out["backend_body"] = summary
    out.update(dashboard_links(settings, summary))
    changed: list[str] = []
    if found.name is not None:
        changed.append(f"renamed {found.name!r}")
    if found.description is not None:
        changed.append("description set" if found.description else "description cleared")
    if found.edit is not None:
        changed += [*found.edit.changed, *found.edit.notes]
        if found.edit.removed_widgets:
            out["removed_widgets"] = found.edit.removed_widgets
        if found.edit.removed_sections:
            out["removed_sections"] = found.edit.removed_sections
    out["changed"] = changed
    out["note"] = RELOAD_NOTE


__all__ = [
    "DASHBOARD_CREATE_EXAMPLE",
    "DASHBOARD_UPDATE_EXAMPLE",
    "analytics_facts",
    "build_create",
    "build_update",
    "decorate_create",
    "decorate_update",
    "dry_run_note",
    "models",
    "prepare_create",
    "prepare_update",
    "validate_widgets",
]
