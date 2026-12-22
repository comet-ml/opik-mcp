"""One warning line per refused request, so repeated probing can raise an alert."""

from __future__ import annotations

import ipaddress
import json
import logging
from collections.abc import Mapping

from mcp.server.lowlevel.server import request_ctx

logger = logging.getLogger("opik_mcp.refusals")

_MAX_USER_AGENT_CHARS = 200


def log_refusal(reason: str, *, headers: Mapping[str, str], peer: str | None) -> None:
    """Log the caller's address and user agent with ``reason``; never its credential."""
    logger.warning(
        "refused reason=%s client=%s peer=%s user_agent=%s",
        reason,
        _client_address(headers, peer),
        peer or "-",
        json.dumps(headers.get("user-agent", "")[:_MAX_USER_AGENT_CHARS]),
    )


def log_tool_refusal(reason: str) -> None:
    """``log_refusal`` for the MCP request being served; stdio has no address to log."""
    try:
        request = request_ctx.get().request
    except LookupError:
        request = None
    headers = getattr(request, "headers", None) or {}
    client = getattr(request, "client", None)
    log_refusal(reason, headers=headers, peer=getattr(client, "host", None))


def _client_address(headers: Mapping[str, str], peer: str | None) -> str:
    # The proxy nearest this server appends the address it saw; earlier
    # entries are whatever the caller sent.
    forwarded = headers.get("x-forwarded-for", "").split(",")[-1].strip()
    try:
        return str(ipaddress.ip_address(forwarded or peer or ""))
    except ValueError:
        return "-"
