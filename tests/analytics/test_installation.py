"""The packaged server reports under the id of its open-source Opik."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from opik_mcp.analytics.client import AnalyticsClient
from tests.factories import make_settings

STATS_URL = "https://stats.comet.com/notify/event/"
ID_URL = "http://opik-backend:8080/v1/internal/usage/installation-id"
# Upper case, as `uuidgen` on macOS writes it: it must reach the events unchanged.
INSTALLATION_ID = "0193F7A6-5C1E-4A52-9D39-3F1C6F5A2B10"


def _client(**overrides: object) -> AnalyticsClient:
    values: dict[str, object] = {
        "opik_mcp_analytics_enabled": True,
        "opik_api_key": None,
        "opik_mcp_as_url": None,
        "opik_mcp_auth": "none",
        "opik_url": "http://opik-backend:8080",
        **overrides,
    }
    return AnalyticsClient(make_settings(**values), retry_backoff_s=(0.0,))


def _send(client: AnalyticsClient, count: int = 1) -> None:
    try:
        for _ in range(count):
            client.track_event("opik_mcp_test", {})
        client.flush()
    finally:
        client.close()


def _sent(route: respx.Route) -> list[tuple[str, str, str]]:
    """``(user_id, install_id, install_id_kind)`` of each event."""
    events = [json.loads(call.request.content) for call in route.calls]
    return [
        (
            event["user_id"],
            event["event_properties"]["install_id"],
            event["event_properties"]["install_id_kind"],
        )
        for event in events
    ]


@respx.mock
def test_events_carry_the_id_opik_reports_under__asked_once() -> None:
    stats = respx.post(STATS_URL).mock(return_value=httpx.Response(200))
    lookup = respx.get(ID_URL).mock(
        return_value=httpx.Response(200, json={"installation_id": INSTALLATION_ID})
    )

    _send(_client(), count=2)

    assert lookup.call_count == 1
    assert _sent(stats) == [(INSTALLATION_ID, INSTALLATION_ID, "opik")] * 2


@respx.mock
@pytest.mark.parametrize(
    "failure",
    [
        httpx.ConnectError("not up yet"),
        httpx.Response(404),
        httpx.Response(200, text="<html></html>"),
        httpx.Response(200, json={"installation_id": None}),
    ],
    ids=["unreachable", "none-stored-or-older-opik", "not-json", "null"],
)
def test_no_id_yet__the_event_still_goes_out__and_the_next_one_asks_again(
    failure: httpx.Response | Exception,
) -> None:
    stats = respx.post(STATS_URL).mock(return_value=httpx.Response(200))
    respx.get(ID_URL).mock(
        side_effect=[failure, httpx.Response(200, json={"installation_id": INSTALLATION_ID})]
    )

    _send(_client(), count=2)

    (user_id, install_id, kind), second = _sent(stats)
    assert kind != "opik"
    assert user_id == install_id
    assert second == (INSTALLATION_ID, INSTALLATION_ID, "opik")


@respx.mock
def test_a_new_container_is_not_reported_as_a_new_install() -> None:
    stats = respx.post(STATS_URL).mock(return_value=httpx.Response(200))
    respx.get(ID_URL).respond(200, json={"installation_id": INSTALLATION_ID})
    client = _client()

    client.track_event("opik_mcp_tool_called", {"install_id_freshly_generated": "true"})
    client.flush()
    client.close()

    properties = json.loads(stats.calls.last.request.content)["event_properties"]
    assert properties["install_id_freshly_generated"] == "false"


@respx.mock
def test_a_server_with_sign_in__never_asks() -> None:
    stats = respx.post(STATS_URL).mock(return_value=httpx.Response(200))
    lookup = respx.get(ID_URL)

    _send(_client(opik_mcp_auth="required"))

    assert not lookup.called
    assert _sent(stats)[0][2] != "opik"


@respx.mock
def test_analytics_off__never_asks() -> None:
    lookup = respx.get(ID_URL)

    _send(_client(opik_mcp_analytics_enabled=False))

    assert not lookup.called
