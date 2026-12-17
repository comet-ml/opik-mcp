from __future__ import annotations

from collections.abc import Mapping
from typing import Final, cast

from opik_mcp.client.protocols import (
    DashboardClient,
    DashboardKind,
    OpikListClient,
    OpikReadClient,
)
from opik_mcp.read_list.entities.dashboard.structure import counts_of
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.handler import FETCH_ARGS
from opik_mcp.read_list.paging import name_candidates, page_items
from opik_mcp.read_list.project_scope import require_project_id

ECHO_LIMIT: Final = 64


def dashboard_row(record: Mapping[str, object], kind: DashboardKind) -> dict[str, object]:
    sections, widgets = counts_of(record.get("config"))
    return {
        "id": record.get("id"),
        "name": record.get("name"),
        "description": record.get("description"),
        "kind": kind,
        "project_id": record.get("project_id"),
        "section_count": sections,
        "widget_count": widgets,
        "last_updated_at": record.get("last_updated_at"),
    }


async def list_page(client: OpikListClient, **kw: object) -> dict[str, object]:
    page, size, name = kw.get("page"), kw.get("size"), kw.get("name")
    given_id, given_name = kw.get("project_id"), kw.get("project_name")
    project_id: str | None = None
    if given_id is not None or given_name is not None:
        project_id = await require_project_id(
            client,
            project_id=given_id if isinstance(given_id, str) else None,
            project_name=given_name if isinstance(given_name, str) else None,
            caller="list('dashboard')",
        )
    kind: DashboardKind = "workspace" if project_id is None else "project"
    body = await cast(DashboardClient, client).list_dashboards(
        kind=kind,
        page=page if isinstance(page, int) else 1,
        size=size if isinstance(size, int) else 10,
        name=name if isinstance(name, str) and name else None,
        project_id=project_id,
    )
    return {**body, "content": [dashboard_row(record, kind) for record in page_items(body)]}


async def _only_project(client: OpikReadClient) -> tuple[str, str | None] | None:
    """The workspace's one project, as its id and name, or None."""
    page = await cast(OpikListClient, client).list_projects(size=2)
    rows = page_items(page)
    if page.get("total") != 1 or len(rows) != 1:
        return None
    only, name = rows[0].get("id"), rows[0].get("name")
    if not isinstance(only, str):
        return None
    return only, name if isinstance(name, str) else None


def _matches(
    body: Mapping[str, object], *, kind: DashboardKind, project: tuple[str, str] | None = None
) -> list[dict[str, object]]:
    """A name search's candidates, each carrying its row and kind, and its project's stored name
    only when the row belongs to the project searched."""
    rows = {row.get("id"): row for row in page_items(dict(body))}
    found: list[dict[str, object]] = []
    for candidate in name_candidates(dict(body)):
        row = rows[candidate["id"]]
        fetch_args: dict[str, object] = {"record": row, "kind": kind}
        if project is not None and row.get("project_id") == project[0]:
            fetch_args["project_name"] = project[1]
        found.append({**candidate, FETCH_ARGS: fetch_args})
    return found


async def search_by_name(
    client: OpikReadClient,
    name: str,
    *,
    project_id: str | None = None,
    project_name: str | None = None,
) -> list[dict[str, object]]:
    """A name among the workspace's dashboards, or the named project's, or the one project's
    when the workspace has one; never every project."""
    dashboards = cast(DashboardClient, client)
    echoed = name[:ECHO_LIMIT]
    if project_id is None and project_name is None:
        body = await dashboards.list_dashboards(kind="workspace", name=name, size=5)
        candidates = _matches(body, kind="workspace")
        if candidates:
            return candidates
        one = await _only_project(client)
        if one is None:
            raise EntityArgValidationError(
                f"No workspace dashboard is named {echoed!r}. A project dashboard is found by "
                f"passing its project: read('dashboard', {echoed!r}, project_name='<project>')."
            )
        only, only_name = one
        body = await dashboards.list_dashboards(kind="project", name=name, size=5, project_id=only)
        candidates = _matches(
            body, kind="project", project=(only, only_name) if only_name is not None else None
        )
        if not candidates:
            raise EntityArgValidationError(
                f"No dashboard is named {echoed!r}: neither the workspace's dashboards nor "
                f"those of its one project have it. list('dashboard', project_id={only!r}) "
                "shows that project's dashboards."
            )
        return candidates
    scoped = await require_project_id(
        cast(OpikListClient, client),
        project_id=project_id,
        project_name=project_name,
        caller="read('dashboard')",
    )
    body = await dashboards.list_dashboards(kind="project", name=name, size=5, project_id=scoped)
    # The caller's project_name is their text, not the stored name; the fetch looks
    # the name up from the row's own project.
    candidates = _matches(body, kind="project")
    if not candidates:
        given = f"project_id={project_id!r}" if project_id else f"project_name={project_name!r}"
        raise EntityArgValidationError(
            f"No dashboard of this project is named {echoed!r}. "
            f"list('dashboard', {given}) shows its dashboards."
        )
    return candidates


__all__ = ["ECHO_LIMIT", "dashboard_row", "list_page", "search_by_name"]
