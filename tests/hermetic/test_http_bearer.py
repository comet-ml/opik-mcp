"""The hosted server's bearer path, as a host meets it over Streamable HTTP.

WHAT THIS COVERS THAT NOTHING ELSE DOES. ``tests/identity/test_http_auth.py`` and
``tests/identity/test_oauth_token_validation.py`` drive the ASGI app in-process with
introspection stubbed as a function. Here the server is the process the
Docker image runs, introspection is an HTTP call to the stub, and every
assertion is on what crossed a socket: the status and challenge a host keys
its refresh on, and the ``Authorization`` header the backend received.

The failure this file exists for is the one OPIK-8252 fixed: an expired OAuth
token that came back as a tool error inside HTTP 200, so the host never
refreshed and the connector died about an hour after connecting. The last
test walks that whole sequence: a live session, the token dying, the tool
error that tells the model to retry, and the 401 the retry meets.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from opik_mcp.identity.context import OAUTH_ACCESS_TOKEN_PREFIX, OAUTH_TOKEN_EXPIRED_HINT
from tests.hermetic.servers import (
    WORKSPACE,
    HttpServer,
    http_session,
    post_initialize,
    result_json,
    result_text,
    stub_with_http_server,
)
from tests.hermetic.stub_backend import PROJECT_NAME, StubBackend

pytestmark = pytest.mark.hermetic

_INTROSPECT = "/opik/auth-oauth"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="module")
def module_server() -> Iterator[tuple[StubBackend, HttpServer]]:
    # Long enough that no test outlives a cached validation on a slow runner:
    # the tests count introspection calls and rely on the cache between them.
    with stub_with_http_server(OPIK_MCP_OAUTH_VALIDATION_CACHE_TTL_S="600") as running:
        yield running


@pytest.fixture
def backend(module_server: tuple[StubBackend, HttpServer]) -> StubBackend:
    stub, _ = module_server
    stub.reset()
    return stub


@pytest.fixture
def server(module_server: tuple[StubBackend, HttpServer], backend: StubBackend) -> HttpServer:
    return module_server[1]


def _oauth_token(name: str) -> str:
    """A token per test: the server caches a validation per token, and one
    test's cached answer must not decide the next test's."""
    return f"{OAUTH_ACCESS_TOKEN_PREFIX}{name}"


def _read_project() -> tuple[str, dict[str, object]]:
    return "read", {"entity_type": "project", "id": PROJECT_NAME}


@pytest.mark.anyio
async def test_a_request_with_no_bearer_is_challenged_and_reaches_nothing(
    server: HttpServer, backend: StubBackend
) -> None:
    response = await post_initialize(server, headers={})

    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}
    assert "resource_metadata=" in response.headers.get("www-authenticate", "")
    assert backend.requests == []


@pytest.mark.anyio
async def test_an_api_key_bearer_is_forwarded_as_sent_with_its_workspace(
    server: HttpServer, backend: StubBackend
) -> None:
    """The key is checked with the backend's own auth route, not OAuth
    introspection, and every call carries it and the workspace as sent."""
    async with http_session(server, bearer="caller-api-key") as session:
        result = await session.call_tool(*_read_project())
    assert not result.isError, result_text(result)

    assert not backend.called(_INTROSPECT)
    assert backend.requests, "the read reached no backend"
    for request in backend.requests:
        assert request.headers.get("authorization") == "Bearer caller-api-key", request.path
        assert request.headers.get("comet-workspace") == WORKSPACE, request.path


@pytest.mark.anyio
async def test_a_refused_api_key_gets_401_before_any_tool_can_run(
    server: HttpServer, backend: StubBackend
) -> None:
    """Some tools never call the backend (send_feedback, read_skill, schema),
    so a key the backend refuses must not get a session at all."""
    backend.dead_bearers.add("revoked-api-key")
    response = await post_initialize(server, headers={"Authorization": "Bearer revoked-api-key"})

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_token"
    assert [request.path for request in backend.requests] == ["/v1/private/auth/workspace"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("check_status", "served_status"), [(429, 401), (431, 401), (500, 503), (503, 503)]
)
async def test_a_key_is_refused_whenever_its_check_does_not_accept_it(
    server: HttpServer, backend: StubBackend, check_status: int, served_status: int
) -> None:
    """A throttled or oversized check is a 401; a backend failure is a 503 to retry."""
    backend.auth_check_status = check_status
    key = f"unchecked-key-{check_status}"
    response = await post_initialize(server, headers={"Authorization": f"Bearer {key}"})

    assert response.status_code == served_status, response.text


@pytest.mark.anyio
async def test_a_key_sent_without_a_workspace_is_still_checked(
    server: HttpServer, backend: StubBackend
) -> None:
    """opik-backend answers a missing workspace with 403 before it looks at the key."""
    backend.dead_bearers.add("no-workspace-key")
    response = await post_initialize(server, headers={"Authorization": "Bearer no-workspace-key"})

    assert response.status_code == 401, response.text
    (check,) = backend.requests
    assert check.headers.get("comet-workspace") == "default"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("check_body", "served_status"),
    [
        (b"<html><body>Request blocked</body></html>", 401),
        (b"", 401),
        ({"code": 403, "message": "User is not allowed to access workspace"}, 200),
    ],
    ids=["firewall-page", "empty", "backend-error"],
)
async def test_only_the_backends_own_403_counts_as_a_real_key(
    server: HttpServer, backend: StubBackend, check_body: object, served_status: int
) -> None:
    backend.auth_check_status = 403
    backend.auth_check_body = check_body
    key = f"forbidden-key-{served_status}-{type(check_body).__name__}"
    response = await post_initialize(server, headers={"Authorization": f"Bearer {key}"})

    assert response.status_code == served_status, response.text


@pytest.mark.anyio
async def test_a_live_oauth_token_is_checked_once_and_forwarded(
    server: HttpServer, backend: StubBackend
) -> None:
    token = _oauth_token("live")
    async with http_session(server, bearer=token, workspace=None) as session:
        read = await session.call_tool(*_read_project())
        written = await session.call_tool(
            "write", {"operation": "dataset.create", "data": {"name": "refund-cases"}}
        )
    assert not read.isError, result_text(read)
    assert not written.isError, result_json(written)

    # Validated on the first request and served from the cache after it.
    (introspection,) = backend.sent(_INTROSPECT)
    assert introspection.headers.get("authorization") == f"Bearer {token}"
    (write,) = backend.writes()
    assert write.headers.get("authorization") == f"Bearer {token}"


@pytest.mark.anyio
async def test_an_expired_oauth_token_gets_the_401_a_host_refreshes_on(
    server: HttpServer, backend: StubBackend
) -> None:
    token = _oauth_token("expired-at-connect")
    backend.dead_bearers.add(token)

    response = await post_initialize(server, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["error"] == "invalid_token"
    assert 'error="invalid_token"' in response.headers.get("www-authenticate", "")
    # Refused after introspection, before anything reached a data route.
    assert [r.path for r in backend.requests] == [_INTROSPECT]


@pytest.mark.anyio
async def test_a_token_that_expires_mid_session_leads_the_host_to_refresh(
    server: HttpServer, backend: StubBackend
) -> None:
    """The sequence OPIK-8252 broke. The validation is cached, so the call
    after the token dies still reaches the backend and gets its 401. That
    answer has to tell the model to retry and drop the cached validation, so
    the retry is refused with the ``invalid_token`` a host refreshes on."""
    token = _oauth_token("expires-mid-session")
    async with http_session(server, bearer=token, workspace=None) as session:
        before = await session.call_tool(*_read_project())
        assert not before.isError, result_text(before)

        backend.dead_bearers.add(token)
        after = await session.call_tool(
            "write", {"operation": "dataset.create", "data": {"name": "refund-cases"}}
        )
    assert after.isError
    envelope = result_json(after)
    backend_error = envelope["backend_error"]
    assert isinstance(backend_error, dict)
    assert backend_error["status"] == 401
    assert OAUTH_TOKEN_EXPIRED_HINT in str(envelope["message"])

    retry = await post_initialize(server, headers={"Authorization": f"Bearer {token}"})
    assert retry.status_code == 401
    assert retry.json()["error"] == "invalid_token"


@pytest.mark.anyio
async def test_the_callers_credential_wins_over_the_servers_own() -> None:
    """A server that also holds a key and a workspace, as a misconfigured
    deployment might, still forwards the caller's. Falling back to the
    environment would run one user's call in another user's workspace."""
    with stub_with_http_server(
        OPIK_API_KEY="server-own-key", OPIK_WORKSPACE="server-own-workspace"
    ) as (backend, server):
        async with http_session(server, bearer="caller-api-key") as session:
            result = await session.call_tool(*_read_project())
    assert not result.isError, result_text(result)

    assert backend.requests, "the read reached no backend"
    for request in backend.requests:
        assert request.headers.get("authorization") == "Bearer caller-api-key", request.path
        assert request.headers.get("comet-workspace") == WORKSPACE, request.path
