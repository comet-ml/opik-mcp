"""Ask opik-backend whether an inbound API key is accepted, before any tool runs.

Some tools never call the backend (``send_feedback``, ``read_skill``,
``schema``), so forwarding the key and letting the backend refuse it is not
enough on the HTTP transport: those tools would answer any string.
"""

from __future__ import annotations

import logging

import httpx

from opik_mcp.config import DEFAULT_WORKSPACE, Settings, opik_rest_base
from opik_mcp.identity.oauth import IntrospectionStatus

logger = logging.getLogger("opik_mcp")

# ``AuthenticationResource.getWorkspaceName``: the cheapest route behind
# opik-backend's AuthFilter, answered with no body work.
_CHECK_PATH = "/v1/private/auth/workspace"


async def check_api_key(
    authorization: str, *, workspace: str | None, settings: Settings
) -> IntrospectionStatus:
    """``valid`` on 200 or opik-backend's 403, ``unknown`` on a 5xx or no answer, else ``invalid``.

    ``unknown`` is not acceptance: the caller refuses the request as retryable.

    The workspace is the one data calls will use: with none, opik-backend
    answers 403 before it looks at the key. Its 403 then means the key is real
    but not a member of that workspace, and every Opik call is still refused per
    request. A 403 that is not its JSON error (a firewall page, an empty body),
    or any other refusal (a 429, an oversized header), is not evidence the key
    is good.
    """
    base = opik_rest_base(settings)
    if base is None:
        logger.warning("API key not checked: neither OPIK_URL nor COMET_URL_OVERRIDE is set")
        return "unknown"
    url = f"{base}{_CHECK_PATH}"
    headers = {
        "Authorization": authorization,
        "Accept": "application/json",
        "Comet-Workspace": workspace or settings.comet_workspace or DEFAULT_WORKSPACE,
    }
    try:
        async with httpx.AsyncClient(
            timeout=settings.opik_mcp_oauth_introspect_timeout_s
        ) as client:
            resp = await client.get(url, headers=headers)
    except UnicodeEncodeError:
        # httpx sends header text as ASCII, so no retry can get this one checked.
        return "invalid"
    except Exception as exc:
        logger.warning("API key not checked: GET %s raised %s", url, type(exc).__name__)
        return "unknown"
    if resp.status_code == 200 or (resp.status_code == 403 and _is_backend_refusal(resp)):
        return "valid"
    if resp.status_code >= 500:
        logger.warning("API key not checked: GET %s returned %s", url, resp.status_code)
        return "unknown"
    return "invalid"


def _is_backend_refusal(resp: httpx.Response) -> bool:
    """Whether the body is opik-backend's error, ``{"code": 403, "message": "..."}``."""
    try:
        body = resp.json()
    except ValueError:
        return False
    return (
        isinstance(body, dict) and body.get("code") == 403 and isinstance(body.get("message"), str)
    )


__all__ = ["check_api_key"]
