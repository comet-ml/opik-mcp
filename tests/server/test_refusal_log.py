"""Each refused request leaves one warning line that names the caller, never its key."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from mcp.server.fastmcp.exceptions import ToolError
from starlette.types import Message, Receive, Scope, Send

from opik_mcp.client.base import uuid_segment
from opik_mcp.client.errors import UnsafePathError
from opik_mcp.read_list.read_tool import run_read
from opik_mcp.server.http.middleware import AuthRejectionMiddleware
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import ValidationFailedError
from tests.factories import make_settings

TOKEN_CANARY = "REFUSAL-LOG-CANARY-7d41"


def _refusal_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "opik_mcp.refusals"]


def test_a_rejected_bearer_is_logged_with_the_proxy_appended_address_and_no_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 401, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_message: Message) -> None:
        return None

    scope: Scope = {
        "type": "http",
        "path": "/mcp",
        "client": ("10.0.0.5", 443),
        "headers": [
            (b"authorization", f"Bearer {TOKEN_CANARY}".encode()),
            (b"x-forwarded-for", b"6.6.6.6, 203.0.113.7"),
            (b"user-agent", b'probe\n"injected'),
        ],
    }
    middleware = AuthRejectionMiddleware(
        app, settings=make_settings(opik_mcp_analytics_enabled=False)
    )
    with caplog.at_level("WARNING", logger="opik_mcp.refusals"):
        asyncio.run(middleware(scope, receive, send))

    [line] = _refusal_lines(caplog)
    assert line.startswith("refused reason=token_rejected client=203.0.113.7 peer=10.0.0.5 "), line
    assert TOKEN_CANARY not in line, line
    assert "\n" not in line, line


@pytest.mark.parametrize(
    ("refused_id", "reason"),
    [
        ("../../v1/private/workspaces", "unsafe_path"),
        ("%252e%252e%252fetc", "unsafe_path"),
        ("file:///etc/passwd", "unsafe_path"),
        ("abc%00def", "unsafe_path"),
        ("checkout flow v1.2", "not_uuid"),
    ],
)
def test_a_refused_id_counts_as_a_probe_only_when_it_reads_as_a_path(
    caplog: pytest.LogCaptureFixture, refused_id: str, reason: str
) -> None:
    with caplog.at_level("WARNING", logger="opik_mcp.refusals"), pytest.raises(UnsafePathError):
        uuid_segment(refused_id, what="trace")

    [line] = _refusal_lines(caplog)
    assert line.startswith(f"refused reason={reason} "), line


PROBE = "../../v1/private/workspaces"


def _score_with_target(target_id: str) -> Callable[[], Awaitable[object]]:
    data = {"target": "span", "target_id": target_id, "name": "h", "value": 0.5}
    return lambda: run_write(operation="score.create", data=data)


@pytest.mark.parametrize(
    ("refused_call", "refusal"),
    [
        (_score_with_target(PROBE), ValidationFailedError),
        (lambda: run_read("agent_insights_issue", "x", project_id=PROBE), ToolError),
        (lambda: run_read("trace", f"opik://{PROBE}"), ToolError),
    ],
    ids=["write target_id", "project_id", "opik uri"],
)
@pytest.mark.anyio
async def test_an_id_refused_before_any_backend_call_is_logged_too(
    caplog: pytest.LogCaptureFixture,
    refused_call: Callable[[], Awaitable[object]],
    refusal: type[Exception],
) -> None:
    with caplog.at_level("WARNING", logger="opik_mcp.refusals"), pytest.raises(refusal):
        await refused_call()

    [line] = _refusal_lines(caplog)
    assert line.startswith("refused reason=unsafe_path "), line
