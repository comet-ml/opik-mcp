"""``online_rule.create`` through the dispatcher, against a mocked backend."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import ValidationFailedError

OPIK_BASE = "https://opik.test"
RULES = "/v1/private/automations/evaluators/"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
RULE_ID = "0193a300-0000-7000-8000-00000000c001"
SETTINGS = Settings(opik_api_key="key-abc", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")
JUDGE: dict[str, object] = {
    "project_id": PROJECT_ID,
    "name": "Claim complete",
    "model": "gpt-4o-mini",
    "messages": [
        {"role": "system", "content": "You grade claims intake."},
        {"role": "assistant", "content": "Ready."},
        {"role": "user", "content": "Transcript: {{output}}"},
    ],
    "scores": [{"name": "claim_complete", "type": "boolean", "description": "All fields taken."}],
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _write(data: dict[str, object]) -> dict[str, object]:
    client = OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws")
    return await run_write(
        operation="online_rule.create", data=data, client=client, settings=SETTINGS
    )


@pytest.mark.anyio
async def test_a_trace_rule_goes_out_in_the_backends_words_and_answers_with_its_id() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(RULES).mock(
            return_value=httpx.Response(201, headers={"Location": f"{OPIK_BASE}{RULES}{RULE_ID}"})
        )
        out = await _write(
            {
                **JUDGE,
                "variables": {"output": "output"},
                "sampling_rate": 0.25,
                "max_cost_usd": 0.01,
                "filters": 'name = "claims_turn" AND metadata.demo_seed is_empty',
            }
        )
    sent = json.loads(post.calls.last.request.content)
    assert sent["type"] == "llm_as_judge"
    assert sent["project_ids"] == [PROJECT_ID]
    assert sent["sampling_rate"] == 0.25
    assert [m["role"] for m in sent["code"]["messages"]] == ["SYSTEM", "AI", "USER"]
    assert sent["code"]["schema"][0]["type"] == "BOOLEAN"
    assert sent["code"]["max_cost_usd"] == 0.01
    assert [(f["field"], f["operator"], f["key"]) for f in sent["filters"]] == [
        ("name", "=", ""),
        ("metadata", "is_empty", "demo_seed"),
    ]
    assert out["id"] == RULE_ID
    assert out["url"] == f"{OPIK_BASE}/ws/projects/{PROJECT_ID}/online-evaluation"


@pytest.mark.anyio
async def test_a_thread_rule_takes_thread_fields_and_sends_no_variables() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(RULES).mock(return_value=httpx.Response(201))
        await _write({**JUDGE, "scope": "thread", "filters": 'status = "inactive"'})
    sent = json.loads(post.calls.last.request.content)
    assert sent["type"] == "trace_thread_llm_as_judge"
    assert "variables" not in sent["code"]
    assert sent["filters"][0]["field"] == "status"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("data", "code"),
    [
        ({**JUDGE, "variables": {"output": "output"}, "filters": "nme = 1"}, "filters_invalid"),
        (JUDGE, "variables_missing"),
        ({**JUDGE, "scope": "thread", "variables": {"output": "output"}}, "thread_rule_variables"),
        (
            {**JUDGE, "scope": "thread", "filters": 'tags contains "vip"'},
            "thread_rule_filter_unsupported",
        ),
        (
            {**JUDGE, "scope": "span", "variables": {"output": "output"}, "max_cost_usd": 1},
            "span_rule_cost_limit",
        ),
    ],
    ids=[
        "bad-filter",
        "no-variables",
        "thread-variables",
        "thread-filter-never-matches",
        "span-cost-limit",
    ],
)
async def test_a_rule_the_backend_would_refuse_is_refused_before_anything_is_sent(
    data: dict[str, object], code: str
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock, pytest.raises(ValidationFailedError, match=code):
        await _write(data)
    assert not mock.calls


RULE_ID = "0193a300-0000-7000-8000-00000000e001"
RULE_PATH = f"/v1/private/automations/evaluators/{RULE_ID}"
OTHER_PROJECT_ID = "0193a300-0000-7000-8000-00000000b002"


async def _update(data: dict[str, object]) -> dict[str, object]:
    client = OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws")
    return await run_write(
        operation="online_rule.update", data=data, client=client, settings=SETTINGS
    )


def _stored_rule(rule_type: str = "llm_as_judge") -> dict[str, object]:
    """A rule as the backend reads it back, read-only fields included."""
    return {
        "id": RULE_ID,
        "type": rule_type,
        "name": "answered",
        "project_id": PROJECT_ID,
        "project_name": "support-bot",
        "projects": [
            {"project_id": PROJECT_ID, "project_name": "support-bot"},
            {"project_id": OTHER_PROJECT_ID, "project_name": "billing-bot"},
        ],
        "sampling_rate": 1.0,
        "enabled": True,
        "trigger_scope": "production",
        "filters": [{"field": "name", "operator": "=", "key": "", "value": "support_turn"}],
        "code": {
            "model": {"name": "gpt-4o-mini", "temperature": 0.0, "custom_parameters": {"x": 1}},
            "messages": [{"role": "USER", "content": "Q: {{input}} A: {{output}}"}],
            "variables": {"input": "input", "output": "output"},
            "schema": [{"name": "answered", "type": "BOOLEAN", "description": "Answers."}],
        },
        "created_at": "2026-12-01T00:00:00Z",
        "created_by": "someone",
    }


@pytest.mark.anyio
async def test_an_update_sends_the_whole_rule_with_only_the_passed_fields_changed() -> None:
    """The backend replaces the rule, so a field the caller left out is sent as stored."""
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(RULE_PATH).mock(return_value=httpx.Response(200, json=_stored_rule()))
        patch = mock.patch(RULE_PATH).mock(return_value=httpx.Response(204))
        out = await _update({"id": RULE_ID, "sampling_rate": 0.25})
    stored = _stored_rule()
    sent = json.loads(patch.calls.last.request.content)
    assert sent == {
        "type": "llm_as_judge",
        "name": "answered",
        "project_id": PROJECT_ID,
        "project_ids": [PROJECT_ID, OTHER_PROJECT_ID],
        "sampling_rate": 0.25,
        "enabled": True,
        "trigger_scope": "production",
        "filters": stored["filters"],
        "code": stored["code"],
    }
    assert out["url"] == f"{OPIK_BASE}/ws/projects/{PROJECT_ID}/online-evaluation"


@pytest.mark.anyio
async def test_new_filters_and_messages_replace_the_stored_ones_in_wire_form() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(RULE_PATH).mock(return_value=httpx.Response(200, json=_stored_rule()))
        patch = mock.patch(RULE_PATH).mock(return_value=httpx.Response(204))
        await _update(
            {
                "id": RULE_ID,
                "filters": "",
                "model": "gpt-5.4-mini",
                "messages": [{"role": "assistant", "content": "Judge {{output}}"}],
            },
        )
    sent = json.loads(patch.calls.last.request.content)
    assert sent["filters"] == []
    assert sent["code"]["model"] == {
        "name": "gpt-5.4-mini",
        "temperature": 0.0,
        "custom_parameters": {"x": 1},
    }, "fields the operation does not model survive"
    assert sent["code"]["messages"] == [{"role": "AI", "content": "Judge {{output}}"}]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("rule_type", "data", "code"),
    [
        ("trace_thread_llm_as_judge", {"variables": {"x": "input"}}, "thread_rule_variables"),
        ("trace_thread_llm_as_judge", {"filters": 'name = "x"'}, "filters_invalid"),
        (
            "trace_thread_llm_as_judge",
            {"filters": "duration > 30"},
            "thread_rule_filter_unsupported",
        ),
        ("span_llm_as_judge", {"max_cost_usd": 1.0}, "span_rule_cost_limit"),
        ("user_defined_metric_python", {"enabled": False}, "rule_type_unsupported"),
    ],
)
async def test_a_change_that_does_not_fit_the_stored_rule_is_refused_before_the_write(
    rule_type: str, data: dict[str, object], code: str
) -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(RULE_PATH).mock(return_value=httpx.Response(200, json=_stored_rule(rule_type)))
        patch = mock.patch(RULE_PATH).mock(return_value=httpx.Response(204))
        with pytest.raises(ValidationFailedError, match=code):
            await _update({"id": RULE_ID, **data})
    assert not patch.called


@pytest.mark.anyio
async def test_an_update_of_a_missing_rule_is_refused_before_the_write() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(RULE_PATH).mock(return_value=httpx.Response(404))
        patch = mock.patch(RULE_PATH).mock(return_value=httpx.Response(204))
        with pytest.raises(ValidationFailedError, match="rule_not_found"):
            await _update({"id": RULE_ID, "enabled": False})
    assert not patch.called


@pytest.mark.anyio
async def test_an_update_with_nothing_to_change_sends_nothing() -> None:
    with (
        respx.mock(base_url=OPIK_BASE) as mock,
        pytest.raises(ValidationFailedError, match="nothing_to_change"),
    ):
        await _update({"id": RULE_ID})
    assert not mock.calls
