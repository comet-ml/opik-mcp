"""The evaluation starter writes over both transports.

Their hooks are ``src/opik_mcp/writes/operations/starters/__init__.py``. The
stub answers a build and a create with the build record opik-backend returns,
which is where the answer's id and stored checks come from.
"""

from __future__ import annotations

import pytest

from tests.hermetic.servers import WORKSPACE, result_json
from tests.hermetic.stub_records import (
    PROJECT_ID,
    PROJECT_NAME,
    STARTER_BUILD_ID,
    STARTER_DATASET_ID,
    TRACE_ID,
)
from tests.hermetic.writes.surface import (
    Sent,
    Wire,
    WriteCase,
    assert_refused_before_anything_is_sent,
    assert_the_write_lands_and_links,
    operations_of,
)

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

STARTERS = "/v1/private/evaluation-starters"
CHECK = {"kind": "assertion", "text": "Does not promise a delivery date."}
CODE_CASE = {
    "input": {"question": "When will my order arrive?"},
    "assertions": ["Refuses to name a delivery date."],
}
TRACE_CASE = {
    "trace_id": TRACE_ID,
    "reason": "The reply promised a delivery date the prompt forbids",
    "assertions": ["Refuses to name a delivery date."],
}
SET_PAGE = f"/{WORKSPACE}/projects/{PROJECT_ID}/datasets/{STARTER_DATASET_ID}"

CASES: tuple[WriteCase, ...] = (
    WriteCase(
        case_id="evaluation_starter.dismiss",
        operation="evaluation_starter.dismiss",
        data={"project_name": PROJECT_NAME},
        sent=(Sent("PUT", f"{STARTERS}/dismissal", {}),),
        url_suffix=None,
        query=f"project_id={PROJECT_ID}",
    ),
    WriteCase(
        case_id="evaluation_starter_build.start",
        operation="evaluation_starter_build.start",
        data={"project_name": PROJECT_NAME, "starter_id": "follows_prompt", "harness": "cursor"},
        sent=(
            Sent(
                "POST",
                f"{STARTERS}/builds",
                {"project_id": PROJECT_ID, "starter_id": "follows_prompt", "harness": "cursor"},
            ),
        ),
        url_suffix=None,
        extra_keys=frozenset({"id", "next"}),
    ),
    WriteCase(
        case_id="evaluation_starter.create-from-the-code",
        operation="evaluation_starter.create",
        data={
            "project_name": PROJECT_NAME,
            "name": "follows-the-prompt",
            "starter_id": "follows_prompt",
            "harness": "cursor",
            "cases": [CODE_CASE],
            "checks": [CHECK],
        },
        sent=(
            Sent(
                "POST",
                f"{STARTERS}/proposals",
                {
                    "project_id": PROJECT_ID,
                    "name": "follows-the-prompt",
                    "starter_id": "follows_prompt",
                    "harness": "cursor",
                    "flow": "code",
                    "cases": [CODE_CASE],
                    "checks": [CHECK],
                },
            ),
        ),
        url_suffix=SET_PAGE,
        extra_keys=frozenset({"id", "name", "stored_checks", "cases_with_own_assertions"}),
    ),
    WriteCase(
        case_id="evaluation_starter.create-from-a-build",
        operation="evaluation_starter.create",
        data={
            "project_id": PROJECT_ID,
            "name": "follows-the-prompt",
            "starter_id": "follows_prompt",
            "build_id": STARTER_BUILD_ID,
            "harness": "cursor",
            "cases": [TRACE_CASE],
            "checks": [CHECK],
        },
        sent=(
            Sent(
                "POST",
                f"{STARTERS}/proposals",
                {
                    "project_id": PROJECT_ID,
                    "name": "follows-the-prompt",
                    "starter_id": "follows_prompt",
                    "build_id": STARTER_BUILD_ID,
                    "harness": "cursor",
                    "flow": "starter",
                    "cases": [TRACE_CASE],
                    "checks": [CHECK],
                },
            ),
        ),
        url_suffix=SET_PAGE,
        extra_keys=frozenset({"id", "name", "stored_checks"}),
    ),
)


@pytest.mark.parametrize("case", CASES, ids=[case.case_id for case in CASES])
async def test_a_write_sends_its_request_and_answers_with_where_to_look(
    wire: Wire, case: WriteCase
) -> None:
    await assert_the_write_lands_and_links(wire, case)


@pytest.mark.parametrize("operation", operations_of(CASES))
async def test_a_payload_the_operation_does_not_accept_is_refused_before_anything_is_sent(
    wire: Wire, operation: str
) -> None:
    await assert_refused_before_anything_is_sent(wire, operation)


async def test_a_started_build_answers_with_the_id_the_read_takes(wire: Wire) -> None:
    async with wire.connect() as session:
        started = result_json(
            await session.call_tool(
                "write",
                {
                    "operation": "evaluation_starter_build.start",
                    "data": {
                        "project_id": PROJECT_ID,
                        "goal": "catch promised delivery dates",
                        "harness": "cursor",
                    },
                },
            )
        )
        read = await session.call_tool(
            "read", {"entity_type": "evaluation_starter_build", "id": started["id"]}
        )

    assert started["id"] == STARTER_BUILD_ID
    assert not read.isError, read.content
    assert wire.backend.called(f"{STARTERS}/builds/{STARTER_BUILD_ID}")


async def test_a_created_set_answers_without_the_proposal_it_was_sent(wire: Wire) -> None:
    async with wire.connect() as session:
        created = result_json(
            await session.call_tool(
                "write",
                {
                    "operation": "evaluation_starter.create",
                    "data": {
                        "project_id": PROJECT_ID,
                        "name": "follows-the-prompt",
                        "starter_id": "follows_prompt",
                        "harness": "cursor",
                        "cases": [CODE_CASE],
                        "checks": [CHECK, {"kind": "metric", "name": "equals"}],
                    },
                },
            )
        )

    assert "backend_body" not in created
    assert created["id"] == STARTER_DATASET_ID
    assert created["stored_checks"] == [CHECK["text"]]
    assert created["cases_with_own_assertions"] == 1
    run_yourself = created["run_yourself"]
    assert isinstance(run_yourself, dict)
    assert run_yourself["checks"] == [{"kind": "metric", "name": "equals"}]


async def test_an_opik_without_starters_refuses_the_write_and_points_to_the_sdk(wire: Wire) -> None:
    wire.backend.evaluation_starters_state = None
    async with wire.connect() as session:
        result = await session.call_tool(
            "write",
            {"operation": "evaluation_starter.dismiss", "data": {"project_id": PROJECT_ID}},
        )

    assert result.isError
    envelope = result_json(result)
    assert envelope["issues"] == [{"field": "", "code": "starters_unavailable"}]
    assert "read_skill('opik-evaluate')" in str(envelope["message"])
    assert "/v1/private" not in str(envelope)
