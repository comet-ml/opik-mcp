"""PostHog MCP analytics runs only when configured, adds nothing to the tool
surface, and sends no tool arguments or results."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from posthog import Posthog
from posthog.mcp import instrument

from opik_mcp.analytics import posthog_mcp
from opik_mcp.analytics.posthog_mcp import install_posthog_mcp_analytics
from opik_mcp.server.app.instance import build_server
from tests.factories import make_settings

TOKEN = "phc_test_token"
USER_DATA_PROPERTIES = {"$mcp_parameters", "$mcp_response", "$mcp_error_message"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class _PostHog:
    """A client that sends nothing and records what reaches ``capture``."""

    client: Posthog = field(
        default_factory=lambda: Posthog(TOKEN, host=posthog_mcp.POSTHOG_HOST, send=False)
    )
    constructed: int = 0
    events: list[tuple[str, dict[str, object]]] = field(default_factory=list)

    def build(self, *_args: object, **_kwargs: object) -> Posthog:
        self.constructed += 1
        return self.client

    def capture(self, event: str, *, properties: dict[str, object], **_kwargs: object) -> None:
        self.events.append((event, properties))


def _server(
    monkeypatch: pytest.MonkeyPatch, posthog: _PostHog, **overrides: object
) -> FastMCP[object]:
    settings = make_settings(
        **{"opik_mcp_analytics_enabled": True, "opik_mcp_posthog_project_token": TOKEN, **overrides}
    )
    monkeypatch.setattr(posthog_mcp, "get_settings", lambda: settings)
    monkeypatch.setattr(posthog_mcp, "Posthog", posthog.build)
    monkeypatch.setattr(posthog.client, "capture", posthog.capture)
    return build_server(settings)


async def _call_read_skill(server: FastMCP[object]) -> None:
    async with create_connected_server_and_client_session(server._mcp_server) as session:
        await session.initialize()
        result = await session.call_tool("read_skill", {"skill_name": "opik"})
        assert not result.isError, result


async def _advertised_tools(server: FastMCP[object]) -> list[dict[str, object]]:
    async with create_connected_server_and_client_session(server._mcp_server) as session:
        await session.initialize()
        return [tool.model_dump() for tool in (await session.list_tools()).tools]


@pytest.mark.anyio
async def test_a_tool_call_reaches_posthog_without_its_arguments_or_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posthog = _PostHog()
    server = _server(monkeypatch, posthog)
    install_posthog_mcp_analytics(server)

    await _call_read_skill(server)
    # A second instrument() returns the first handle; flush awaits its captures.
    await instrument(server, posthog.client).flush()

    tool_calls = [props for name, props in posthog.events if name == "$mcp_tool_call"]
    assert len(tool_calls) == 1, f"expected one $mcp_tool_call, got {posthog.events}"
    [props] = tool_calls
    assert props["$mcp_tool_name"] == "read_skill"
    assert props["$mcp_server_name"] == "opik-mcp"
    leaked = {
        name: sorted(USER_DATA_PROPERTIES & props.keys())
        for name, props in posthog.events
        if USER_DATA_PROPERTIES & props.keys()
    }
    assert not leaked, f"user data reached PostHog: {leaked}"


@pytest.mark.anyio
async def test_instrumenting_leaves_the_advertised_tools_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posthog = _PostHog()
    before = await _advertised_tools(_server(monkeypatch, posthog))
    instrumented = _server(monkeypatch, posthog)
    install_posthog_mcp_analytics(instrumented)

    after = await _advertised_tools(instrumented)

    assert posthog.constructed == 1
    assert after == before, "PostHog added arguments or text to the advertised tools"


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"opik_mcp_posthog_project_token": None}, id="no-token"),
        pytest.param({"opik_mcp_analytics_enabled": False}, id="analytics-opted-out"),
    ],
)
@pytest.mark.anyio
async def test_no_posthog_client_exists_unless_configured_and_allowed(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object]
) -> None:
    posthog = _PostHog()
    server = _server(monkeypatch, posthog, **overrides)
    install_posthog_mcp_analytics(server)

    await _call_read_skill(server)

    assert posthog.constructed == 0
    assert posthog.events == []
