"""``online_rule.create`` and ``.update`` over both transports.

Its hooks are ``src/opik_mcp/writes/operations/online_rule/__init__.py``.
"""

from __future__ import annotations

import pytest

from tests.hermetic.servers import WORKSPACE
from tests.hermetic.stub_records import ONLINE_RULE_ID, PROJECT_ID, PROJECT_NAME
from tests.hermetic.writes.surface import (
    Sent,
    Wire,
    WriteCase,
    assert_refused_before_anything_is_sent,
    assert_the_write_lands_and_links,
    operations_of,
)

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

PROMPT = "Reply: {{output}}\nDoes it answer the customer?"

CASES: tuple[WriteCase, ...] = (
    WriteCase(
        case_id="online_rule.create",
        operation="online_rule.create",
        data={
            "project_name": PROJECT_NAME,
            "name": "Reply answers",
            "model": "gpt-4o-mini",
            "messages": [{"role": "user", "content": PROMPT}],
            "variables": {"output": "output"},
            "scores": [{"name": "answered", "type": "boolean", "description": "It answers."}],
            "filters": 'name = "checkout_turn"',
        },
        sent=(
            Sent(
                "POST",
                "/v1/private/automations/evaluators/",
                {
                    "type": "llm_as_judge",
                    "name": "Reply answers",
                    "project_id": PROJECT_ID,
                    "project_ids": [PROJECT_ID],
                    "sampling_rate": 1.0,
                    "enabled": True,
                    "filters": [
                        {"field": "name", "operator": "=", "key": "", "value": "checkout_turn"}
                    ],
                    "code": {
                        "model": {"name": "gpt-4o-mini"},
                        "messages": [{"role": "USER", "content": PROMPT}],
                        "schema": [
                            {"name": "answered", "type": "BOOLEAN", "description": "It answers."}
                        ],
                        "variables": {"output": "output"},
                    },
                },
            ),
        ),
        url_suffix=f"/{WORKSPACE}/projects/{PROJECT_ID}/online-evaluation",
    ),
    WriteCase(
        case_id="online_rule.update-keeps-what-it-was-not-told-to-change",
        operation="online_rule.update",
        data={"id": ONLINE_RULE_ID, "sampling_rate": 0.25},
        sent=(
            Sent(
                "PATCH",
                f"/v1/private/automations/evaluators/{ONLINE_RULE_ID}",
                {
                    "type": "llm_as_judge",
                    "name": "Reply answers",
                    "project_id": PROJECT_ID,
                    "project_ids": [PROJECT_ID],
                    "sampling_rate": 0.25,
                    "enabled": True,
                    "trigger_scope": "production",
                    "filters": [
                        {"field": "name", "operator": "=", "key": "", "value": "checkout_turn"}
                    ],
                    "code": {
                        "model": {"name": "gpt-4o-mini"},
                        "messages": [{"role": "USER", "content": PROMPT}],
                        "variables": {"output": "output"},
                        "schema": [
                            {"name": "answered", "type": "BOOLEAN", "description": "It answers."}
                        ],
                    },
                },
            ),
        ),
        url_suffix=f"/{WORKSPACE}/projects/{PROJECT_ID}/online-evaluation",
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
