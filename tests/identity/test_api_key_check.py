"""An API key opik-backend could not check is refused as retryable, not let through.

The real ASGI app with the real check, and opik-backend mocked at the route it asks.
"""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
import respx

from opik_mcp.config import get_settings, opik_rest_base
from opik_mcp.identity import api_key

KEY_CANARY = "UNCHECKED-KEY-CANARY-51c7"

BACKEND_FAILURES: dict[str, httpx.Response | Exception] = {
    "500": httpx.Response(500),
    "503": httpx.Response(503),
    "timeout": httpx.ReadTimeout("slow"),
    "connection error": httpx.ConnectError("down"),
}

INITIALIZE: tuple[str, dict[str, object]] = (
    "initialize",
    {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
)
#: ``schema`` never calls the backend, so only this check can stop it.
CALL_SCHEMA: tuple[str, dict[str, object]] = (
    "tools/call",
    {"name": "schema", "arguments": {"operation": "dataset.create"}},
)


@pytest.fixture(autouse=True)
def _live_key_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("opik_mcp.server.http.middleware.check_api_key", api_key.check_api_key)


@pytest.fixture
def check_route() -> Iterator[respx.Route]:
    base = opik_rest_base(get_settings())
    with respx.mock(assert_all_called=False) as mock:
        yield mock.get(f"{base}/v1/private/auth/workspace")


async def _post(
    client: httpx.AsyncClient, request: tuple[str, dict[str, object]], *, key: str = KEY_CANARY
) -> httpx.Response:
    method, params = request
    return await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        headers={
            b"Authorization": f"Bearer {key}".encode(),
            b"Accept": b"application/json, text/event-stream",
        },
    )


def _assert_retryable_refusal(response: httpx.Response) -> None:
    assert response.status_code == 503, response.text
    assert int(response.headers["Retry-After"]) > 0
    assert "www-authenticate" not in response.headers
    assert response.json()["error"] == "temporarily_unavailable"


@pytest.mark.anyio
@pytest.mark.parametrize("request_body", [INITIALIZE, CALL_SCHEMA], ids=["initialize", "schema"])
@pytest.mark.parametrize("failure", list(BACKEND_FAILURES))
async def test_a_key_the_backend_could_not_check_is_refused_as_retryable(
    http_client: httpx.AsyncClient,
    check_route: respx.Route,
    failure: str,
    request_body: tuple[str, dict[str, object]],
) -> None:
    check_route.mock(side_effect=[BACKEND_FAILURES[failure]])

    _assert_retryable_refusal(await _post(http_client, request_body))
    assert check_route.called


@pytest.mark.anyio
async def test_a_key_is_refused_when_no_backend_is_configured_to_check_it(
    http_client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMET_URL_OVERRIDE", "")
    monkeypatch.delenv("OPIK_URL", raising=False)
    get_settings.cache_clear()
    assert opik_rest_base(get_settings()) is None

    _assert_retryable_refusal(await _post(http_client, INITIALIZE))


@pytest.mark.anyio
async def test_an_accepted_key_keeps_working_while_the_backend_fails(
    http_client: httpx.AsyncClient, check_route: respx.Route
) -> None:
    check_route.mock(side_effect=[httpx.Response(200), httpx.Response(500)])

    assert (await _post(http_client, INITIALIZE)).status_code == 200
    assert (await _post(http_client, INITIALIZE)).status_code == 200
    _assert_retryable_refusal(await _post(http_client, INITIALIZE, key="another-key"))


@pytest.mark.anyio
@pytest.mark.parametrize("key", ["refused-key", "ключ"], ids=["backend 401", "not ASCII"])
async def test_a_key_no_retry_can_fix_gets_401(
    http_client: httpx.AsyncClient, check_route: respx.Route, key: str
) -> None:
    check_route.mock(return_value=httpx.Response(401))

    response = await _post(http_client, INITIALIZE, key=key)

    assert response.status_code == 401, response.text
    assert response.json()["error"] == "invalid_token"


@pytest.mark.anyio
async def test_an_unchecked_key_is_logged_once_and_never_by_value(
    http_client: httpx.AsyncClient, check_route: respx.Route, caplog: pytest.LogCaptureFixture
) -> None:
    check_route.mock(return_value=httpx.Response(500))
    with caplog.at_level("WARNING"):
        await _post(http_client, INITIALIZE)

    [line] = [r.getMessage() for r in caplog.records if r.name == "opik_mcp.refusals"]
    assert line.startswith("refused reason=credential_unchecked "), line
    assert KEY_CANARY not in caplog.text
