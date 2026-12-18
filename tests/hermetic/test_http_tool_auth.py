"""Every tool on the HTTP transport needs a key opik-backend accepts.

Three tools never call the backend (``send_feedback``, ``read_skill``,
``schema``), so the backend refusing the key on a data call is not enough:
the server has to refuse it before any tool runs. Each case is a raw request,
because the SDK's client turns a 401 into an exception and hides the status.
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest

from opik_mcp.skills_catalog import skill_names
from tests.hermetic.servers import (
    API_KEY,
    HttpServer,
    http_session,
    result_text,
    stub_with_http_server,
)
from tests.hermetic.stub_backend import PROJECT_NAME, StubBackend

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

AUTH_CHECK = "/v1/private/auth/workspace"
REFUSED_KEY = "refused-api-key"

TOOL_ARGS: dict[str, dict[str, object]] = {
    "read": {"entity_type": "project", "id": PROJECT_NAME},
    "list": {"entity_type": "project"},
    "write": {"operation": "dataset.create", "data": {"name": "refund-cases"}},
    "schema": {"operation": "dataset.create"},
    "read_skill": {"skill_name": skill_names()[0]},
    "send_feedback": {
        "category": "other",
        "impact": "minor",
        "description": "The list answer was clear.",
    },
}

BAD_HEADERS = {
    "no header": {},
    "not a bearer": {"Authorization": "Basic dXNlcjpwYXNz"},
    "scheme only": {"Authorization": "Bearer"},
    "refused key": {"Authorization": f"Bearer {REFUSED_KEY}"},
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module")
def module_server(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[tuple[StubBackend, HttpServer]]:
    # Analytics on, posting to the stub, so send_feedback is served.
    with stub_with_http_server(
        OPIK_MCP_ANALYTICS_ENABLED="true",
        OPIK_MCP_ANALYTICS_URL="http://127.0.0.1:0/unused",
        HOME=str(tmp_path_factory.mktemp("home")),
    ) as running:
        yield running


@pytest.fixture
def backend(module_server: tuple[StubBackend, HttpServer]) -> StubBackend:
    stub, _ = module_server
    stub.reset()
    stub.dead_bearers.add(REFUSED_KEY)
    return stub


async def _post(
    server: HttpServer, method: str, params: dict[str, object], headers: dict[str, str]
) -> httpx.Response:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    async with httpx.AsyncClient(timeout=30) as client:
        return await client.post(
            server.mcp_url,
            json=body,
            headers={"Accept": "application/json, text/event-stream", **headers},
        )


REQUESTS: list[tuple[str, dict[str, object]]] = [("tools/list", {})] + [
    ("tools/call", {"name": tool, "arguments": args}) for tool, args in TOOL_ARGS.items()
]


@pytest.mark.parametrize("case", list(BAD_HEADERS))
@pytest.mark.parametrize(("method", "params"), REQUESTS, ids=["tools/list", *TOOL_ARGS])
async def test_a_missing_or_refused_key_gets_401_and_runs_nothing(
    module_server: tuple[StubBackend, HttpServer],
    backend: StubBackend,
    method: str,
    params: dict[str, object],
    case: str,
) -> None:
    response = await _post(module_server[1], method, params, BAD_HEADERS[case])

    assert response.status_code == 401, response.text
    reached = [r.path for r in backend.requests if r.path != AUTH_CHECK]
    assert reached == [], f"{case}: {method} reached {reached}"


@pytest.mark.parametrize("tool", list(TOOL_ARGS))
async def test_an_accepted_key_lists_and_runs_every_tool(
    module_server: tuple[StubBackend, HttpServer], backend: StubBackend, tool: str
) -> None:
    # A key per tool: the server caches an accepted key, and the check must be seen.
    async with http_session(module_server[1], bearer=f"{API_KEY}-{tool}") as session:
        listed = [t.name for t in (await session.list_tools()).tools]
        result = await session.call_tool(tool, TOOL_ARGS[tool])

    assert tool in listed
    assert not result.isError, result_text(result)
    assert backend.called(AUTH_CHECK)
