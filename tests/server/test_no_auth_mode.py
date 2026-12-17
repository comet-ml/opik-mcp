"""OPIK_MCP_AUTH=none: the hosted server packaged with open-source Opik, whose
backend has no auth. A host connects with a bare URL, links follow the address
the request came in on, and the mode never coexists with OAuth."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import pytest
import respx
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

from opik_mcp.analytics import boot_props
from opik_mcp.config import Settings, get_settings
from opik_mcp.identity.context import inbound_authorization, inbound_workspace
from opik_mcp.read_list.ui_links import opik_ui_base
from opik_mcp.server.http.middleware import BearerAuthMiddleware

OSS_IN_CLUSTER_API = "http://backend:8080"


@pytest.fixture
def no_auth(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("OPIK_MCP_AUTH", "none")
    monkeypatch.setenv("OPIK_URL", OSS_IN_CLUSTER_API)
    monkeypatch.delenv("OPIK_MCP_AS_URL", raising=False)
    monkeypatch.delenv("OPIK_MCP_PUBLIC_UI_URL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _request(headers: dict[str, str]) -> Request:
    scope: Scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "scheme": "http",
        "server": ("opik-mcp", 8080),
        "client": ("10.0.0.7", 40000),
        "root_path": "",
        "http_version": "1.1",
        "extensions": {},
    }
    return Request(scope)


async def _unused_app(scope: Scope, receive: Receive, send: Send) -> None:
    raise AssertionError("dispatch() is driven directly; the wrapped app is never called")


async def _dispatch(headers: dict[str, str]) -> tuple[Response, dict[str, str | None]]:
    middleware = BearerAuthMiddleware(_unused_app, resource_metadata_url=None)
    seen: dict[str, str | None] = {}

    async def call_next(_request: Request) -> Response:
        seen["auth"] = inbound_authorization.get()
        seen["workspace"] = inbound_workspace.get()
        seen["ui_base"] = opik_ui_base(get_settings())
        return JSONResponse({"ok": True})

    response = await middleware.dispatch(_request(headers), call_next)
    return response, seen


@pytest.mark.anyio
@pytest.mark.usefixtures("no_auth")
async def test_a_request_without_credentials_is_served_and_sent_on_without_any() -> None:
    response, seen = await _dispatch({"host": "localhost:5173"})
    assert response.status_code == 200
    assert seen["auth"] is None


@pytest.mark.anyio
async def test_the_default_mode_still_refuses_a_request_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPIK_MCP_AUTH", raising=False)
    get_settings.cache_clear()
    response, seen = await _dispatch({"host": "localhost:5173"})
    assert response.status_code == 401, "OPIK_MCP_AUTH must default to required"
    assert seen == {}


@pytest.mark.anyio
@pytest.mark.usefixtures("no_auth")
async def test_links_follow_the_address_and_root_path_the_user_came_in_on() -> None:
    _, seen = await _dispatch(
        {
            "host": "opik-frontend:5173",
            "x-forwarded-host": "opik.example.com",
            "x-forwarded-proto": "https",
            "x-forwarded-prefix": "/opik/",
            "comet-workspace": "default",
        }
    )
    assert seen["ui_base"] == "https://opik.example.com/opik"
    assert seen["workspace"] == "default"


@pytest.mark.anyio
@pytest.mark.usefixtures("no_auth")
async def test_a_forged_host_header_is_dropped_and_links_fall_back() -> None:
    _, seen = await _dispatch({"host": "evil.example/path?x=1"})
    assert seen["ui_base"] == OSS_IN_CLUSTER_API


@pytest.mark.anyio
@pytest.mark.usefixtures("no_auth")
async def test_a_configured_public_url_wins_over_the_request_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPIK_MCP_PUBLIC_UI_URL", "https://opik.example.com/")
    get_settings.cache_clear()
    _, seen = await _dispatch({"host": "10.1.2.3:5173"})
    assert seen["ui_base"] == "https://opik.example.com"


@pytest.mark.usefixtures("no_auth")
def test_without_a_public_url_the_host_check_is_off_so_any_address_works() -> None:
    assert get_settings().dns_rebinding_protection_enabled is False


@pytest.mark.usefixtures("no_auth")
def test_a_public_url_leaves_the_host_check_off_for_agents_on_another_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPIK_MCP_PUBLIC_UI_URL", "https://opik.example.com/opik")
    assert Settings().dns_rebinding_protection_enabled is False


@pytest.mark.usefixtures("no_auth")
def test_a_written_host_list_turns_the_host_check_on_unless_it_is_switched_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPIK_MCP_ALLOWED_HOSTS", "opik.example.com")
    assert Settings().dns_rebinding_protection_enabled is True
    assert boot_props.dns_rebinding_protection(Settings()) == "true"
    monkeypatch.setenv("OPIK_MCP_DNS_REBINDING_PROTECTION", "false")
    assert Settings().dns_rebinding_protection_enabled is False


@pytest.mark.parametrize("value", ["opik.example.com", "ftp://opik.example.com", "https://"])
def test_a_public_url_no_browser_can_open_is_refused_at_startup(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("OPIK_MCP_PUBLIC_UI_URL", value)
    with pytest.raises(ValidationError, match="OPIK_MCP_PUBLIC_UI_URL"):
        Settings()


@pytest.mark.anyio
@pytest.mark.usefixtures("no_auth")
async def test_a_caller_with_a_key_has_that_key_sent_on() -> None:
    response, seen = await _dispatch(
        {"host": "localhost:5173", "authorization": "Bearer their-key"}
    )
    assert response.status_code == 200
    assert seen["auth"] == "Bearer their-key"


@pytest.mark.anyio
@pytest.mark.usefixtures("no_auth")
async def test_a_proxys_basic_auth_counts_as_no_credentials() -> None:
    response, seen = await _dispatch({"host": "localhost:5173", "authorization": "Basic dTpw"})
    assert response.status_code == 200
    assert seen["auth"] is None


@pytest.mark.anyio
@pytest.mark.usefixtures("no_auth")
async def test_readiness_asks_the_opik_backend_and_not_comet(
    http_client: httpx.AsyncClient,
) -> None:
    with respx.mock(assert_all_called=False) as mock:
        mock.head("https://www.comet.com").mock(side_effect=httpx.ConnectError("air-gapped"))
        backend = mock.head(OSS_IN_CLUSTER_API).mock(return_value=httpx.Response(404))
        ready = await http_client.get("/health/ready")
        backend.mock(side_effect=httpx.ConnectError("down"))
        not_ready = await http_client.get("/health/ready")
    assert (ready.status_code, not_ready.status_code) == (200, 503)


def test_no_auth_refuses_to_start_next_to_an_authorization_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPIK_MCP_AUTH", "none")
    monkeypatch.setenv("OPIK_MCP_AS_URL", "https://opik.example.com")
    with pytest.raises(ValidationError, match="OPIK_MCP_AS_URL"):
        Settings()


def test_no_auth_refuses_to_start_with_a_server_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPIK_MCP_AUTH", "none")
    monkeypatch.setenv("OPIK_API_KEY", "not-a-real-key")
    with pytest.raises(ValidationError, match="OPIK_API_KEY") as refused:
        Settings()
    assert "not-a" not in str(refused.value), "the refusal is logged and must not show the key"
