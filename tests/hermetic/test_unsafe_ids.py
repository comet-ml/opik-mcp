"""An id from a tool argument never changes which backend URL a call reaches.

Each tool that puts a caller's id into a URL path (read, list, write) is driven
with the shapes that could move it: traversal, encoded traversal, an absolute
URL and a ``file://`` URL. The stub records every request, so the assertion is
on what crossed the socket, not on the refusal text.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.hermetic.servers import (
    API_KEY,
    HttpServer,
    http_session,
    result_text,
    stub_with_http_server,
)
from tests.hermetic.stub_backend import StubBackend
from tests.hermetic.stub_records import PROMPT_ID, TRACE_ID

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

UNSAFE_IDS = [
    "../../etc/passwd",
    "%2e%2e%2f%2e%2e%2fetc%2fpasswd",
    "file:///etc/passwd",
    "http://169.254.169.254/latest/meta-data",
]


def _read_trace(trace_id: str) -> tuple[str, dict[str, object]]:
    return "read", {"entity_type": "trace", "id": trace_id}


def _list_prompt_versions(prompt_id: str) -> tuple[str, dict[str, object]]:
    return "list", {"entity_type": "prompt_version", "prompt_id": prompt_id}


def _comment_on_trace(trace_id: str) -> tuple[str, dict[str, object]]:
    data = {"target": "trace", "target_id": trace_id, "text": "checked"}
    return "write", {"operation": "comment.create", "data": data}


CALLS = {
    "read": (_read_trace, TRACE_ID),
    "list": (_list_prompt_versions, PROMPT_ID),
    "write": (_comment_on_trace, TRACE_ID),
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module")
def module_server() -> Iterator[tuple[StubBackend, HttpServer]]:
    with stub_with_http_server() as running:
        yield running


@pytest.fixture
def backend(module_server: tuple[StubBackend, HttpServer]) -> StubBackend:
    stub, _ = module_server
    stub.reset()
    return stub


@pytest.mark.parametrize("unsafe_id", UNSAFE_IDS)
@pytest.mark.parametrize("tool", list(CALLS))
async def test_an_unsafe_id_is_refused_before_any_request_carries_it(
    module_server: tuple[StubBackend, HttpServer], backend: StubBackend, tool: str, unsafe_id: str
) -> None:
    build, _valid_id = CALLS[tool]
    async with http_session(module_server[1], bearer=API_KEY) as session:
        result = await session.call_tool(*build(unsafe_id))

    assert result.isError, result_text(result)
    carried = [r.path for r in backend.requests if "passwd" in r.path or "meta-data" in r.path]
    assert carried == [], f"{tool}: {unsafe_id!r} reached the backend as {carried}"


@pytest.mark.parametrize("tool", list(CALLS))
async def test_a_valid_id_still_reaches_its_route(
    module_server: tuple[StubBackend, HttpServer], backend: StubBackend, tool: str
) -> None:
    build, valid_id = CALLS[tool]
    async with http_session(module_server[1], bearer=API_KEY) as session:
        result = await session.call_tool(*build(valid_id))

    assert not result.isError, result_text(result)
    assert any(valid_id in r.path for r in backend.requests), [r.path for r in backend.requests]
