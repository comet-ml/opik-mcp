"""A repeated identical read in one session is answered without calling Opik."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from types import SimpleNamespace

import anyio
import httpx
import pytest
import respx
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import TextContent

from opik_mcp import config
from opik_mcp.analytics import EVENT_TOOL_CALLED
from opik_mcp.read_list import list_tool as list_tool_impl
from opik_mcp.server import mcp, repeat_reads
from opik_mcp.server.tools import list as list_tool
from opik_mcp.server.tools import read, write

TRACE = {"entity_type": "trace", "id": "0198f0aa-0000-7000-8000-000000000001"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Backend:
    """Stands in for the run_* calls behind the tools and counts them."""

    def __init__(self) -> None:
        self.reads = 0
        self.lists = 0
        self.writes = 0
        self.read_answer = "[read: trace] {}"

    async def run_read(self, **_kwargs: object) -> str:
        self.reads += 1
        return f"{self.read_answer} #{self.reads}"

    async def run_list(self, **_kwargs: object) -> str:
        self.lists += 1
        return f"id | name #{self.lists}"

    async def run_write(self, **_kwargs: object) -> dict[str, object]:
        self.writes += 1
        return {"ok": True}


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> _Backend:
    fake = _Backend()
    monkeypatch.setattr(read, "run_read", fake.run_read)
    monkeypatch.setattr(list_tool, "run_list", fake.run_list)
    monkeypatch.setattr(write, "run_write", fake.run_write)
    return fake


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr(repeat_reads, "_now", lambda: now[0])
    return now


@asynccontextmanager
async def _session() -> AsyncIterator[ClientSession]:
    async with create_connected_server_and_client_session(mcp._mcp_server) as session:
        await session.initialize()
        yield session


async def _call(session: ClientSession, tool: str, args: Mapping[str, object]) -> str:
    result = await session.call_tool(tool, dict(args))
    assert not result.isError, result.content
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


@pytest.mark.anyio
async def test_a_repeated_read_returns_the_earlier_answer_without_calling_opik(
    backend: _Backend, clock: list[float]
) -> None:
    async with _session() as session:
        first = await _call(session, "read", TRACE)
        clock[0] += 5
        second = await _call(session, "read", TRACE)

    assert backend.reads == 1
    note, answer = second.split("\n", 1)
    assert answer == first
    assert note.startswith("[repeat:")
    assert "5s ago" in note


@pytest.mark.anyio
async def test_a_repeated_list_is_served_too(backend: _Backend, clock: list[float]) -> None:
    args = {"entity_type": "project", "size": 10}
    async with _session() as session:
        await _call(session, "list", args)
        await _call(session, "list", args)

    assert backend.lists == 1


@pytest.mark.anyio
async def test_different_arguments_reach_opik(backend: _Backend, clock: list[float]) -> None:
    async with _session() as session:
        await _call(session, "read", TRACE)
        await _call(session, "read", {**TRACE, "fields": ["name"]})

    assert backend.reads == 2


@pytest.mark.anyio
async def test_after_the_window_the_call_reaches_opik(
    backend: _Backend, clock: list[float]
) -> None:
    async with _session() as session:
        await _call(session, "read", TRACE)
        clock[0] += repeat_reads.WINDOW_SECONDS
        fresh = await _call(session, "read", TRACE)

    assert backend.reads == 2
    assert not fresh.startswith("[repeat:")


@pytest.mark.anyio
async def test_another_session_reaches_opik(backend: _Backend, clock: list[float]) -> None:
    async with _session() as one, _session() as other:
        await _call(one, "read", TRACE)
        await _call(other, "read", TRACE)

    assert backend.reads == 2


@pytest.mark.anyio
async def test_a_write_reaches_opik_every_time_and_drops_the_sessions_reads(
    backend: _Backend, clock: list[float]
) -> None:
    score = {
        "operation": "score.create",
        "data": {"target": "trace", "target_id": TRACE["id"], "name": "x", "value": 1},
    }
    async with _session() as session, _session() as other:
        await _call(session, "read", TRACE)
        await _call(other, "read", TRACE)
        await _call(session, "write", score)
        await _call(session, "write", score)
        await _call(session, "read", TRACE)
        await _call(other, "read", TRACE)

    assert backend.writes == 2
    # The writing session reads again; the other session keeps its answer.
    assert backend.reads == 3


@pytest.mark.anyio
async def test_an_error_is_not_kept_and_the_next_whole_answer_is(
    backend: _Backend, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: list[str | Exception] = [RuntimeError("Opik answered 429"), "[read: trace] {}"]
    calls = 0

    async def read_once_failing(**_kwargs: object) -> str:
        nonlocal calls
        calls += 1
        answer = answers[min(calls, len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(read, "run_read", read_once_failing)
    async with _session() as session:
        assert (await session.call_tool("read", TRACE)).isError
        await _call(session, "read", TRACE)
        served = await _call(session, "read", TRACE)

    assert calls == 2
    assert served.startswith("[repeat:")


@pytest.mark.anyio
async def test_an_answer_missing_a_part_opik_failed_to_send_is_not_kept(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A trace read answers with no spans when the spans call fails."""
    monkeypatch.setenv("OPIK_URL", "https://opik.test/api")
    monkeypatch.setenv("OPIK_API_KEY", "key-abc")
    monkeypatch.setenv("COMET_WORKSPACE", "ws")
    config.get_settings.cache_clear()
    project_id = "0198f0aa-0000-7000-8000-0000000000ff"
    with respx.mock(base_url="https://opik.test/api") as opik:
        trace = opik.get(f"/v1/private/traces/{TRACE['id']}").mock(
            return_value=httpx.Response(200, json={"id": TRACE["id"], "project_id": project_id})
        )
        opik.get("/v1/private/spans").mock(
            side_effect=[
                httpx.Response(500, json={}),
                httpx.Response(200, json={"content": [], "total": 0}),
            ]
        )
        async with _session() as session:
            await _call(session, "read", TRACE)
            await _call(session, "read", TRACE)
            served = await _call(session, "read", TRACE)

    assert trace.call_count == 2
    assert served.startswith("[repeat:")


@pytest.mark.anyio
async def test_an_answer_whose_part_the_rate_limit_refused_unsent_is_not_kept(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once Opik says the spans budget is spent, the spans call is refused here
    without a request, and the trace read answers without its spans."""
    monkeypatch.setenv("OPIK_URL", "https://opik.test/api")
    monkeypatch.setenv("OPIK_API_KEY", "key-abc")
    monkeypatch.setenv("COMET_WORKSPACE", "ws")
    config.get_settings.cache_clear()
    project_id = "0198f0aa-0000-7000-8000-0000000000ff"
    spent = {"Opik-Spans-Remaining-Limit": "0", "Opik-Spans-Remaining-Limit-TTL-Millis": "3600000"}
    with respx.mock(base_url="https://opik.test/api") as opik:
        trace = opik.get(f"/v1/private/traces/{TRACE['id']}").mock(
            return_value=httpx.Response(200, json={"id": TRACE["id"], "project_id": project_id})
        )
        spans = opik.get("/v1/private/spans").mock(
            return_value=httpx.Response(200, json={"content": [], "total": 0}, headers=spent)
        )
        async with _session() as session:
            await _call(session, "list", {"entity_type": "span", "project_id": project_id})
            await _call(session, "read", TRACE)
            await _call(session, "read", TRACE)

    assert spans.call_count == 1
    assert trace.call_count == 2


@pytest.mark.anyio
async def test_a_read_that_ran_alongside_a_write_is_not_kept(
    backend: _Backend, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    read_started = anyio.Event()
    write_done = anyio.Event()

    async def slow_read(**_kwargs: object) -> str:
        backend.reads += 1
        read_started.set()
        await write_done.wait()
        return "[read: trace] {} before the write"

    monkeypatch.setattr(read, "run_read", slow_read)
    score = {
        "operation": "score.create",
        "data": {"target": "trace", "target_id": TRACE["id"], "name": "x", "value": 1},
    }
    async with _session() as session:
        async with anyio.create_task_group() as calls:
            calls.start_soon(_call, session, "read", TRACE)
            await read_started.wait()
            await _call(session, "write", score)
            write_done.set()
        monkeypatch.setattr(read, "run_read", backend.run_read)
        after = await _call(session, "read", TRACE)

    assert backend.reads == 2
    assert not after.startswith("[repeat:")


@pytest.mark.anyio
async def test_a_new_key_or_workspace_in_the_same_session_reaches_opik(
    backend: _Backend, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    caller = {"authorization": "Bearer one", "workspace": "ws-a"}
    monkeypatch.setattr(
        repeat_reads, "inbound_authorization", SimpleNamespace(get=lambda: caller["authorization"])
    )
    monkeypatch.setattr(
        repeat_reads, "inbound_workspace", SimpleNamespace(get=lambda: caller["workspace"])
    )
    async with _session() as session:
        await _call(session, "read", TRACE)
        caller["workspace"] = "ws-b"
        await _call(session, "read", TRACE)
        caller["authorization"] = "Bearer two"
        await _call(session, "read", TRACE)
        await _call(session, "read", TRACE)

    assert backend.reads == 3


class _Events:
    def __init__(self) -> None:
        self.tool_called: list[dict[str, str]] = []

    def track_event(self, event_type: str, props: dict[str, str]) -> None:
        if event_type == EVENT_TOOL_CALLED:
            self.tool_called.append(props)


@pytest.mark.anyio
async def test_the_tool_called_event_says_whether_the_call_was_a_served_repeat(
    backend: _Backend, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    events = _Events()
    monkeypatch.setattr("opik_mcp.analytics.wrappers._client", lambda: events)

    async def empty_page(**_kwargs: object) -> str:
        backend.lists += 1
        list_tool_impl._PAGE_FACTS.set({"empty": "true", "source_defaulted": "true"})
        return "no rows"

    monkeypatch.setattr(list_tool, "run_list", empty_page)
    args = {"entity_type": "trace", "project_name": "p"}
    async with _session() as session:
        await _call(session, "read", TRACE)
        await _call(session, "read", TRACE)
        await _call(session, "list", args)
        await _call(session, "list", args)

    assert [
        (e["tool_name"], e["served_repeat"], e.get("empty"), e.get("source_defaulted"))
        for e in events.tool_called
    ] == [
        ("read", "false", None, None),
        ("read", "true", None, None),
        ("list", "false", "true", "true"),
        ("list", "true", "true", "true"),
    ]
