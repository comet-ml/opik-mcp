"""Every dashboard refusal through the dispatcher, the door a caller uses: the
issue's code and field, and that nothing was sent."""

from __future__ import annotations

import copy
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

OPIK_BASE = "https://opik.test"
DASHBOARD_ID = "0193a300-0000-7000-8000-00000000d001"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
SETTINGS = Settings(opik_api_key="k", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")

Json = dict[str, object]

FIXTURES = pathlib.Path(__file__).parent / "fixtures"


def _stored() -> Json:
    data = json.loads((FIXTURES / "dashboard_with_each_widget_type.json").read_text())
    return cast("Json", data)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _refusal(operation: str, data: Json) -> Json:
    """The single issue of a refused write, after checking that nothing was written."""
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"/v1/private/dashboards/{DASHBOARD_ID}").mock(
            return_value=httpx.Response(200, json={"id": DASHBOARD_ID, "config": _stored()})
        )
        mock.get("/v1/private/projects").mock(
            return_value=httpx.Response(200, json={"content": [], "total": 0})
        )
        writes = [
            mock.patch(url__regex=r".*/v1/private/(dashboards|insights-views)/.*"),
            mock.post(url__regex=r".*/v1/private/(dashboards|insights-views)$"),
        ]
        client = OpikClient(base_url=OPIK_BASE, api_key="k", workspace="ws")
        with pytest.raises(ValidationFailedError) as refusal:
            await run_write(
                operation=operation, data=copy.deepcopy(data), client=client, settings=SETTINGS
            )
    assert not any(route.called for route in writes), "a refused write sent something"
    issues = cast("list[Json]", refusal.value.to_dict()["issues"])
    assert len(issues) == 1, issues
    return issues[0]


def _update(**fields: object) -> Json:
    return {"id": DASHBOARD_ID, **fields}


def _create(**fields: object) -> Json:
    return {"name": "d", "workspace": True, **fields}


UPDATE_REFUSALS: list[tuple[str, Json, str, str]] = [
    (
        "a size past the grid beside a bad height",
        _update(widgets=[{"id": "w1", "size": {"w": 7, "h": "a"}}]),
        "size_out_of_range",
        "widgets",
    ),
    (
        "a size past the grid beside an unknown key",
        _update(widgets=[{"id": "w1", "size": {"w": 7, "h": 4, "z": 1}}]),
        "size_out_of_range",
        "widgets",
    ),
    (
        "a place above the grid beside a bad column",
        _update(widgets=[{"id": "w1", "position": {"x": "a", "y": -1}}]),
        "position_out_of_range",
        "widgets",
    ),
    ("widget not found", _update(remove_widgets=["nope"]), "widget_not_found", "remove_widgets[0]"),
    (
        "section not found",
        _update(remove_sections=["nope"]),
        "section_not_found",
        "remove_sections[0]",
    ),
    ("last section", _update(remove_sections=["s1", "s2"]), "last_section", "remove_sections"),
    (
        "unknown target section",
        _update(widgets=[{"id": "w1", "section": "Z"}]),
        "section_not_found",
        "widgets[0].section",
    ),
    (
        "section named twice",
        _update(sections=[{"id": "s2", "title": "C"}, {"id": "s2", "title": "D"}]),
        "section_repeated",
        "sections[1].id",
    ),
    ("new section title taken", _update(sections=[{"title": "B"}]), "section_exists", "sections"),
    (
        "rename to a taken title",
        _update(sections=[{"id": "s2", "title": "A"}]),
        "section_exists",
        "sections",
    ),
    (
        "same widget twice",
        _update(widgets=[{"id": "w1", "title": "X"}, {"id": "w1", "title": "Y"}]),
        "widget_repeated",
        "widgets[1].id",
    ),
    (
        "changed and removed",
        _update(widgets=[{"id": "w1", "title": "X"}], remove_widgets=["w1"]),
        "widget_repeated",
        "widgets[0].id",
    ),
    ("nothing in an entry", _update(widgets=[{"id": "w1"}]), "widget_change_empty", "widgets"),
    ("nothing at all", _update(widgets=[]), "update_empty", ""),
    (
        "values already stored",
        _update(widgets=[{"id": "w1", "title": "Notes"}]),
        "update_empty",
        "id",
    ),
    (
        "size below minimum",
        _update(widgets=[{"id": "w2", "size": {"w": 1, "h": 4}}]),
        "size_out_of_range",
        "widgets[0].size",
    ),
    (
        "past the right edge",
        _update(widgets=[{"id": "w1", "position": {"x": 5, "y": 0}}]),
        "position_out_of_range",
        "widgets[0].position",
    ),
    (
        "covers a widget",
        _update(widgets=[{"id": "w3", "position": {"x": 0, "y": 0}}]),
        "widgets_overlap",
        "widgets[0].position",
    ),
    (
        "a widget removed twice",
        _update(remove_widgets=["w1", "w1"]),
        "widget_repeated",
        "remove_widgets",
    ),
]

CREATE_REFUSALS: list[tuple[str, Json, str, str]] = [
    ("no place", {"name": "d"}, "place_missing", ""),
    (
        "two places",
        {"name": "d", "workspace": True, "project_id": PROJECT_ID},
        "place_conflict",
        "",
    ),
    (
        "two project spellings",
        {"name": "d", "project_id": PROJECT_ID, "project_name": "p"},
        "project_xor",
        "",
    ),
    (
        "unknown project name",
        {"name": "d", "project_name": "nope"},
        "project_scope_missing",
        "project_name",
    ),
    (
        "two sections, one title",
        _create(sections=[{"title": "A"}, {"title": "A"}]),
        "section_exists",
        "",
    ),
]


@pytest.mark.parametrize(
    ("data", "code", "field"),
    [(data, code, field) for _, data, code, field in UPDATE_REFUSALS],
    ids=[case[0] for case in UPDATE_REFUSALS],
)
@pytest.mark.anyio
async def test_an_update_that_cannot_apply_is_refused_and_sends_nothing(
    data: Json, code: str, field: str
) -> None:
    issue = await _refusal("dashboard.update", data)

    assert issue["code"] == code
    assert str(issue["field"]).startswith(field), issue


@pytest.mark.parametrize(
    ("data", "code", "field"),
    [(data, code, field) for _, data, code, field in CREATE_REFUSALS],
    ids=[case[0] for case in CREATE_REFUSALS],
)
@pytest.mark.anyio
async def test_a_create_that_cannot_apply_is_refused_and_sends_nothing(
    data: Json, code: str, field: str
) -> None:
    issue = await _refusal("dashboard.create", data)

    assert issue["code"] == code
    assert str(issue["field"]).startswith(field), issue


@pytest.mark.parametrize(
    ("entry", "code"),
    [
        ({"size": {"w": 7, "h": 4}}, "size_out_of_range"),
        ({"size": {"w": 2, "h": 13}}, "size_out_of_range"),
        ({"position": {"x": -1, "y": 0}}, "position_out_of_range"),
    ],
    ids=["too wide", "too tall", "left of the grid"],
)
@pytest.mark.anyio
async def test_a_size_or_place_off_the_grid_is_refused_by_its_own_code(
    entry: Json, code: str
) -> None:
    issue = await _refusal("dashboard.update", _update(widgets=[{"id": "w1", **entry}]))

    assert issue["code"] == code


@pytest.mark.anyio
async def test_a_size_refusal_repeats_the_size_as_json() -> None:
    issue = await _refusal(
        "dashboard.update", _update(widgets=[{"id": "w1", "size": {"w": 7, "h": 4}}])
    )

    assert '{"w": 7, "h": 4}' in str(issue["message"])


@pytest.mark.parametrize(
    "entry",
    [
        {"id": "w1", "size": {"w": 7, "h": "a" * 50_000}},
        {"id": "w1", "size": {"w": 7, "h": 4, "note": "a" * 50_000}},
        {"id": "w1", "position": {"x": -1, "y": "a" * 50_000}},
    ],
    ids=["size", "size key", "position"],
)
@pytest.mark.anyio
async def test_a_refusal_echoes_at_most_a_short_part_of_what_was_sent(entry: Json) -> None:
    issue = await _refusal("dashboard.update", _update(widgets=[entry]))

    assert len(str(issue["message"])) < 400, issue["message"]


async def _dry_refusal(data: Json) -> Json:
    with pytest.raises(ValidationFailedError) as refusal:
        await run_write(
            operation="dashboard.update",
            data=copy.deepcopy(data),
            client=OpikClient(base_url=OPIK_BASE, api_key="k", workspace="ws"),
            settings=SETTINGS,
            dry_run=True,
        )
    issues = cast("list[Json]", refusal.value.to_dict()["issues"])
    return issues[0]


@pytest.mark.anyio
async def test_an_existing_widget_past_the_last_column_is_refused_without_a_read() -> None:
    data = _update(widgets=[{"id": "w1", "position": {"x": 6, "y": 0}}])

    live = await _refusal("dashboard.update", data)
    dry = await _dry_refusal(data)

    assert (live["code"], dry["code"]) == ("position_out_of_range", "position_out_of_range")
