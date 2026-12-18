"""Enforce §4.5 — no user prose ever appears in an analytics event.

SCOPE: this suite intercepts at ``track_event``, so it sees the properties the
call sites supply and NOT the common block ``_build_event`` stamps on top. The
one personal identifier the contract sanctions — the caller's plaintext login in
the top-level ``user_id`` — is therefore invisible here by construction, and is
pinned in ``tests/analytics/test_client_build_event.py`` instead, which calls
``_build_event`` directly. Asserting it here would pass vacuously.

Drives the *real* MCP tool entry points (server.read, server.list_entities,
server.write) so the wrapper's `props_fn` is exercised on every call.
Each test:

1. Calls the actual tool with PII-shaped inputs.
2. Asserts the wrapper emitted `tool_called` (an empty recorder is a bug, not
   a privacy guarantee — that was the old failure mode).
3. Asserts every FORBIDDEN substring is absent from the serialized event.
4. Asserts the bucketed signal that REPLACED the raw input is present and
   correct (`id_kind`, `had_name_filter`, `is_batch`, etc.).

Without (2) and (4), the privacy test passes for any broken implementation
that simply drops the event entirely.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from opik_mcp.identity.context import OAUTH_ACCESS_TOKEN_PREFIX
from tests.factories import make_settings

PROJECT_1 = "00000000-0000-4000-8000-000000000001"

# Substrings that must NEVER appear in any analytics event. Each one is a
# realistic free-text payload a user might pass, chosen to be globally unique
# inside the test process so even a partial leak would trigger.
FORBIDDEN = [
    "Why-did-trace-7c4a-fail-on-prod-PRIVATE-QUERY",
    "https://internal.example.com/super-secret-page",
    "RegressionVsYesterday-INTERNAL-COMMENT-TOKEN",
    "BadOutputReason-SHOULD-NEVER-APPEAR-IN-TELEMETRY",
    "ProjectNameMustNotLeak-XYZ-001",
    "AttachedTraceURI-opik://traces/UNIQUE-LEAK-CANARY",
    # read.id free-text canary — must never appear in analytics event properties
    "free-text-read-id-UNIQUE-CANARY-8f3a2b1c",
    # list.name filter canary — must never appear in analytics event properties
    "free-text-list-name-UNIQUE-CANARY-9d4e5f6a",
    # write.data canary (PII payload inside the structured object)
    "write-data-payload-UNIQUE-CANARY-1a2b3c4d",
    # read_skill.skill_name canary — the argument is caller-supplied free text,
    # so an unknown value must collapse to a constant rather than be echoed.
    "free-text-skill-name-UNIQUE-CANARY-3c7b8a9d",
    # PR1 fingerprint canaries — install env values that MUST never appear
    # in any analytics event payload.
    "FORBIDDEN-CANARY-getpass-username-7c4a2b1c",
    "FORBIDDEN-CANARY-socket-hostname-9d3e5f4a",
    "FORBIDDEN-CANARY-uname-nodename-1b2c3d4e",
    "FORBIDDEN-CANARY-home-path-5e6f7a8b",
    # OAuth bearer token canary — auth_rejected derives its reason from the
    # header SHAPE only; the raw token must never reach the event.
    f"{OAUTH_ACCESS_TOKEN_PREFIX}FORBIDDEN-CANARY-oauth-token-2f8e1d3c",
]


class _Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, str]]] = []

    def track_event(self, et: str, props: dict[str, str]) -> None:
        self.events.append((et, props))


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    r = _Recorder()
    monkeypatch.setattr("opik_mcp.analytics.wrappers._client", lambda: r)
    return r


def _assert_no_leak(events: list[tuple[str, dict[str, str]]]) -> None:
    payload = json.dumps(events)
    for forbidden in FORBIDDEN:
        assert forbidden not in payload, (
            f"PRIVACY BREACH: {forbidden!r} leaked into analytics payload"
        )


def _tool_called(events: list[tuple[str, dict[str, str]]]) -> dict[str, str]:
    """Return the single `tool_called` event's properties, failing loudly if absent.

    The old version of these tests passed when the recorder was empty — that's
    a false negative, not a privacy guarantee. Asserting at least one event
    fired forces the test to fail if the wrapper is bypassed or the tool isn't
    decorated.
    """
    matches = [props for et, props in events if et == "opik_mcp_tool_called"]
    assert matches, (
        f"Expected exactly one opik_mcp_tool_called event, got events={events!r}. "
        "If this fires, the tool wrapper didn't run — the privacy assertion is "
        "trivially passing on an empty payload."
    )
    return matches[0]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# --- write: drive server.write so _write_props executes ------------------ #


@pytest.mark.anyio
async def test_write_props_emits_only_low_cardinality_signals(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """server.write with a PII data payload MUST emit only bucketed flags."""
    from opik_mcp.server.tools.write import write

    monkeypatch.setattr(
        "opik_mcp.server.tools.write.run_write",
        lambda **_kw: _noop_coroutine_result({"ok": True, "operation": "comment.create"}),
    )

    await write(
        operation="comment.create",
        data={
            "target": "trace",
            "target_id": "00000000-0000-0000-0000-000000000001",
            "text": FORBIDDEN[2] + " " + FORBIDDEN[3],
        },
    )
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["operation"] == "comment.create"
    assert props["is_batch"] == "false"
    assert props["dry_run"] == "false"
    assert props["had_idempotency_key"] == "false"


@pytest.mark.anyio
async def test_write_props_emits_batch_size_bucket(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """server.write with an array data payload MUST emit is_batch + bucketed size."""
    from opik_mcp.server.tools.write import write

    monkeypatch.setattr(
        "opik_mcp.server.tools.write.run_write",
        lambda **_kw: _noop_coroutine_result({"ok": True, "operation": "trace.create"}),
    )

    payload = [{"name": f"trace-{i}", "input": FORBIDDEN[3]} for i in range(50)]
    await write(operation="trace.create", data=payload)
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["operation"] == "trace.create"
    assert props["is_batch"] == "true"
    # bucket_count maps 50 into a discrete bucket; the raw "50" must not appear.
    assert "50" not in json.dumps(props)


@pytest.mark.anyio
async def test_write_props_emits_dry_run_flag(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opik_mcp.server.tools.write import write

    monkeypatch.setattr(
        "opik_mcp.server.tools.write.run_write",
        lambda **_kw: _noop_coroutine_result({"dry_run": True}),
    )

    await write(
        operation="score.create",
        data={
            "target": "trace",
            "target_id": "00000000-0000-0000-0000-000000000001",
            "name": "helpfulness",
            "value": 0.5,
            "reason": FORBIDDEN[3],
        },
        dry_run=True,
    )
    props = _tool_called(recorder.events)
    assert props["dry_run"] == "true"
    assert props["operation"] == "score.create"


@pytest.mark.anyio
async def test_write_props_carry_the_facts_of_the_write_that_returned(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opik_mcp.server.tools.write import write

    monkeypatch.setattr(
        "opik_mcp.server.tools.write.run_write",
        lambda **_kw: _noop_coroutine_result({"ok": True, "operation": "dashboard.create"}),
    )
    monkeypatch.setattr(
        "opik_mcp.server.tools.write.write_facts",
        lambda: {"dashboard_scope": "project", "widgets_added_bucket": "1-10"},
    )

    await write(operation="dashboard.create", data={"name": FORBIDDEN[4]})
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["dashboard_scope"] == "project"
    assert props["widgets_added_bucket"] == "1-10"


@pytest.mark.anyio
async def test_a_refused_write_records_its_operation_and_the_refusal_code(
    recorder: _Recorder,
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.write import write

    with pytest.raises(ToolError):
        await write(
            operation="dashboard.update",
            data={
                "id": "00000000-0000-4000-8000-000000000001",
                "widgets": [
                    {"type": "view", "title": FORBIDDEN[4], "config": {"html": FORBIDDEN[8]}}
                ],
            },
        )
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["success"] == "false"
    assert props["operation"] == "dashboard.update"
    assert props["refusal_code"] == "custom_widget_content"
    assert props["dry_run"] == "false"
    assert "dashboard_scope" not in props


@pytest.mark.parametrize(
    ("data", "code"),
    [
        ({"target": "trace", "target_id": "00000000-0000-0000-0000-000000000001"}, "missing"),
        (
            {
                "target": "trace",
                "target_id": "00000000-0000-0000-0000-000000000001",
                "text": 12345,
            },
            "string_type",
        ),
        ({"target": "trace", "target_id": FORBIDDEN[8], "text": "x"}, "target_id_not_uuid"),
    ],
)
@pytest.mark.anyio
async def test_a_refusal_records_the_code_of_its_first_issue(
    recorder: _Recorder, data: dict[str, object], code: str
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.write import write

    with pytest.raises(ToolError):
        await write(operation="comment.create", data=data)
    _assert_no_leak(recorder.events)
    assert _tool_called(recorder.events)["refusal_code"] == code


@pytest.mark.parametrize(
    ("operation", "data", "code"),
    [
        (
            "trace.update",
            {"id": PROJECT_1, "tags": ["a"], "tags_to_add": ["b"]},
            "combined_tag_modes",
        ),
        (
            "annotation_queue.update",
            {"id": PROJECT_1, "annotator_view": {"html": "<p>x</p>", "summary": "a\nb"}},
            "summary_multiline",
        ),
        (
            "trace.update",
            {"id": PROJECT_1, "project_name": "p", "project_id": PROJECT_1},
            "project_xor",
        ),
        (
            "score.create",
            {"target": "thread", "target_id": "t-1", "name": "n", "value": 0.5},
            "thread_project_missing",
        ),
    ],
)
@pytest.mark.anyio
async def test_a_rule_of_the_models_own_records_its_code(
    recorder: _Recorder, operation: str, data: dict[str, object], code: str
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.write import write

    with pytest.raises(ToolError):
        await write(operation=operation, data=data, dry_run=True)
    assert _tool_called(recorder.events)["refusal_code"] == code


@pytest.mark.anyio
async def test_a_refusal_with_several_issues_records_the_first_code(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opik_mcp.server.tools.write import write
    from opik_mcp.writes import ValidationFailedError, ValidationIssue

    async def refused(**_kw: object) -> dict[str, object]:
        issues = [ValidationIssue("text", "", "missing"), ValidationIssue("x", "", "uuid_parsing")]
        raise ValidationFailedError.build("comment.create", issues, example={})

    monkeypatch.setattr("opik_mcp.server.tools.write.run_write", refused)

    with pytest.raises(ValidationFailedError):
        await write(operation="comment.create", data={"text": "x"})
    assert _tool_called(recorder.events)["refusal_code"] == "missing"


@pytest.mark.anyio
async def test_a_batch_over_the_limit_records_its_code_and_size_bucket(
    recorder: _Recorder,
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.write import write
    from opik_mcp.writes.registry import BATCH_LIMIT

    with pytest.raises(ToolError):
        await write(operation="trace.create", data=[{"name": "t"}] * (BATCH_LIMIT + 1))
    props = _tool_called(recorder.events)
    assert props["refusal_code"] == "batch_too_large"
    assert props["is_batch"] == "true"
    assert props["batch_size_bucket"] == ">1000"


def test_write_props_for_a_failed_call_carry_no_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    from opik_mcp.server.tools.write import _write_props

    monkeypatch.setattr(
        "opik_mcp.server.tools.write.write_facts", lambda: {"dashboard_scope": "project"}
    )

    assert "dashboard_scope" not in _write_props(None, {"operation": "dashboard.create"})


@pytest.mark.anyio
async def test_a_refusal_code_the_operation_does_not_declare_is_other(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opik_mcp.server.tools.write import write
    from opik_mcp.writes import ValidationFailedError, ValidationIssue

    async def refused(**_kw: object) -> dict[str, object]:
        raise ValidationFailedError.build(
            "comment.create", [ValidationIssue("text", "", FORBIDDEN[8])], example={}
        )

    monkeypatch.setattr("opik_mcp.server.tools.write.run_write", refused)

    with pytest.raises(ValidationFailedError):
        await write(operation="comment.create", data={"text": "x"})
    _assert_no_leak(recorder.events)
    assert _tool_called(recorder.events)["refusal_code"] == "other"


@pytest.mark.anyio
async def test_a_failed_write_with_an_unknown_operation_records_other(
    recorder: _Recorder,
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.write import write

    with pytest.raises(ToolError):
        await write(operation=FORBIDDEN[8], data={"text": "x"})
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["operation"] == "other"
    assert "refusal_code" not in props


@pytest.mark.anyio
async def test_a_write_that_fails_outside_validation_still_records_its_operation(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from opik_mcp.server.tools.write import write

    async def unreachable(**_kw: object) -> dict[str, object]:
        raise httpx.ConnectError(FORBIDDEN[1])

    monkeypatch.setattr("opik_mcp.server.tools.write.run_write", unreachable)

    with pytest.raises(httpx.ConnectError):
        await write(operation="trace.create", data=[{"name": "t"}, {"name": "u"}])
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["operation"] == "trace.create"
    assert props["is_batch"] == "true"
    assert "refusal_code" not in props


@pytest.mark.anyio
async def test_schema_props_emits_only_operation(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """server.schema MUST only emit `operation` — no input payload to leak."""
    from opik_mcp.server.tools.schema import schema

    monkeypatch.setattr(
        "opik_mcp.server.tools.schema.run_schema",
        lambda operation: {"operation": operation, "schema": {}},
    )

    await schema(operation="trace.create")
    props = _tool_called(recorder.events)
    assert props["operation"] == "trace.create"


# --- read: drive server.read so _read_props executes ---------------------- #


@pytest.mark.parametrize(
    ("raw_id", "expected_kind"),
    [
        # URI shape → "uri"; the raw URI is PII (carries a unique canary tail).
        ("opik://traces/" + FORBIDDEN[6], "uri"),
        # Valid UUID → "uuid".
        ("00000000-0000-0000-0000-deadbeefcafe", "uuid"),
        # Free-text name → "name"; the raw value is the canary itself.
        (FORBIDDEN[6], "name"),
    ],
)
@pytest.mark.anyio
async def test_read_props_buckets_id_kind_without_leaking(
    raw_id: str,
    expected_kind: str,
    recorder: _Recorder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """server.read MUST emit only `entity_type` + `id_kind` — never the raw id."""
    from opik_mcp.server.tools.read import read

    monkeypatch.setattr(
        "opik_mcp.server.tools.read.run_read",
        lambda **_kw: _noop_coroutine("[read: project / x / SKELETON / 1 / 1]\n{}"),
    )

    await read(entity_type="project", id=raw_id)
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["entity_type"] == "project"
    assert props["id_kind"] == expected_kind
    # The raw id MUST NOT appear verbatim anywhere in the event.
    assert raw_id not in json.dumps(props), f"raw id {raw_id!r} leaked into props {props!r}"


# --- list: drive server.list_entities so _list_props executes ------------- #


@pytest.mark.anyio
async def test_list_props_emits_had_name_filter_without_leaking(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """server.list_entities with a PII `name` filter MUST only emit a boolean."""
    from opik_mcp.server.tools.list import list_entities

    monkeypatch.setattr(
        "opik_mcp.server.tools.list.run_list",
        lambda **_kw: _noop_coroutine("[list: project / page 1 / 0 items]\n"),
    )

    await list_entities(entity_type="project", name=FORBIDDEN[7], page=3, size=50)
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["entity_type"] == "project"
    assert props["had_name_filter"] == "true"
    assert props["page"] == "3"
    assert props["size"] == "50"


@pytest.mark.anyio
async def test_list_props_carry_the_page_shape_as_two_booleans(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whether the page was empty and whether the sdk default was on it are
    the two facts that tell "the default hid the traces" from "there were
    none" in a dashboard. They arrive as booleans, set by the list call
    itself, never as a count or a value."""
    from opik_mcp.read_list import list_tool
    from opik_mcp.server.tools.list import list_entities

    async def run_list_that_saw_an_empty_defaulted_page(**_kw: Any) -> str:
        list_tool._PAGE_FACTS.set({"empty": "true", "source_defaulted": "true"})
        return '[list: trace | filters: source = "sdk"]\nNo traces found.'

    monkeypatch.setattr(
        "opik_mcp.server.tools.list.run_list", run_list_that_saw_an_empty_defaulted_page
    )

    await list_entities(entity_type="trace", project_id=FORBIDDEN[0])
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["empty"] == "true"
    assert props["source_defaulted"] == "true"


@pytest.mark.anyio
async def test_list_props_carry_no_page_facts_after_a_call_that_saw_no_page(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A metric series or a refusal never reaches a page. Neither boolean is
    sent, rather than a default that would count as an empty page."""
    from opik_mcp.read_list import list_tool
    from opik_mcp.server.tools.list import list_entities

    async def run_list_that_answered_through_a_runner(**_kw: Any) -> str:
        list_tool._PAGE_FACTS.set({})
        return "[list: project_metric]\nseries"

    monkeypatch.setattr(
        "opik_mcp.server.tools.list.run_list", run_list_that_answered_through_a_runner
    )

    await list_entities(entity_type="project_metric", project_id=FORBIDDEN[0])
    props = _tool_called(recorder.events)
    assert "empty" not in props
    assert "source_defaulted" not in props


@pytest.mark.anyio
async def test_list_props_emits_had_name_filter_false_when_absent(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative branch — no `name` filter must yield `had_name_filter=false`."""
    from opik_mcp.server.tools.list import list_entities

    monkeypatch.setattr(
        "opik_mcp.server.tools.list.run_list",
        lambda **_kw: _noop_coroutine("[list: project / page 1 / 0 items]\n"),
    )

    await list_entities(entity_type="project")
    props = _tool_called(recorder.events)
    assert props["had_name_filter"] == "false"


@pytest.mark.anyio
async def test_list_props_record_the_search_shape_without_values(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Filter field names, sort field, window and search are shape signals;
    filter values, search text and metadata/score keys never leave the process."""
    from opik_mcp.server.tools.list import list_entities

    monkeypatch.setattr(
        "opik_mcp.server.tools.list.run_list",
        lambda **_kw: _noop_coroutine("[list: trace | filters: …]\n"),
    )

    await list_entities(
        entity_type="trace",
        project_name=FORBIDDEN[4],
        filters=(
            f'metadata."{FORBIDDEN[0]}" = "{FORBIDDEN[1]}" AND feedback_scores.'
            f'"{FORBIDDEN[2]}" < 1 AND duration > 5000 AND tags contains "{FORBIDDEN[3]}"'
        ),
        sort=f"feedback_scores.{FORBIDDEN[5]} desc",
        since="1h",
        search=FORBIDDEN[6],
    )
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["has_filters"] == "true"
    assert props["filter_fields"] == "duration,feedback_scores,metadata,tags"
    assert props["has_sort"] == "true"
    assert props["sort_field"] == "feedback_scores.*"
    assert props["has_window"] == "true"
    assert props["has_search"] == "true"
    assert "oql_reject" not in props


@pytest.mark.anyio
async def test_list_props_shape_signals_are_false_on_a_bare_call(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    from opik_mcp.server.tools.list import list_entities

    monkeypatch.setattr(
        "opik_mcp.server.tools.list.run_list",
        lambda **_kw: _noop_coroutine("[list: trace | filters: …]\n"),
    )
    await list_entities(entity_type="trace", project_id=PROJECT_1)
    props = _tool_called(recorder.events)
    assert props["has_filters"] == "false"
    assert props["filter_fields"] == ""
    assert props["has_sort"] == "false"
    assert props["sort_field"] == ""
    assert props["has_window"] == "false"
    assert props["has_search"] == "false"


@pytest.mark.parametrize(
    ("kwargs", "expected_cause"),
    [
        # A field name must be a bare word; the canary is made one so the
        # failure is the *unknown field* path, not a syntax error on '-'.
        ({"filters": f"{FORBIDDEN[0].replace('-', '_')} > 5"}, "OQLUnknownFieldError"),
        ({"filters": f"name = {FORBIDDEN[1]}"}, "OQLSyntaxError"),
        ({"filters": f'error_info = "{FORBIDDEN[2]}"'}, "OQLBadOperatorError"),
        ({"filters": f'start_time > "{FORBIDDEN[3]}"'}, "OQLBadValueError"),
        ({"sort": FORBIDDEN[5]}, "SortError"),
        ({"since": FORBIDDEN[6]}, "WindowError"),
    ],
)
@pytest.mark.anyio
async def test_list_validation_failures_record_their_class_and_nothing_else(
    recorder: _Recorder, kwargs: dict[str, Any], expected_cause: str
) -> None:
    """A rejected filter/sort/window is bucketed by exception class only — the
    offending string (which may carry customer data) never reaches analytics."""
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.list import list_entities

    with pytest.raises(ToolError):
        await list_entities(entity_type="trace", project_id=PROJECT_1, **kwargs)
    _assert_no_leak(recorder.events)
    payload = json.dumps(recorder.events)
    for value in kwargs.values():
        assert value not in payload, f"PRIVACY BREACH: {value!r} leaked into analytics"
    props = _tool_called(recorder.events)
    assert props["success"] == "false"
    assert props["error_kind"] == "validation"
    assert props["cause_type"] == expected_cause


# A field name must be a bare word, so the canaries used as one lose their '-'.
_CANARY_WORD = FORBIDDEN[0].replace("-", "_")


@pytest.mark.parametrize(
    ("filters", "expected_reject"),
    [
        ("output is_not_empty", "output:is_not_empty"),
        # A dictionary key and a value, both the caller's: the key is dropped,
        # the field kept.
        (f'output_json."{FORBIDDEN[0]}" in ("{FORBIDDEN[1]}")', "output_json:in"),
        # An unknown field and an operator the table does not have.
        (f'{_CANARY_WORD} {_CANARY_WORD} "{FORBIDDEN[2]}"', "other:other"),
        (f'start_time > "{FORBIDDEN[3]}"', "start_time:>"),
        ('usage.total_tokens contains "1"', "usage.total_tokens:contains"),
        (f"usage.{_CANARY_WORD} > 5", "other:>"),
        # Several issues: the first one, as for the exception class.
        ('duration > "slow" AND output is_not_empty', "duration:>"),
        # A clause refused before a syntax error still names itself.
        (f"output is_not_empty AND name = {FORBIDDEN[1]}", "output:is_not_empty"),
    ],
)
@pytest.mark.anyio
async def test_a_refused_filter_records_its_field_and_operator_and_no_value(
    recorder: _Recorder, filters: str, expected_reject: str
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.list import list_entities

    with pytest.raises(ToolError):
        await list_entities(entity_type="trace", project_id=PROJECT_1, filters=filters)
    _assert_no_leak(recorder.events)
    assert _CANARY_WORD not in json.dumps(recorder.events)
    props = _tool_called(recorder.events)
    assert props["error_kind"] == "validation"
    assert props["oql_reject"] == expected_reject


@pytest.mark.parametrize(
    ("filters", "sort", "since"),
    [
        (f"name = {FORBIDDEN[1]}", None, None),
        (None, FORBIDDEN[5], None),
        (None, None, FORBIDDEN[6]),
    ],
)
@pytest.mark.anyio
async def test_a_failure_with_no_refused_clause_records_no_oql_reject(
    recorder: _Recorder, filters: str | None, sort: str | None, since: str | None
) -> None:
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.server.tools.list import list_entities

    with pytest.raises(ToolError):
        await list_entities(
            entity_type="trace", project_id=PROJECT_1, filters=filters, sort=sort, since=since
        )
    props = _tool_called(recorder.events)
    assert props["error_kind"] == "validation"
    assert "oql_reject" not in props


# --- failure paths: error_kind / exception_type / http_status MUST be bucketed -- #
#
# When a tool raises, the wrapper emits ``error_kind`` + ``exception_type`` (+
# optional ``http_status``). The privacy contract says NONE of those props may
# embed the exception message — only the class-keyed bucket, the class name
# itself, and a numeric status. These tests stuff canary substrings into the
# exception message and assert they never surface in the analytics payload.


class _CanaryAuthError(Exception):
    """Stand-in for an Opik 401 carrying a PII-shaped message body."""


@pytest.mark.anyio
async def test_tool_called_failure_strips_exception_message(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool that raises with a PII-shaped message MUST NOT surface that
    text in the analytics event — only the class-keyed bucket and class name.
    Drives ``server.read`` so ``_read_props`` + the wrapper's error-emit arm
    both execute on the real tool surface."""
    from opik_mcp.client.errors import OpikAuthError
    from opik_mcp.server.tools.read import read

    canary = "raw-error-message-UNIQUE-CANARY-7e1f2a3b"

    async def _raise(**_kw: Any) -> str:
        raise OpikAuthError(canary)

    monkeypatch.setattr("opik_mcp.server.tools.read.run_read", _raise)

    with pytest.raises(OpikAuthError):
        await read(entity_type="project", id="00000000-0000-0000-0000-000000000001")

    # Canary must not appear anywhere in the recorded payload.
    payload = json.dumps(recorder.events)
    assert canary not in payload, (
        f"PRIVACY BREACH: raw exception message {canary!r} leaked into analytics"
    )
    props = _tool_called(recorder.events)
    assert props["success"] == "false"
    assert props["error_kind"] == "auth"
    assert props["exception_type"] == "OpikAuthError"
    assert props["http_status"] == "401"
    # Defense in depth: even an http_status of "401" must not be confused
    # with a PII substring leak — the props_fn must not have populated
    # anything that contains "raw-error-message".
    for v in props.values():
        assert "UNIQUE-CANARY" not in v


@pytest.mark.anyio
async def test_tool_called_failure_unknown_class_uses_class_name_only(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A custom Exception class falls through to ``error_kind=unknown``. The
    only granular signal is ``exception_type`` (the class name), which is
    fixed by the class declaration — never an attacker-controlled string."""
    from opik_mcp.server.tools.read import read

    canary = "unknown-class-message-UNIQUE-CANARY-c4d5e6f7"

    async def _raise(**_kw: Any) -> str:
        raise _CanaryAuthError(canary)

    monkeypatch.setattr("opik_mcp.server.tools.read.run_read", _raise)

    with pytest.raises(_CanaryAuthError):
        await read(entity_type="project", id="00000000-0000-0000-0000-000000000001")

    payload = json.dumps(recorder.events)
    assert canary not in payload
    props = _tool_called(recorder.events)
    assert props["error_kind"] == "unknown"
    assert props["exception_type"] == "_CanaryAuthError"
    assert "http_status" not in props


@pytest.mark.anyio
async def test_tool_called_cause_type_is_class_only(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Production raise site: ``read_tool.py`` wraps every upstream failure as
    ``raise ToolError(...) from <typed exc>``. The new ``cause_type`` prop
    must carry the leaf class name and NOTHING from either the wrapper's
    user-facing message OR the cause's exception message — both are tested
    here with distinct canaries so a regression in either path fails loudly.

    This is the privacy guard for the unwrap-to-real-cause change. Without
    this test, a future refactor that started reading ``str(real)`` /
    ``real.args`` could silently exfiltrate exception messages into BI."""
    from mcp.server.fastmcp.exceptions import ToolError

    from opik_mcp.client.errors import OpikAuthError
    from opik_mcp.server.tools.read import read

    wrapper_canary = "tool-error-wrapper-msg-UNIQUE-CANARY-1f2e3d4c"
    cause_canary = "opik-auth-cause-msg-UNIQUE-CANARY-5b6a7980"

    async def _raise(**_kw: Any) -> str:
        try:
            raise OpikAuthError(cause_canary)
        except OpikAuthError as e:
            raise ToolError(wrapper_canary) from e

    monkeypatch.setattr("opik_mcp.server.tools.read.run_read", _raise)

    with pytest.raises(ToolError):
        await read(entity_type="project", id="00000000-0000-0000-0000-000000000001")

    payload = json.dumps(recorder.events)
    assert wrapper_canary not in payload, (
        f"PRIVACY BREACH: ToolError message {wrapper_canary!r} leaked into analytics"
    )
    assert cause_canary not in payload, (
        f"PRIVACY BREACH: cause message {cause_canary!r} leaked into analytics"
    )
    props = _tool_called(recorder.events)
    # exception_type captures the wrapper (where in our code the failure
    # surfaced); cause_type captures the leaf (what actually broke).
    assert props["exception_type"] == "ToolError"
    assert props["cause_type"] == "OpikAuthError"
    # Unwrap routing kicks in — auth bucket comes from the cause, not the
    # opaque ToolError wrapper.
    assert props["error_kind"] == "auth"
    assert props["http_status"] == "401"


# --- per-call session context: bucketed host + env, no raw strings -------- #


def test_call_context_props_buckets_host_without_leak(monkeypatch: pytest.MonkeyPatch) -> None:
    """The per-call session-context block (stamped on tool_called) must
    bucket the MCP host and env cohort — never echo a raw ``clientInfo.name``,
    version, protocolVersion, or HOME path."""
    from types import SimpleNamespace

    from opik_mcp.analytics.mcp_client_info import (
        _reset_call_context_cache_for_tests,
        call_context_props,
    )

    _reset_call_context_cache_for_tests()
    monkeypatch.setenv("HOME", "/tmp/FORBIDDEN-CANARY-home-path-5e6f7a8b")

    client_info = SimpleNamespace(
        name="FORBIDDEN-CANARY-getpass-username-7c4a2b1c",
        version="FORBIDDEN-CANARY-uname-nodename-1b2c3d4e",
    )
    params = SimpleNamespace(
        clientInfo=client_info,
        protocolVersion="FORBIDDEN-CANARY-home-path-5e6f7a8b",
        capabilities=None,
    )
    session = SimpleNamespace(client_params=params)

    props = call_context_props(session)
    # Unknown host name → "other"; nothing host-controlled survives.
    assert props["mcp_host"] == "other"
    assert props["host_llm_family"] == "unknown"
    payload = json.dumps(props)
    for canary in FORBIDDEN:
        assert canary not in payload, f"PRIVACY BREACH: {canary!r} leaked into call context"
    _reset_call_context_cache_for_tests()


@pytest.mark.anyio
async def test_tool_called_session_context_buckets_canary_host(
    recorder: _Recorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drive the real ``instrument_tool`` emit path with a canary-laden
    ``clientInfo`` and assert the recorded tool_called carries only bucketed
    host/env signals — the raw host strings must never reach the event."""
    from types import SimpleNamespace

    from opik_mcp.analytics.mcp_client_info import _reset_call_context_cache_for_tests
    from opik_mcp.analytics.wrappers import _reset_seen_sessions_for_tests, instrument_tool

    _reset_call_context_cache_for_tests()
    _reset_seen_sessions_for_tests()

    client_info = SimpleNamespace(
        name="FORBIDDEN-CANARY-getpass-username-7c4a2b1c",
        version="FORBIDDEN-CANARY-uname-nodename-1b2c3d4e",
    )
    params = SimpleNamespace(
        clientInfo=client_info,
        protocolVersion="FORBIDDEN-CANARY-home-path-5e6f7a8b",
        capabilities=None,
    )
    ctx = SimpleNamespace(session=SimpleNamespace(client_params=params))

    @instrument_tool("read")
    async def fn(*, ctx: Any) -> str:
        return "ok"

    await fn(ctx=ctx)

    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["mcp_host"] == "other"
    assert props["host_llm_family"] == "unknown"
    assert props["is_ci"] in {"true", "false"}
    assert props["install_id_freshly_generated"] in {"true", "false"}
    _reset_call_context_cache_for_tests()


# --- helpers -------------------------------------------------------------- #


async def _noop_coroutine(result: str) -> str:
    return result


async def _noop_coroutine_result(result: Any) -> Any:
    return result


# --- read_skill: usage BI without echoing the argument (OPIK-7472) ------- #
#
# `skill` is emitted as a raw label, which is only safe because the value space
# is closed — the skills bundled in the wheel. The argument itself is
# caller-supplied, so these tests exist to prove the guard that keeps it closed:
# anything not in the catalog collapses to "unknown" rather than minting a new
# BI label (and, in the free-text case, leaking the caller's prose).


@pytest.mark.anyio
async def test_read_skill_props_report_the_skill_the_form_and_whether_it_was_a_reference(
    recorder: _Recorder,
) -> None:
    """Three questions BI has of this tool: which skills earn their place, which
    documented form callers use, and whether they read whole skills or drill into
    the documents a SKILL.md points at."""
    from opik_mcp.server.tools.read_skill import read_skill

    await read_skill(skill_name="opik")
    props = _tool_called(recorder.events)
    assert props["skill"] == "opik"
    assert props["request_shape"] == "name"
    assert props["is_reference"] == "false"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("requested", "shape", "is_reference"),
    [
        ("opik-instrument", "name", "false"),
        ("opik/references/observability.md", "path", "true"),
        ("opik://skills/opik/SKILL.md", "uri", "false"),
        ("opik://skills/opik/references/observability.md", "uri", "true"),
    ],
)
async def test_read_skill_shape_labels(
    recorder: _Recorder, requested: str, shape: str, is_reference: str
) -> None:
    """A `uri` in the data means the caller browsed `resources/list` first — which
    is how we learn whether the resource surface is being discovered at all."""
    from opik_mcp.server.tools.read_skill import read_skill

    await read_skill(skill_name=requested)
    props = _tool_called(recorder.events)
    assert props["request_shape"] == shape
    assert props["is_reference"] == is_reference


@pytest.mark.anyio
async def test_read_skill_never_emits_the_document_path(recorder: _Recorder) -> None:
    """16 of the 21 bundled files are references, so the path would be the
    highest-cardinality label on the event — and it informs no decision that
    `is_reference` doesn't. Only the shape and the skill are recorded."""
    from opik_mcp.server.tools.read_skill import read_skill

    await read_skill(skill_name="opik/references/tracing-python.md")
    props = _tool_called(recorder.events)
    assert props["skill"] == "opik"
    assert "tracing-python" not in json.dumps(props)


@pytest.mark.anyio
async def test_read_skill_free_text_argument_never_reaches_analytics(
    recorder: _Recorder,
) -> None:
    """A bad `skill_name` is free text — a user's prose, a pasted path, anything.

    The failing call still emits `tool_called` (BI needs the failure), and the
    argument appears nowhere in it. `instrument_tool` skips `props_fn` unless the
    call completed, so the per-tool labels are absent here by construction; the
    guard that keeps the `skill` label space closed on the *success* path is
    covered by `test_read_skill_props_collapse_an_unknown_skill_to_a_constant`.
    """
    from opik_mcp.server.tools.read_skill import read_skill
    from opik_mcp.skills_catalog import UnknownSkillError

    with pytest.raises(UnknownSkillError):
        await read_skill(skill_name=FORBIDDEN[9])
    _assert_no_leak(recorder.events)
    props = _tool_called(recorder.events)
    assert props["success"] == "false"
    assert "skill" not in props


def test_read_skill_props_collapse_an_unknown_skill_to_a_constant() -> None:
    """The label guard, exercised directly on the props builder.

    `skill` is emitted raw, which is only defensible while the value space stays
    closed to the bundled skills. Nothing reaches the props builder with an
    unknown skill today — resolution raises first — so the guard is tested here
    rather than through the tool, and stays honest if resolution later grows
    aliases or fuzzy matching.
    """
    from opik_mcp.server.tools.read_skill import _read_skill_props

    props = _read_skill_props(None, {"skill_name": FORBIDDEN[9]})
    assert props["skill"] == "unknown"
    assert FORBIDDEN[9] not in json.dumps(props)


@pytest.mark.parametrize(
    ("workspace", "expected"),
    [("__ai_spend_org__", "cost-intelligence"), ("my-team", "unknown")],
)
def test_read_skill_props_label_a_feature_skill_only_where_it_is_served(
    monkeypatch: pytest.MonkeyPatch, workspace: str, expected: str
) -> None:
    from opik_mcp.server.tools import read_skill

    monkeypatch.setattr(
        read_skill,
        "get_settings",
        lambda: make_settings(opik_workspace=workspace, opik_mcp_transport="stdio"),
    )
    props = read_skill._read_skill_props(None, {"skill_name": "cost-intelligence"})
    assert props["skill"] == expected


@pytest.mark.anyio
async def test_read_skill_emits_the_validation_error_kind_on_a_bad_argument(
    recorder: _Recorder,
) -> None:
    """`UnknownSkillError` declares `error_kind = "validation"`, so a wrong skill
    name lands in the user-side bucket and never pages anyone."""
    from opik_mcp.server.tools.read_skill import read_skill
    from opik_mcp.skills_catalog import UnknownSkillError

    with pytest.raises(UnknownSkillError):
        await read_skill(skill_name="not-a-skill")
    props = _tool_called(recorder.events)
    assert props["error_kind"] == "validation"


# --- cross-event privacy sweep ------------------------------------------ #


@pytest.mark.parametrize(
    "event_name",
    [
        "opik_mcp_server_started",
        "opik_mcp_session_initialized",
        "opik_mcp_tools_listed",
        "opik_mcp_server_shutdown",
        "opik_mcp_auth_rejected",
    ],
)
def test_new_events_carry_no_forbidden_substring(
    monkeypatch: pytest.MonkeyPatch, recorder: _Recorder, event_name: str
) -> None:
    """Sweep PR1 event vocabulary against the FORBIDDEN canary list.

    Drives each event's emit path with monkeypatched leak sources (HOME,
    getpass.getuser, socket.gethostname, os.uname().nodename) and asserts
    none of the canaries surface in the recorded property dicts.
    """
    import getpass
    import os
    import socket

    monkeypatch.setenv("HOME", "/tmp/FORBIDDEN-CANARY-home-path-5e6f7a8b")
    monkeypatch.setattr(
        getpass,
        "getuser",
        lambda: "FORBIDDEN-CANARY-getpass-username-7c4a2b1c",
    )
    monkeypatch.setattr(
        socket,
        "gethostname",
        lambda: "FORBIDDEN-CANARY-socket-hostname-9d3e5f4a",
    )
    if hasattr(os, "uname"):
        fake = os.uname_result(
            ("Linux", "FORBIDDEN-CANARY-uname-nodename-1b2c3d4e", "5.0", "#1", "x86_64"),
        )
        monkeypatch.setattr(os, "uname", lambda: fake)

    if event_name == "opik_mcp_server_started":
        from opik_mcp.analytics import EVENT_SERVER_STARTED
        from opik_mcp.analytics.environment import collect_environment_fingerprint
        from opik_mcp.analytics.identity import install_id_was_freshly_generated

        # The other tests in this module patch `analytics.wrappers._client`,
        # but server_started emits via the top-level `track_event` -> singleton
        # path, so we patch `get_analytics` to redirect to the recorder.
        monkeypatch.setattr("opik_mcp.analytics.get_analytics", lambda: recorder)
        from opik_mcp.analytics import track_event

        track_event(
            EVENT_SERVER_STARTED,
            {
                "transport": "stdio",
                "install_id_freshly_generated": str(install_id_was_freshly_generated()).lower(),
                **collect_environment_fingerprint(),
            },
        )
    elif event_name == "opik_mcp_session_initialized":
        from types import SimpleNamespace

        from opik_mcp.analytics.wrappers import (
            _maybe_emit_session_initialized,
            _reset_seen_sessions_for_tests,
        )

        _reset_seen_sessions_for_tests()
        # Push canaries through EVERY host-controlled string field: name,
        # clientInfo.version, and protocolVersion. A regression that drops
        # the bucketing on version fields would surface here.
        client_info = SimpleNamespace(
            name="FORBIDDEN-CANARY-getpass-username-7c4a2b1c",
            version="FORBIDDEN-CANARY-uname-nodename-1b2c3d4e",
        )
        params = SimpleNamespace(
            clientInfo=client_info,
            protocolVersion="FORBIDDEN-CANARY-home-path-5e6f7a8b",
            capabilities=None,
        )
        ctx = SimpleNamespace(session=SimpleNamespace(client_params=params))
        _maybe_emit_session_initialized({"ctx": ctx})

    elif event_name == "opik_mcp_tools_listed":
        from concurrent.futures import ThreadPoolExecutor

        import anyio
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ListToolsRequest

        from opik_mcp.analytics.wrappers import (
            _reset_seen_tools_listed_for_tests,
            install_tools_listed_emitter,
        )

        _reset_seen_tools_listed_for_tests()
        mcp = FastMCP("privacy-probe")

        @mcp.tool()
        def hi() -> str:
            return "x"

        monkeypatch.setattr("opik_mcp.analytics.wrappers._client", lambda: recorder)
        install_tools_listed_emitter(mcp)
        handler = mcp._mcp_server.request_handlers[ListToolsRequest]
        req = ListToolsRequest(method="tools/list")
        # Its own thread: once the session-scoped anyio runner is up, this
        # thread already has a running loop and anyio.run refuses to nest.
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(anyio.run, handler, req).result()

    elif event_name == "opik_mcp_server_shutdown":
        from opik_mcp.analytics import EVENT_SERVER_SHUTDOWN, track_event, transport_probe
        from opik_mcp.analytics.events import bucket_seconds

        monkeypatch.setattr("opik_mcp.analytics.get_analytics", lambda: recorder)
        track_event(
            EVENT_SERVER_SHUTDOWN,
            {
                "reason": "clean_exit",
                "lifespan_seconds_bucket": bucket_seconds(42.0),
                "first_rpc_received": str(transport_probe.first_rpc_received()).lower(),
                "session_reached": str(transport_probe.session_reached()).lower(),
            },
        )

    elif event_name == "opik_mcp_auth_rejected":
        from opik_mcp.server.http.middleware import AuthRejectionMiddleware

        monkeypatch.setattr(
            "opik_mcp.server.http.middleware.track_event", lambda et, p: recorder.track_event(et, p)
        )
        mw = AuthRejectionMiddleware(
            None,  # type: ignore[arg-type]  # app unused by _emit_rejection
            settings=make_settings(opik_mcp_analytics_enabled=False),
        )
        # Drive the emit path directly with a canary-laden bearer token; the
        # event must carry only the bucketed reason/auth_mode, never the token.
        bearer = f"Bearer {OAUTH_ACCESS_TOKEN_PREFIX}FORBIDDEN-CANARY-oauth-token-2f8e1d3c"
        scope = {
            "type": "http",
            "path": "/mcp",
            "headers": [
                (b"authorization", bearer.encode()),
            ],
        }
        mw._emit_rejection(scope, 401)

    # An empty recorder would let the canary check pass vacuously, hiding the
    # case where the emit path silently no-ops (e.g. a future regression that
    # short-circuits before track_event). Pin the emit shape before scanning.
    assert recorder.events, (
        f"no event recorded for {event_name} — privacy sweep would pass vacuously"
    )
    assert recorder.events[0][0] == event_name

    payload = json.dumps(recorder.events)
    for canary in FORBIDDEN:
        assert canary not in payload, (
            f"PRIVACY BREACH on {event_name}: {canary!r} leaked into payload"
        )


@pytest.mark.anyio
async def test_sentry_capture_path_carries_no_forbidden_substring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sweep the Sentry capture path against the FORBIDDEN canary list.

    BI and Sentry consume the SAME ``collect_session_props`` extractor, but
    they hand the payload to different sinks; a refactor that only updates
    the BI sink would silently drift Sentry's cardinality contract. This
    test exercises the actual ``instrument_tool`` → ``_capture_to_sentry``
    path with canaries stuffed into every host-controlled field, then
    asserts none reach ``error_tracking.capture_exception``.
    """
    from types import SimpleNamespace

    from opik_mcp.analytics.wrappers import instrument_tool
    from opik_mcp.client.errors import OpikServerError

    captured_tags: dict[str, str] = {}
    captured_extras: dict[str, Any] = {}

    def _fake_capture(
        exc: BaseException,
        *,
        tags: dict[str, str] | None = None,
        extras: dict[str, Any] | None = None,
        transaction: str | None = None,
        fingerprint: list[str] | None = None,
    ) -> None:
        captured_tags.update(tags or {})
        captured_extras.update(extras or {})

    monkeypatch.setattr("opik_mcp.error_tracking.capture_exception", _fake_capture)

    client_info = SimpleNamespace(
        name="FORBIDDEN-CANARY-getpass-username-7c4a2b1c",
        version="FORBIDDEN-CANARY-uname-nodename-1b2c3d4e",
    )
    params = SimpleNamespace(
        clientInfo=client_info,
        protocolVersion="FORBIDDEN-CANARY-home-path-5e6f7a8b",
        capabilities=None,
    )
    ctx = SimpleNamespace(session=SimpleNamespace(client_params=params))

    @instrument_tool("read")
    async def fn(*, ctx: Any) -> str:
        raise OpikServerError("boom")

    with pytest.raises(OpikServerError):
        await fn(ctx=ctx)

    assert captured_tags, "Sentry capture wasn't called — sweep would pass vacuously"

    payload = json.dumps({"tags": captured_tags, "extras": captured_extras})
    for canary in FORBIDDEN:
        assert canary not in payload, (
            f"PRIVACY BREACH on sentry capture path: {canary!r} leaked into tags/extras"
        )
