"""``search_takes_project``: a read by name passes the caller's project scope to
the entity's search only when the entity declares it takes one."""

from __future__ import annotations

from typing import cast

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from opik_mcp.client.protocols import OpikReadClient
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.handler import EntityHandler
from opik_mcp.read_list.read_tool import run_read
from opik_mcp.read_list.registry import ENTITY_REGISTRY
from tests.factories import make_settings

FAKE_TYPE = "scoped_probe"
FOUND_ID = "0193a500-0000-7000-8000-000000000001"
PROJECT_ID = "0193a500-0000-7000-8000-0000000000b1"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _install(
    monkeypatch: pytest.MonkeyPatch, *, takes_project: bool, searches: list[dict[str, object]]
) -> None:
    async def search(_client: object, name: str, **scope: object) -> list[dict[str, object]]:
        searches.append({"name": name, **scope})
        if scope.get("project_name") == "unknown":
            raise EntityArgValidationError("No project is named 'unknown'.")
        return [{"id": FOUND_ID, "name": name}]

    async def fetch(_client: object, entity_id: str) -> dict[str, object]:
        return {"id": entity_id}

    handler = EntityHandler(
        entity_type=FAKE_TYPE,
        fetch_fn=fetch,
        search_by_name_fn=search,
        search_takes_project=takes_project,
        description="A test entity found by name.",
    )
    monkeypatch.setitem(ENTITY_REGISTRY, FAKE_TYPE, handler)


async def _read(*, project_id: str | None = None, project_name: str | None = None) -> str:
    return await run_read(
        FAKE_TYPE,
        "Costs",
        project_id=project_id,
        project_name=project_name,
        settings=make_settings(opik_api_key="k", comet_workspace="ws"),
        client=cast("OpikReadClient", object()),
    )


@pytest.mark.anyio
async def test_a_search_that_takes_a_project_is_given_the_callers_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    searches: list[dict[str, object]] = []
    _install(monkeypatch, takes_project=True, searches=searches)

    out = await _read(project_id=PROJECT_ID)

    assert FOUND_ID in out
    assert searches == [{"name": "Costs", "project_id": PROJECT_ID, "project_name": None}]


@pytest.mark.anyio
async def test_a_search_that_takes_no_project_is_called_with_the_name_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    searches: list[dict[str, object]] = []
    _install(monkeypatch, takes_project=False, searches=searches)

    await _read(project_id=PROJECT_ID)

    assert searches == [{"name": "Costs"}]


@pytest.mark.anyio
async def test_a_scope_the_search_refuses_comes_back_as_its_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, takes_project=True, searches=[])

    with pytest.raises(ToolError, match="No project is named 'unknown'"):
        await _read(project_name="unknown")


@pytest.mark.anyio
async def test_a_project_id_that_is_not_a_uuid_is_refused_before_the_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    searches: list[dict[str, object]] = []
    _install(monkeypatch, takes_project=True, searches=searches)

    with pytest.raises(ToolError, match="project_id must be a UUID"):
        await _read(project_id="support-bot")
    assert searches == []


def _install_found(
    monkeypatch: pytest.MonkeyPatch,
    *,
    candidates: list[dict[str, object]],
    fetches: list[dict[str, object]],
    needs_project: bool = False,
) -> None:
    async def search(_client: object, _name: str, **_scope: object) -> list[dict[str, object]]:
        return candidates

    async def fetch(_client: object, entity_id: str, **kwargs: object) -> dict[str, object]:
        fetches.append({"id": entity_id, **kwargs})
        return {"id": entity_id}

    handler = EntityHandler(
        entity_type=FAKE_TYPE,
        fetch_fn=fetch,
        search_by_name_fn=search,
        search_takes_project=not needs_project,
        needs_project=needs_project,
        description="A test entity found by name.",
    )
    monkeypatch.setitem(ENTITY_REGISTRY, FAKE_TYPE, handler)


@pytest.mark.anyio
async def test_a_single_matchs_fetch_args_reach_the_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetches: list[dict[str, object]] = []
    found: dict[str, object] = {"id": FOUND_ID, "name": "Costs", "fetch_args": {"kind": "project"}}
    _install_found(monkeypatch, candidates=[found], fetches=fetches)

    await _read(project_id=PROJECT_ID)

    assert fetches == [{"id": FOUND_ID, "kind": "project"}]


@pytest.mark.anyio
async def test_an_ambiguous_name_lists_its_candidates_without_their_fetch_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_id = "0193a500-0000-7000-8000-000000000002"
    candidates: list[dict[str, object]] = [
        {"id": FOUND_ID, "name": "Costs", "fetch_args": {"kind": "secret-kind"}},
        {"id": other_id, "name": "Costs", "fetch_args": {"kind": "secret-kind"}},
    ]
    _install_found(monkeypatch, candidates=candidates, fetches=[])

    with pytest.raises(ToolError) as refused:
        await _read(project_id=PROJECT_ID)

    assert FOUND_ID in str(refused.value)
    assert other_id in str(refused.value)
    assert "secret-kind" not in str(refused.value)


@pytest.mark.anyio
async def test_fetch_args_that_name_the_project_take_the_place_of_the_callers_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetches: list[dict[str, object]] = []
    found: dict[str, object] = {
        "id": FOUND_ID,
        "name": "Costs",
        "fetch_args": {"project_id": PROJECT_ID},
    }
    _install_found(monkeypatch, candidates=[found], fetches=fetches, needs_project=True)

    await _read(project_name="Support bot")

    assert fetches == [{"id": FOUND_ID, "project_id": PROJECT_ID, "project_name": "Support bot"}]
