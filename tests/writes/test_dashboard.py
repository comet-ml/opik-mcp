"""``dashboard.create`` and ``.update`` through the dispatcher, against a mocked backend."""

from __future__ import annotations

import json
import pathlib
from typing import cast

import httpx
import pytest
import respx

from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import ValidationFailedError
from opik_mcp.writes.schema_tool import run_schema

OPIK_BASE = "https://opik.test"
WORKSPACE = "/v1/private/dashboards"
PROJECT = "/v1/private/insights-views"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
SETTINGS = Settings(opik_api_key="key-abc", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _client() -> OpikClient:
    return OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws")


async def _write(
    operation: str, data: dict[str, object], *, dry_run: bool = False
) -> dict[str, object]:
    return await run_write(
        operation=operation, data=data, client=_client(), settings=SETTINGS, dry_run=dry_run
    )


def _stored(*, project_id: str | None = PROJECT_ID, version: int = 4) -> dict[str, object]:
    data = json.loads((FIXTURES / "dashboard_record.json").read_text())
    data["project_id"] = project_id
    data["config"]["version"] = version
    return cast("dict[str, object]", data)


def _codes(refusal: ValidationFailedError) -> list[object]:
    issues = refusal.to_dict()["issues"]
    assert isinstance(issues, list)
    return [issue["code"] for issue in issues]


def _sent(route: respx.Route) -> dict[str, object]:
    body: dict[str, object] = json.loads(route.calls.last.request.content)
    return body


@pytest.mark.anyio
async def test_a_project_dashboard_is_created_in_the_project_named_with_one_overview_section() -> (
    None
):
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get("/v1/private/projects").mock(
            return_value=httpx.Response(
                200, json={"content": [{"id": PROJECT_ID, "name": "support-bot"}], "total": 1}
            )
        )
        post = mock.post(PROJECT).mock(
            side_effect=lambda request: httpx.Response(
                201, json={"id": DASHBOARD_ID, **json.loads(request.content)}
            )
        )
        out = await _write("dashboard.create", {"name": "Quality", "project_name": "support-bot"})

    body = _sent(post)
    assert body["project_id"] == PROJECT_ID
    config = body["config"]
    assert isinstance(config, dict)
    assert config["version"] == 4
    assert [s["title"] for s in config["sections"]] == ["Overview"]
    assert out["url"] == f"{OPIK_BASE}/ws/projects/{PROJECT_ID}/dashboards/{DASHBOARD_ID}"
    summary = out["backend_body"]
    assert isinstance(summary, dict)
    assert summary["sections"] == [{"id": config["sections"][0]["id"], "title": "Overview"}]


@pytest.mark.anyio
async def test_a_workspace_dashboard_is_created_with_the_sections_named() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(WORKSPACE).mock(
            return_value=httpx.Response(201, json={"id": DASHBOARD_ID, "name": "Costs"})
        )
        out = await _write(
            "dashboard.create",
            {
                "name": "Costs",
                "workspace": True,
                "sections": [{"title": "Spend"}, {"title": "Usage"}],
            },
        )

    body = _sent(post)
    assert "project_id" not in body
    config = body["config"]
    assert isinstance(config, dict)
    assert [s["title"] for s in config["sections"]] == ["Spend", "Usage"]
    assert out["url"] == f"{OPIK_BASE}/ws/dashboards/{DASHBOARD_ID}"


@pytest.mark.anyio
async def test_a_create_that_names_no_place_is_refused_so_the_agent_asks() -> None:
    with pytest.raises(ValidationFailedError) as refusal:
        await _write("dashboard.create", {"name": "Costs"})

    assert _codes(refusal.value) == ["place_missing"]


@pytest.mark.anyio
async def test_an_update_finds_a_project_dashboard_and_sends_its_whole_config() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(404))
        mock.get(f"{PROJECT}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=_stored()))
        patch = mock.patch(f"{PROJECT}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored())
        )
        out = await _write(
            "dashboard.update",
            {"id": DASHBOARD_ID, "name": "Renamed", "remove_widgets": ["w-view"]},
        )

    body = _sent(patch)
    assert body["name"] == "Renamed"
    config = body["config"]
    assert isinstance(config, dict)
    assert [w["id"] for w in config["sections"][0]["widgets"]] == ["w-text"]
    assert [e["i"] for e in config["sections"][0]["layout"]] == ["w-text"]
    assert out["removed_widgets"] == [
        {
            "section": "Overview",
            "widget": {
                "id": "w-view",
                "type": "view",
                "title": "Custom",
                "config": {"view_id": "v"},
            },
            "layout": {"i": "w-view", "x": 0, "y": 0, "w": 2, "h": 4},
        }
    ]
    assert "reload" in str(out["note"])
    assert out["url"] == f"{OPIK_BASE}/ws/projects/{PROJECT_ID}/dashboards/{DASHBOARD_ID}"


@pytest.mark.anyio
async def test_a_name_only_update_sends_no_config() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored(project_id=None))
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored(project_id=None))
        )
        await _write("dashboard.update", {"id": DASHBOARD_ID, "description": "Weekly"})

    assert _sent(patch) == {"description": "Weekly"}


@pytest.mark.anyio
async def test_an_edit_that_cannot_apply_is_refused_and_nothing_is_sent() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored())
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}")
        with pytest.raises(ValidationFailedError) as refusal:
            await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["w-gone"]})

    assert not patch.called
    assert _codes(refusal.value) == ["widget_not_found"]


@pytest.mark.parametrize(
    ("stored", "code"),
    [(None, "dashboard_not_found"), (_stored(version=3), "config_outdated")],
)
@pytest.mark.anyio
async def test_a_missing_or_outdated_dashboard_is_refused(
    stored: dict[str, object] | None, code: str
) -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        found = httpx.Response(200, json=stored) if stored else httpx.Response(404)
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=found)
        mock.get(f"{PROJECT}/{DASHBOARD_ID}").mock(return_value=httpx.Response(404))
        with pytest.raises(ValidationFailedError) as refusal:
            await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["w-text"]})

    assert _codes(refusal.value) == [code]


@pytest.mark.anyio
async def test_a_dry_run_reads_nothing_and_says_what_it_did_not_check() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        out = await _write(
            "dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["w-text"]}, dry_run=True
        )
        assert not mock.calls

    would_call = out["would_call"]
    assert isinstance(would_call, dict)
    assert would_call["method"] == "PATCH"
    assert would_call.get("note")


@pytest.mark.parametrize(
    ("operation", "data", "has_note"),
    [
        ("dashboard.update", {"id": DASHBOARD_ID, "name": "Renamed"}, True),
        ("dashboard.update", {"id": DASHBOARD_ID, "remove_sections": ["s-1"]}, True),
        ("dashboard.create", {"name": "D", "project_id": PROJECT_ID}, False),
        ("dashboard.create", {"name": "D", "project_name": "support-bot"}, True),
        (
            "dashboard.create",
            {
                "name": "D",
                "workspace": True,
                "widgets": [{"type": "text_markdown", "title": "N", "config": {"content": "x"}}],
            },
            True,
        ),
    ],
    ids=["update name only", "update config", "create by id", "create by name", "create widgets"],
)
@pytest.mark.anyio
async def test_a_dry_run_notes_only_where_the_live_request_differs(
    operation: str, data: dict[str, object], has_note: bool
) -> None:
    out = await _write(operation, data, dry_run=True)

    would_call = out["would_call"]
    assert isinstance(would_call, dict)
    assert bool(would_call.get("note")) is has_note


@pytest.mark.parametrize(
    ("version", "code"),
    [
        (5, "config_unknown"),
        (True, "config_unknown"),
        ("4", "config_unknown"),
        (10**400, "config_unknown"),
        (None, "config_outdated"),
        (3.0, "config_outdated"),
    ],
)
@pytest.mark.anyio
async def test_a_config_version_is_older_only_when_the_ui_would_migrate_it(
    version: object, code: str
) -> None:
    stored = _stored()
    config = stored["config"]
    assert isinstance(config, dict)
    config["version"] = version
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        with pytest.raises(ValidationFailedError) as refusal:
            await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["w-text"]})

    (issue,) = refusal.value.to_dict()["issues"]
    assert issue["code"] == code


@pytest.mark.anyio
async def test_a_low_place_that_packs_back_to_the_widgets_place_sends_nothing() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored())
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}")
        with pytest.raises(ValidationFailedError) as refusal:
            await _write(
                "dashboard.update",
                {"id": DASHBOARD_ID, "widgets": [{"id": "w-text", "position": {"x": 2, "y": 8}}]},
            )

    assert not patch.called
    assert refusal.value.to_dict()["issues"][0]["code"] == "update_empty"


@pytest.mark.anyio
async def test_an_update_to_values_already_stored_sends_nothing_and_says_so() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored())
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}")
        with pytest.raises(ValidationFailedError) as refusal:
            await _write(
                "dashboard.update",
                {
                    "id": DASHBOARD_ID,
                    "name": "Support quality",
                    "widgets": [{"id": "w-text", "title": "Notes"}],
                },
            )

    assert not patch.called
    assert refusal.value.to_dict()["issues"][0]["code"] == "update_empty"


@pytest.mark.anyio
async def test_an_update_sends_only_what_differs_from_the_stored_dashboard() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json={**_stored(), "description": "Weekly"})
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored())
        )
        out = await _write(
            "dashboard.update",
            {
                "id": DASHBOARD_ID,
                "name": "Support quality",
                "description": "",
                "widgets": [{"id": "w-text", "title": "Notes"}],
            },
        )

    assert _sent(patch) == {"description": ""}
    assert out["changed"] == ["description cleared"]


@pytest.mark.anyio
async def test_an_answer_names_only_what_the_backend_sent_back() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored())
        )
        mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        out = await _write("dashboard.update", {"id": DASHBOARD_ID, "name": "Renamed"})

    assert out["backend_body"] == {
        "kind": "workspace",
        "id": DASHBOARD_ID,
        "project_id": PROJECT_ID,
    }


@pytest.mark.anyio
async def test_a_create_naming_both_project_spellings_gets_the_shared_refusal() -> None:
    with pytest.raises(ValidationFailedError) as refusal:
        await _write(
            "dashboard.create",
            {"name": "d", "project_id": PROJECT_ID, "project_name": "support-bot"},
            dry_run=True,
        )

    assert refusal.value.to_dict()["issues"][0]["code"] == "project_xor"


@pytest.mark.anyio
async def test_a_config_that_is_not_an_object_is_not_called_older() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json={**_stored(), "config": "broken"})
        )
        with pytest.raises(ValidationFailedError) as refusal:
            await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["w-text"]})

    answer = refusal.value.to_dict()
    assert answer["issues"][0]["code"] == "config_unknown"
    assert "empty" in str(answer["message"])


@pytest.mark.anyio
async def test_an_empty_description_clears_it_and_counts_as_a_change() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json={**_stored(), "description": "Old"})
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        out = await _write("dashboard.update", {"id": DASHBOARD_ID, "description": ""})

    assert _sent(patch) == {"description": ""}
    assert out["changed"] == ["description cleared"]


@pytest.mark.parametrize(
    ("sent_type", "code"), [("text_markdown", None), ("view", "widget_type_fixed")]
)
@pytest.mark.anyio
async def test_a_widgets_own_type_sent_back_is_ignored_and_another_refused(
    sent_type: str, code: str | None
) -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored())
        )
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        data: dict[str, object] = {
            "id": DASHBOARD_ID,
            "widgets": [{"id": "w-text", "type": sent_type, "title": "New"}],
        }
        if code is None:
            out = await _write("dashboard.update", data)
            assert out["changed"] == ["widget 'New': retitled 'New'"]
            return
        with pytest.raises(ValidationFailedError) as refusal:
            await _write("dashboard.update", data)

    assert not patch.called
    assert _codes(refusal.value) == [code]
    assert "remove" not in str(refusal.value.to_dict()["message"]).lower()


@pytest.mark.anyio
async def test_a_row_with_a_key_the_server_does_not_take_is_refused_naming_it() -> None:
    stored = _stored()
    config = cast("dict[str, list[dict[str, list[object]]]]", stored["config"])
    section = config["sections"][0]
    section["widgets"].append(
        {
            "id": "w-cost",
            "type": "project_metrics",
            "title": "Cost",
            "config": {"metricType": "COST"},
        }
    )
    section["layout"].append({"i": "w-cost", "x": 0, "y": 4, "w": 2, "h": 4})
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}")
        with pytest.raises(ValidationFailedError) as refusal:
            await _write(
                "dashboard.update",
                {
                    "id": DASHBOARD_ID,
                    "widgets": [
                        {
                            "id": "w-cost",
                            "config": {
                                "traceFilters": [
                                    {"field": "name", "operator": "=", "value": "x", "xRow": 1}
                                ]
                            },
                        }
                    ],
                },
            )

    assert not patch.called
    message = str(refusal.value.to_dict()["message"])
    assert "xRow" in message
    assert "a filter row takes field, operator, key, value" in message


@pytest.mark.anyio
async def test_a_widget_stored_without_a_place_is_given_one_when_its_section_is_touched() -> None:
    stored = _stored()
    config = cast("dict[str, list[dict[str, list[object]]]]", stored["config"])
    config["sections"][0]["widgets"].append(
        {"id": "w-lost", "type": "text_markdown", "title": "Lost", "config": {"content": "x"}}
    )
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        patch = mock.patch(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        out = await _write(
            "dashboard.update",
            {"id": DASHBOARD_ID, "widgets": [{"id": "w-text", "title": "Renamed"}]},
        )

    sent = cast("dict[str, list[dict[str, list[dict[str, object]]]]]", _sent(patch)["config"])
    lost = next(e for e in sent["sections"][0]["layout"] if e["i"] == "w-lost")
    # x 0 at the bottom, at the type's minimum size, as the grid adds a child it has no
    # place for and the editor's normalizeLayout sizes it.
    assert (lost["x"], lost["w"], lost["h"]) == (0, 1, 4)
    assert any(
        line.startswith("widget 'Lost': given a place")
        for line in cast("list[str]", out["changed"])
    )


@pytest.mark.parametrize(
    "given",
    ["Support quality", "https://opik.test/ws/dashboards/x", f"opik://dashboards/{DASHBOARD_ID}"],
    ids=["a name", "a link", "a URI"],
)
@pytest.mark.anyio
async def test_an_update_id_that_is_not_a_uuid_says_where_the_id_comes_from(given: str) -> None:
    with pytest.raises(ValidationFailedError) as refusal:
        await _write("dashboard.update", {"id": given, "name": "N"}, dry_run=True)

    assert _codes(refusal.value) == ["dashboard_id_invalid"]
    assert "read('dashboard'" in str(refusal.value.to_dict())


@pytest.mark.anyio
async def test_an_older_dashboard_is_refused_with_the_read_that_gives_its_link() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json=_stored(version=3))
        )
        with pytest.raises(ValidationFailedError) as refusal:
            await _write("dashboard.update", {"id": DASHBOARD_ID, "remove_widgets": ["w-text"]})

    assert _codes(refusal.value) == ["config_outdated"]
    assert f"read('dashboard', '{DASHBOARD_ID}')" in str(refusal.value.to_dict()["message"])


@pytest.mark.anyio
async def test_an_empty_stored_project_id_is_not_looked_up() -> None:
    stored = _stored()
    config = cast("dict[str, list[dict[str, list[object]]]]", stored["config"])
    config["sections"][0]["widgets"].append(
        {
            "id": "w-card",
            "type": "project_stats_card",
            "title": "Card",
            "config": {"projectId": "", "source": "traces", "metric": "trace_count"},
        }
    )
    config["sections"][0]["layout"].append({"i": "w-card", "x": 0, "y": 4, "w": 1, "h": 2})
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{PROJECT}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(404))
        lookup = mock.get(url__regex=r".*/v1/private/projects/.*")
        mock.patch(f"{PROJECT}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        await _write(
            "dashboard.update",
            {
                "id": DASHBOARD_ID,
                "widgets": [{"id": "w-card", "config": {"metric": "error_count"}}],
            },
        )

    assert not lookup.called


@pytest.mark.anyio
async def test_a_new_widgets_row_with_an_unknown_key_is_refused_naming_it() -> None:
    with pytest.raises(ValidationFailedError) as refusal:
        await _write(
            "dashboard.create",
            {
                "name": "d",
                "project_id": PROJECT_ID,
                "widgets": [
                    {
                        "type": "experiment_leaderboard",
                        "title": "L",
                        "config": {"sorting": [{"id": "name", "xRow": 1}]},
                    }
                ],
            },
            dry_run=True,
        )

    message = json.dumps(refusal.value.to_dict())
    assert "xRow" in message
    assert "a sort row takes id, desc" in message


@pytest.mark.parametrize(
    ("widget", "code"),
    [
        (
            {
                "type": "project_metrics",
                "title": "Cost",
                "config": {"metricType": "COST", "breakdown": {"field": "model"}},
            },
            "breakdown_not_for_metric",
        ),
        (
            {
                "type": "text_markdown",
                "title": "N",
                "config": {"content": "x"},
                "size": {"w": 1, "h": 1},
            },
            "size_out_of_range",
        ),
        (
            {
                "type": "project_metrics",
                "title": "T",
                "config": {"traceFilters": [{"field": "nope", "operator": "=", "value": "a"}]},
            },
            "filter_field_unknown",
        ),
    ],
    ids=["breakdown for another metric", "below the minimum size", "unknown filter field"],
)
@pytest.mark.anyio
async def test_an_update_dry_run_refuses_a_new_widget_a_create_would_refuse(
    widget: dict[str, object], code: str
) -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        with pytest.raises(ValidationFailedError) as refusal:
            await _write(
                "dashboard.update", {"id": DASHBOARD_ID, "widgets": [widget]}, dry_run=True
            )
        assert not mock.calls

    assert _codes(refusal.value) == [code]


@pytest.mark.parametrize("key", ["projectIds", "allProjects"])
@pytest.mark.anyio
async def test_a_null_project_key_clears_the_project_choice(key: str) -> None:
    stored = _stored()
    config = cast("dict[str, list[dict[str, list[object]]]]", stored["config"])
    config["sections"][0]["widgets"].append(
        {
            "id": "w-cost",
            "type": "project_metrics",
            "title": "Cost",
            "config": {"metricType": "COST", "projectIds": [PROJECT_ID], "allProjects": False},
        }
    )
    config["sections"][0]["layout"].append({"i": "w-cost", "x": 0, "y": 4, "w": 2, "h": 4})
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{WORKSPACE}/{DASHBOARD_ID}").mock(return_value=httpx.Response(404))
        mock.get(f"{PROJECT}/{DASHBOARD_ID}").mock(return_value=httpx.Response(200, json=stored))
        patch = mock.patch(f"{PROJECT}/{DASHBOARD_ID}").mock(return_value=httpx.Response(204))
        await _write(
            "dashboard.update",
            {"id": DASHBOARD_ID, "widgets": [{"id": "w-cost", "config": {key: None}}]},
        )

    sent = cast("dict[str, list[dict[str, list[dict[str, object]]]]]", _sent(patch)["config"])
    widget_config = cast("dict[str, object]", sent["sections"][0]["widgets"][-1]["config"])
    assert (widget_config.get("projectIds"), widget_config.get("allProjects")) == ([], False)


def test_the_update_schema_says_to_send_one_call_per_dashboard() -> None:
    """Two updates of one dashboard at once both read it, and the second overwrites the
    first; the schema is where an agent learns that before it sends them."""
    description = str(run_schema("dashboard.update")["schema"].get("description", ""))

    assert "one call" in description
    assert "overwrites" in description
    assert "\n" not in description
