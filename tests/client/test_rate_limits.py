"""Opik's per-workspace request budget (429) at the read tool's door.

The transport is mocked with respx and the sleep is recorded instead of taken,
so a test sees how long the server would have waited without waiting.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx
from mcp.server.fastmcp.exceptions import ToolError

from opik_mcp.analytics.errors import bucket_exception
from opik_mcp.client import rate_limit
from opik_mcp.client.rate_limit import WAIT_BUDGET_SECONDS, WaitBudget
from opik_mcp.config import Settings
from opik_mcp.read_list.list_tool import run_list
from opik_mcp.read_list.read_tool import run_read
from opik_mcp.writes.write_tool import run_write

OPIK_BASE = "https://opik.test"
SETTINGS = Settings(opik_api_key="k", comet_workspace="ws", opik_url=OPIK_BASE)

TRACE_ID = "11111111-1111-4111-8111-111111111111"
PROJECT_ID = "22222222-2222-4222-8222-222222222222"
TRACE = {"id": TRACE_ID, "name": "t", "project_id": PROJECT_ID}
SPANS = {"content": [{"id": "sp-1", "name": "child"}], "page": 1, "size": 1, "total": 1}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def slept(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    waits: list[float] = []

    async def record(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(rate_limit, "_sleep", record)
    return waits


def _too_many(reset_seconds: int) -> httpx.Response:
    return httpx.Response(
        429,
        headers={
            "RateLimit-Reset": str(reset_seconds),
            "Opik-Get-Spans-Remaining-Limit": "0",
            "Opik-Get-Spans-Remaining-Limit-TTL-Millis": str(reset_seconds * 1000),
        },
        json={"code": 429, "message": "Too Many Requests"},
    )


def _payload(out: str) -> dict[str, object]:
    body: dict[str, object] = json.loads(out.split("\n", 1)[1])
    return body


@pytest.mark.anyio
async def test_a_429_that_resets_within_the_budget_is_retried_and_the_read_succeeds(
    slept: list[float],
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/traces/{TRACE_ID}").mock(
            return_value=httpx.Response(200, json=TRACE)
        )
        spans = mock.get("/v1/private/spans").mock(
            side_effect=[_too_many(2), httpx.Response(200, json=SPANS)]
        )
        out = _payload(await run_read("trace", TRACE_ID, settings=SETTINGS))

    assert spans.call_count == 2
    assert slept == [2]
    assert out["spans"] == SPANS["content"]


@pytest.mark.anyio
async def test_a_429_past_the_budget_is_a_rate_limit_error_with_the_wait_and_no_sleep(
    slept: list[float],
) -> None:
    reset = int(WAIT_BUDGET_SECONDS) + 20
    with respx.mock(base_url=OPIK_BASE) as mock:
        trace = mock.get(f"/v1/private/traces/{TRACE_ID}").mock(return_value=_too_many(reset))
        with pytest.raises(ToolError) as refused:
            await run_read("trace", TRACE_ID, settings=SETTINGS)

    assert trace.call_count == 1
    assert slept == []
    message = str(refused.value)
    assert "rate limit" in message
    assert f"after {reset} s" in message
    assert bucket_exception(refused.value) == "rate_limited"


@pytest.mark.anyio
async def test_a_bucket_reported_empty_is_waited_out_before_the_next_request(
    slept: list[float],
) -> None:
    emptied = httpx.Response(
        200,
        headers={
            "Opik-Get-Spans-Remaining-Limit": "0",
            "Opik-Get-Spans-Remaining-Limit-TTL-Millis": "4000",
        },
        json=SPANS,
    )
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/traces/{TRACE_ID}").mock(
            return_value=httpx.Response(200, json=TRACE)
        )
        spans = mock.get("/v1/private/spans").mock(
            side_effect=[emptied, httpx.Response(200, json=SPANS)]
        )
        await run_read("trace", TRACE_ID, settings=SETTINGS)
        assert slept == []
        await run_read("trace", TRACE_ID, settings=SETTINGS)

    assert spans.call_count == 2
    assert len(slept) == 1
    assert 3.5 < slept[0] <= 4.0


@pytest.mark.anyio
async def test_a_trace_whose_spans_hit_the_rate_limit_says_so_and_gives_the_call(
    slept: list[float],
) -> None:
    reset = int(WAIT_BUDGET_SECONDS) + 20
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/traces/{TRACE_ID}").mock(
            return_value=httpx.Response(200, json=TRACE)
        )
        mock.get("/v1/private/spans").mock(return_value=_too_many(reset))
        out = _payload(await run_read("trace", TRACE_ID, settings=SETTINGS))

    assert "spans" not in out, "a failed spans call must not read as a trace without spans"
    error = str(out["spansError"])
    assert "rate limit" in error
    assert f"after {reset} s" in error
    assert f"list('span', project_id='{PROJECT_ID}'" in error
    assert slept == []


@pytest.mark.anyio
async def test_the_per_key_bucket_is_waited_out_by_that_key_only(slept: list[float]) -> None:
    emptied = httpx.Response(
        200,
        headers={
            "Opik-User-Remaining-Limit": "0",
            "Opik-User-Remaining-Limit-TTL-Millis": "4000",
        },
        json=SPANS,
    )
    other_key = Settings(opik_api_key="other", comet_workspace="ws", opik_url=OPIK_BASE)
    same_key_other_ws = Settings(opik_api_key="k", comet_workspace="ws-2", opik_url=OPIK_BASE)
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/traces/{TRACE_ID}").mock(
            return_value=httpx.Response(200, json=TRACE)
        )
        mock.get("/v1/private/spans").mock(
            side_effect=[emptied, httpx.Response(200, json=SPANS), httpx.Response(200, json=SPANS)]
        )
        await run_read("trace", TRACE_ID, settings=SETTINGS)
        await run_read("trace", TRACE_ID, settings=other_key)
        assert slept == [], "another key in the same workspace has its own per-key budget"
        await run_read("trace", TRACE_ID, settings=same_key_other_ws)

    assert len(slept) == 1, "the same key in another workspace shares the per-key budget"


@pytest.mark.anyio
async def test_a_cancelled_wait_costs_only_the_time_it_slept() -> None:
    budget = WaitBudget(10.0)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await budget.spend(8.0)

    assert budget.left > 9.0


THREAD_ID = "conv-1"
PROMPT_ID = "33333333-3333-4333-8333-333333333333"
THREAD = {"id": THREAD_ID, "project_id": PROJECT_ID, "status": "active"}


def _rate_limit_sentence(what: str, reset: int) -> str:
    return (
        f"Opik rate limit reached for {what} (429): this workspace's request budget, "
        "shared with the Opik UI and SDKs, is spent for now. Repeat the same call "
        f"after {reset} s; one list(...) with fields=[...] spends less of it than many reads."
    )


@pytest.mark.anyio
async def test_a_rate_limited_read_says_whose_budget_how_long_and_what_to_repeat(
    slept: list[float],
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/traces/{TRACE_ID}").mock(return_value=_too_many(40))
        with pytest.raises(ToolError) as refused:
            await run_read("trace", TRACE_ID, settings=SETTINGS)

    assert str(refused.value) == _rate_limit_sentence(f"trace {TRACE_ID!r}", 40)


@pytest.mark.anyio
async def test_a_spent_per_key_budget_is_named_as_the_keys(slept: list[float]) -> None:
    per_key = httpx.Response(
        429,
        headers={
            "RateLimit-Reset": "40",
            "Opik-User-Remaining-Limit": "0",
            "Opik-User-Remaining-Limit-TTL-Millis": "40000",
            "Opik-Get-Spans-Remaining-Limit": "12",
        },
    )
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/traces/{TRACE_ID}").mock(return_value=per_key)
        with pytest.raises(ToolError) as refused:
            await run_read("trace", TRACE_ID, settings=SETTINGS)

    assert "this API key's request budget" in str(refused.value)


@pytest.mark.anyio
async def test_a_thread_whose_turns_hit_the_rate_limit_says_so_and_gives_the_call(
    slept: list[float],
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post("/v1/private/traces/threads/retrieve").mock(
            return_value=httpx.Response(200, json=THREAD)
        )
        mock.get("/v1/private/traces").mock(return_value=_too_many(40))
        out = _payload(
            await run_read("thread", THREAD_ID, project_id=PROJECT_ID, settings=SETTINGS)
        )

    assert "messages" not in out
    error = str(out["messagesError"])
    assert "Opik rate limit (429)" in error
    assert error.endswith(
        f"Run list('trace', project_id='{PROJECT_ID}', "
        f"filters='thread_id = \"{THREAD_ID}\"') after 40 s."
    )


@pytest.mark.anyio
async def test_a_prompt_whose_versions_hit_the_rate_limit_says_so_and_gives_the_call(
    slept: list[float],
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/prompts/{PROMPT_ID}").mock(
            return_value=httpx.Response(200, json={"id": PROMPT_ID, "name": "p"})
        )
        mock.get(f"/v1/private/prompts/{PROMPT_ID}/versions").mock(return_value=_too_many(40))
        out = _payload(await run_read("prompt", PROMPT_ID, settings=SETTINGS))

    assert "versions" not in out
    assert str(out["versionsError"]).endswith(
        f"Run list('prompt_version', prompt_id='{PROMPT_ID}') after 40 s."
    )


@pytest.mark.anyio
async def test_a_rate_limited_name_lookup_is_not_reported_as_not_found(
    slept: list[float],
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get("/v1/private/projects").mock(return_value=_too_many(40))
        with pytest.raises(ToolError) as refused:
            await run_read("project", "support-bot", settings=SETTINGS)

    message = str(refused.value)
    assert "rate limit" in message
    assert "not found" not in message.lower()


@pytest.mark.anyio
async def test_a_rate_limited_write_is_retried_within_the_budget(slept: list[float]) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"/v1/private/traces/{TRACE_ID}/comments").mock(
            side_effect=[_too_many(2), httpx.Response(201)]
        )
        out = await run_write(
            operation="comment.create",
            data={"target": "trace", "target_id": TRACE_ID, "text": "x"},
            settings=SETTINGS,
        )

    assert out["ok"] is True
    assert post.call_count == 2
    assert slept == [2]


@pytest.mark.anyio
async def test_a_write_past_the_budget_says_rate_limit_and_the_wait(slept: list[float]) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"/v1/private/traces/{TRACE_ID}/comments").mock(return_value=_too_many(40))
        with pytest.raises(ToolError) as refused:
            await run_write(
                operation="comment.create",
                data={"target": "trace", "target_id": TRACE_ID, "text": "x"},
                settings=SETTINGS,
            )

    message = json.loads(str(refused.value))["message"]
    assert message == (
        "Opik rate limit reached for 'comment.create' (429): this workspace's request "
        "budget, shared with the Opik UI and SDKs, is spent for now. Retry the same "
        "write('comment.create', data=…) after 40 s."
    )
    assert slept == []


@pytest.mark.anyio
async def test_parallel_waits_in_one_call_cannot_spend_the_same_seconds() -> None:
    budget = WaitBudget(10.0)
    first = asyncio.create_task(budget.spend(6.0))
    await asyncio.sleep(0)

    assert not budget.allows(6.0), "the first wait's seconds are already taken"
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first


@pytest.mark.anyio
async def test_a_bucket_empty_for_longer_than_the_budget_is_not_asked_again(
    slept: list[float],
) -> None:
    emptied = httpx.Response(
        200,
        headers={
            "Opik-Get-Spans-Remaining-Limit": "0",
            "Opik-Get-Spans-Remaining-Limit-TTL-Millis": "40000",
        },
        json=SPANS,
    )
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"/v1/private/traces/{TRACE_ID}").mock(
            return_value=httpx.Response(200, json=TRACE)
        )
        spans = mock.get("/v1/private/spans").mock(return_value=emptied)
        await run_read("trace", TRACE_ID, settings=SETTINGS)
        out = _payload(await run_read("trace", TRACE_ID, settings=SETTINGS))

    assert spans.call_count == 1
    assert slept == []
    assert str(out["spansError"]).endswith("after 40 s.")


def _traces(count: int) -> list[dict[str, str]]:
    return [{"name": f"t{n}", "start_time": "2026-05-18T12:00:00Z"} for n in range(count)]


@pytest.mark.anyio
async def test_a_batch_waits_when_the_bucket_holds_fewer_events_than_its_rows(
    slept: list[float],
) -> None:
    two_left = httpx.Response(
        200,
        headers={
            "Opik-Workspace-Remaining-Limit": "2",
            "Opik-Workspace-Remaining-Limit-TTL-Millis": "5000",
        },
    )
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post("/v1/private/traces/batch").mock(return_value=two_left)
        await run_write(operation="trace.create", data=_traces(2), settings=SETTINGS)
        await run_write(operation="trace.create", data=_traces(2), settings=SETTINGS)
        assert slept == [], "two rows fit the two events left"
        await run_write(operation="trace.create", data=_traces(3), settings=SETTINGS)

    assert len(slept) == 1
    assert 4.5 < slept[0] <= 5.0


@pytest.mark.anyio
async def test_an_empty_page_whose_explanation_hit_the_rate_limit_says_so(
    slept: list[float],
) -> None:
    empty = {"content": [], "page": 1, "size": 10, "total": 0}
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get("/v1/private/experiments").mock(
            side_effect=[httpx.Response(200, json=empty), _too_many(40)]
        )
        out = await run_list("experiment", name="nightly", settings=SETTINGS)

    assert "Could not check how many experiments the workspace has: Opik rate limit (429)" in out
    assert "after 40 s" in out
