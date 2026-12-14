"""``annotation_queue.create`` and ``.update`` through the dispatcher, against a mocked backend."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
import respx

from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import ValidationFailedError

OPIK_BASE = "https://opik.test"
QUEUES = "/v1/private/annotation-queues"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
QUEUE_ID = "0193a300-0000-7000-8000-00000000a001"
VIEW = {
    "html": "<script>kit.mount(() => kit.h('p', { text: 'hi' }));</script>",
    "summary": "Annotators see a greeting.",
}
SETTINGS = Settings(opik_api_key="key-abc", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")
QUEUE_PAGE = f"{OPIK_BASE}/ws/projects/{PROJECT_ID}/annotation-queues"
ANNOTATOR_PAGE = f"{OPIK_BASE}/ws/sme?queueId={QUEUE_ID}"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _client() -> OpikClient:
    return OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws")


def _queue(*, with_view: bool) -> dict[str, object]:
    queue: dict[str, object] = {"id": QUEUE_ID, "project_id": PROJECT_ID, "name": "q"}
    if with_view:
        queue["annotator_view"] = {**VIEW, "kit_version": 1}
    return queue


async def _write(operation: str, data: dict[str, object]) -> dict[str, object]:
    return await run_write(operation=operation, data=data, client=_client(), settings=SETTINGS)


@pytest.mark.anyio
async def test_create_sends_the_view_with_the_kit_version_and_links_the_queue() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(QUEUES).mock(return_value=httpx.Response(201))
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_queue(with_view=True))
        )
        out = await _write(
            "annotation_queue.create",
            {
                "id": QUEUE_ID,
                "project_id": PROJECT_ID,
                "name": "q",
                "scope": "trace",
                "annotator_view": VIEW,
            },
        )
    sent = json.loads(post.calls.last.request.content)
    assert sent["annotator_view"] == {**VIEW, "kit_version": 1}
    assert sent["project_id"] == PROJECT_ID
    assert out["url"] == f"{QUEUE_PAGE}/{QUEUE_ID}"
    assert out["annotator_url"] == ANNOTATOR_PAGE
    assert "id" not in out, "the caller already has the id it sent"
    assert "warning" not in out


@pytest.mark.anyio
async def test_a_create_without_an_id_answers_with_the_id_the_backend_chose() -> None:
    """No view, so no read-back: the id and link come from Location alone."""
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.post(QUEUES).mock(
            return_value=httpx.Response(
                201, headers={"Location": f"{OPIK_BASE}{QUEUES}/{QUEUE_ID}"}
            )
        )
        read_back = mock.get(f"{QUEUES}/{QUEUE_ID}")
        out = await _write(
            "annotation_queue.create", {"project_id": PROJECT_ID, "name": "q", "scope": "trace"}
        )
    assert out["id"] == QUEUE_ID
    assert out["url"] == f"{QUEUE_PAGE}/{QUEUE_ID}"
    assert out["annotator_url"] == ANNOTATOR_PAGE
    assert not read_back.called


@pytest.mark.anyio
async def test_a_create_without_an_id_checks_the_view_of_the_queue_in_location() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(QUEUES).mock(
            return_value=httpx.Response(
                201, headers={"Location": f"{OPIK_BASE}{QUEUES}/{QUEUE_ID}"}
            )
        )
        read_back = mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_queue(with_view=True))
        )
        out = await _write(
            "annotation_queue.create",
            {"project_id": PROJECT_ID, "name": "q", "scope": "trace", "annotator_view": VIEW},
        )
    assert out["url"] == f"{QUEUE_PAGE}/{QUEUE_ID}"
    assert read_back.called


@pytest.mark.anyio
async def test_a_backend_that_drops_the_view_is_named_in_the_answer() -> None:
    """Released Opik before custom views ignores the field and answers 204."""
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_queue(with_view=False))
        )
        mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        out = await _write("annotation_queue.update", {"id": QUEUE_ID, "annotator_view": VIEW})
    assert out["ok"] is True
    assert "did not store the annotator view" in str(out["warning"])


@pytest.mark.anyio
async def test_a_failed_read_back_still_reports_the_write_as_done(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="opik_mcp.writes.operations.annotation_queue")
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            side_effect=[
                httpx.Response(200, json=_queue(with_view=False)),
                httpx.Response(500),
            ]
        )
        mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        out = await _write("annotation_queue.update", {"id": QUEUE_ID, "annotator_view": VIEW})
    assert out["ok"] is True
    assert "warning" in out
    assert "did not store" not in str(out["warning"]), "an unread view is not a dropped one"
    assert "read-back failed" in caplog.text


@pytest.mark.anyio
async def test_clearing_the_view_sends_an_empty_object_and_reads_nothing_back() -> None:
    """``annotator_view: None`` is dropped from the body, which the backend
    reads as "unchanged"; an empty object is what clears it."""
    with respx.mock(base_url=OPIK_BASE) as mock:
        get = mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_queue(with_view=True))
        )
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        out = await _write(
            "annotation_queue.update", {"id": QUEUE_ID, "clear_annotator_view": True}
        )
    assert json.loads(patch.calls.last.request.content) == {"annotator_view": {}}
    assert get.call_count == 1, "only the project lookup before the write"
    assert out["url"] == f"{QUEUE_PAGE}/{QUEUE_ID}"
    assert out["annotator_url"] == ANNOTATOR_PAGE
    assert "warning" not in out


@pytest.mark.anyio
async def test_an_update_of_a_missing_queue_is_refused_before_the_write() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(404))
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        with pytest.raises(ValidationFailedError, match="queue_not_found"):
            await _write("annotation_queue.update", {"id": QUEUE_ID, "name": "renamed"})
    assert not patch.called


@pytest.mark.anyio
async def test_a_failed_project_lookup_costs_only_the_link(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="opik_mcp.writes.operations.annotation_queue")
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(500))
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        out = await _write("annotation_queue.update", {"id": QUEUE_ID, "name": "renamed"})
    assert patch.called
    assert out["ok"] is True
    assert "url" not in out
    assert "project lookup failed" in caplog.text


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("view", "code"),
    [
        ({"html": VIEW["html"]}, "missing"),
        ({**VIEW, "summary": "Annotators see the email.\nThen the reply."}, "summary_multiline"),
    ],
)
async def test_a_view_needs_a_one_line_summary_since_the_queue_form_shows_it(
    view: dict[str, str], code: str
) -> None:
    """An update replaces the whole view, so html sent alone would erase the summary."""
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        with pytest.raises(ValidationFailedError, match=code):
            await _write("annotation_queue.update", {"id": QUEUE_ID, "annotator_view": view})
    assert not patch.called


@pytest.mark.anyio
async def test_setting_and_clearing_the_view_at_once_is_refused() -> None:
    with pytest.raises(ValidationFailedError, match="view_conflict"):
        await run_write(
            operation="annotation_queue.update",
            data={"id": QUEUE_ID, "annotator_view": VIEW, "clear_annotator_view": True},
            dry_run=True,
        )


@pytest.mark.anyio
async def test_a_view_over_the_backend_cap_is_refused_without_echoing_it() -> None:
    html = "x" * 200_001
    with pytest.raises(ValidationFailedError) as refused:
        await run_write(
            operation="annotation_queue.update",
            data={"id": QUEUE_ID, "annotator_view": {"html": html}},
            dry_run=True,
        )
    assert "string_too_long" in str(refused.value)
    assert html not in str(refused.value)


LOW_SCORES = {"field": "feedback_scores", "operator": "<", "key": "claim_complete", "value": "1"}


@pytest.mark.anyio
async def test_a_queue_automation_goes_out_as_filter_groups_and_is_read_back() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(QUEUES).mock(return_value=httpx.Response(201))
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(
                200,
                json={
                    **_queue(with_view=False),
                    "automation": {"enabled": True, "filter_groups": [[LOW_SCORES]]},
                },
            )
        )
        out = await _write(
            "annotation_queue.create",
            {
                "id": QUEUE_ID,
                "project_id": PROJECT_ID,
                "name": "q",
                "scope": "thread",
                "automation": {
                    "filter_groups": ["feedback_scores.claim_complete < 1"],
                    "max_items_in_queue": 50,
                },
            },
        )
    sent = json.loads(post.calls.last.request.content)
    assert sent["automation"] == {
        "enabled": True,
        "filter_groups": [[LOW_SCORES]],
        "max_items_in_queue": 50,
    }
    assert "warning" not in out


@pytest.mark.anyio
async def test_a_backend_that_drops_the_automation_is_named_in_the_answer() -> None:
    """Released Opik before queue automation ignores the field and answers 201."""
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(QUEUES).mock(return_value=httpx.Response(201))
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_queue(with_view=False))
        )
        out = await _write(
            "annotation_queue.create",
            {
                "id": QUEUE_ID,
                "project_id": PROJECT_ID,
                "name": "q",
                "scope": "trace",
                "automation": {"filter_groups": ["feedback_scores.claim_complete < 1"]},
            },
        )
    assert out["ok"] is True
    assert "did not store the automation" in str(out["warning"])


@pytest.mark.anyio
async def test_a_filter_group_with_a_field_the_scope_lacks_is_refused_before_the_queue_exists() -> (
    None
):
    with (
        respx.mock(base_url=OPIK_BASE) as mock,
        pytest.raises(ValidationFailedError, match="filters_invalid"),
    ):
        await _write(
            "annotation_queue.create",
            {
                "project_id": PROJECT_ID,
                "name": "q",
                "scope": "trace",
                "automation": {"filter_groups": ["number_of_messages > 2"]},
            },
        )
    assert not mock.calls


def _thread_queue(**extra: object) -> dict[str, object]:
    return {**_queue(with_view=False), "scope": "thread", **extra}


@pytest.mark.anyio
async def test_an_update_replaces_the_automation_and_reads_it_back() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        get = mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(
                200,
                json=_thread_queue(automation={"enabled": True, "filter_groups": [[LOW_SCORES]]}),
            )
        )
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        out = await _write(
            "annotation_queue.update",
            {
                "id": QUEUE_ID,
                "automation": {"filter_groups": ["feedback_scores.claim_complete < 1"]},
            },
        )
    assert json.loads(patch.calls.last.request.content) == {
        "automation": {"enabled": True, "filter_groups": [[LOW_SCORES]]}
    }
    assert get.call_count == 2, "the scope lookup before the write and the read-back after"
    assert "warning" not in out


@pytest.mark.anyio
async def test_disabling_the_automation_keeps_its_rules_and_reads_nothing_back() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        get = mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_thread_queue())
        )
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        out = await _write("annotation_queue.update", {"id": QUEUE_ID, "disable_automation": True})
    assert json.loads(patch.calls.last.request.content) == {"automation": {"enabled": False}}
    assert get.call_count == 1, "only the lookup before the write"
    assert out["ok"] is True


@pytest.mark.anyio
async def test_an_update_whose_filters_do_not_fit_the_queue_scope_is_refused_before_the_write() -> (
    None
):
    """``name`` is a trace field: the group compiles, but not for a thread queue."""
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_thread_queue())
        )
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        with pytest.raises(ValidationFailedError, match="filters_invalid"):
            await _write(
                "annotation_queue.update",
                {"id": QUEUE_ID, "automation": {"filter_groups": ['name = "claims_turn"']}},
            )
    assert not patch.called


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("data", "code"),
    [
        (
            {
                "automation": {"filter_groups": ["feedback_scores.x < 1"]},
                "disable_automation": True,
            },
            "automation_conflict",
        ),
        ({"automation": {"filter_groups": ["no_such_field = 1"]}}, "filters_invalid"),
        ({"enable_automation": True, "disable_automation": True}, "automation_conflict"),
        ({"clear_max_items_in_queue": True}, "automation_conflict"),
        (
            {
                "automation": {"filter_groups": ["feedback_scores.x < 1"], "max_items_in_queue": 5},
                "clear_max_items_in_queue": True,
            },
            "automation_conflict",
        ),
    ],
    ids=[
        "replace-and-disable",
        "bad-filter",
        "enable-and-disable",
        "clear-ceiling-alone-would-stop-routing",
        "set-and-clear-ceiling",
    ],
)
async def test_an_automation_update_the_operation_can_rule_out_sends_nothing(
    data: dict[str, object], code: str
) -> None:
    with respx.mock(base_url=OPIK_BASE) as mock, pytest.raises(ValidationFailedError, match=code):
        await _write("annotation_queue.update", {"id": QUEUE_ID, **data})
    assert not mock.calls


@pytest.mark.anyio
async def test_enabling_turns_routing_on_with_the_stored_rules_and_can_drop_the_ceiling() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        get = mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_thread_queue())
        )
        patch = mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=httpx.Response(204))
        await _write(
            "annotation_queue.update",
            {"id": QUEUE_ID, "enable_automation": True, "clear_max_items_in_queue": True},
        )
    assert json.loads(patch.calls.last.request.content) == {
        "automation": {"enabled": True, "clear_max_items_in_queue": True}
    }
    assert get.call_count == 1, "no filter groups were sent, so there is nothing to read back"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("operation", "data", "backend_error", "code"),
    [
        (
            "annotation_queue.create",
            {
                "project_id": PROJECT_ID,
                "name": "q",
                "scope": "trace",
                "automation": {"filter_groups": ["feedback_scores.x < 1"]},
            },
            "Annotation queue automation requires conditions",
            "automation_unsupported",
        ),
        (
            "annotation_queue.update",
            {"id": QUEUE_ID, "enable_automation": True},
            "Annotation queue automation requires filter groups",
            "automation_missing",
        ),
    ],
    ids=["opik-before-2.4-takes-conditions", "nothing-stored-to-turn-on"],
)
async def test_an_automation_400_names_the_fix(
    operation: str, data: dict[str, object], backend_error: str, code: str
) -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get(f"{QUEUES}/{QUEUE_ID}").mock(
            return_value=httpx.Response(200, json=_thread_queue())
        )
        rejected = httpx.Response(400, json={"errors": [backend_error]})
        mock.post(QUEUES).mock(return_value=rejected)
        mock.patch(f"{QUEUES}/{QUEUE_ID}").mock(return_value=rejected)
        with pytest.raises(ValidationFailedError, match=code):
            await _write(operation, data)
