"""OPIK_MCP_AUTH=none: the hosted server packaged with open-source Opik, whose
backend has no auth. A host connects with a bare URL, links follow the address
the request came in on, and the mode never coexists with OAuth."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import Receive, Scope, Send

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
def test_a_public_url_turns_the_host_check_on_for_its_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPIK_MCP_PUBLIC_UI_URL", "https://opik.example.com/opik")
    settings = Settings()
    assert settings.dns_rebinding_protection_enabled is True
    assert "opik.example.com" in settings.allowed_hosts_list
    assert "https://opik.example.com" in settings.allowed_origins_list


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
    with pytest.raises(ValidationError, match="OPIK_API_KEY"):
        Settings()
