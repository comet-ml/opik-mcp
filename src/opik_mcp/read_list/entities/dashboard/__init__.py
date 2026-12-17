"""``dashboard``: a workspace or project dashboard, its sections and placed widgets."""

# The backend keeps the two kinds on two paths and an id answers only on its own
# kind's path, so a read by id tries one and then the other.

from __future__ import annotations

import re
from typing import Final, cast

from opik_mcp.client.errors import OpikNotFoundError
from opik_mcp.client.protocols import (
    DashboardClient,
    DashboardKind,
    OpikListClient,
    OpikReadClient,
)
from opik_mcp.config import Settings
from opik_mcp.read_list.decorations import BLOCK_ERRORS, row_link_line
from opik_mcp.read_list.entities.dashboard.listing import ECHO_LIMIT, list_page, search_by_name
from opik_mcp.read_list.entities.dashboard.structure import (
    CURRENT_CONFIG_VERSION,
    config_age,
    config_version,
    sections_of,
)
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.handler import EntityHandler, PageContext
from opik_mcp.read_list.project_scope import resolved_project
from opik_mcp.read_list.ui_links import link_workspace, opik_ui_base, project_page_url
from opik_mcp.read_list.uri import UriMatch, UriPattern, is_uuid, is_web_link, opik_uri

_KINDS: Final[tuple[DashboardKind, ...]] = ("workspace", "project")


async def get_either(
    client: DashboardClient, dashboard_id: str
) -> tuple[dict[str, object], DashboardKind]:
    for kind in _KINDS:
        try:
            return await client.get_dashboard(dashboard_id, kind=kind), kind
        except OpikNotFoundError:
            continue
    raise OpikNotFoundError(f"dashboard {dashboard_id!r} not found (404).")


async def _project_name(client: OpikReadClient, project_id: object) -> str | None:
    if not isinstance(project_id, str) or not project_id:
        return None
    try:
        name = (await client.get_project(project_id)).get("name")
    except BLOCK_ERRORS:
        return None
    return name if isinstance(name, str) else None


async def fetch(
    client: OpikReadClient,
    entity_id: str,
    *,
    record: dict[str, object] | None = None,
    kind: DashboardKind | None = None,
) -> dict[str, object]:
    """The dashboard by id, on the workspace path then the project path, or from what a name
    search already found."""
    if not is_uuid(entity_id):
        raise EntityArgValidationError(
            f"read('dashboard') takes a dashboard id (a UUID), its opik://dashboards/<id> URI "
            f"or its Opik link; got {entity_id[:ECHO_LIMIT]!r}. Find the id with "
            f"list('dashboard', name='<part of the name>')."
        )
    if record is None or kind is None:
        record, kind = await get_either(cast(DashboardClient, client), entity_id)
    config = record.get("config")
    version = config_version(config)
    answer: dict[str, object] = {
        "id": record.get("id"),
        "name": record.get("name"),
        "description": record.get("description"),
        "kind": kind,
        "project_id": record.get("project_id"),
    }
    project_name = await _project_name(client, record.get("project_id"))
    if project_name is not None:
        answer["project_name"] = project_name
    answer |= {
        "created_at": record.get("created_at"),
        "created_by": record.get("created_by"),
        "last_updated_at": record.get("last_updated_at"),
        "last_updated_by": record.get("last_updated_by"),
        "config_version": version,
        "sections": sections_of(config),
    }
    note = _config_note(config)
    if note is not None:
        answer["configNote"] = note
    return answer


def _config_note(config: object) -> str | None:
    age = config_age(config)
    version = config_version(config)
    if age == "older":
        return (
            f"config version {version}, an older format than {CURRENT_CONFIG_VERSION}: "
            "shown as stored; Opik upgrades it when the dashboard is opened"
        )
    if age == "unknown":
        return f"config version {version!r} is not a format this server knows: shown as stored"
    if age == "not_object":
        return "the stored config is not an object: Opik opens this dashboard empty"
    return None


def _workspace_dashboards_url(settings: Settings) -> str | None:
    base = opik_ui_base(settings)
    workspace = link_workspace(settings)
    if base is None or workspace is None:
        return None
    return f"{base}/{workspace}/dashboards"


def dashboard_links(settings: Settings, data: dict[str, object]) -> dict[str, str]:
    dashboard_id = data.get("id")
    if not isinstance(dashboard_id, str) or not dashboard_id:
        return {}
    if data.get("kind") == "workspace":
        listing = _workspace_dashboards_url(settings)
        return {"url": f"{listing}/{dashboard_id}"} if listing is not None else {}
    project_id = data.get("project_id")
    if not isinstance(project_id, str) or not project_id:
        return {
            "url_absent": (
                "This project dashboard names no project, so Opik lists it under every "
                "project's Dashboards page rather than at one address."
            )
        }
    url = project_page_url(settings, project_id, "dashboards", subpath=dashboard_id)
    return {"url": url} if url is not None else {}


_PROJECT_HINT: Final = (
    "These are workspace dashboards only; project dashboards: list('dashboard', project_name=…)."
)


async def page_link_note(
    _client: OpikListClient, settings: Settings, ctx: PageContext
) -> str | None:
    """The template for a row's page, by the page's kind, never a project a row carries; a
    workspace page, empty or not, also says where project dashboards are."""
    if ctx.is_empty:
        return None if ctx.project_id or ctx.project_name else _PROJECT_HINT
    if ctx.project_id or ctx.project_name:
        project_id = ctx.project_id or resolved_project()
        template = (
            project_page_url(settings, project_id, "dashboards", subpath="{id}")
            if project_id
            else None
        )
    else:
        listing = _workspace_dashboards_url(settings)
        template = f"{listing}/{{id}}" if listing is not None else None
    lines = [] if template is None else [row_link_line(template)]
    if not (ctx.project_id or ctx.project_name):
        lines.append(_PROJECT_HINT)
    return "\n".join(lines) or None


_WEB_DASHBOARD_RE: Final = re.compile(r"/dashboards/([0-9a-fA-F-]{36})(?:[/?#]|$)")


def dashboard_link_id(url: str) -> UriMatch | None:
    if not is_web_link(url):
        return None
    found = _WEB_DASHBOARD_RE.search(url)
    return (found.group(1), None) if found is not None else None


HANDLER = EntityHandler(
    entity_type="dashboard",
    fetch_fn=fetch,
    list_fn=list_page,
    list_extra_fields=(
        "description",
        "kind",
        "project_id",
        "section_count",
        "widget_count",
        "last_updated_at",
    ),
    list_optional_kwargs=("project_id",),
    search_by_name_fn=search_by_name,
    search_takes_project=True,
    is_name_searchable=True,
    uri_patterns=(
        opik_uri("dashboards/{id}"),
        UriPattern(match=dashboard_link_id, is_web_link=True),
    ),
    link_fn=dashboard_links,
    page_note_fn=page_link_note,
    description=(
        "A workspace or project dashboard: its sections, and each widget's type, title, "
        "stored config and layout (x, y, w, h). "
        "A list returns the workspace's dashboards; project_id or project_name lists "
        "that project's. "
        "A read by id takes one to three calls, by name two or three."
    ),
)


__all__ = ["HANDLER", "dashboard_links", "get_either"]
