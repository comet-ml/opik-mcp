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


#: One search page: names are short and share prefixes, and the backend lists the newest
#: first, so a smaller page can miss the exact name behind newer ones that contain it.
_SEARCH_SIZE: Final = 100
_SHOWN: Final = 10


def _where(row: Mapping[str, object], kind: DashboardKind) -> str:
    if kind == "workspace":
        return "workspace"
    project_id = row.get("project_id")
    return f"project {project_id}" if project_id else "no project (listed under every project)"


def _candidates(
    body: Mapping[str, object], kind: DashboardKind, *, every_place: bool
) -> list[dict[str, object]]:
    """A search page's candidates, each carrying its row and kind; ``where`` says the place
    when the search covered more than one, and for a project dashboard that names none."""
    rows = {row.get("id"): row for row in page_items(dict(body))}
    found: list[dict[str, object]] = []
    for candidate in name_candidates(dict(body)):
        row = rows[candidate["id"]]
        shown: dict[str, object] = {**candidate}
        if every_place or (kind == "project" and not row.get("project_id")):
            shown["where"] = _where(row, kind)
        found.append({**shown, FETCH_ARGS: {"record": row, "kind": kind}})
    return found


def _total(body: Mapping[str, object]) -> int:
    total = body.get("total")
    return total if isinstance(total, int) else len(page_items(dict(body)))


def _pick(
    found: list[dict[str, object]], name: str, *, total: int, echoed: str
) -> list[dict[str, object]]:
    """The names that match exactly, ignoring case, wherever they sit on the page, or every
    match when none does; a page that holds fewer than all matches says how many there are."""
    exact = [c for c in found if str(c["name"]).casefold() == name.casefold()]
    chosen = exact or found
    if len(chosen) <= 1 or exact or total <= len(found):
        return chosen
    lines = [
        f"  - id={c['id']}, name={c['name']!r}"
        + (f", where={c['where']!r}" if "where" in c else "")
        for c in chosen[:_SHOWN]
    ]
    raise EntityArgValidationError(
        "\n".join(
            [
                f"{total} match {echoed!r} and none is named exactly that; the newest "
                f"{len(lines)}:",
                *lines,
                "Pass the full name, or project_name=… to search one project, and read() "
                "the one meant by its id.",
            ]
        )
    )


async def search_by_name(
    client: OpikReadClient,
    name: str,
    *,
    project_id: str | None = None,
    project_name: str | None = None,
) -> list[dict[str, object]]:
    """A name among the workspace's dashboards and every project's, or among the named
    project's: an exact name wins wherever it is; the same exact name in two places comes
    back as both."""
    dashboards = cast(DashboardClient, client)
    echoed = name[:ECHO_LIMIT]
    if project_id is None and project_name is None:
        workspace = await dashboards.list_dashboards(kind="workspace", name=name, size=_SEARCH_SIZE)
        projects = await dashboards.list_dashboards(kind="project", name=name, size=_SEARCH_SIZE)
        found = [
            *_candidates(workspace, "workspace", every_place=True),
            *_candidates(projects, "project", every_place=True),
        ]
        if not found:
            raise EntityArgValidationError(
                f"No dashboard is named {echoed!r}, in the workspace or in any project. "
                "list('dashboard', name='<part of the name>') searches the workspace's, "
                "with project_name=… a project's."
            )
        return _pick(found, name, total=_total(workspace) + _total(projects), echoed=echoed)
    scoped = await require_project_id(
        cast(OpikListClient, client),
        project_id=project_id,
        project_name=project_name,
        caller="read('dashboard')",
    )
    body = await dashboards.list_dashboards(
        kind="project", name=name, size=_SEARCH_SIZE, project_id=scoped
    )
    # The caller's project_name is their text, not the stored name; the fetch looks
    # the name up from the row's own project.
    found = _candidates(body, "project", every_place=False)
    if not found:
        given = f"project_id={project_id!r}" if project_id else f"project_name={project_name!r}"
        raise EntityArgValidationError(
            f"No dashboard of this project is named {echoed!r}. "
            f"list('dashboard', {given}) shows its dashboards."
        )
    return _pick(found, name, total=_total(body), echoed=echoed)


__all__ = ["ECHO_LIMIT", "dashboard_row", "list_page", "search_by_name"]
