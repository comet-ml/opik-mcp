"""The analytics properties of a dashboard write: counts of what reached Opik as
buckets, the scope and the built-in widget types, and nothing the caller typed."""

from __future__ import annotations

import json
from typing import cast

import httpx
import pytest
import respx
from pydantic import BaseModel

from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write, write_facts
from opik_mcp.writes.errors import BackendError, ValidationFailedError
from opik_mcp.writes.operations.dashboard.layout import BUILT_IN_TYPES
from opik_mcp.writes.registry import WRITE_REGISTRY

OPIK_BASE = "https://opik.test"
WORKSPACE = "/v1/private/dashboards"
PROJECT = "/v1/private/insights-views"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
SETTINGS = Settings(opik_api_key="key-abc", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")
CANARY = "dashboard-facts-UNIQUE-CANARY-5b6c7d8e"

Json = dict[str, object]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _write(operation: str, data: Json, *, dry_run: bool = False) -> Json:
    return await run_write(
        operation=operation,
        data=data,
        dry_run=dry_run,
        client=OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws"),
        settings=SETTINGS,
    )


def _note(title: str) -> Json:
    return {"type": "text_markdown", "title": title, "config": {"content": CANARY}}


def _section(section_id: str, count: int) -> Json:
    ids = [f"{section_id}-w{n}" for n in range(1, count + 1)]
    return {
        "id": section_id,
        "title": section_id.upper(),
        "widgets": [
            {"id": i, "type": "text_markdown", "title": i.upper(), "config": {"content": "x"}}
            for i in ids
        ],
        "layout": [{"i": i, "x": 0, "y": n * 2, "w": 6, "h": 2} for n, i in enumerate(ids)],
    }


def _stored(*sections: Json, **extra: object) -> Json:
    return {
        "id": DASHBOARD_ID,
        "name": "Board",
        "config": {"version": 4, "sections": list(sections) or [_section("s1", 3)]},
        **extra,
    }


def _serve_workspace(stored: Json, *, patch_status: int = 200) -> None:
    respx.get(f"{OPIK_BASE}{WORKSPACE}/{DASHBOARD_ID}").mock(
        return_value=httpx.Response(200, json=stored)
    )
    respx.patch(f"{OPIK_BASE}{WORKSPACE}/{DASHBOARD_ID}").mock(
        return_value=httpx.Response(patch_status, json=stored)
    )


def _serve_create(path: str) -> None:
    respx.post(f"{OPIK_BASE}{path}").mock(
        return_value=httpx.Response(201, headers={"Location": f"{path}/{DASHBOARD_ID}"})
    )
    respx.get(f"{OPIK_BASE}{path}/{DASHBOARD_ID}").mock(
        return_value=httpx.Response(200, json=_stored())
    )


def _facts(**expected: str) -> Json:
    zeros = {
        "details_changed": "false",
        "sections_added_count": "0",
        "sections_renamed_count": "0",
        "sections_removed_count": "0",
        "widgets_added_count": "0",
        "widgets_changed_count": "0",
        "widgets_removed_count": "0",
        **{f"{widget_type}_widgets_added_count": "0" for widget_type in BUILT_IN_TYPES},
    }
    return {**zeros, **expected}


@pytest.mark.anyio
@respx.mock
async def test_a_created_workspace_dashboard_reports_its_scope_sizes_and_widget_types() -> None:
    _serve_create(WORKSPACE)

    await _write(
        "dashboard.create",
        {
            "name": CANARY,
            "workspace": True,
            "sections": [{"title": CANARY}, {"title": "Second"}],
            "widgets": [
                *[_note(f"{CANARY} {n}") for n in range(11)],
                {"type": "experiment_leaderboard", "title": "Runs"},
            ],
        },
    )

    assert write_facts() == _facts(
        dashboard_scope="workspace",
        sections_added_count="2",
        widgets_added_count=">10",
        text_markdown_widgets_added_count=">10",
        experiment_leaderboard_widgets_added_count="1",
    )
    assert CANARY not in json.dumps(write_facts())


@pytest.mark.anyio
@respx.mock
async def test_a_created_project_dashboard_without_sections_reports_its_one_default_section() -> (
    None
):
    respx.get(f"{OPIK_BASE}/v1/private/projects/{PROJECT_ID}").mock(
        return_value=httpx.Response(200, json={"id": PROJECT_ID, "name": "p"})
    )
    _serve_create(PROJECT)

    await _write("dashboard.create", {"name": "Board", "project_id": PROJECT_ID})

    assert write_facts() == _facts(dashboard_scope="project", sections_added_count="1")


@pytest.mark.anyio
@respx.mock
async def test_an_update_counts_a_new_widget_apart_from_a_changed_one() -> None:
    _serve_workspace(_stored())

    await _write(
        "dashboard.update",
        {"id": DASHBOARD_ID, "widgets": [_note("Added"), {"id": "s1-w1", "title": CANARY}]},
    )

    assert write_facts() == _facts(
        dashboard_scope="workspace",
        widgets_added_count="1",
        widgets_changed_count="1",
        text_markdown_widgets_added_count="1",
    )


@pytest.mark.anyio
@respx.mock
async def test_an_update_counts_removed_widgets_and_no_change_for_the_ones_that_moved_up() -> None:
    _serve_workspace(_stored())

    await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["s1-w1", "s1-w2"]})

    assert write_facts() == _facts(dashboard_scope="workspace", widgets_removed_count="2")


@pytest.mark.anyio
@respx.mock
async def test_widgets_removed_with_their_section_are_counted() -> None:
    _serve_workspace(_stored(_section("s1", 1), _section("s2", 11)))

    await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_sections": ["s2"]})

    assert write_facts() == _facts(
        dashboard_scope="workspace", sections_removed_count="1", widgets_removed_count=">10"
    )


@pytest.mark.anyio
@respx.mock
async def test_a_renamed_section_is_not_an_added_one() -> None:
    _serve_workspace(_stored())

    await _write("dashboard.update", {"id": DASHBOARD_ID, "sections": [{"id": "s1", "title": "B"}]})
    assert write_facts() == _facts(dashboard_scope="workspace", sections_renamed_count="1")

    await _write("dashboard.update", {"id": DASHBOARD_ID, "sections": [{"title": "New"}]})
    assert write_facts() == _facts(dashboard_scope="workspace", sections_added_count="1")


@pytest.mark.anyio
@respx.mock
async def test_a_small_count_is_sent_as_it_is_and_a_large_one_capped() -> None:
    _serve_workspace(_stored(_section("s1", 1)))

    await _write("dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note("A")]})
    one = write_facts()["widgets_added_count"]
    await _write(
        "dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note(f"N{n}") for n in range(9)]}
    )
    nine = write_facts()["widgets_added_count"]
    await _write(
        "dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note(f"N{n}") for n in range(10)]}
    )
    ten = write_facts()["widgets_added_count"]

    assert (one, nine, ten) == ("1", "9", "10")


@pytest.mark.anyio
@respx.mock
async def test_an_update_that_only_changes_sections_or_details_is_not_all_zeros() -> None:
    _serve_workspace(_stored(_section("s1", 1), _section("s2", 0), _section("s3", 0)))

    await _write(
        "dashboard.update",
        {
            "id": DASHBOARD_ID,
            "description": "What this shows",
            "sections": [{"id": "s1", "title": "Renamed"}, {"title": "New"}],
            "remove_sections": ["s2", "s3"],
        },
    )

    assert write_facts() == _facts(
        dashboard_scope="workspace",
        details_changed="true",
        sections_added_count="1",
        sections_renamed_count="1",
        sections_removed_count="2",
    )


@pytest.mark.anyio
@respx.mock
async def test_a_change_that_is_already_stored_is_not_counted() -> None:
    _serve_workspace(_stored())

    await _write(
        "dashboard.update",
        {"id": DASHBOARD_ID, "name": "Other", "widgets": [{"id": "s1-w1", "title": "S1-W1"}]},
    )
    assert write_facts() == _facts(dashboard_scope="workspace", details_changed="true")

    await _write(
        "dashboard.update",
        {
            "id": DASHBOARD_ID,
            "widgets": [{"id": "s1-w1", "title": "S1-W1"}, {"id": "s1-w2", "title": "New title"}],
        },
    )
    assert write_facts() == _facts(dashboard_scope="workspace", widgets_changed_count="1")


@pytest.mark.anyio
@respx.mock
async def test_a_stored_change_sent_beside_a_real_one_is_not_counted() -> None:
    _serve_workspace(_stored())

    await _write(
        "dashboard.update",
        {"id": DASHBOARD_ID, "widgets": [_note("Added"), {"id": "s1-w1", "title": "S1-W1"}]},
    )

    assert write_facts() == _facts(
        dashboard_scope="workspace",
        widgets_added_count="1",
        text_markdown_widgets_added_count="1",
    )


@pytest.mark.anyio
@respx.mock
async def test_a_named_widget_that_only_moved_up_after_a_removal_is_not_counted() -> None:
    _serve_workspace(_stored())

    await _write(
        "dashboard.update",
        {
            "id": DASHBOARD_ID,
            "remove_widgets": ["s1-w1"],
            "widgets": [{"id": "s1-w2", "title": "S1-W2"}],
        },
    )

    assert write_facts() == _facts(dashboard_scope="workspace", widgets_removed_count="1")


@pytest.mark.parametrize(
    "change",
    [
        {"id": "s1-w1", "size": {"w": 3, "h": 4}},
        {"id": "s1-w1", "section": "S2"},
    ],
)
@pytest.mark.anyio
@respx.mock
async def test_a_resize_and_a_move_each_count_as_a_change(change: Json) -> None:
    _serve_workspace(_stored(_section("s1", 3), _section("s2", 0)))

    await _write(
        "dashboard.update",
        {"id": DASHBOARD_ID, "widgets": [change], "remove_widgets": ["s1-w2"]},
    )

    assert write_facts() == _facts(
        dashboard_scope="workspace", widgets_changed_count="1", widgets_removed_count="1"
    )


@pytest.mark.anyio
@respx.mock
async def test_a_new_position_counts_as_a_change() -> None:
    narrow = _section("s1", 2)
    for entry in cast("list[Json]", narrow["layout"]):
        entry["w"] = 3
    _serve_workspace(_stored(narrow))

    await _write(
        "dashboard.update",
        {"id": DASHBOARD_ID, "widgets": [{"id": "s1-w2", "position": {"x": 3, "y": 0}}]},
    )

    assert write_facts() == _facts(dashboard_scope="workspace", widgets_changed_count="1")


@pytest.mark.anyio
@respx.mock
async def test_a_stored_layout_entry_with_an_odd_id_does_not_lose_the_facts() -> None:
    odd = _section("s2", 2)
    odd["layout"] = [*cast("list[Json]", odd["layout"]), {"i": {"a": 1}, "x": 0, "y": 9}]
    _serve_workspace(_stored(_section("s1", 1), odd))

    await _write(
        "dashboard.update", {"id": DASHBOARD_ID, "widgets": [{**_note("Added"), "section": "S1"}]}
    )

    assert write_facts()["widgets_added_count"] == "1"


@pytest.mark.anyio
@respx.mock
async def test_a_widget_id_stored_twice_is_counted_once_per_copy_removed() -> None:
    twice = _section("s2", 11)
    cast("list[Json]", twice["widgets"])[0]["id"] = "s1-w1"
    cast("list[Json]", twice["layout"])[0]["i"] = "s1-w1"
    _serve_workspace(_stored(_section("s1", 1), twice))

    await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_sections": ["s2"]})

    assert write_facts()["widgets_removed_count"] == ">10"


@pytest.mark.anyio
@respx.mock
async def test_a_change_to_a_widget_id_stored_twice_is_counted() -> None:
    twice = _section("s2", 1)
    cast("list[Json]", twice["widgets"])[0]["id"] = "s1-w1"
    cast("list[Json]", twice["layout"])[0]["i"] = "s1-w1"
    _serve_workspace(_stored(_section("s1", 1), twice))

    await _write(
        "dashboard.update", {"id": DASHBOARD_ID, "widgets": [{"id": "s1-w1", "title": "N"}]}
    )

    assert write_facts() == _facts(dashboard_scope="workspace", widgets_changed_count="1")


@pytest.mark.anyio
@respx.mock
async def test_a_project_dashboards_update_reports_the_project_scope() -> None:
    respx.get(f"{OPIK_BASE}{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(404))
    stored = _stored(project_id=PROJECT_ID)
    respx.get(f"{OPIK_BASE}{PROJECT}/{DASHBOARD_ID}").mock(
        return_value=httpx.Response(200, json=stored)
    )
    respx.patch(f"{OPIK_BASE}{PROJECT}/{DASHBOARD_ID}").mock(
        return_value=httpx.Response(200, json=stored)
    )

    await _write("dashboard.update", {"id": DASHBOARD_ID, "name": "Renamed"})

    assert write_facts() == _facts(dashboard_scope="project", details_changed="true")


@pytest.mark.anyio
@respx.mock
async def test_a_refused_write_leaves_no_facts() -> None:
    _serve_workspace(_stored())
    await _write("dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note("Added")]})
    assert write_facts()

    with pytest.raises(ValidationFailedError):
        await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["no-such"]})

    assert write_facts() == {}


@pytest.mark.anyio
@respx.mock
async def test_a_write_the_backend_refuses_leaves_no_facts() -> None:
    _serve_workspace(_stored(), patch_status=400)

    with pytest.raises(BackendError):
        await _write("dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note("Added")]})

    assert write_facts() == {}


@pytest.mark.parametrize(
    ("operation", "data"),
    [
        ("dashboard.create", {"name": "Board", "workspace": True, "widgets": [_note("Added")]}),
        ("dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note("Added")]}),
    ],
)
@pytest.mark.anyio
@respx.mock
async def test_a_dry_run_leaves_no_facts(operation: str, data: Json) -> None:
    _serve_workspace(_stored())
    await _write("dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note("Added")]})
    assert write_facts()

    await _write(operation, data, dry_run=True)

    assert write_facts() == {}


@pytest.mark.anyio
@respx.mock
async def test_an_operation_without_facts_reports_none() -> None:
    respx.post(url__regex=rf"{OPIK_BASE}/v1/private/.*").mock(return_value=httpx.Response(201))

    await _write(
        "comment.create",
        {"target": "trace", "target_id": "00000000-0000-0000-0000-000000000001", "text": "x"},
    )

    assert write_facts() == {}


@pytest.mark.anyio
@respx.mock
async def test_an_accepted_write_is_answered_as_accepted_when_its_facts_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    def broken(_items: list[BaseModel], _prepared: object) -> dict[str, str]:
        raise RuntimeError("facts failed")

    op = replace(WRITE_REGISTRY["dashboard.update"], facts_fn=broken)
    monkeypatch.setattr("opik_mcp.writes.dispatch.WRITE_REGISTRY", {"dashboard.update": op})
    _serve_workspace(_stored())

    answer = await _write("dashboard.update", {"id": DASHBOARD_ID, "widgets": [_note("Added")]})

    assert answer["ok"] is True
    assert write_facts() == {}


@pytest.mark.anyio
@respx.mock
async def test_the_write_tools_event_carries_the_facts_of_an_accepted_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from opik_mcp.server.tools.write import write

    events: list[tuple[str, dict[str, str]]] = []

    class _Recorder:
        def track_event(self, event_type: str, props: dict[str, str]) -> None:
            events.append((event_type, props))

    monkeypatch.setattr("opik_mcp.analytics.wrappers._client", _Recorder)
    monkeypatch.setattr("opik_mcp.writes.dispatch.get_settings", lambda: SETTINGS)
    respx.post(f"{OPIK_BASE}/api{WORKSPACE}").mock(
        return_value=httpx.Response(201, headers={"Location": f"{WORKSPACE}/{DASHBOARD_ID}"})
    )
    respx.get(f"{OPIK_BASE}/api{WORKSPACE}/{DASHBOARD_ID}").mock(
        return_value=httpx.Response(200, json=_stored())
    )

    await write(
        operation="dashboard.create",
        data={"name": CANARY, "workspace": True, "widgets": [_note(CANARY)]},
    )

    props = next(props for name, props in events if name == "opik_mcp_tool_called")
    assert props["success"] == "true"
    assert props["operation"] == "dashboard.create"
    assert props["dashboard_scope"] == "workspace"
    assert props["widgets_added_count"] == "1"
    assert props["text_markdown_widgets_added_count"] == "1"
    assert CANARY not in json.dumps(events)
