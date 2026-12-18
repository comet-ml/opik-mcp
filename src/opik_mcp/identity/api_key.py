"""Ask opik-backend whether an inbound API key is accepted, before any tool runs.

Some tools never call the backend (``send_feedback``, ``read_skill``,
``schema``), so forwarding the key and letting the backend refuse it is not
enough on the HTTP transport: those tools would answer any string.
"""

from __future__ import annotations

import logging

import httpx

from opik_mcp.config import Settings, opik_rest_base
from opik_mcp.identity.oauth import IntrospectionStatus

logger = logging.getLogger("opik_mcp")

# ``AuthenticationResource.getWorkspaceName``: the cheapest route behind
# opik-backend's AuthFilter, answered with no body work.
_CHECK_PATH = "/v1/private/auth/workspace"


async def check_api_key(
    authorization: str, *, workspace: str | None, settings: Settings
) -> IntrospectionStatus:
    """``valid`` on 200 or 403, ``unknown`` on a 5xx or no answer, else ``invalid``.

    A 403 means the key is real but not a member of the workspace asked for:
    every Opik call is still refused per request. Only a backend failure fails
    open, as for OAuth; any other refusal (a 429, an oversized header) is not
    evidence the key is good.
    """
    base = opik_rest_base(settings)
    if base is None:
        return "unknown"
    url = f"{base}{_CHECK_PATH}"
    headers = {"Authorization": authorization, "Accept": "application/json"}
    if workspace:
        headers["Comet-Workspace"] = workspace
    try:
        async with httpx.AsyncClient(
            timeout=settings.opik_mcp_oauth_introspect_timeout_s
        ) as client:
            resp = await client.get(url, headers=headers)
    except Exception as exc:
        logger.warning("API key check failed open: GET %s raised %s", url, type(exc).__name__)
        return "unknown"
    if resp.status_code in (200, 403):
        return "valid"
    if resp.status_code >= 500:
        logger.warning("API key check failed open: GET %s returned %s", url, resp.status_code)
        return "unknown"
    return "invalid"


__all__ = ["check_api_key"]
