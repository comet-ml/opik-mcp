"""The ``evaluation_starters`` block of ``read('project')``, against a fake client."""

from __future__ import annotations

import json
import re

import pytest

from opik_mcp.client.errors import OpikPermissionError, OpikServerError
from opik_mcp.read_list.read_tool import run_read
from opik_mcp.skills_catalog import resolve

from .test_read_tool import FakeOpikClient

PROJECT = "11111111-2222-3333-4444-555555555555"
SUITE = "0193a300-0000-7000-8000-00000000d001"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _starter(starter_id: str, **fields: object) -> dict[str, object]:
    return {
        "id": starter_id,
        "name": f"name of {starter_id}",
        "group": "improves",
        "type": "dataset",
        "dataset_id": None,
        "suggested": False,
        "reason": None,
        **fields,
    }


def _offer(*starters: dict[str, object], state: str = "starters") -> dict[str, object]:
    return {
        "project_id": PROJECT,
        "state": state,
        "trace_count": 240,
        "min_traces": 20,
        "starters": list(starters),
    }


async def _read(
    offer: dict[str, object] | None, *, failing_with: Exception | None = None
) -> dict[str, object]:
    client = FakeOpikClient(
        projects_by_id={PROJECT: {"id": PROJECT, "name": "demo"}},
        evaluation_starters=offer,
        fail_evaluation_starters_with=failing_with,
    )
    answer = await run_read("project", PROJECT, client=client)
    body: dict[str, object] = json.loads(answer.split("\n", 1)[1])
    return body


async def _block(offer: dict[str, object] | None) -> dict[str, object]:
    block = (await _read(offer))["evaluation_starters"]
    assert isinstance(block, dict)
    return block


@pytest.mark.anyio
@pytest.mark.parametrize("state", ["few_traces", "starters"])
async def test_the_block_carries_the_backends_state_and_the_counts_behind_it(state: str) -> None:
    block = await _block(_offer(_starter("find_and_fix"), state=state))

    assert (block["state"], block["trace_count"], block["min_traces"]) == (state, 240, 20)


@pytest.mark.anyio
async def test_suggested_starters_keep_the_backends_order_and_carry_their_reason() -> None:
    block = await _block(
        _offer(
            _starter("right_tools"),
            _starter("grounded", suggested=True, reason="12 answers cite no document"),
            _starter("find_and_fix", suggested=True, reason="31 of 240 traces failed"),
        )
    )

    assert block["suggested"] == [
        {
            "id": "grounded",
            "name": "name of grounded",
            "type": "dataset",
            "reason": "12 answers cite no document",
        },
        {
            "id": "find_and_fix",
            "name": "name of find_and_fix",
            "type": "dataset",
            "reason": "31 of 240 traces failed",
        },
    ]
    assert block["more"] == [
        {"id": "right_tools", "name": "name of right_tools", "type": "dataset"}
    ]


@pytest.mark.anyio
async def test_the_block_asks_for_an_offer_only_when_something_is_suggested() -> None:
    suggested = _starter("find_and_fix", suggested=True, reason="31 of 240 traces failed")

    assert "offer" in await _block(_offer(suggested))
    assert "offer" not in await _block(_offer(_starter("find_and_fix")))
    assert "offer" not in await _block(_offer(suggested, state="dismissed"))


@pytest.mark.anyio
async def test_a_test_suite_starter_is_typed_in_the_word_the_caller_writes() -> None:
    """The backend still spells a test suite ``evaluation_suite``."""
    block = await _block(_offer(_starter("follows_prompt", type="evaluation_suite")))

    assert block["more"] == [
        {"id": "follows_prompt", "name": "name of follows_prompt", "type": "test_suite"}
    ]


@pytest.mark.anyio
async def test_a_starter_that_already_has_a_set_is_listed_as_created_and_not_offered() -> None:
    block = await _block(
        _offer(
            _starter("grounded", suggested=True, reason="still suggested", dataset_id=SUITE),
            _starter("right_tools"),
        )
    )

    created = block["created"]
    assert isinstance(created, list)
    assert {key: created[0][key] for key in ("id", "dataset_id")} == {
        "id": "grounded",
        "dataset_id": SUITE,
    }
    # An id resolves to a page: the set's, under its project.
    assert created[0]["url"].endswith(f"/projects/{PROJECT}/datasets/{SUITE}")
    assert block["suggested"] == []
    assert block["more"] == [
        {"id": "right_tools", "name": "name of right_tools", "type": "dataset"}
    ]


@pytest.mark.anyio
async def test_a_project_with_no_set_from_a_starter_has_no_created_list() -> None:
    assert "created" not in await _block(_offer(_starter("right_tools")))


@pytest.mark.anyio
async def test_a_dismissed_project_names_no_starter_and_keeps_the_sets_it_has() -> None:
    """Nothing is offered there, so the list is not carried on every read of the project."""
    block = await _block(
        _offer(
            _starter("find_and_fix"),
            _starter("grounded", dataset_id=SUITE),
            state="dismissed",
        )
    )

    assert set(block) == {"state", "how", "created"}
    assert block["state"] == "dismissed"
    created = block["created"]
    assert isinstance(created, list)
    assert created[0]["dataset_id"] == SUITE


@pytest.mark.anyio
async def test_an_opik_without_the_starters_endpoint_leaves_the_block_out() -> None:
    body = await _read(None)

    assert "evaluation_starters" not in body
    assert body["project"] == {"id": PROJECT, "name": "demo"}


@pytest.mark.anyio
async def test_a_user_who_may_not_create_datasets_is_offered_no_starters() -> None:
    body = await _read(None, failing_with=OpikPermissionError("starters 403"))

    assert "evaluation_starters" not in body
    assert body["project"] == {"id": PROJECT, "name": "demo"}


@pytest.mark.anyio
async def test_an_answer_that_is_no_starter_list_leaves_the_block_out() -> None:
    assert "evaluation_starters" not in await _read({"state": "starters"})


@pytest.mark.anyio
async def test_a_failed_starters_call_is_named_in_place_and_the_project_still_arrives() -> None:
    body = await _read(None, failing_with=OpikServerError("starters 503"))

    block = body["evaluation_starters"]
    assert isinstance(block, dict)
    assert block.keys() == {"error"}, "a part that failed to load never looks like an offer"
    assert "503" in str(block["error"])
    assert body["project"] == {"id": PROJECT, "name": "demo"}


@pytest.mark.anyio
async def test_the_block_points_at_a_skill_file_read_skill_serves() -> None:
    block = await _block(_offer(_starter("find_and_fix")))

    named = re.fullmatch(
        r"read_skill\('([\w-]+)'\), then its (references/[\w-]+\.md)", str(block["how"])
    )
    assert named is not None, block["how"]
    skill, reference = named.groups()
    assert resolve(f"{skill}/{reference}").path == reference, (
        "HOW in src/opik_mcp/read_list/entities/project/starters.py names a file "
        "plugins/opik/skills/ does not hold"
    )
