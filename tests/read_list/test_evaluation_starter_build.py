"""``read('evaluation_starter_build', id)``: a build's status, its proposal, the next call."""

from __future__ import annotations

import json
import re

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from opik_mcp.read_list.read_tool import run_read
from opik_mcp.read_list.registry import ENTITY_REGISTRY
from opik_mcp.read_list.visibility import DEFAULT_LISTABLE_TYPES, DEFAULT_READABLE_TYPES
from opik_mcp.writes.registry import WRITE_REGISTRY

from .test_read_tool import FakeOpikClient

BUILD = "0193a300-0000-7000-8000-00000000e001"
PROJECT = "11111111-2222-3333-4444-555555555555"
TRACE = "0193a300-0000-7000-8000-00000000e002"
SUITE = "0193a300-0000-7000-8000-00000000e003"
PROPOSAL: dict[str, object] = {
    "cases": [{"trace_id": TRACE, "reason": "promised a date", "assertions": ["Names no date."]}],
    "checks": [{"kind": "assertion", "text": "Does not promise a delivery date."}],
}
#: Every status opik-backend's EvaluationStarterBuildStatus can send.
STATUSES = ("building", "ready", "too_few", "too_broad", "failed", "accepted")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _build(status: str, **fields: object) -> dict[str, object]:
    return {
        "id": BUILD,
        "starter_id": "follows_prompt",
        "status": status,
        "dataset_type": "evaluation_suite",
        **fields,
    }


async def _read(*states: dict[str, object]) -> dict[str, object]:
    answer = await run_read(
        "evaluation_starter_build", BUILD, client=FakeOpikClient(starter_builds=list(states))
    )
    body: dict[str, object] = json.loads(answer.split("\n", 1)[1])
    return body


@pytest.mark.anyio
@pytest.mark.parametrize("status", STATUSES)
async def test_every_status_comes_with_what_to_do_next(status: str) -> None:
    body = await _read(_build(status))

    assert body["status"] == status
    assert isinstance(body["next"], str), f"a {status} build leaves the caller without a next step"
    assert body["next"]


@pytest.mark.anyio
async def test_a_ready_build_returns_its_proposal_whole_and_names_a_registered_write() -> None:
    body = await _read(_build("ready", proposal=PROPOSAL))

    assert body["proposal"] == PROPOSAL
    named = re.search(r"write\('([\w.]+)'", str(body["next"]))
    assert named is not None, body["next"]
    assert named.group(1) in WRITE_REGISTRY


@pytest.mark.anyio
async def test_a_failed_build_keeps_the_backends_reason() -> None:
    body = await _read(_build("failed", failure_reason="out_of_credits"))

    assert body["failure_reason"] == "out_of_credits"


@pytest.mark.anyio
async def test_an_accepted_build_names_the_set_it_became_and_where_it_opens() -> None:
    body = await _read(_build("accepted", dataset_id=SUITE, project_id=PROJECT))

    assert body["dataset_id"] == SUITE
    assert str(body["url"]).endswith(f"/projects/{PROJECT}/datasets/{SUITE}")


@pytest.mark.anyio
async def test_a_ready_build_says_where_any_proposed_trace_opens() -> None:
    """One template for every case: the trace ids in a proposal are not left bare."""
    body = await _read(_build("ready", proposal=PROPOSAL, project_id=PROJECT))

    assert "{trace_id}" in str(body["trace_url"])
    assert "url" not in body


@pytest.mark.anyio
async def test_a_build_with_no_proposal_carries_no_trace_link() -> None:
    assert "trace_url" not in await _read(_build("building", project_id=PROJECT))


@pytest.mark.anyio
async def test_a_goal_that_fits_no_starter_says_where_the_starters_are() -> None:
    assert "read('project'" in str((await _read(_build("too_broad")))["next"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("on_the_wire", "answered"), [("evaluation_suite", "test_suite"), ("dataset", "dataset")]
)
async def test_the_type_is_in_the_word_the_caller_writes(on_the_wire: str, answered: str) -> None:
    assert (await _read(_build("ready", dataset_type=on_the_wire)))["dataset_type"] == answered


@pytest.mark.anyio
async def test_a_goal_not_yet_mapped_to_a_starter_reads_without_a_type() -> None:
    body = await _read({"id": BUILD, "status": "building", "goal": "catch rude replies"})

    assert "dataset_type" not in body
    assert body["goal"] == "catch rude replies"


@pytest.mark.anyio
async def test_a_status_this_server_does_not_know_comes_back_without_a_guessed_next() -> None:
    body = await _read(_build("paused"))

    assert body["status"] == "paused"
    assert "next" not in body


@pytest.mark.anyio
async def test_the_answer_states_its_size() -> None:
    answer = await run_read(
        "evaluation_starter_build", BUILD, client=FakeOpikClient(starter_builds=[_build("ready")])
    )

    assert re.match(rf"\[read: evaluation_starter_build {BUILD} \| [\d,]+ tok", answer), answer


@pytest.mark.anyio
async def test_a_build_opik_does_not_have_is_refused_as_not_found() -> None:
    with pytest.raises(ToolError, match="Not found"):
        await run_read("evaluation_starter_build", BUILD, client=FakeOpikClient())


def test_a_build_is_read_by_id_and_never_listed() -> None:
    assert "evaluation_starter_build" in DEFAULT_READABLE_TYPES
    assert "evaluation_starter_build" not in DEFAULT_LISTABLE_TYPES


def test_only_a_build_is_read_to_wait_on() -> None:
    """Such a read skips the repeat-read cache, so the flag stays off everywhere else."""
    waited_on = {name for name, handler in ENTITY_REGISTRY.items() if handler.is_read_to_wait}

    assert waited_on == {"evaluation_starter_build"}
