"""Dashboard reads at the client: each kind's path, the list params, and the
typed error a refusal becomes."""

from __future__ import annotations

import httpx
import pytest
import respx

from opik_mcp.client.errors import OpikAuthError, OpikNotFoundError
from opik_mcp.client.opik import OpikClient
from opik_mcp.client.protocols import DashboardKind

OPIK_BASE = "https://opik.test"
DASHBOARD_ID = "55555555-5555-4555-8555-555555555555"
PROJECT_ID = "22222222-2222-4222-8222-222222222222"
KIND_PATHS: list[tuple[DashboardKind, str]] = [
    ("workspace", "/v1/private/dashboards"),
    ("project", "/v1/private/insights-views"),
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _client() -> OpikClient:
    return OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws")


@pytest.mark.parametrize(("kind", "path"), KIND_PATHS)
@pytest.mark.anyio
async def test_a_get_reads_the_dashboard_from_its_kinds_path(
    kind: DashboardKind, path: str
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        route = mock.get(f"{path}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json={"id": DASHBOARD_ID, "config": {"version": 4}})
        )
        record = await _client().get_dashboard(DASHBOARD_ID, kind=kind)

    assert route.called
    assert record["config"] == {"version": 4}


@pytest.mark.parametrize(("kind", "path"), KIND_PATHS)
@pytest.mark.anyio
async def test_a_list_sends_page_size_name_and_project_only_when_given(
    kind: DashboardKind, path: str
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        route = mock.get(path).mock(
            return_value=httpx.Response(200, json={"content": [], "total": 0})
        )
        await _client().list_dashboards(kind=kind, page=2, size=5)
        await _client().list_dashboards(kind=kind, name="cost", project_id=PROJECT_ID)

    first, second = (dict(call.request.url.params) for call in route.calls)
    assert first == {"page": "2", "size": "5"}
    assert second == {"page": "1", "size": "10", "name": "cost", "project_id": PROJECT_ID}


@pytest.mark.anyio
async def test_a_missing_dashboard_is_a_not_found_error() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/insights-views/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(404, json={"errors": ["Dashboard not found"]})
        )
        with pytest.raises(OpikNotFoundError):
            await _client().get_dashboard(DASHBOARD_ID, kind="project")


@pytest.mark.anyio
async def test_a_refused_key_is_an_auth_error() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get("/v1/private/dashboards").mock(return_value=httpx.Response(401))
        with pytest.raises(OpikAuthError):
            await _client().list_dashboards(kind="workspace")
