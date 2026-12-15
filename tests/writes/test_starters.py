"""The evaluation starter writes through the dispatcher, against a mocked backend."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.writes.dispatch import run_write
from opik_mcp.writes.errors import BackendError, ValidationFailedError
from opik_mcp.writes.registry import WRITE_REGISTRY

OPIK_BASE = "https://opik.test"
STARTERS = "/v1/private/evaluation-starters"
PROJECT_ID = "0193a300-0000-7000-8000-00000000b001"
BUILD_ID = "0193a300-0000-7000-8000-00000000b002"
SET_ID = "0193a300-0000-7000-8000-00000000b003"
TRACE_ID = "0193a300-0000-7000-8000-00000000b004"
SETTINGS = Settings(opik_api_key="key-abc", comet_workspace="ws", opik_url=f"{OPIK_BASE}/api")
CODE_CASE: dict[str, object] = {"input": {"question": "When will my order arrive?"}}
ASSERTION: dict[str, object] = {"kind": "assertion", "text": "Does not promise a delivery date."}
METRIC: dict[str, object] = {"kind": "metric", "name": "equals"}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _write(operation: str, data: dict[str, object]) -> dict[str, object]:
    client = OpikClient(base_url=OPIK_BASE, api_key="key-abc", workspace="ws")
    return await run_write(operation=operation, data=data, client=client, settings=SETTINGS)


def _create(**fields: object) -> dict[str, object]:
    return {
        "project_id": PROJECT_ID,
        "name": "follows-the-prompt",
        "starter_id": "follows_prompt",
        "harness": "claude_code",
        "cases": [CODE_CASE],
        **fields,
    }


def _created(dataset_type: str, *checks: dict[str, object]) -> httpx.Response:
    """The build opik-backend answers a create with: the set, its type, the proposal it kept."""
    return httpx.Response(
        201,
        json={
            "id": BUILD_ID,
            "status": "accepted",
            "dataset_id": SET_ID,
            "dataset_type": dataset_type,
            "proposal": {"cases": [CODE_CASE], "checks": list(checks)},
        },
    )


# --- evaluation_starter_build.start ---------------------------------------- #


@pytest.mark.anyio
async def test_a_build_starts_for_the_picked_starter_and_answers_with_the_read_that_waits() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"{STARTERS}/builds").mock(
            return_value=httpx.Response(201, json={"id": BUILD_ID, "status": "building"})
        )
        out = await _write(
            "evaluation_starter_build.start",
            {"project_id": PROJECT_ID, "starter_id": "find_and_fix", "harness": "cursor"},
        )

    assert json.loads(post.calls.last.request.content) == {
        "project_id": PROJECT_ID,
        "starter_id": "find_and_fix",
        "harness": "cursor",
    }
    assert out["id"] == BUILD_ID
    assert f"read('evaluation_starter_build', '{BUILD_ID}')" in str(out["next"])


@pytest.mark.anyio
async def test_a_goal_in_the_users_words_is_sent_in_place_of_a_starter() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"{STARTERS}/builds").mock(
            return_value=httpx.Response(201, json={"id": BUILD_ID, "status": "building"})
        )
        await _write(
            "evaluation_starter_build.start",
            {"project_id": PROJECT_ID, "goal": "catch rude replies", "harness": "codex"},
        )

    assert json.loads(post.calls.last.request.content) == {
        "project_id": PROJECT_ID,
        "goal": "catch rude replies",
        "harness": "codex",
    }


@pytest.mark.anyio
async def test_a_project_named_instead_of_identified_is_sent_as_its_id() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.get("/v1/private/projects").mock(
            return_value=httpx.Response(200, json={"content": [{"id": PROJECT_ID, "name": "demo"}]})
        )
        post = mock.post(f"{STARTERS}/builds").mock(
            return_value=httpx.Response(201, json={"id": BUILD_ID, "status": "building"})
        )
        await _write(
            "evaluation_starter_build.start",
            {"project_name": "demo", "starter_id": "grounded", "harness": "claude_code"},
        )

    sent = json.loads(post.calls.last.request.content)
    assert sent["project_id"] == PROJECT_ID
    assert "project_name" not in sent


@pytest.mark.anyio
async def test_a_project_name_opik_does_not_have_is_refused_before_anything_is_written() -> None:
    with respx.mock(base_url=OPIK_BASE, assert_all_called=False) as mock:
        mock.get("/v1/private/projects").mock(
            return_value=httpx.Response(200, json={"content": []})
        )
        post = mock.post(f"{STARTERS}/builds")
        with pytest.raises(ValidationFailedError, match="project_scope_missing") as refused:
            await _write(
                "evaluation_starter_build.start",
                {"project_name": "nope", "starter_id": "grounded", "harness": "claude_code"},
            )

    assert not post.called
    assert "nope" in refused.value.message


@pytest.mark.anyio
async def test_a_build_that_fails_at_once_says_why_and_sends_no_one_to_wait_on_it() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/builds").mock(
            return_value=httpx.Response(
                201, json={"id": BUILD_ID, "status": "failed", "failure_reason": "out_of_credits"}
            )
        )
        out = await _write(
            "evaluation_starter_build.start",
            {"project_id": PROJECT_ID, "starter_id": "find_and_fix", "harness": "cursor"},
        )

    assert out["id"] == BUILD_ID
    assert "out_of_credits" in str(out["next"])
    assert "read('evaluation_starter_build'" not in str(out["next"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    "subject",
    [
        {},
        {"starter_id": "find_and_fix", "goal": "catch rude replies"},
        {"goal": "   "},
    ],
    ids=["neither", "both", "a blank goal"],
)
async def test_a_build_takes_exactly_one_of_a_starter_and_a_goal(subject: dict[str, str]) -> None:
    with pytest.raises(ValidationFailedError, match="build_subject_invalid"):
        await run_write(
            operation="evaluation_starter_build.start",
            data={"project_id": PROJECT_ID, "harness": "cursor", **subject},
            dry_run=True,
        )


@pytest.mark.anyio
async def test_a_starter_outside_the_fixed_list_is_refused_with_the_list() -> None:
    with pytest.raises(ValidationFailedError) as refused:
        await run_write(
            operation="evaluation_starter_build.start",
            data={"project_id": PROJECT_ID, "starter_id": "be_nice", "harness": "cursor"},
            dry_run=True,
        )

    [issue] = refused.value.extra["issues"]
    assert issue["field"] == "starter_id"
    assert "'follows_prompt'" in issue["message"]


# --- evaluation_starter.create --------------------------------------------- #


@pytest.mark.anyio
async def test_cases_from_the_code_are_sent_as_the_code_flow_with_the_project_as_an_id() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"{STARTERS}/proposals").mock(
            return_value=_created("evaluation_suite", ASSERTION)
        )
        await _write("evaluation_starter.create", _create(checks=[ASSERTION]))

    assert json.loads(post.calls.last.request.content) == {
        "project_id": PROJECT_ID,
        "name": "follows-the-prompt",
        "starter_id": "follows_prompt",
        "harness": "claude_code",
        "flow": "code",
        "cases": [{**CODE_CASE, "assertions": []}],
        "checks": [ASSERTION],
    }


@pytest.mark.anyio
async def test_a_confirmed_build_is_sent_with_its_id_and_its_traces_as_the_cases() -> None:
    case = {"trace_id": TRACE_ID, "reason": "promised a date", "assertions": ["Names no date."]}
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"{STARTERS}/proposals").mock(return_value=_created("evaluation_suite"))
        await _write("evaluation_starter.create", _create(build_id=BUILD_ID, cases=[case]))

    sent = json.loads(post.calls.last.request.content)
    # The backend takes the build's own flow; this call cannot know whether it was a goal.
    assert "flow" not in sent
    assert sent["build_id"] == BUILD_ID
    assert sent["cases"] == [case]


@pytest.mark.anyio
async def test_a_create_without_checks_still_sends_the_list_the_backend_requires() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"{STARTERS}/proposals").mock(return_value=_created("dataset"))
        await _write("evaluation_starter.create", _create(starter_id="find_and_fix"))

    assert json.loads(post.calls.last.request.content)["checks"] == []


@pytest.mark.anyio
async def test_a_cases_own_assertions_travel_on_that_case() -> None:
    cases = [
        {**CODE_CASE, "assertions": ["Refuses the return, which is past 30 days."]},
        {"input": "Where is my refund?"},
    ]
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"{STARTERS}/proposals").mock(return_value=_created("evaluation_suite"))
        out = await _write("evaluation_starter.create", _create(cases=cases))

    sent = json.loads(post.calls.last.request.content)
    assert [case["assertions"] for case in sent["cases"]] == [
        ["Refuses the return, which is past 30 days."],
        [],
    ]
    assert out["cases_with_own_assertions"] == 1
    assert out["item_count"] == 2


@pytest.mark.anyio
async def test_the_answer_names_the_set_and_does_not_echo_the_proposal_back() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/proposals").mock(
            return_value=_created("evaluation_suite", ASSERTION)
        )
        out = await _write("evaluation_starter.create", _create(checks=[ASSERTION]))

    assert "backend_body" not in out
    assert "cases" not in json.dumps(out)
    assert (out["id"], out["name"]) == (SET_ID, "follows-the-prompt")
    assert out["url"] == f"{OPIK_BASE}/ws/projects/{PROJECT_ID}/datasets/{SET_ID}"


@pytest.mark.anyio
async def test_a_test_suite_reports_the_assertions_opik_stored_and_hands_back_the_rest() -> None:
    """``stored_checks`` is the backend's record; a metric is never stored."""
    kept: dict[str, object] = {
        "kind": "assertion",
        "text": "Does not promise a delivery date (as stored).",
    }
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/proposals").mock(
            return_value=_created("evaluation_suite", kept, METRIC)
        )
        out = await _write("evaluation_starter.create", _create(checks=[ASSERTION, METRIC]))

    assert out["stored_checks"] == ["Does not promise a delivery date (as stored)."]
    run_yourself = out["run_yourself"]
    assert isinstance(run_yourself, dict)
    assert run_yourself["checks"] == [METRIC]
    assert "cases_with_own_assertions" not in out


@pytest.mark.anyio
async def test_a_dataset_stores_no_checks_and_hands_every_one_back_to_run() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/proposals").mock(return_value=_created("dataset", ASSERTION, METRIC))
        out = await _write(
            "evaluation_starter.create",
            _create(starter_id="find_and_fix", checks=[ASSERTION, METRIC]),
        )

    assert "stored_checks" not in out
    run_yourself = out["run_yourself"]
    assert isinstance(run_yourself, dict)
    assert run_yourself["checks"] == [ASSERTION, METRIC]


@pytest.mark.anyio
async def test_a_set_with_nothing_left_to_run_says_nothing_about_running() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/proposals").mock(
            return_value=_created("evaluation_suite", ASSERTION)
        )
        out = await _write("evaluation_starter.create", _create(checks=[ASSERTION]))

    assert "run_yourself" not in out


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"cases": [{"input": "hi", "trace_id": TRACE_ID}]}, "case_source_invalid"),
        ({"cases": [{"reason": "no source at all"}]}, "case_source_invalid"),
        ({"build_id": BUILD_ID}, "case_source_invalid"),
        ({"cases": [{"trace_id": TRACE_ID}]}, "case_source_invalid"),
        ({"checks": [{"kind": "assertion", "name": "equals"}]}, "check_text_missing"),
        ({"checks": [{"kind": "metric", "text": "Is polite."}]}, "check_name_missing"),
        ({"cases": [{"input": "hi", "assertions": ["a"] * 6}]}, "too_long"),
        ({"cases": []}, "too_short"),
        ({"project_id": None}, "project_scope_missing"),
    ],
    ids=[
        "a case with both sources",
        "a case with neither source",
        "a build with cases from the code",
        "traces without a build",
        "an assertion without its sentence",
        "a metric without its name",
        "six assertions on one case",
        "no cases",
        "no project",
    ],
)
async def test_a_proposal_opik_would_reject_is_refused_before_it_is_sent(
    fields: dict[str, object], code: str
) -> None:
    with pytest.raises(ValidationFailedError, match=code):
        await run_write(operation="evaluation_starter.create", data=_create(**fields), dry_run=True)


@pytest.mark.anyio
async def test_a_name_that_is_taken_comes_back_as_one_sentence_with_the_call_to_retry() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/proposals").mock(
            return_value=httpx.Response(
                409, json={"errors": ["Dataset already exists"], "trace": "backend internals"}
            )
        )
        with pytest.raises(BackendError) as refused:
            await _write("evaluation_starter.create", _create())

    envelope = refused.value.to_dict()
    assert envelope["backend_error"] == {"status": 409}
    assert envelope["backend_message"] == "Dataset already exists"
    assert "write('evaluation_starter.create', data=…)" in str(envelope["message"])
    assert "backend internals" not in refused.value.to_json()
    assert STARTERS not in refused.value.to_json()


@pytest.mark.anyio
async def test_a_server_error_names_the_retry_and_keeps_the_backends_body_out() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/builds").mock(
            return_value=httpx.Response(503, json={"message": "ollie unavailable"})
        )
        with pytest.raises(BackendError) as refused:
            await _write(
                "evaluation_starter_build.start",
                {"project_id": PROJECT_ID, "starter_id": "grounded", "harness": "cursor"},
            )

    envelope = refused.value.to_dict()
    assert envelope["backend_error"] == {"status": 503}
    assert "write('evaluation_starter_build.start', data=…)" in str(envelope["message"])
    assert "ollie unavailable" not in refused.value.to_json()


# --- evaluation_starter.dismiss -------------------------------------------- #


@pytest.mark.anyio
async def test_a_dismissal_names_the_project_in_the_query_and_sends_no_fields() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        put = mock.put(f"{STARTERS}/dismissal").mock(return_value=httpx.Response(204))
        out = await _write("evaluation_starter.dismiss", {"project_id": PROJECT_ID})

    request = put.calls.last.request
    assert dict(request.url.params) == {"project_id": PROJECT_ID}
    assert json.loads(request.content) == {}
    assert out["ok"] is True


@pytest.mark.anyio
async def test_undoing_a_dismissal_deletes_it_for_the_same_project() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        undone = mock.delete(f"{STARTERS}/dismissal").mock(return_value=httpx.Response(204))
        out = await _write(
            "evaluation_starter.dismiss", {"project_id": PROJECT_ID, "dismissed": False}
        )

    assert dict(undone.calls.last.request.url.params) == {"project_id": PROJECT_ID}
    assert out["ok"] is True
    assert out["method"] == "DELETE"


@pytest.mark.anyio
async def test_a_dismissal_takes_nothing_but_the_project() -> None:
    with pytest.raises(ValidationFailedError, match="extra_forbidden"):
        await run_write(
            operation="evaluation_starter.dismiss",
            data={"project_id": PROJECT_ID, "starter_id": "grounded"},
            dry_run=True,
        )


@pytest.mark.anyio
async def test_a_dismissal_of_a_project_opik_does_not_have_says_to_check_its_id() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.put(f"{STARTERS}/dismissal").mock(return_value=httpx.Response(404))
        mock.get(STARTERS).mock(return_value=httpx.Response(404))
        mock.get(f"/v1/private/projects/{PROJECT_ID}").mock(return_value=httpx.Response(404))
        with pytest.raises(BackendError) as refused:
            await _write("evaluation_starter.dismiss", {"project_id": PROJECT_ID})

    assert refused.value.to_dict()["backend_error"] == {"status": 404}
    assert "write('evaluation_starter.dismiss', data=…)" in refused.value.message


# --- an Opik with starters turned off, or from before them ------------------ #

_NO_ROUTE: dict[str, tuple[str, str, dict[str, object]]] = {
    "evaluation_starter.dismiss": ("PUT", f"{STARTERS}/dismissal", {"project_id": PROJECT_ID}),
    "evaluation_starter_build.start": (
        "POST",
        f"{STARTERS}/builds",
        {"project_id": PROJECT_ID, "starter_id": "grounded", "harness": "cursor"},
    ),
    "evaluation_starter.create": ("POST", f"{STARTERS}/proposals", _create()),
}


@pytest.mark.anyio
@pytest.mark.parametrize("operation", sorted(_NO_ROUTE))
async def test_a_write_to_an_opik_without_starters_says_so_and_points_to_the_sdk(
    operation: str,
) -> None:
    method, path, data = _NO_ROUTE[operation]
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.request(method, path).mock(return_value=httpx.Response(404))
        mock.get(STARTERS).mock(return_value=httpx.Response(404))
        mock.get(f"/v1/private/projects/{PROJECT_ID}").mock(
            return_value=httpx.Response(200, json={"id": PROJECT_ID, "name": "demo"})
        )
        with pytest.raises(ValidationFailedError) as refused:
            await _write(operation, data)

    envelope = refused.value.to_dict()
    assert envelope["issues"] == [{"field": "", "code": "starters_unavailable"}]
    assert "no evaluation starters" in str(envelope["message"])
    assert "read_skill('opik-evaluate')" in str(envelope["message"])


@pytest.mark.anyio
async def test_a_missing_build_on_an_opik_with_starters_stays_a_plain_not_found() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/proposals").mock(return_value=httpx.Response(404))
        mock.get(STARTERS).mock(return_value=httpx.Response(200, json={"starters": []}))
        with pytest.raises(BackendError) as refused:
            await _write(
                "evaluation_starter.create",
                _create(build_id=BUILD_ID, cases=[{"trace_id": TRACE_ID}]),
            )

    assert refused.value.to_dict()["backend_error"] == {"status": 404}


@pytest.mark.anyio
async def test_a_blank_goal_next_to_a_starter_is_not_sent() -> None:
    with respx.mock(base_url=OPIK_BASE) as mock:
        post = mock.post(f"{STARTERS}/builds").mock(
            return_value=httpx.Response(201, json={"id": BUILD_ID, "status": "building"})
        )
        await _write(
            "evaluation_starter_build.start",
            {
                "project_id": PROJECT_ID,
                "starter_id": "grounded",
                "goal": "   ",
                "harness": "cursor",
            },
        )

    assert "goal" not in json.loads(post.calls.last.request.content)


@pytest.mark.anyio
async def test_a_created_answer_whose_proposal_is_in_another_shape_still_names_the_set() -> None:
    """The summary is read before the answer is changed: another shape costs nothing."""
    odd = {"dataset_id": SET_ID, "dataset_type": "evaluation_suite", "proposal": "not an object"}
    with respx.mock(base_url=OPIK_BASE) as mock:
        mock.post(f"{STARTERS}/proposals").mock(return_value=httpx.Response(201, json=odd))
        out = await _write("evaluation_starter.create", _create())

    assert out["id"] == SET_ID
    assert out["stored_checks"] == []


@pytest.mark.parametrize("operation", sorted(_NO_ROUTE))
def test_every_starter_write_declares_that_starters_may_be_unavailable(operation: str) -> None:
    assert "starters_unavailable" in WRITE_REGISTRY[operation].failure_modes
