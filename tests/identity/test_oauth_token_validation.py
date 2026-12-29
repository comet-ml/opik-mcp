"""OAuth access-token validation at the HTTP boundary (OPIK-8252).

opik-mcp is the OAuth resource server for the hosted connector. Per the MCP
authorization spec (2026-07-28, "Token Handling") it MUST validate every
access token and MUST answer HTTP 401 for an invalid or expired one — that 401
is the only signal an MCP host has to run the ``refresh_token`` grant. Before
this suite existed a dead token surfaced as a tool error inside HTTP 200, the
host never refreshed, and users lost the connector an hour after connecting.

Seam: the real ASGI app over ``http_client``; opik-backend mocked with respx at
the introspection endpoint (``POST {rest_base}/opik/auth-oauth``). Tests assert
only what a host observes — status, ``WWW-Authenticate``, body, and how many
times the backend was asked.
"""

from collections.abc import Iterator

import httpx
import pytest
import respx

from opik_mcp.config import get_settings, opik_rest_base
from opik_mcp.identity import oauth as oauth_identity
from opik_mcp.identity.context import OAUTH_ACCESS_TOKEN_PREFIX

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}

OAUTH_HEADERS = {
    "Authorization": f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}expired-token",
    "Accept": "application/json, text/event-stream",
}


def _introspection_url() -> str:
    base = opik_rest_base(get_settings())
    assert base is not None
    return f"{base}/opik/auth-oauth"


@pytest.fixture(autouse=True)
def _live_introspection(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Undo conftest's no-op stub so the real introspection runs against respx."""
    monkeypatch.setattr(
        "opik_mcp.server.http.middleware.introspect_oauth_token",
        oauth_identity.introspect_oauth_token,
    )
    yield


@pytest.mark.anyio
async def test_expired_oauth_token_gets_401_with_invalid_token_challenge(
    http_client: httpx.AsyncClient,
) -> None:
    """opik-backend says the token is dead → the host gets a real 401 it can act on."""
    with respx.mock(assert_all_called=True) as mock:
        mock.post(_introspection_url()).mock(return_value=httpx.Response(401))
        r = await http_client.post("/mcp", json=INITIALIZE, headers=OAUTH_HEADERS)

    assert r.status_code == 401
    challenge = r.headers["WWW-Authenticate"]
    assert challenge.startswith("Bearer ")
    assert 'error="invalid_token"' in challenge
    assert "resource_metadata=" in challenge
    assert r.json()["error"] == "invalid_token"


#: ``schema`` never calls the backend, so only this check can stop it.
CALL_SCHEMA = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "schema", "arguments": {"operation": "dataset.create"}},
}


@pytest.mark.anyio
@pytest.mark.parametrize("request_body", [INITIALIZE, CALL_SCHEMA], ids=["initialize", "schema"])
@pytest.mark.parametrize(
    "outcome",
    [
        httpx.Response(500),
        httpx.Response(503),
        httpx.Response(403),
        httpx.Response(404),
        httpx.Response(429),
        httpx.ReadTimeout("slow"),
        httpx.ConnectError("backend down"),
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
    ],
    ids=[
        "500",
        "503",
        "403",
        "404",
        "429",
        "timeout",
        "connection-error",
        "non-json",
        "non-object",
    ],
)
async def test_a_token_the_backend_could_not_check_is_refused_without_logging_the_host_out(
    http_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
    outcome: httpx.Response | Exception,
    request_body: dict[str, object],
) -> None:
    """A 401 here would make every connected host drop its token on a backend hiccup."""
    with respx.mock(assert_all_called=True) as mock, caplog.at_level("WARNING"):
        mock.post(_introspection_url()).mock(side_effect=[outcome])
        r = await http_client.post("/mcp", json=request_body, headers=OAUTH_HEADERS)

    assert r.status_code == 503, r.text
    assert int(r.headers["Retry-After"]) > 0
    assert "www-authenticate" not in r.headers
    [line] = [rec.getMessage() for rec in caplog.records if rec.name == "opik_mcp.refusals"]
    assert line.startswith("refused reason=credential_unchecked "), line
    assert OAUTH_HEADERS["Authorization"].removeprefix("Bearer ") not in caplog.text


@pytest.mark.anyio
async def test_an_accepted_token_keeps_working_while_the_backend_fails(
    http_client: httpx.AsyncClient,
) -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.post(_introspection_url()).mock(
            side_effect=[_valid_introspection(), httpx.Response(500)]
        )
        first = await http_client.post("/mcp", json=INITIALIZE, headers=OAUTH_HEADERS)
        cached = await http_client.post("/mcp", json=INITIALIZE, headers=OAUTH_HEADERS)
        other = {**OAUTH_HEADERS, "Authorization": f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}other"}
        unchecked = await http_client.post("/mcp", json=INITIALIZE, headers=other)

    assert [first.status_code, cached.status_code, unchecked.status_code] == [200, 200, 503]


@pytest.mark.anyio
async def test_a_token_that_cannot_be_sent_as_a_header_gets_401(
    http_client: httpx.AsyncClient,
) -> None:
    r = await http_client.post(
        "/mcp",
        json=INITIALIZE,
        headers={
            b"Authorization": f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}токен".encode(),
            b"Accept": b"application/json, text/event-stream",
        },
    )

    assert r.status_code == 401, r.text
    assert r.json()["error"] == "invalid_token"


@pytest.mark.anyio
async def test_api_key_bearer_is_never_introspected(http_client: httpx.AsyncClient) -> None:
    """An API key has its own check (``test_api_key_check.py``)."""
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(_introspection_url()).mock(return_value=httpx.Response(401))
        r = await http_client.post(
            "/mcp",
            json=INITIALIZE,
            headers={
                "Authorization": "Bearer some-static-api-key",
                "Accept": "application/json, text/event-stream",
            },
        )

    assert r.status_code == 200
    assert not route.called


@pytest.mark.anyio
async def test_handshake_validates_once_and_names_the_workspace(
    http_client: httpx.AsyncClient,
) -> None:
    """The session-creating request pays exactly one introspection round-trip,
    which both validates the token and tells the instructions blob which
    workspace the agent is operating against."""
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(_introspection_url()).mock(
            return_value=httpx.Response(
                200,
                json={
                    "user_name": "andrei",
                    "workspace_id": "ws-uuid",
                    "workspace_name": "andreicautisanu",
                    "resource": "https://www.comet.com/opik/api/v1/mcp",
                },
            )
        )
        r = await http_client.post(
            "/mcp",
            json=INITIALIZE,
            headers={
                "Authorization": f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}live-token",
                "Accept": "application/json, text/event-stream",
            },
        )

    assert r.status_code == 200
    assert route.call_count == 1
    assert "andreicautisanu" in r.text


# --- tool errors on an upstream 401 ------------------------------------------ #

PROJECT_ID = "0f1c1a2b-3d4e-4f60-8a9b-0c1d2e3f4a5b"


def _valid_introspection() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "user_name": "andrei",
            "workspace_id": "ws-uuid",
            "workspace_name": "andreicautisanu",
            "resource": "https://www.comet.com/opik/api/v1/mcp",
        },
    )


def _project_url() -> str:
    base = opik_rest_base(get_settings())
    return f"{base}/v1/private/projects/{PROJECT_ID}"


def _jsonrpc_result(r: httpx.Response) -> dict[str, object]:
    """The JSON-RPC result out of either a JSON or an SSE-framed response."""
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        payloads = [
            line[len("data:") :].strip() for line in r.text.splitlines() if line.startswith("data:")
        ]
        assert payloads, r.text
        body = httpx.Response(200, content=payloads[-1]).json()
    else:
        body = r.json()
    assert "result" in body, body
    result: dict[str, object] = body["result"]
    return result


async def _read_project(http_client: httpx.AsyncClient, authorization: str) -> dict[str, object]:
    """Run ``read(project, PROJECT_ID)`` over a fresh MCP session as the host would."""
    headers = {"Authorization": authorization, "Accept": "application/json, text/event-stream"}
    init = await http_client.post("/mcp", json=INITIALIZE, headers=headers)
    assert init.status_code == 200, init.text
    session = {**headers, "Mcp-Session-Id": init.headers["mcp-session-id"]}
    await http_client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=session,
    )
    r = await http_client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "read",
                "arguments": {"entity_type": "project", "id": PROJECT_ID},
            },
        },
        headers=session,
    )
    assert r.status_code == 200, r.text
    return _jsonrpc_result(r)


def _error_text(result: dict[str, object]) -> str:
    assert result.get("isError") is True, result
    content = result["content"]
    assert isinstance(content, list)
    return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))


@pytest.mark.anyio
async def test_upstream_401_in_oauth_mode_says_token_expired_retry(
    http_client: httpx.AsyncClient,
) -> None:
    """A token that dies inside the validation window still reaches opik-backend
    once. The tool error must tell the model the *token* expired and to retry —
    not to check API keys, and not to tell the user to reconnect — because the
    retry is what runs into the 401 that triggers the host's refresh."""
    with respx.mock(assert_all_called=True) as mock:
        mock.post(_introspection_url()).mock(return_value=_valid_introspection())
        mock.get(_project_url()).mock(return_value=httpx.Response(401))
        result = await _read_project(
            http_client, f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}dies-mid-window"
        )

    text = _error_text(result)
    assert "access token" in text.lower()
    assert "expired" in text.lower()
    assert "retry" in text.lower()
    assert "OPIK_API_KEY" not in text
    assert "permission denied" not in text.lower()


@pytest.mark.anyio
async def test_upstream_401_in_api_key_mode_keeps_the_api_key_wording(
    http_client: httpx.AsyncClient,
) -> None:
    with respx.mock(assert_all_called=True) as mock:
        mock.get(_project_url()).mock(return_value=httpx.Response(401))
        result = await _read_project(http_client, "Bearer some-static-api-key")

    text = _error_text(result)
    assert "OPIK_API_KEY" in text


@pytest.mark.anyio
async def test_upstream_403_keeps_the_permission_wording(http_client: httpx.AsyncClient) -> None:
    """403 really is about workspace access; only the 401 wording changed."""
    with respx.mock(assert_all_called=True) as mock:
        mock.post(_introspection_url()).mock(return_value=_valid_introspection())
        mock.get(_project_url()).mock(return_value=httpx.Response(403))
        result = await _read_project(http_client, f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}no-access")

    text = _error_text(result)
    assert "permission denied" in text.lower()
    assert "expired" not in text.lower()


# --- validation cache ----------------------------------------------------------- #


class _Clock:
    """Monotonic clock the validation cache reads; tests advance it by hand."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    monkeypatch.setattr("opik_mcp.identity.store._now", c)
    return c


def _session_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}{token}",
        "Accept": "application/json, text/event-stream",
        "Mcp-Session-Id": "session-held-by-the-host",
    }


@pytest.mark.anyio
async def test_valid_token_is_cached_for_the_ttl(
    http_client: httpx.AsyncClient, clock: _Clock
) -> None:
    """Validating on every request must not double the load on opik-backend:
    inside the TTL the answer is remembered, after it the backend is asked again."""
    ttl = get_settings().opik_mcp_oauth_validation_cache_ttl_s
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(_introspection_url()).mock(return_value=_valid_introspection())
        headers = _session_headers("cached")

        await http_client.post("/mcp", json=INITIALIZE, headers=headers)
        clock.advance(ttl / 2)
        await http_client.post("/mcp", json=INITIALIZE, headers=headers)
        assert route.call_count == 1

        clock.advance(ttl)
        await http_client.post("/mcp", json=INITIALIZE, headers=headers)
        assert route.call_count == 2


@pytest.mark.anyio
async def test_upstream_401_evicts_the_cached_validation(
    http_client: httpx.AsyncClient, clock: _Clock
) -> None:
    """A token that dies inside the cache window reaches opik-backend once. That
    401 must drop the cache entry so the very next MCP request re-validates and
    gets the ``invalid_token`` 401 — not after the TTL, now."""
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(_introspection_url()).mock(return_value=_valid_introspection())
        mock.get(_project_url()).mock(return_value=httpx.Response(401))
        await _read_project(http_client, f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}dies-in-window")
        assert route.call_count == 1

        clock.advance(1)
        await http_client.post("/mcp", json=INITIALIZE, headers=_session_headers("dies-in-window"))
        assert route.call_count == 2


def _introspection_with_expiry(seconds_from_now: float) -> httpx.Response:
    from datetime import UTC, datetime, timedelta

    expires_at = (datetime.now(UTC) + timedelta(seconds=seconds_from_now)).isoformat()
    body = _valid_introspection().json()
    return httpx.Response(200, json={**body, "expires_at": expires_at})


@pytest.mark.anyio
async def test_cache_is_capped_by_the_backend_expires_at(
    http_client: httpx.AsyncClient, clock: _Clock
) -> None:
    """Once opik-backend reports ``expires_at`` the entry is trusted until that
    instant minus a skew margin, not the whole TTL; and a request landing after
    the expiry is answered 401 from the cache without asking the backend."""
    from opik_mcp.identity.store import EXPIRY_SKEW_MARGIN_S

    ttl = get_settings().opik_mcp_oauth_validation_cache_ttl_s
    expires_in = ttl - 5
    assert expires_in - EXPIRY_SKEW_MARGIN_S > 0
    headers = _session_headers("short-lived")
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(_introspection_url()).mock(
            return_value=_introspection_with_expiry(expires_in)
        )
        await http_client.post("/mcp", json=INITIALIZE, headers=headers)
        assert route.call_count == 1

        # Past (expires_at - margin) but inside the TTL: ask again. (The SDK
        # answers 404 for a session id it never minted — that is after the
        # middleware, which is all this test observes.)
        clock.advance(expires_in - EXPIRY_SKEW_MARGIN_S + 1)
        r = await http_client.post("/mcp", json=INITIALIZE, headers=headers)
        assert r.status_code != 401
        assert route.call_count == 2

    # Fresh entry, then time runs out entirely: 401 straight from the cache.
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(_introspection_url()).mock(
            return_value=_introspection_with_expiry(expires_in)
        )
        await http_client.post("/mcp", json=INITIALIZE, headers=_session_headers("doomed"))
        assert route.call_count == 1
        clock.advance(expires_in + 1)
        r = await http_client.post("/mcp", json=INITIALIZE, headers=_session_headers("doomed"))
        assert r.status_code == 401
        assert 'error="invalid_token"' in r.headers["WWW-Authenticate"]
        assert route.call_count == 1


def test_validation_cache_ttl_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    from opik_mcp.config import Settings

    assert Settings().opik_mcp_oauth_validation_cache_ttl_s == 30.0
    monkeypatch.setenv("OPIK_MCP_OAUTH_VALIDATION_CACHE_TTL_S", "5")
    assert Settings().opik_mcp_oauth_validation_cache_ttl_s == 5.0
