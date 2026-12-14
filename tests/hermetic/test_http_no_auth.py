"""The server packaged with open-source Opik (``OPIK_MCP_AUTH=none``), as a host
meets it: a bare URL, no bearer, reached on whatever address the install has.

The in-process tests in ``tests/server/test_no_auth_mode.py`` drive the
middleware alone. Here the Host check, the transport and the outbound client
run as the Docker image runs them, and the assertions are on what crossed a
socket.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.hermetic.servers import HttpServer, http_session, result_text, stub_with_http_server
from tests.hermetic.stub_backend import PROJECT_NAME, StubBackend

pytestmark = pytest.mark.hermetic

# An address the server cannot know in advance: a LAN IP with the compose port.
USER_FACING_HOST = "10.9.8.7:5173"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module")
def running() -> Iterator[tuple[StubBackend, HttpServer]]:
    with stub_with_http_server(OPIK_MCP_AUTH="none") as pair:
        yield pair


@pytest.mark.anyio
async def test_a_host_with_no_bearer_reads_a_project_and_gets_a_link_it_can_open(
    running: tuple[StubBackend, HttpServer],
) -> None:
    backend, server = running
    backend.reset()
    async with http_session(
        server, bearer=None, workspace=None, extra_headers={"Host": USER_FACING_HOST}
    ) as session:
        result = await session.call_tool("read", {"entity_type": "project", "id": PROJECT_NAME})

    assert not result.isError, result_text(result)
    assert f"http://{USER_FACING_HOST}/default/projects/" in result_text(result), (
        "the project link should use the address the host connected on"
    )
    assert backend.requests, "the read reached no backend"
    for request in backend.requests:
        assert "authorization" not in request.headers, request.path
