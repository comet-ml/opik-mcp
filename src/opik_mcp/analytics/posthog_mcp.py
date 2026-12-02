"""PostHog MCP analytics: the ``$mcp_*`` events, sent beside the BI events of ``client.py``."""

from __future__ import annotations

import logging
from functools import lru_cache

from mcp.server.fastmcp import FastMCP
from posthog import Posthog
from posthog.mcp import instrument
from posthog.mcp.types import MCPAnalyticsOptions, PostHogCaptureEvent

from opik_mcp.analytics.identity import OPIK_MCP_VERSION
from opik_mcp.config import get_settings

logger = logging.getLogger("opik_mcp.analytics")

# The project lives on PostHog US Cloud (us.posthog.com); this is its ingest host.
POSTHOG_HOST = "https://us.i.posthog.com"

# Tool arguments, tool results and error text: user data that the analytics
# contract never sends (docs/analytics/design-doc.md).
_USER_DATA_PROPERTIES = ("$mcp_parameters", "$mcp_response", "$mcp_error_message")

# Same ceiling as the BI drain in __main__: long enough for one cold POST, short
# enough that a dead network does not hold up the exit.
_FLUSH_DEADLINE_S = 3.5

# The SDK batches for 5 s. A stdio host may kill the server about 2 s after its
# last call, before the exit flush runs, so a session's last calls never left.
_SEND_INTERVAL_S = 0.5


@lru_cache(maxsize=1)
def _posthog_client() -> Posthog | None:
    settings = get_settings()
    token = settings.opik_mcp_posthog_project_token
    if not settings.opik_mcp_analytics_enabled or not token:
        return None
    return Posthog(token, host=POSTHOG_HOST, flush_interval=_SEND_INTERVAL_S)


def install_posthog_mcp_analytics(server: FastMCP[object]) -> None:
    """Off unless analytics is on and ``OPIK_MCP_POSTHOG_PROJECT_TOKEN`` is set.

    Must run after the other ``install_*`` wrappers, so it sees what they add,
    and before ``streamable_http_app()``, which it wraps."""
    client = _posthog_client()
    if client is None:
        return
    instrument(
        server,
        client,
        MCPAnalyticsOptions(
            # Each of these adds an argument to every tool schema or text to
            # every answer: tokens the host pays for on each call (ADR 0001).
            context=False,
            capture_model=False,
            enable_conversation_id=False,
            # Its events carry the exception message; Sentry already has these.
            enable_exception_autocapture=False,
            server_build=OPIK_MCP_VERSION,
            before_send=_without_user_data,
        ),
    )


def _without_user_data(event: PostHogCaptureEvent) -> PostHogCaptureEvent:
    properties = event.get("properties", {})
    for name in _USER_DATA_PROPERTIES:
        properties.pop(name, None)
    return event


def flush_posthog_mcp_analytics() -> None:
    """Never raises. The SDK's own exit hook then stops its threads."""
    if not _posthog_client.cache_info().currsize:
        return
    client = _posthog_client()
    if client is None:
        return
    try:
        client.flush(timeout_seconds=_FLUSH_DEADLINE_S)
    except Exception:
        logger.debug("posthog flush failed", exc_info=True)


def reset_posthog_mcp_analytics_for_tests() -> None:
    _posthog_client.cache_clear()
