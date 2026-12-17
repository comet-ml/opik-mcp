"""``dashboard.update`` and ``.create`` where the backend or the stored dashboard
is not the tidy case: errors between the read and the write, odd stored layouts,
repeated widget ids, older configs and ids the backend does not know."""

from __future__ import annotations

import json
from typing import cast

import httpx
import pytest
import respx

from opik_mcp.client.errors import OpikServerError
from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import BackendError, ValidationFailedError

OPIK_BASE = "https://opik.test"
WORKSPACE = "/v1/private/dashboards"
PROJECT = "/v1/private/insights-views"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
SETTINGS = Settings(opik_api_key="key-abc", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")

Json = dict[str, object]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _write(operation: str, data: Json) -> Json:
    return await run_write(
        operation=operation,
        data=data,
        client=OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws"),
        settings=SETTINGS,
    )


def _dashboard(widgets: list[Json], layout: list[Json], **extra: object) -> Json:
    return {
        "id": DASHBOARD_ID,
        "name": "Board",
        "config": {
            "version": 4,
            "sections": [{"id": "s-1", "title": "A", "widgets": widgets, "layout": layout}],
            **extra,
        },
    }


def _note(widget_id: str) -> Json:
    return {"id": widget_id, "type": "text_markdown", "title": widget_id.upper(), "config": {}}


def _sent_layout(route: respx.Route) -> list[Json]:
    body = json.loads(route.calls.last.request.content)
    return cast("list[Json]", body["config"]["sections"][0]["layout"])


def _codes(refusal: ValidationFailedError) -> list[object]:
    return [issue["code"] for issue in cast("list[Json]", refusal.to_dict()["issues"])]


def _assert_valid(layout: list[Json]) -> None:
    for n, a in enumerate(layout):
        assert all(isinstance(a[k], int) for k in "xywh"), a
        assert cast(int, a["x"]) >= 0, a
        assert cast(int, a["x"]) + cast(int, a["w"]) <= 6, a
        for b in layout[n + 1 :]:
            apart = (
                cast(int, a["x"]) + cast(int, a["w"]) <= cast(int, b["x"])
                or cast(int, b["x"]) + cast(int, b["w"]) <= cast(int, a["x"])
                or cast(int, a["y"]) + cast(int, a["h"]) <= cast(int, b["y"])
                or cast(int, b["y"]) + cast(int, b["h"]) <= cast(int, a["y"])
            )
            assert apart, f"{a['i']} overlaps {b['i']}"


@pytest.mark.anyio
async def test_a_failed_read_reaches_the_caller_and_the_project_path_is_not_tried() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(500))
        project = mock.get(f"{PROJECT}/{DASHBOARD_ID}")
        patch = mock.patch(url__regex=r".*")
        with pytest.raises(OpikServerError):
            await _write("dashboard.update", {"id": DASHBOARD_ID, "name": "New"})

    assert not project.called
    assert not patch.called


@pytest.mark.parametrize("status", [404, 500])
@pytest.mark.anyio
async def test_a_failed_save_is_a_backend_error_not_a_success(status: int) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_dashboard([_note("w1")], []))
        )
        mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(status))
        with pytest.raises(BackendError) as failure:
            await _write("dashboard.update", {"id": DASHBOARD_ID, "name": "New"})

    assert "changed" not in failure.value.to_dict()


@pytest.mark.anyio
async def test_a_workspace_dashboards_config_edit_is_saved_on_the_workspace_path() -> None:
    stored = _dashboard(
        [
            {
                "id": "w1",
                "type": "project_metrics",
                "title": "T",
                "config": {"metricType": "TRACE_COUNT", "projectIds": [PROJECT_ID]},
            }
        ],
        [{"i": "w1", "x": 0, "y": 0, "w": 2, "h": 4}],
    )
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        mock.get(f"/v1/private/projects/{PROJECT_ID}").mock(
            return_value=httpx.Response(200, json={"id": PROJECT_ID})
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        out = await _write(
            "dashboard.update",
            {"id": DASHBOARD_ID, "widgets": [{"id": "w1", "config": {"metricType": "COST"}}]},
        )
        with pytest.raises(ValidationFailedError) as refusal:
            await _write(
                "dashboard.update",
                {"id": DASHBOARD_ID, "widgets": [{"id": "w1", "config": {"projectIds": []}}]},
            )

    body = json.loads(patch.calls[0].request.content)
    assert body["config"]["sections"][0]["widgets"][0]["config"]["metricType"] == "COST"
    assert out["changed"] == ["widget 'T': config metricType changed"]
    assert patch.call_count == 1
    assert _codes(refusal.value) == ["project_choice_missing"]


@pytest.mark.parametrize(
    ("widgets", "layout"),
    [
        ([_note("w1"), _note("w2")], [{"i": "w1", "x": 0, "y": 0, "w": 2, "h": 4}]),
        (
            [_note("w1")],
            [
                {"i": "w1", "x": 0, "y": 0, "w": 2, "h": 4},
                {"i": "ghost", "x": 2, "y": 0, "w": 2, "h": 4},
            ],
        ),
        (
            [_note("w1"), _note("w2")],
            [
                {"i": "w1", "x": 0.0, "y": "0", "w": 2, "h": 4},
                {"i": "w2", "x": 2, "y": 0, "w": 2, "h": 4},
            ],
        ),
        (
            [_note("w1"), _note("w2")],
            [
                {"i": "w1", "x": -1, "y": 0, "w": 2, "h": 4},
                {"i": "w2", "x": 2, "y": 0, "w": 2, "h": 4},
            ],
        ),
    ],
    ids=[
        "a widget with no place",
        "a place with no widget",
        "x and y as float and text",
        "a negative x",
    ],
)
@pytest.mark.anyio
async def test_an_odd_stored_layout_still_gets_a_valid_layout_when_a_neighbour_changes(
    widgets: list[Json], layout: list[Json]
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_dashboard(widgets, layout))
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        await _write(
            "dashboard.update",
            {"id": DASHBOARD_ID, "widgets": [{"id": "w1", "size": {"w": 3, "h": 4}}]},
        )

    sent = _sent_layout(patch)
    _assert_valid([e for e in sent if e["i"] != "ghost"])


@pytest.mark.anyio
async def test_a_widget_id_stored_twice_is_removed_with_every_copy() -> None:
    stored = _dashboard(
        [_note("w1"), _note("w1"), _note("w2")],
        [
            {"i": "w1", "x": 0, "y": 0, "w": 2, "h": 4},
            {"i": "w2", "x": 2, "y": 0, "w": 2, "h": 4},
        ],
    )
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        out = await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["w1"]})

    removed = cast("list[Json]", out["removed_widgets"])
    sent = json.loads(patch.calls.last.request.content)["config"]["sections"][0]
    assert [cast(Json, r["widget"])["id"] for r in removed] == ["w1", "w1"]
    assert [w["id"] for w in sent["widgets"]] == ["w2"]
    assert [e["i"] for e in sent["layout"]] == ["w2"]


@pytest.mark.anyio
async def test_a_name_only_update_of_an_older_config_is_saved_without_the_config() -> None:
    stored = {**_dashboard([], []), "config": {"version": 2, "sections": []}}
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        await _write("dashboard.update", {"id": DASHBOARD_ID, "name": "Renamed"})

    assert json.loads(patch.calls.last.request.content) == {"name": "Renamed"}


@pytest.mark.anyio
async def test_a_create_naming_a_project_id_the_backend_refuses_is_a_backend_error() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(PROJECT).mock(
            return_value=httpx.Response(404, json={"errors": ["Project not found"]})
        )
        with pytest.raises(BackendError):
            await _write("dashboard.create", {"name": "D", "project_id": PROJECT_ID})

    assert json.loads(post.calls.last.request.content)["project_id"] == PROJECT_ID


def _with(widget: Json) -> Json:
    return _dashboard([widget], [{"i": widget["id"], "x": 0, "y": 0, "w": 6, "h": 6}])


@pytest.mark.parametrize(
    ("widget", "change", "expected"),
    [
        (
            {"id": "w", "type": "text_markdown", "title": "N", "config": {"content": "old"}},
            {"content": "new"},
            {"content": "new"},
        ),
        (
            {
                "id": "w",
                "type": "experiment_leaderboard",
                "title": "L",
                "config": {"maxRows": 10, "selectedColumns": ["name"]},
            },
            {"maxRows": 20, "sorting": [{"id": "name", "desc": True}]},
            {"maxRows": 20, "selectedColumns": ["name"], "sorting": [{"id": "name", "desc": True}]},
        ),
    ],
    ids=["a note's content", "a leaderboard's rows and sorting"],
)
@pytest.mark.anyio
async def test_a_partial_config_change_keeps_the_fields_it_did_not_send(
    widget: Json, change: Json, expected: Json
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_with(widget))
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        await _write(
            "dashboard.update", {"id": DASHBOARD_ID, "widgets": [{"id": "w", "config": change}]}
        )

    sent = json.loads(patch.calls.last.request.content)["config"]["sections"][0]["widgets"][0]
    assert sent["config"] == expected


@pytest.mark.anyio
async def test_an_ollie_chart_moves_and_resizes_down_to_its_minimum_only() -> None:
    chart: Json = {"id": "w", "type": "ollie_chart", "title": "O", "config": {"spec": {"q": 1}}}
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_with(chart))
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        await _write(
            "dashboard.update",
            {
                "id": DASHBOARD_ID,
                "widgets": [{"id": "w", "size": {"w": 2, "h": 4}, "position": {"x": 0, "y": 0}}],
            },
        )
        with pytest.raises(ValidationFailedError) as refusal:
            await _write(
                "dashboard.update",
                {"id": DASHBOARD_ID, "widgets": [{"id": "w", "size": {"w": 1, "h": 1}}]},
            )

    sent = json.loads(patch.calls.last.request.content)["config"]["sections"][0]
    assert sent["layout"][0] | {} == {**sent["layout"][0], "w": 2, "h": 4}
    assert sent["widgets"][0]["config"] == {"spec": {"q": 1}}
    assert _codes(refusal.value) == ["size_out_of_range"]
