"""``read('dataset')`` of a test suite shows the assertions its newest version stores."""

from __future__ import annotations

import json

import pytest

from opik_mcp.client.errors import OpikServerError
from opik_mcp.read_list.read_tool import run_read

from .test_read_tool import FakeOpikClient

SUITE = "0193a300-0000-7000-8000-00000000f001"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _version(*assertions: str) -> dict[str, object]:
    schema = [{"name": text, "type": "BOOLEAN"} for text in assertions]
    return {"id": "v-2", "evaluators": [{"type": "llm_judge", "config": {"schema": schema}}]}


async def _read(
    dataset_type: str,
    *,
    version: dict[str, object] | None = None,
    failing_with: Exception | None = None,
) -> dict[str, object]:
    client = FakeOpikClient(
        datasets_by_id={SUITE: {"id": SUITE, "name": "refunds", "type": dataset_type}},
        dataset_versions={SUITE: version} if version is not None else {},
        fail_dataset_versions_with=failing_with,
    )
    answer = await run_read("dataset", SUITE, client=client)
    body: dict[str, object] = json.loads(answer.split("\n", 1)[1])
    return body


@pytest.mark.anyio
async def test_a_test_suite_read_lists_the_assertions_of_its_newest_version() -> None:
    body = await _read(
        "evaluation_suite",
        version=_version("Names no delivery date.", "Answers in English."),
    )

    assert body["assertions"] == ["Names no delivery date.", "Answers in English."]
    assert body["name"] == "refunds"


@pytest.mark.anyio
async def test_a_suite_with_no_stored_assertions_says_so_with_an_empty_list() -> None:
    assert (await _read("evaluation_suite"))["assertions"] == []


@pytest.mark.anyio
async def test_a_plain_dataset_is_not_asked_for_assertions_it_cannot_store() -> None:
    body = await _read("dataset", failing_with=AssertionError("versions were read"))

    assert "assertions" not in body


@pytest.mark.anyio
async def test_assertions_that_fail_to_load_are_named_in_place_and_the_suite_still_arrives() -> (
    None
):
    body = await _read("evaluation_suite", failing_with=OpikServerError("versions 503"))

    assert body["name"] == "refunds"
    failed = body["assertions"]
    assert isinstance(failed, dict), "a list here would read as a suite that checks nothing"
    assert "503" in str(failed["error"])
