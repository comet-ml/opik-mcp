"""Workspace dashboards, and project dashboards, which the backend calls insights views; an id
answers only on its own kind's path."""

from __future__ import annotations

from typing import Final

from opik_mcp.client.base import OpikClientBase, _drop_none, uuid_segment
from opik_mcp.client.protocols import DashboardKind

DASHBOARD_PATHS: Final[dict[DashboardKind, str]] = {
    "workspace": "/v1/private/dashboards",
    "project": "/v1/private/insights-views",
}
_NOUNS: Final[dict[DashboardKind, str]] = {
    "workspace": "dashboard",
    "project": "project dashboard",
}


class DashboardEndpoints(OpikClientBase):
    async def get_dashboard(self, dashboard_id: str, *, kind: DashboardKind) -> dict[str, object]:
        return await self._get_json(
            f"{DASHBOARD_PATHS[kind]}/{uuid_segment(dashboard_id, what=_NOUNS[kind])}",
            params=None,
            entity_hint=f"{_NOUNS[kind]} {dashboard_id!r}",
        )

    async def list_dashboards(
        self,
        *,
        kind: DashboardKind,
        page: int = 1,
        size: int = 10,
        name: str | None = None,
        project_id: str | None = None,
    ) -> dict[str, object]:
        """A page of one kind, each row with its whole ``config``; ``name`` is a case-
        insensitive substring."""
        params: dict[str, object] = {"page": page, "size": size}
        params.update(_drop_none({"name": name, "project_id": project_id}))
        return await self._get_json(
            DASHBOARD_PATHS[kind],
            params=params,
            entity_hint=f"{_NOUNS[kind]}s",
        )


__all__ = ["DASHBOARD_PATHS", "DashboardEndpoints"]
