"""The transport and config every ``OpikClient`` endpoint group shares; its
errors are in ``client.errors``."""

from __future__ import annotations

import json as _json
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Final
from urllib.parse import unquote

import httpx

from opik_mcp.client.backend_failures import request_answered, request_started
from opik_mcp.client.errors import OpikServerError, UnsafePathError, raise_for_status
from opik_mcp.client.rate_limit import WaitBudget, budget_scope, send_within_budget
from opik_mcp.config import (
    DEFAULT_WORKSPACE,
    DOCS_LOCAL_SERVER,
    WORKSPACE_ENV_VARS,
    MissingConfigError,
    Settings,
    looks_unsubstituted,
    opik_rest_base,
    unfilled_workspace_error,
)
from opik_mcp.identity.context import (
    OAUTH_ACCESS_TOKEN_PREFIX,
    inbound_authorization,
    inbound_workspace,
)
from opik_mcp.refusals import log_tool_refusal

# --- client --------------------------------------------------------------- #

_DEFAULT_TIMEOUT: Final = 30.0


# Ids are UUIDs or percent-encoded text; anything else in a segment is caller
# input that would change the URL's structure (a scheme, a query, a fragment).
_PATH_SEGMENT: Final = re.compile(r"[A-Za-z0-9_.~%-]+")
_CONTROL_CHAR: Final = re.compile(r"[\x00-\x1f\x7f]")
_MAX_DECODES: Final = 5


def uuid_segment(value: object, *, what: str) -> str:
    """``value`` as the canonical UUID a path segment takes.

    Every id opik-backend reads from a path is a ``UUID``; the canonical form is
    also what its ``UUID.fromString`` accepts, and needs no encoding.
    """
    try:
        return str(uuid.UUID(str(value)))
    except ValueError as exc:
        log_refused_id(str(value))
        raise UnsafePathError(
            f"{what} id {str(value)[:80]!r} is not a UUID. Pass the {what}'s UUID, or its "
            "name where read takes one."
        ) from exc


def log_refused_id(value: str) -> None:
    """Log a refused id as ``unsafe_path`` when it reads as a path, else ``not_uuid``."""
    # A mistyped name is refused too, so only a path-shaped id counts as a probe.
    log_tool_refusal("unsafe_path" if _reads_as_a_path(value) else "not_uuid")


def _fully_decoded(segment: str) -> str | None:
    """``segment`` percent-decoded until it stops changing; None if it never does."""
    for _ in range(_MAX_DECODES):
        decoded = unquote(segment)
        if decoded == segment:
            return decoded
        segment = decoded
    return None


def _reads_as_a_path(text: str) -> bool:
    """True when ``text``, decoded, holds a dot-segment, a control character or a URL scheme."""
    decoded = _fully_decoded(text)
    if decoded is None or _CONTROL_CHAR.search(decoded) or "://" in decoded:
        return True
    parts = decoded.replace("\\", "/").split("/")
    return any(part and not part.strip(".") for part in parts)


def _checked_url(base_url: str, path: str) -> str:
    """``base_url + path``, refused when a segment could reach another endpoint.

    Every path is built by interpolating ids into a template, so this is the
    one place that sees each of them. Dot-segments and control characters are
    refused after every layer of decoding: a proxy in front of Opik may decode
    ``%2e%2e``, or ``%252e%252e`` twice, before it routes.
    """
    first, *segments = path.split("/")
    if first:
        log_tool_refusal("unsafe_path")
        raise UnsafePathError(f"{path[:80]!r} is not an API path.")
    if segments and segments[-1] == "":
        # A few collection routes are declared with a trailing slash.
        segments.pop()
    for segment in segments:
        decoded = _fully_decoded(segment)
        if (
            decoded is None
            or not _PATH_SEGMENT.fullmatch(segment)
            or _CONTROL_CHAR.search(decoded)
            or any(not part.strip(".") for part in decoded.replace("\\", "/").split("/"))
        ):
            log_tool_refusal("unsafe_path")
            raise UnsafePathError(
                f"{segment[:80]!r} is not a valid id. Pass the record's UUID, or its name "
                "where the entity has one."
            )
    return f"{base_url}{path}"


def _drop_none(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


def _ids_param(ids: list[str]) -> str:
    """A list of ids as opik-backend's ``experiment_ids`` query param.

    ``ParamsValidator.getIds`` deserializes the whole param as JSON into a
    ``List<UUID>``, so it is a JSON array and not the comma-separated list
    every other multi-value param in this API uses. Comma-joined reaches the
    caller as ``Invalid query param ids`` (400), which says nothing about the
    format it wanted — so it is written once, here.
    """
    return _json.dumps(list(ids), separators=(",", ":"))


def _search_params(
    *,
    filters: str | None,
    sorting: str | None,
    search: str | None,
    from_time: str | None,
    to_time: str | None,
    should_truncate: bool | None,
) -> dict[str, Any]:
    """Query params shared by the searchable list endpoints (traces, spans,
    threads, experiments). Only set values are sent: the backend treats an
    empty ``filters=`` as malformed JSON and answers 400.

    ``should_truncate`` is rendered as the lowercase literal the backend's boolean
    query param parser expects (httpx would otherwise send ``True``)."""
    params = _drop_none(
        {
            "filters": filters,
            "sorting": sorting,
            "search": search,
            "from_time": from_time,
            "to_time": to_time,
        }
    )
    if should_truncate is not None:
        params["truncate"] = "true" if should_truncate else "false"
    return params


class OpikClientBase:
    """Transport every endpoint mixin shares: the bound credential, workspace and session.

    Workspace is constructor-bound — the MCP tool layer never passes it.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        workspace: str | None,
        client: httpx.AsyncClient | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._workspace = workspace
        self._client = client
        self._timeout = timeout
        # One client serves one tool call, so the rate-limit sleep it may
        # still spend lives here and ends with it.
        self._wait_budget = WaitBudget()

    async def _send(
        self, http: httpx.AsyncClient, request: httpx.Request, *, events: int = 1
    ) -> httpx.Response:
        scope = budget_scope(workspace=self._workspace, credential=self._api_key)
        request_started()
        resp = await send_within_budget(
            http,
            request,
            scope=scope,
            budget=self._wait_budget,
            events=events,
            deadline=self._timeout,
        )
        request_answered(resp.status_code)
        return resp

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        # Optional — self-hosted backends run with auth disabled and authorize on the
        # workspace header alone, so only send Authorization when a key is configured.
        if self._api_key:
            headers["Authorization"] = self._api_key
        # Omitted for OAuth tokens — opik-backend derives the workspace from the token row
        if self._workspace:
            headers["Comet-Workspace"] = self._workspace
        return headers

    @asynccontextmanager
    async def _http(self) -> AsyncIterator[httpx.AsyncClient]:
        if self._client is not None:
            yield self._client
            return
        async with httpx.AsyncClient(timeout=self._timeout) as c:
            yield c

    async def _get_json(
        self,
        path: str,
        *,
        params: dict[str, Any] | None,
        entity_hint: str,
    ) -> dict[str, Any]:
        """GET with the standard headers, expect 200, return parsed JSON.

        Non-2xx maps to the same typed errors as the write path via
        ``errors.raise_for_status`` so resource callers don't have to translate.
        """
        url = _checked_url(self._base_url, path)
        async with self._http() as http:
            request = http.build_request("GET", url, params=params, headers=self._headers())
            resp = await self._send(http, request)
        raise_for_status(resp, entity_hint)
        if resp.status_code != 200:
            raise OpikServerError(
                f"Unexpected status {resp.status_code} for {entity_hint} (expected 200)."
            )
        try:
            body = resp.json()
        except ValueError as exc:
            raise OpikServerError(f"Opik returned a non-JSON answer for {entity_hint}.") from exc
        if not isinstance(body, dict):
            raise OpikServerError(
                f"Opik returned non-object JSON for {entity_hint}: {type(body).__name__}."
            )
        return body

    async def _post_json(
        self,
        path: str,
        *,
        json: dict[str, Any],
        entity_hint: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """POST a JSON body, expect 200, return the parsed object.

        Read-side sibling of ``_get_json`` for endpoints the backend models as
        POST-with-body rather than ``GET /{id}`` (thread ``retrieve``). Same
        typed error mapping via ``errors.raise_for_status`` so callers don't translate.
        """
        body = await self._post_parsed(path, json, params, entity_hint)
        if not isinstance(body, dict):
            raise OpikServerError(
                f"Opik returned non-object JSON for {entity_hint}: {type(body).__name__}."
            )
        return body

    async def _post_json_list(
        self,
        path: str,
        *,
        json: dict[str, Any],
        entity_hint: str,
        params: dict[str, Any] | None = None,
    ) -> list[Any]:
        """``_post_json`` for endpoints whose answer is a top-level JSON array."""
        body = await self._post_parsed(path, json, params, entity_hint)
        if not isinstance(body, list):
            raise OpikServerError(
                f"Opik returned non-array JSON for {entity_hint}: {type(body).__name__}."
            )
        return body

    async def _post_parsed(
        self,
        path: str,
        json: dict[str, Any],
        params: dict[str, Any] | None,
        entity_hint: str,
    ) -> object:
        url = _checked_url(self._base_url, path)
        content = _json.dumps(json, separators=(",", ":")).encode()
        async with self._http() as http:
            request = http.build_request(
                "POST", url, params=params, content=content, headers=self._headers()
            )
            resp = await self._send(http, request)
        raise_for_status(resp, entity_hint)
        if resp.status_code != 200:
            raise OpikServerError(
                f"Unexpected status {resp.status_code} for {entity_hint} (expected 200)."
            )
        try:
            return resp.json()
        except ValueError as exc:
            raise OpikServerError(f"Opik returned a non-JSON answer for {entity_hint}.") from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any],
        expected_status: int,
        entity_hint: str,
    ) -> httpx.Response:
        url = _checked_url(self._base_url, path)
        # We serialize manually so dicts are emitted in insertion order and the
        # body is byte-stable for tests; httpx's default json= keeps insertion
        # order in 3.13 too, but encoding it ourselves removes that dependency.
        content = _json.dumps(json, separators=(",", ":")).encode()
        async with self._http() as http:
            request = http.build_request(method, url, content=content, headers=self._headers())
            resp = await self._send(http, request)
        raise_for_status(resp, entity_hint)
        if resp.status_code != expected_status:
            # Body present but wrong code (e.g. 200 instead of 204) — not fatal
            # by itself, but it means the contract changed; surface it.
            raise OpikServerError(
                f"Unexpected status {resp.status_code} for {entity_hint} "
                f"(expected {expected_status})."
            )
        return resp

    async def write_json(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | list[Any],
        *,
        query: dict[str, str] | None = None,
        idempotency_key: str | None = None,
        events: int = 1,
    ) -> httpx.Response:
        """Generic write — used by the universal write tool's dispatcher.

        ``events`` is the rows the body carries: what Opik charges each rate
        limit bucket for it.

        Unlike ``_request``, this does NOT raise on 4xx/5xx; the dispatcher
        wraps non-2xx responses into structured ``BackendError`` envelopes
        so the model sees the BE's body verbatim alongside the request
        shape. 2xx with non-empty body is returned as-is for the caller to
        parse (some endpoints echo the created entity).
        """
        url = _checked_url(self._base_url, path)
        # Stable byte-order serialization (matches ``_request``) so respx-based
        # tests can assert on the exact request body. The dispatcher's ``_dump``
        # already JSON-serializes datetimes/UUIDs via ``model_dump(mode='json')``,
        # so anything reaching here is JSON-primitive — we deliberately omit
        # ``default=`` so a stray non-JSON value surfaces as ``TypeError`` here
        # rather than getting silently stringified into a malformed wire shape
        # the BE would reject far away from the source.
        content = _json.dumps(body, separators=(",", ":")).encode()
        headers = self._headers()
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        async with self._http() as http:
            request = http.build_request(
                method, url, params=query, content=content, headers=headers
            )
            return await self._send(http, request, events=events)


def resolve_opik_config(settings: Settings) -> tuple[str, str | None, str | None]:
    """Resolve ``(opik_base_url, api_key, workspace)`` from settings or raise.

    Centralizes the rule for deriving Opik's REST base from either an explicit
    ``OPIK_URL`` override or ``COMET_URL_OVERRIDE + "/opik/api"``. Both the
    score/comment orchestrator and the resource layer call this so the config
    contract lives in exactly one place.

    **Per-request bearer + workspace forwarding.** When the process is
    serving an inbound HTTP request that carried an ``Authorization``
    header (OAuth-passthrough mode), the middleware populates
    :mod:`opik_mcp.identity.context` ContextVars and we prefer those over the
    env-bound ``OPIK_API_KEY`` / ``COMET_WORKSPACE``. opik-backend's
    ``AuthFilter`` accepts both shapes (API key and an
    ``OAUTH_ACCESS_TOKEN_PREFIX``-prefixed ``Bearer``) and enforces
    ``@RequiredPermissions`` per endpoint, so opik-mcp is a
    thin forwarder either way.
    """
    inbound_auth = inbound_authorization.get()
    inbound_ws = inbound_workspace.get()
    # Optional: self-hosted backends run with auth disabled and authorize on the
    # workspace header alone. When absent, requests go out without an Authorization
    # header and the backend decides (a hosted Opik rejects with 401, surfaced as a
    # normal request error). Mirrors the workspace handling just below.
    api_key = inbound_auth if inbound_auth else settings.opik_api_key
    # OAuth access tokens carry their workspace server-side (opik-backend
    # derives it from the token row). Identified by token prefix — mirrors
    # the backend's McpOAuthTokenUtils.isMcpOAuthToken — so an API key that
    # merely contains the marker can't skip the workspace requirement.
    oauth_passthrough = False
    if inbound_auth is not None:
        scheme, _, token = inbound_auth.partition(" ")
        oauth_passthrough = scheme.lower() == "bearer" and token.lstrip().startswith(
            OAUTH_ACCESS_TOKEN_PREFIX
        )
    if oauth_passthrough:
        # Workspace is derived from the token server-side; may be None here.
        workspace = inbound_ws
    else:
        # Workspace is optional: inbound Comet-Workspace header, else the
        # configured workspace, else "default" (Opik SDK convention). No hard
        # failure — lets local/OSS users run without setting a workspace.
        workspace = inbound_ws or settings.comet_workspace or DEFAULT_WORKSPACE
    if workspace and looks_unsubstituted(workspace):
        # Fail here with something actionable rather than forwarding a
        # placeholder and letting the backend answer with an auth error that
        # names neither the setting nor the value. Classified as `validation`
        # (see MissingConfigError) so it buckets as a fixable setup problem.
        source = "the inbound Comet-Workspace header" if inbound_ws else WORKSPACE_ENV_VARS
        raise unfilled_workspace_error(workspace, source)
    base = opik_rest_base(settings)
    if base is None:
        # ``comet_url_override`` has a non-empty default in ``Settings`` but
        # ``COMET_URL_OVERRIDE=""`` would override it to empty — defend against
        # that so we never POST to ``/opik/api`` (relative URL → wherever the
        # process happens to be).
        raise MissingConfigError(
            f"OPIK_URL or COMET_URL_OVERRIDE is required to call Opik REST: {DOCS_LOCAL_SERVER}"
        )
    return base, api_key, workspace
