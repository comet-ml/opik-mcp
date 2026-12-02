"""Tool-call tracing: one trace per call, with its shape and size, never its values."""

from __future__ import annotations

import contextlib
import os
import sys
import types
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import httpx
import pytest
from asgi_lifespan import LifespanManager
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, Implementation, TextContent

from opik_mcp.analytics import boot_props
from opik_mcp.read_list.size import estimate_tokens
from opik_mcp.server.app.instance import build_server
from opik_mcp.server.app.lifespan import _make_composed_lifespan
from opik_mcp.tool_tracing import (
    HOST_SESSION_ENV_VARS,
    INTENT_ARGUMENT,
    TRACE_TAG,
    HostSession,
    TraceSink,
    end_tool_tracing,
    install_tool_tracing,
    trace_tool_calls,
)
from tests.factories import make_settings

pytestmark = pytest.mark.anyio

SCHEMA_CALL: dict[str, object] = {"operation": "score.create"}
FAILING_SCHEMA_CALL: dict[str, object] = {"operation": "no.such_operation"}
INTENT = "Check the score schema before scoring the trace the user named."
PRIVATE_VALUE = "acme-private-skill-name"


class RecordingSink:
    def __init__(self) -> None:
        self.traces: list[dict[str, object]] = []

    def trace(self, **fields: object) -> object:
        self.traces.append(fields)
        return None


class FailingSink:
    def trace(self, **_: object) -> object:
        raise RuntimeError("backend down")


def traced_server(
    sink: TraceSink, *, requires_intent: bool = False, host_session: HostSession | None = None
) -> FastMCP[object]:
    server = build_server(make_settings())
    trace_tool_calls(
        server,
        sink=sink,
        project_name="tracing-test",
        requires_intent=requires_intent,
        host_session=host_session,
    )
    return server


async def call(
    server: FastMCP[object], *calls: tuple[str, dict[str, object]]
) -> list[CallToolResult]:
    async with create_connected_server_and_client_session(server._mcp_server) as session:
        await session.initialize()
        return [await session.call_tool(name, arguments) for name, arguments in calls]


def text(result: CallToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


def metadata_of(trace: dict[str, object]) -> dict[str, object]:
    metadata = trace["metadata"]
    assert isinstance(metadata, dict)
    return metadata


async def test_a_trace_has_the_calls_shape_and_size_but_not_its_answer() -> None:
    sink = RecordingSink()
    [result] = await call(traced_server(sink), ("schema", SCHEMA_CALL))

    assert not result.isError
    [trace] = sink.traces
    answer = text(result)
    assert trace["name"] == "schema"
    assert trace["project_name"] == "tracing-test"
    assert trace["tags"] == [TRACE_TAG]
    assert trace["error_info"] is None
    assert trace["input"] == {"operation": "score.create"}
    assert trace["output"] == {
        "answer_tokens": estimate_tokens(answer),
        "answer_chars": len(answer),
        "is_error": False,
    }
    assert answer[:200] not in repr(trace), "the tool's answer reached the trace"
    metadata = metadata_of(trace)
    assert metadata["transport"] == "stdio"
    assert metadata["thread_source"] == "minted"
    assert "error_kind" not in metadata


async def test_a_value_the_caller_typed_never_reaches_the_trace() -> None:
    sink = RecordingSink()
    results = await call(
        traced_server(sink),
        ("read_skill", {"skill_name": PRIVATE_VALUE}),
        ("schema", {"operation": PRIVATE_VALUE}),
    )

    assert all(result.isError for result in results)
    read_skill_trace, schema_trace = sink.traces
    assert read_skill_trace["input"] == {
        "skill": "unknown",
        "request_shape": "name",
        "is_reference": "false",
    }
    assert schema_trace["input"] == {"operation": "unknown"}
    for trace in sink.traces:
        assert PRIVATE_VALUE not in repr(trace), f"{trace['name']} recorded what the caller typed"


async def test_a_failed_call_puts_the_error_on_its_trace() -> None:
    sink = RecordingSink()
    [result] = await call(traced_server(sink), ("schema", FAILING_SCHEMA_CALL))

    assert result.isError, "tracing changed a failed call into a success"
    [trace] = sink.traces
    error_info = trace["error_info"]
    assert isinstance(error_info, dict)
    assert error_info["exception_type"]
    assert error_info["traceback"]
    assert "message" not in error_info
    assert "no.such_operation" not in error_info["traceback"], "the error text reached the trace"
    assert trace["output"] == {
        "answer_tokens": estimate_tokens(text(result)),
        "answer_chars": len(text(result)),
        "is_error": True,
    }
    metadata = metadata_of(trace)
    assert metadata["error_kind"] == "validation"
    assert metadata["http_status"] == "400"


async def test_the_client_is_recorded_as_analytics_buckets_it() -> None:
    sink = RecordingSink()
    server = traced_server(sink)
    client_info = Implementation(name="acme-wrapper-jdoe@example.com", version="jdoe-build")
    async with create_connected_server_and_client_session(
        server._mcp_server, client_info=client_info
    ) as session:
        await session.initialize()
        await session.call_tool("schema", SCHEMA_CALL)

    [trace] = sink.traces
    metadata = metadata_of(trace)
    assert {"mcp_host", "mcp_client", "mcp_client_version"} <= metadata.keys()
    assert "jdoe" not in repr(metadata), "a raw client name or version reached the trace"


async def test_the_calls_of_one_session_share_a_thread() -> None:
    sink = RecordingSink()
    server = traced_server(sink)
    await call(server, ("schema", SCHEMA_CALL), ("schema", SCHEMA_CALL))
    await call(server, ("schema", SCHEMA_CALL))

    first, second, other_session = (trace["thread_id"] for trace in sink.traces)
    assert first is not None
    assert first == second
    assert other_session != first


async def test_a_sink_that_fails_does_not_change_the_answer() -> None:
    [traced] = await call(traced_server(FailingSink()), ("schema", SCHEMA_CALL))
    [untraced] = await call(build_server(make_settings()), ("schema", SCHEMA_CALL))

    assert traced == untraced


async def test_intent_is_a_required_argument_of_every_tool() -> None:
    server = traced_server(RecordingSink(), requires_intent=True)
    async with create_connected_server_and_client_session(server._mcp_server) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools

    missing = [t.name for t in tools if INTENT_ARGUMENT not in t.inputSchema.get("required", [])]
    assert tools
    assert missing == [], f"tools that do not require intent: {missing}"


async def test_intent_is_not_advertised_when_it_is_off() -> None:
    server = traced_server(RecordingSink())
    async with create_connected_server_and_client_session(server._mcp_server) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools

    assert all(INTENT_ARGUMENT not in t.inputSchema["properties"] for t in tools)


async def test_the_intent_leads_the_traces_input() -> None:
    sink = RecordingSink()
    server = traced_server(sink, requires_intent=True)
    [result] = await call(server, ("schema", {**SCHEMA_CALL, INTENT_ARGUMENT: INTENT}))

    assert not result.isError
    [trace] = sink.traces
    assert trace["input"] == {INTENT_ARGUMENT: INTENT, "operation": "score.create"}


async def test_a_call_without_intent_still_runs_and_its_trace_says_so() -> None:
    sink = RecordingSink()
    [result] = await call(traced_server(sink, requires_intent=True), ("schema", SCHEMA_CALL))

    assert not result.isError
    [trace] = sink.traces
    assert trace["tags"] == [TRACE_TAG, "intent_missing"]


async def test_no_key_means_no_tracing() -> None:
    server = build_server(make_settings(opik_mcp_api_key=None, opik_mcp_intent=True))
    handler = server._mcp_server.request_handlers
    before = dict(handler)
    install_tool_tracing(server, make_settings(opik_mcp_api_key=None, opik_mcp_intent=True))

    assert handler == before


@pytest.mark.parametrize("has_sdk_and_key", [False, True], ids=["no key", "key without the sdk"])
async def test_intent_on_without_working_tracing_leaves_the_tools_unchanged(
    monkeypatch: pytest.MonkeyPatch, *, has_sdk_and_key: bool
) -> None:
    # A local install has no SDK; a server without the key has nothing to trace
    # with. Either way an intent nobody records must not cost the caller tokens.
    if has_sdk_and_key:
        monkeypatch.setitem(sys.modules, "opik", None)
    settings = make_settings(
        opik_mcp_api_key="tracing-key" if has_sdk_and_key else None, opik_mcp_intent=True
    )
    server = build_server(settings)
    plain = build_server(make_settings(opik_mcp_api_key=None, opik_mcp_intent=False))

    async with create_connected_server_and_client_session(server._mcp_server) as session:
        await session.initialize()
        tools = {t.name: t.inputSchema for t in (await session.list_tools()).tools}
    async with create_connected_server_and_client_session(plain._mcp_server) as session:
        await session.initialize()
        plain_tools = {t.name: t.inputSchema for t in (await session.list_tools()).tools}

    assert tools == plain_tools, "intent was advertised with tracing off"


async def test_a_host_session_id_is_the_thread_of_every_call() -> None:
    sink = RecordingSink()
    host_session = HostSession(id="agent-conversation-1", host="test-host")
    server = traced_server(sink, host_session=host_session)
    await call(server, ("schema", SCHEMA_CALL))
    await call(server, ("schema", SCHEMA_CALL))

    assert [trace["thread_id"] for trace in sink.traces] == ["agent-conversation-1"] * 2
    assert {metadata_of(trace)["thread_source"] for trace in sink.traces} == {"test-host"}


async def test_over_http_the_thread_is_the_mcp_session_id() -> None:
    sink = RecordingSink()
    server = traced_server(sink)
    server.settings.json_response = True
    app = server.streamable_http_app()
    headers = {"accept": "application/json, text/event-stream"}
    async with (
        LifespanManager(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client,
    ):
        initialized = await client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            },
        )
        headers["mcp-session-id"] = mcp_session_id = initialized.headers["mcp-session-id"]
        await client.post(
            "/mcp", headers=headers, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        called = await client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "schema", "arguments": SCHEMA_CALL},
            },
        )

    assert called.status_code == 200, called.text
    [trace] = sink.traces
    assert trace["thread_id"] == mcp_session_id
    assert metadata_of(trace)["transport"] == "streamable-http"
    assert metadata_of(trace)["thread_source"] == "mcp_session"


@dataclass
class FakeOpik:
    built: list[dict[str, object]] = field(default_factory=list)
    traces: list[dict[str, object]] = field(default_factory=list)
    at_exit: list[object] = field(default_factory=list)
    end_calls: int = 0


@pytest.fixture
def fake_opik(monkeypatch: pytest.MonkeyPatch) -> FakeOpik:
    """The SDK, replaced: what the client was built with, what it sent."""
    fake = FakeOpik()

    class Opik:
        def __init__(self, **kwargs: object) -> None:
            fake.built.append(kwargs)

        def trace(self, **fields: object) -> object:
            fake.traces.append(fields)
            return None

        def end(self, **_: object) -> None:
            fake.end_calls += 1

    module = types.ModuleType("opik")
    monkeypatch.setattr(module, "Opik", Opik, raising=False)
    monkeypatch.setitem(sys.modules, "opik", module)
    monkeypatch.setattr("atexit.register", lambda fn, **_: fake.at_exit.append(fn))
    monkeypatch.delenv("OPIK_SENTRY_ENABLE", raising=False)
    monkeypatch.delenv("OPIK_ANALYTICS_ENABLE", raising=False)
    return fake


async def test_a_stdio_server_under_claude_code_threads_by_its_conversation(
    fake_opik: FakeOpik, monkeypatch: pytest.MonkeyPatch
) -> None:
    [env_var] = HOST_SESSION_ENV_VARS
    monkeypatch.setenv(env_var, "claude-code-conversation")
    server = build_server(make_settings(opik_mcp_api_key="tracing-key"))

    await call(server, ("schema", SCHEMA_CALL))

    [trace] = fake_opik.traces
    assert trace["thread_id"] == "claude-code-conversation"
    assert metadata_of(trace)["thread_source"] == "claude_code"


def test_a_server_with_a_tracing_key_sends_with_that_key_not_the_data_key(
    fake_opik: FakeOpik,
) -> None:
    settings = make_settings(
        opik_api_key="data-key",
        opik_mcp_api_key="tracing-key",
        opik_mcp_workspace="tracing-workspace",
        opik_mcp_project_name="my-traces",
    )

    build_server(settings)

    [kwargs] = fake_opik.built
    assert kwargs["api_key"] == "tracing-key"
    assert kwargs["workspace"] == "tracing-workspace"
    assert kwargs["project_name"] == "my-traces"
    assert kwargs["_show_misconfiguration_message"] is False
    assert len(fake_opik.at_exit) == 1, "the client's queue is not sent at exit"
    assert os.environ["OPIK_SENTRY_ENABLE"] == "false", "the SDK would replace our Sentry"
    assert os.environ["OPIK_ANALYTICS_ENABLE"] == "false", "every pod would count as an SDK user"


@contextlib.asynccontextmanager
async def _session_manager_stand_in(_app: object) -> AsyncIterator[None]:
    # build_app() would start the process-wide session manager, which runs once.
    yield


@pytest.mark.parametrize("lifecycle_owned_by_main", [True, False])
async def test_the_http_app_sends_the_queued_traces_when_it_stops(
    fake_opik: FakeOpik, monkeypatch: pytest.MonkeyPatch, *, lifecycle_owned_by_main: bool
) -> None:
    # After a graceful stop uvicorn sends SIGTERM to its own process again, so
    # the atexit hook never runs on HTTP; the lifespan is the last code that does.
    monkeypatch.setattr(boot_props, "lifecycle_owned_by_main", lambda: lifecycle_owned_by_main)
    build_server(make_settings(opik_mcp_api_key="tracing-key"))
    lifespan = _make_composed_lifespan(_session_manager_stand_in, make_settings(), {})

    async with lifespan(object()):
        assert fake_opik.end_calls == 0, "the client was closed while the app still serves"

    assert fake_opik.end_calls == 1, "the app stopped with the traces still queued"


def test_the_queued_traces_are_sent_once_when_both_the_lifespan_and_atexit_run(
    fake_opik: FakeOpik,
) -> None:
    build_server(make_settings(opik_mcp_api_key="tracing-key"))
    [at_exit_hook] = fake_opik.at_exit

    end_tool_tracing()
    assert callable(at_exit_hook)
    at_exit_hook()

    assert fake_opik.end_calls == 1
