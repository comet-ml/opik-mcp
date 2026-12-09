"""One Opik trace per tool call: which tool, when, in which thread, and whether it failed.

On when ``OPIK_MCP_API_KEY`` is set and the ``opik`` package is installed beside
the server; it is not a dependency. The tool's arguments and answer never reach
the trace. With ``OPIK_MCP_INTENT=true`` every tool also requires an ``intent``
argument, and the trace keeps it as its only input.
"""

from __future__ import annotations

import atexit
import importlib
import logging
import os
import traceback
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Protocol, TypedDict
from uuid import uuid4
from weakref import WeakKeyDictionary

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.server.lowlevel.server import request_ctx
from mcp.types import ContentBlock

from opik_mcp.analytics.errors import unwrap_to_real_cause
from opik_mcp.analytics.identity import OPIK_MCP_VERSION
from opik_mcp.config import DEFAULT_WORKSPACE, Settings

logger = logging.getLogger("opik_mcp.tool_tracing")

INTENT_ARGUMENT = "intent"
INTENT_MAX_CHARS = 300
TRACE_TAG = "opik-mcp"
# The agent conversation's id, which a host puts in the environment of the stdio
# servers it starts. Claude Code sets it; other hosts set nothing we know of.
HOST_SESSION_ENV_VAR = "CLAUDE_CODE_SESSION_ID"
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
        host_session_id=os.environ.get(HOST_SESSION_ENV_VAR) or None,
    )


def trace_tool_calls(
    mcp: FastMCP[object],
    *,
    sink: TraceSink,
    project_name: str,
    requires_intent: bool,
    host_session_id: str | None = None,
) -> None:
    """``host_session_id``, when given, is every trace's thread; else the MCP session is."""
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
        tags = [TRACE_TAG]
        try:
            return await mcp.call_tool(name, tool_arguments)
        except anyio.get_cancelled_exc_class():
            tags.append("cancelled")
            raise
        except Exception as exc:
            error_info = _error_info(exc)
            raise
        finally:
            if requires_intent and not intent:
                tags.append("intent_missing")
            _send(
                sink,
                name=name,
                start_time=start_time,
                end_time=datetime.now(UTC),
                input={INTENT_ARGUMENT: str(intent)[:INTENT_MAX_CHARS]} if intent else None,
                metadata={"opik_mcp_version": OPIK_MCP_VERSION},
                tags=tags,
                project_name=project_name,
                error_info=error_info,
                thread_id=_thread_id(host_session_id, minted_thread_ids),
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
            # records which tool ran.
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


def _thread_id(
    host_session_id: str | None, minted_thread_ids: WeakKeyDictionary[object, str]
) -> str | None:
    """The host's conversation id, else ``Mcp-Session-Id``, else an id minted for the session."""
    if host_session_id is not None:
        return host_session_id
    try:
        context = request_ctx.get()
    except LookupError:
        return None
    headers = getattr(context.request, "headers", None)
    if headers is not None and (mcp_session_id := headers.get("mcp-session-id")):
        return str(mcp_session_id)
    try:
        return minted_thread_ids.setdefault(context.session, str(uuid4()))
    except TypeError:
        return None


def _send(sink: TraceSink, **fields: object) -> None:
    # A trace that fails to send must never change the tool's answer.
    try:
        sink.trace(**fields)
    except Exception:
        logger.debug("tool trace failed to send", exc_info=True)
