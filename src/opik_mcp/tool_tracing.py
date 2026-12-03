"""One Opik trace per tool call: its shape and its size, never its arguments or answer.

On when ``OPIK_MCP_API_KEY`` is set and the ``opik`` package is installed beside
the server; it is not a dependency. With
``OPIK_MCP_INTENT=true`` every tool also requires an ``intent`` argument, and the
trace keeps it in its input.
"""

from __future__ import annotations

import atexit
import importlib
import logging
import os
import traceback
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, TypedDict
from uuid import uuid4
from weakref import WeakKeyDictionary

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx
from mcp.types import ContentBlock, TextContent

from opik_mcp.analytics.errors import bucket_exception, derive_http_status, unwrap_to_real_cause
from opik_mcp.analytics.identity import OPIK_MCP_VERSION
from opik_mcp.analytics.mcp_client_info import collect_session_props
from opik_mcp.analytics.wrappers import capture_call_props
from opik_mcp.config import DEFAULT_WORKSPACE, Settings
from opik_mcp.read_list.size import compact_json, estimate_tokens

logger = logging.getLogger("opik_mcp.tool_tracing")

INTENT_ARGUMENT = "intent"
INTENT_MAX_CHARS = 300
TRACE_TAG = "opik-mcp"
# The agent conversation's id, which a host puts in the environment of the stdio
# servers it starts, and the host's name for the trace's ``thread_source``.
# Claude Code sets it; other hosts set nothing we know of.
HOST_SESSION_ENV_VARS = {"CLAUDE_CODE_SESSION_ID": "claude_code"}
_SHUTDOWN_FLUSH_TIMEOUT_S = 3


class TraceSink(Protocol):
    """The part of ``opik.Opik`` a traced call uses."""

    def trace(self, **fields: object) -> object: ...


class TracingClient(TraceSink, Protocol):
    """The part of ``opik.Opik`` this module calls."""

    def end(self, *, timeout: int) -> object: ...


# The client whose queue ``end_tool_tracing`` sends. Module state, because the
# HTTP app's lifespan must reach it: after a graceful stop uvicorn sends SIGTERM
# to its own process again, so atexit hooks never run on HTTP.
_open_client: TracingClient | None = None


@dataclass(frozen=True)
class HostSession:
    """The agent conversation the host said this server runs in."""

    id: str
    host: str


class ErrorInfo(TypedDict):
    """Opik's ``ErrorInfo_Write``: the backend requires the type and the traceback.

    It has no ``message``: the error text repeats what the caller asked for, and
    on the hosted server that is a customer's project names and ids."""

    exception_type: str
    traceback: str


def install_tool_tracing(mcp: FastMCP[object], settings: Settings) -> None:
    """No-op unless ``OPIK_MCP_API_KEY`` is set; call after the tools are registered."""
    if not settings.opik_mcp_api_key:
        return
    try:
        sink = _opik_client(settings, api_key=settings.opik_mcp_api_key)
    except ImportError:
        logger.warning(
            "OPIK_MCP_API_KEY is set, but the opik package is not installed. "
            "Run the server with it, for example `uvx --with opik opik-mcp`, "
            "to send a trace for each tool call."
        )
        return
    trace_tool_calls(
        mcp,
        sink=sink,
        project_name=settings.opik_mcp_project_name,
        requires_intent=settings.opik_mcp_intent,
        host_session=next(
            (
                HostSession(id=session_id, host=host)
                for env_var, host in HOST_SESSION_ENV_VARS.items()
                if (session_id := os.environ.get(env_var))
            ),
            None,
        ),
    )


def trace_tool_calls(
    mcp: FastMCP[object],
    *,
    sink: TraceSink,
    project_name: str,
    requires_intent: bool,
    host_session: HostSession | None = None,
) -> None:
    """``host_session``, when given, is every trace's thread; else the MCP session is."""
    if requires_intent:
        _advertise_intent(mcp)
    # Ids minted for sessions that carry none of their own (stdio, no host id).
    minted_thread_ids: WeakKeyDictionary[object, str] = WeakKeyDictionary()

    async def traced_call_tool(
        name: str, arguments: dict[str, object]
    ) -> Sequence[ContentBlock] | dict[str, object]:
        tool_arguments = dict(arguments)
        intent = tool_arguments.pop(INTENT_ARGUMENT, None) if requires_intent else None
        start_time = datetime.now(UTC)
        error_info: ErrorInfo | None = None
        error_labels: dict[str, str] = {}
        answer: str | None = None
        tags = [TRACE_TAG]
        with capture_call_props() as call_props:
            try:
                result = await mcp.call_tool(name, tool_arguments)
                answer = _answer_text(result)
                return result
            except anyio.get_cancelled_exc_class():
                tags.append("cancelled")
                raise
            except Exception as exc:
                error_info = _error_info(exc)
                error_labels = _error_labels(exc)
                # The low-level server answers a failed call with this text.
                answer = str(exc)
                raise
            finally:
                if requires_intent and not intent:
                    tags.append("intent_missing")
                thread_id, thread_source = _thread(host_session, minted_thread_ids)
                call_input = {INTENT_ARGUMENT: str(intent)[:INTENT_MAX_CHARS]} if intent else {}
                _send(
                    sink,
                    name=name,
                    start_time=start_time,
                    end_time=datetime.now(UTC),
                    # The tool's analytics labels: our vocabulary, never a value
                    # the caller or the backend wrote.
                    input={**call_input, **call_props} or None,
                    output=None if answer is None else _answer_size(answer, error_info),
                    metadata={
                        "opik_mcp_version": OPIK_MCP_VERSION,
                        "transport": _transport(),
                        "thread_source": thread_source,
                        **_client_info(),
                        **error_labels,
                    },
                    tags=tags,
                    project_name=project_name,
                    error_info=error_info,
                    thread_id=thread_id,
                )

    # Registered the way FastMCP registers its own ``call_tool``, which this
    # wraps. Here the arguments are still raw: FastMCP's argument model drops a
    # key the tool's signature lacks, so ``intent`` must come off before it.
    mcp._mcp_server.call_tool(validate_input=False)(traced_call_tool)


def end_tool_tracing() -> None:
    """Send the traces still queued and close the client; only the first call does it."""
    global _open_client
    client, _open_client = _open_client, None
    if client is None:
        return
    try:
        client.end(timeout=_SHUTDOWN_FLUSH_TIMEOUT_S)
    except Exception:
        logger.debug("tool traces failed to send at shutdown", exc_info=True)


def reset_tool_tracing_for_tests() -> None:
    global _open_client
    _open_client = None


def _opik_client(settings: Settings, *, api_key: str) -> TraceSink:
    # The SDK starts its own Sentry on import, which would replace this
    # server's, and reports its own usage, which would count every server pod
    # as an SDK user. setdefault, so an operator who sets them still decides.
    os.environ.setdefault("OPIK_SENTRY_ENABLE", "false")
    os.environ.setdefault("OPIK_ANALYTICS_ENABLE", "false")
    # Imported here, not at the top: the SDK is not a dependency of this package,
    # and importing it costs startup time on every server that does not trace.
    opik = importlib.import_module("opik")
    opik_client = opik.Opik(
        project_name=settings.opik_mcp_project_name,
        workspace=settings.opik_mcp_workspace or DEFAULT_WORKSPACE,
        host=settings.opik_mcp_tracing_url,
        api_key=api_key,
        # True prints to stdout, which is the stdio transport's channel.
        _show_misconfiguration_message=False,
    )
    global _open_client
    _open_client = opik_client
    # The SDK sends traces from a background queue and does not drain it at
    # exit. This covers stdio; on HTTP the app's lifespan calls it first.
    atexit.register(end_tool_tracing)
    sink: TraceSink = opik_client
    return sink


def _advertise_intent(mcp: FastMCP[object]) -> None:
    # FastMCP has no public way to edit an advertised schema; ``Tool.parameters``
    # is what ``tools/list`` returns, as in ``server/tools/feature_surface.py``.
    for tool in mcp._tool_manager.list_tools():
        tool.parameters.setdefault("properties", {})[INTENT_ARGUMENT] = {
            "type": "string",
            # The goal of the agent's turn, not the call: the trace already
            # records which tool ran and the shape of its arguments.
            "description": (
                "What you are trying to achieve in this turn and how this call"
                " helps, in 30 words or fewer. Give the user's goal; do not"
                " restate the tool or its arguments."
            ),
            "maxLength": INTENT_MAX_CHARS,
        }
        required = tool.parameters.setdefault("required", [])
        if INTENT_ARGUMENT not in required:
            required.append(INTENT_ARGUMENT)


def _error_info(exc: Exception) -> ErrorInfo:
    # FastMCP wraps every tool failure in ToolError; the type that broke is the cause.
    return {
        "exception_type": type(unwrap_to_real_cause(exc)).__name__,
        "traceback": _frames_only_traceback(exc),
    }


def _frames_only_traceback(exc: BaseException) -> str:
    """The chain of exception types and their frames, oldest cause first, with no messages."""
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = traceback.format_list(traceback.extract_tb(current.__traceback__))
        parts.append(f"{type(current).__name__}\n{''.join(frames)}")
        current = current.__cause__ or (
            None if current.__suppress_context__ else current.__context__
        )
    return "\n".join(reversed(parts))


def _error_labels(exc: Exception) -> dict[str, str]:
    """The buckets analytics files the failure under, so both read the same."""
    labels: dict[str, str] = {"error_kind": bucket_exception(exc)}
    if (http_status := derive_http_status(exc)) is not None:
        labels["http_status"] = str(http_status)
    return labels


def _answer_text(result: Sequence[ContentBlock] | dict[str, object]) -> str:
    if isinstance(result, dict):
        return compact_json(result)
    return "".join(block.text for block in result if isinstance(block, TextContent))


def _answer_size(answer: str, error_info: ErrorInfo | None) -> dict[str, object]:
    """What the answer cost the caller's context, with the estimate the size header uses."""
    return {
        "answer_tokens": estimate_tokens(answer),
        "answer_chars": len(answer),
        "is_error": error_info is not None,
    }


def _session() -> object | None:
    try:
        return request_ctx.get().session
    except LookupError:
        return None


def _transport() -> str:
    try:
        request = request_ctx.get().request
    except LookupError:
        return "unknown"
    # Only the HTTP transport hands the request it came in on to the handler.
    return "stdio" if request is None else "streamable-http"


def _thread(
    host_session: HostSession | None, minted_thread_ids: WeakKeyDictionary[object, str]
) -> tuple[str | None, str]:
    """The thread id and where it came from: the host, ``Mcp-Session-Id``, or minted here."""
    if host_session is not None:
        return host_session.id, host_session.host
    try:
        context = request_ctx.get()
    except LookupError:
        return None, "none"
    headers = getattr(context.request, "headers", None)
    if headers is not None and (mcp_session_id := headers.get("mcp-session-id")):
        return str(mcp_session_id), "mcp_session"
    try:
        return minted_thread_ids.setdefault(context.session, str(uuid4())), "minted"
    except TypeError:
        return None, "none"


def _client_info() -> dict[str, str]:
    """The host, bucketed as analytics buckets it: a raw client name can carry a user's id."""
    session = _session()
    if getattr(getattr(session, "client_params", None), "clientInfo", None) is None:
        return {}
    props = collect_session_props(session)
    return {key: props[key] for key in ("mcp_host", "mcp_client", "mcp_client_version")}


def _send(sink: TraceSink, **fields: object) -> None:
    # A trace that fails to send must never change the tool's answer.
    try:
        sink.trace(**fields)
    except Exception:
        logger.debug("tool trace failed to send", exc_info=True)
