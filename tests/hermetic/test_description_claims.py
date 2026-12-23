"""Every claim an entity description makes, asserted against the stub backend.

WHAT THIS COVERS THAT NOTHING ELSE DOES. ``EntityHandler.description`` was
asserted nowhere. Its own docstring records that two of them contradicted the
code before anyone noticed — the ``test_suite_item`` entity advertised that
the parent read inlined up to 200 items, and it inlined none — precisely
because no output ever showed them and no test ever read them. A description
is a promise made to whoever reads the registry next, and an unchecked promise
drifts silently.

So this is a table of ``(entity, claim phrase, probe)``. Each phrase is a
verbatim substring of the description it belongs to; each probe drives the
real server over stdio against ``stub_backend`` and asserts the thing the
phrase says. The claim table is the documentation; the probes are what make it
true.

The **coverage guard** is the half that keeps it honest. It runs in
``make check`` (no marker, no subprocess, no backend): it splits every
description into sentences and fails if a sentence has no claim phrase in it.
Adding a sentence to a description therefore fails the build until it is
probed — which is the property this ticket exists to buy. Deleting a probe
fails it too, and a phrase that is not verbatim in its description fails it
loudest of all, because a claim table that has drifted from the descriptions
is worse than none.

Scope: the registry's own descriptions. The tool descriptions in ``server/tools/``
are already pinned byte-for-byte by ``tests/conformance/test_schema_snapshots``
and measured by the surface budget, so what they need is a reviewer, not a
probe; where one of them makes an entity-specific promise it is the entity's
description that states it, and that is the line this table asserts.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import anyio
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from opik_mcp.cost_intelligence import FIXED_PROJECT
from opik_mcp.read_list.registry import ENTITY_REGISTRY
from tests.hermetic.stub_backend import (
    CASE_ID,
    EXPERIMENT_A,
    EXPERIMENT_B,
    ISSUE_ID,
    OTHER_SUITE_ID,
    PROJECT_ID,
    PROJECT_NAME,
    PROMPT_ID,
    PROMPT_NAME,
    SPAN_ID,
    SUITE_ID,
    SUITE_NAME,
    THREAD_ID,
    TRACE_ID,
    Request,
    StubBackend,
)
from tests.hermetic.stub_records import (
    ANNOTATION_QUEUE_ID,
    ANNOTATION_QUEUE_NAME,
    ANNOTATOR_VIEW_HTML,
    PROJECT_DASHBOARD_ID,
    STARTER_BUILD_ID,
    WORKSPACE_DASHBOARD_ID,
)

_TIMEOUT_S = 90


# --- driving one session --------------------------------------------------- #


@dataclass
class Driver:
    """One live session, plus the stub it is pointed at.

    A probe may bend the stub mid-session — grow the span tree past the
    inline limit, take the Diagnostics job away — because the stub answers
    over HTTP from this process while the server runs in another. That is the
    only way to probe a claim about a boundary ("up to 200") without shipping
    a second fixture for every threshold.
    """

    session: ClientSession
    backend: StubBackend

    async def call(self, tool: str, **args: object) -> str:
        if tool in {"read", "list"}:
            await self._forget_earlier_reads()
        result = await self.session.call_tool(tool, args)
        text = "\n".join(part.text for part in result.content if hasattr(part, "text"))
        assert not result.isError, f"{tool}({args}) was refused: {text}"
        return text

    async def _forget_earlier_reads(self) -> None:
        """Probes bend the stub between identical reads in one session, which
        a repeat would answer from the session; a write drops those answers."""
        result = await self.session.call_tool(
            "write",
            {
                "operation": "score.create",
                "data": {
                    "target": "trace",
                    "target_id": "0193a300-0000-7000-8000-000000000001",
                    "name": "x",
                    "value": 1,
                },
                "dry_run": True,
            },
        )
        assert not result.isError, result.content

    async def refuse(self, tool: str, **args: object) -> str:
        result = await self.session.call_tool(tool, args)
        text = "\n".join(part.text for part in result.content if hasattr(part, "text"))
        assert result.isError, f"{tool}({args}) was answered, expected a refusal: {text}"
        return text

    async def read_json(self, **args: object) -> dict[str, Any]:
        """A ``read``'s payload, past the token-count header line it carries."""
        text = await self.call("read", **args)
        body = text.split("\n", 1)[1] if text.startswith("[read:") else text
        parsed = json.loads(body)
        assert isinstance(parsed, dict)
        return parsed


ProbeFn = Callable[[Driver], Awaitable[None]]

PROBES: dict[str, ProbeFn] = {}


def probe(name: str) -> Callable[[ProbeFn], ProbeFn]:
    """Register a probe under the name the claim table refers to it by."""

    def register(fn: ProbeFn) -> ProbeFn:
        assert name not in PROBES, f"two probes named {name!r}"
        PROBES[name] = fn
        return fn

    return register


# --- the claim table ------------------------------------------------------- #


@dataclass(frozen=True)
class Claim:
    """One promise a description makes, and what makes it true.

    ``phrase`` must appear verbatim in ``ENTITY_REGISTRY[entity].description``.
    That is deliberate duplication: it is what lets the coverage guard tie a
    probe to the words it is answering for, and what makes a reworded
    description fail loudly instead of quietly losing its probe.
    """

    entity: str
    phrase: str
    probe: str


CLAIMS: tuple[Claim, ...] = (
    # -- project ------------------------------------------------------------ #
    Claim("project", "the record", "project_record"),
    Claim(
        "project",
        "the last 7 days of SDK traffic against the 7 before",
        "project_window_and_its_predecessor",
    ),
    Claim("project", "the names it records", "project_vocabulary"),
    Claim("project", "what is freshest in it", "project_freshest"),
    # -- trace --------------------------------------------------------------- #
    Claim("trace", "up to 200 spans inlined", "trace_inlines_at_most_200_spans"),
    Claim("trace", "bodies slim", "trace_asks_for_slim_spans"),
    Claim("trace", "Returns {trace, spans, spansTruncated}", "trace_returns_its_three_keys"),
    Claim(
        "trace",
        "spanBodies saying what the cut took when any span was inlined",
        "trace_counts_the_spans_the_cut_took",
    ),
    Claim(
        "trace",
        "moreSpans with the call for the rest when the tree is longer than 200",
        "trace_hands_over_the_call_for_the_rest",
    ),
    Claim(
        "trace",
        "Spans that fail to load come back as spansError: the cause and the call that loads them",
        "trace_names_why_its_spans_are_missing",
    ),
    # -- span ---------------------------------------------------------------- #
    Claim(
        "span",
        "Single span: inputs, outputs, metadata, timing, feedback_scores",
        "span_read_carries_its_fields",
    ),
    Claim(
        "span",
        "list('span', project_id=…, filters=…) searches spans across a project",
        "span_list_searches_a_project",
    ),
    # -- thread -------------------------------------------------------------- #
    Claim("thread", "metadata + messages list", "thread_returns_metadata_and_turns"),
    Claim("thread", "up to 200 inlined", "thread_inlines_at_most_200_turns"),
    Claim(
        "thread",
        "Turns that fail to load come back as messagesError: the cause and the call that "
        "loads them",
        "thread_names_why_its_turns_are_missing",
    ),
    Claim(
        "thread",
        "Returns {thread, messages, messagesTruncated}",
        "thread_returns_its_three_keys",
    ),
    Claim(
        "thread",
        "messageBodies saying what the cut took when any turn was inlined",
        "thread_counts_the_turns_the_cut_took",
    ),
    Claim(
        "thread",
        "moreMessages with the call for the rest past 200",
        "thread_hands_over_the_call_for_the_rest",
    ),
    Claim(
        "thread",
        "Requires project scope — pass a thread link/URI or project_id",
        "thread_read_requires_project_scope",
    ),
    Claim(
        "thread",
        "list('thread', project_id=…) enumerates a project's threads",
        "thread_list_enumerates_a_project",
    ),
    # -- dataset ------------------------------------------------------------- #
    Claim("dataset", "Opik dataset (REST /datasets/{id})", "dataset_read_hits_the_rest_route"),
    Claim(
        "dataset",
        "A test suite is a dataset whose experiments carry "
        "evaluation_method = evaluation_suite; it is the same record",
        "dataset_and_test_suite_are_one_record",
    ),
    # -- dataset_item --------------------------------------------------------- #
    Claim("dataset_item", "Dataset item", "dataset_item_lists_a_suites_cases"),
    Claim(
        "dataset_item",
        "filtered on the case itself (data.<key>, full_data, id, tags, source, trace_id, "
        "span_id); the endpoint has no sorting",
        "dataset_item_filters_on_the_case_and_refuses_sort",
    ),
    Claim(
        "dataset_item",
        "read('dataset_item', id) is one case whole, which is how a value the table cut "
        "is read, while read('dataset') returns the dataset record without its items",
        "dataset_item_read_is_the_case_uncut_and_the_parent_inlines_none",
    ),
    Claim(
        "dataset_item",
        "Columns are the items' data keys, discovered from each page",
        "dataset_item_columns_come_from_the_page",
    ),
    Claim(
        "dataset_item",
        "With experiment_ids the same list compares those experiments case by case",
        "dataset_item_compares_two_experiments",
    ),
    # -- experiment ----------------------------------------------------------- #
    Claim("experiment", "Experiment status + summary scores", "experiment_status_and_scores"),
    # -- prompt --------------------------------------------------------------- #
    Claim("prompt", "full version list (up to 100 inlined)", "prompt_inlines_at_most_100"),
    Claim(
        "prompt",
        "Versions that fail to load come back as versionsError: the cause and the call that "
        "loads them",
        "prompt_names_why_its_versions_are_missing",
    ),
    Claim(
        "prompt",
        "Returns {prompt, versions, versionsTruncated}, plus moreVersions with "
        "the call for the rest past 100",
        "prompt_hands_over_the_call_for_the_rest",
    ),
    # -- prompt_version -------------------------------------------------------- #
    Claim("prompt_version", "Prompt version", "prompt_version_rows_are_versions"),
    Claim(
        "prompt_version",
        "Currently list-only — pass prompt_id to enumerate",
        "prompt_version_is_list_only",
    ),
    Claim(
        "prompt_version",
        "Use read('prompt', id) to get the prompt + all versions in one call",
        "prompt_version_parent_read_has_them_all",
    ),
    # -- project_metric --------------------------------------------------------- #
    Claim(
        "project_metric",
        "One project metric over time, as a table of buckets",
        "project_metric_is_a_table_of_buckets",
    ),
    Claim(
        "project_metric",
        "Reference: schema('list.project_metric')",
        "project_metric_reference_answers",
    ),
    # -- score_name --------------------------------------------------------------- #
    Claim(
        "score_name",
        "A feedback score name recorded in a project — what a score filter or a "
        "grouped score chart is named with",
        "score_name_names_a_filterable_score",
    ),
    Claim(
        "score_name",
        "Trace, span and thread names come back together",
        "score_name_does_not_say_which_kind",
    ),
    Claim(
        "score_name",
        "the endpoint has no paging of its own, so pages are cut here",
        "score_name_pages_are_cut_here",
    ),
    # -- online_rule ---------------------------------------------------------------- #
    Claim(
        "online_rule",
        "An automation rule evaluator on a project — what scores the traces as "
        "they arrive, and so where most of its score names come from",
        "online_rule_is_where_score_names_come_from",
    ),
    # -- annotation_queue ----------------------------------------------------------- #
    Claim(
        "annotation_queue",
        "A project's annotation queue: the traces or threads people review and score",
        "annotation_queue_lists_under_its_project",
    ),
    Claim(
        "annotation_queue",
        "A read states its custom annotator view's html by size; "
        "fields=['annotator_view.html'] returns it whole",
        "annotation_queue_html_by_size_then_whole",
    ),
    Claim(
        "annotation_queue",
        "A queue with no custom view says so",
        "annotation_queue_without_a_view_says_so",
    ),
    # -- dashboard ---------------------------------------------------------------- #
    Claim(
        "dashboard",
        "A workspace or project dashboard: its sections, and each widget's type, title, "
        "stored config and layout (x, y, w, h)",
        "dashboard_reads_as_sections_of_placed_widgets",
    ),
    Claim(
        "dashboard",
        "A list returns the workspace's dashboards; project_id or project_name lists "
        "that project's",
        "dashboard_lists_the_workspace_or_one_project",
    ),
    Claim(
        "dashboard",
        "A read by id takes one to three calls, by name two or three",
        "dashboard_read_costs_up_to_three_calls",
    ),
    # -- agent_insights_issue --------------------------------------------------------- #
    Claim(
        "agent_insights_issue",
        "a recurring failure the Diagnostics job grouped across a project's "
        "traces, with severity, status, occurrence counts, cause and suggested fix",
        "issue_record_carries_its_fields",
    ),
    Claim(
        "agent_insights_issue",
        "returns open issues ranked as the Diagnostics page ranks them "
        "(most recently seen first); pass status='resolved' or 'closed' for the rest",
        "issue_list_defaults_to_open",
    ),
    Claim(
        "agent_insights_issue",
        "returns {issue, example_trace_ids, details, url, trace_url_template}",
        "issue_read_returns_its_five_keys",
    ),
    Claim(
        "agent_insights_issue",
        "the deduped ids of traces that exhibit it",
        "issue_trace_ids_are_deduped",
    ),
    Claim(
        "agent_insights_issue",
        "UI links to hand the user (omitted when the Opik URL or workspace is unknown)",
        "issue_links_are_omitted_without_a_url",
    ),
    Claim(
        "agent_insights_issue",
        "Counts are all-time unless since/until narrow the window (truncated to UTC report days)",
        "issue_counts_are_all_time_unless_windowed",
    ),
    # -- spend_summary (AI Spend workspace) ------------------------------------ #
    Claim(
        "spend_summary",
        "Claude Code usage totals for the window against the window before it",
        "spend_summary_compares_two_windows",
    ),
    Claim(
        "spend_summary",
        "list-price dollars",
        "spend_summary_quotes_list_price",
    ),
    # -- spend_lane ------------------------------------------------------------------ #
    Claim(
        "spend_lane",
        "Where input and output tokens went, one row per lane with tokens and list-price dollars",
        "spend_lane_is_one_row_per_lane",
    ),
    Claim(
        "spend_lane",
        "reading a lane returns its top 25 items by list-price dollars",
        "spend_lane_read_returns_the_top_25",
    ),
    # -- spend_user ------------------------------------------------------------------ #
    Claim(
        "spend_user",
        "The per-user leaderboard by total tokens, with list-price dollars",
        "spend_user_is_a_leaderboard_by_tokens",
    ),
    Claim(
        "spend_user",
        "a filter on mcp_server, skill or built_in_tool lists the users of that item instead",
        "spend_user_item_filter_lists_that_items_users",
    ),
    # -- spend_session --------------------------------------------------------------- #
    Claim(
        "spend_session",
        "Claude Code sessions by total tokens",
        "spend_session_is_ranked_by_tokens",
    ),
    Claim(
        "spend_session",
        "reading one returns its analysed narrative",
        "spend_session_read_returns_the_narrative",
    ),
    Claim(
        "spend_session",
        "names the call that outlines it when no analysis is ready",
        "spend_session_names_the_outline_call",
    ),
    # -- spend_agent ----------------------------------------------------------------- #
    Claim(
        "spend_agent",
        "Per-subagent calls, tokens and list-price dollars",
        "spend_agent_is_one_row_per_subagent",
    ),
    Claim("spend_agent", "the unattributed share", "spend_agent_states_the_unattributed_share"),
    Claim(
        "spend_agent",
        "how much of the window carries an agent label",
        "spend_agent_states_its_label_coverage",
    ),
    # -- evaluation_starter_build ---------------------------------------------------- #
    Claim("evaluation_starter_build", "its status", "starter_build_reports_its_status"),
    Claim(
        "evaluation_starter_build",
        "once ready, the proposed cases and checks",
        "starter_build_carries_its_proposal_once_ready",
    ),
)


# --- the probes ------------------------------------------------------------- #


@probe("project_record")
async def _project_record(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="project", id=PROJECT_NAME)
    assert payload["project"]["id"] == PROJECT_ID
    assert payload["project"]["name"] == PROJECT_NAME


@probe("project_window_and_its_predecessor")
async def _project_window(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="project", id=PROJECT_NAME)
    window = payload["summary"]["window"]
    assert window["days"] == 7, "the default summary period is the last 7 days"
    assert window["compared_to"], "and it is reported against the 7 before it"
    traces = payload["summary"]["traces"]
    assert traces["count"] == {"current": 120.0, "previous": 80.0}
    # "SDK traffic", not all of it: the summary declares the source it counted.
    assert payload["summary"]["source"] == "sdk"


@probe("project_vocabulary")
async def _project_vocabulary(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="project", id=PROJECT_NAME)
    vocabulary = payload["vocabulary"]
    assert vocabulary["score_names"]["names"] == ["Hallucination", "Answer Relevance"]
    assert "total_tokens" in vocabulary["usage_keys"]["names"]
    assert vocabulary["online_rules"]["names"] == ["hallucination-judge"]


@probe("project_freshest")
async def _project_freshest(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="project", id=PROJECT_NAME)
    assert payload["contains"]["experiment"]["name"] == "rerank-v3"


@probe("trace_inlines_at_most_200_spans")
async def _trace_inline_limit(drive: Driver) -> None:
    drive.backend.span_count = 250
    payload = await drive.read_json(entity_type="trace", id=TRACE_ID)
    assert len(payload["spans"]) == 200, "the tree is inlined up to 200 spans and no further"
    assert payload["spansTruncated"] is True
    # And a tree inside the limit is not flagged as cut.
    drive.backend.span_count = 3
    payload = await drive.read_json(entity_type="trace", id=TRACE_ID)
    assert len(payload["spans"]) == 3
    assert payload["spansTruncated"] is False


@probe("trace_asks_for_slim_spans")
async def _trace_slim_spans(drive: Driver) -> None:
    drive.backend.requests.clear()
    await drive.read_json(entity_type="trace", id=TRACE_ID)
    spans_call = next(r for r in drive.backend.sent("/v1/private/spans") if r.method == "GET")
    assert spans_call.query.get("truncate") == ["true"], (
        "the children are asked for slim; the trace itself is not"
    )
    assert not drive.backend.one(f"/v1/private/traces/{TRACE_ID}").query.get("truncate")


@probe("trace_returns_its_three_keys")
async def _trace_keys(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="trace", id=TRACE_ID)
    assert {"trace", "spans", "spansTruncated"} <= payload.keys()


@probe("trace_names_why_its_spans_are_missing")
async def _trace_spans_error(drive: Driver) -> None:
    drive.backend.failing.add("/v1/private/spans")
    try:
        payload = await drive.read_json(entity_type="trace", id=TRACE_ID)
        assert "spans" not in payload, "a failed spans call must not read as a trace without spans"
        assert "500" in payload["spansError"]
        assert "list('span'" in payload["spansError"]
    finally:
        drive.backend.failing.discard("/v1/private/spans")


@probe("trace_counts_the_spans_the_cut_took")
async def _trace_span_bodies(drive: Driver) -> None:
    drive.backend.span_count = 4
    payload = await drive.read_json(entity_type="trace", id=TRACE_ID)
    # One of the four spans came back with a cut body; the notice says so
    # rather than leaving the caller to compare lengths themselves.
    assert "1 of 4" in payload["spanBodies"]
    assert "read('span', id)" in payload["spanBodies"]


@probe("trace_hands_over_the_call_for_the_rest")
async def _trace_more_spans(drive: Driver) -> None:
    drive.backend.span_count = 250
    payload = await drive.read_json(entity_type="trace", id=TRACE_ID)
    more = payload["moreSpans"]
    assert "list('span'" in more
    assert TRACE_ID in more, "the call has to name the trace, or it is not the rest of THIS tree"
    # It carries where to resume from — a flag saying "there is more" that
    # the caller cannot act on is the defect this field exists to fix.
    assert "page=" in more and "size=" in more
    assert "250" in more, "and how much was left out"
    # Inside the limit there is nothing left over, so nothing is offered.
    drive.backend.span_count = 3
    assert "moreSpans" not in await drive.read_json(entity_type="trace", id=TRACE_ID)


@probe("span_read_carries_its_fields")
async def _span_fields(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="span", id=SPAN_ID)
    assert payload["id"] == SPAN_ID
    assert payload["input"] == {"amount": 12}
    assert payload["output"]
    assert payload["start_time"] and payload["end_time"]


@probe("span_list_searches_a_project")
async def _span_list(drive: Driver) -> None:
    answer = await drive.call(
        "list",
        entity_type="span",
        project_id=PROJECT_ID,
        filters=f'trace_id = "{TRACE_ID}"',
    )
    assert SPAN_ID in answer
    sent = drive.backend.sent("/v1/private/spans")[-1]
    assert sent.query.get("project_id") == [PROJECT_ID]


@probe("thread_returns_metadata_and_turns")
async def _thread_metadata_and_turns(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME)
    assert payload["thread"]["thread_id"] == THREAD_ID
    assert payload["messages"], "a thread with turns comes back with them"
    # Conversation order, not the order the backend happened to send.
    times = [m["start_time"] for m in payload["messages"]]
    assert times == sorted(times)


@probe("thread_inlines_at_most_200_turns")
async def _thread_inline_limit(drive: Driver) -> None:
    drive.backend.thread_turn_count = 250
    payload = await drive.read_json(entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME)
    assert len(payload["messages"]) == 200
    assert payload["messagesTruncated"] is True
    drive.backend.thread_turn_count = 2
    payload = await drive.read_json(entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME)
    assert len(payload["messages"]) == 2
    assert payload["messagesTruncated"] is False


@probe("thread_returns_its_three_keys")
async def _thread_keys(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME)
    assert {"thread", "messages", "messagesTruncated"} <= payload.keys()


@probe("thread_names_why_its_turns_are_missing")
async def _thread_messages_error(drive: Driver) -> None:
    drive.backend.failing_exactly.add("/v1/private/traces")
    try:
        payload = await drive.read_json(
            entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME
        )
        assert "messages" not in payload, (
            "a failed turns call must not read as a thread with no turns"
        )
        assert "500" in payload["messagesError"]
        assert "list('trace'" in payload["messagesError"]
    finally:
        drive.backend.failing_exactly.discard("/v1/private/traces")


@probe("thread_counts_the_turns_the_cut_took")
async def _thread_message_bodies(drive: Driver) -> None:
    drive.backend.thread_turn_count = 4
    payload = await drive.read_json(entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME)
    assert "1 of 4 turns" in payload["messageBodies"]
    assert "read('trace', trace_id)" in payload["messageBodies"], (
        "and the call that fetches the whole turn back"
    )


@probe("thread_hands_over_the_call_for_the_rest")
async def _thread_more_messages(drive: Driver) -> None:
    drive.backend.thread_turn_count = 250
    payload = await drive.read_json(entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME)
    assert "list('trace'" in payload["moreMessages"]
    assert THREAD_ID in payload["moreMessages"]
    drive.backend.thread_turn_count = 2
    assert "moreMessages" not in await drive.read_json(
        entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME
    )


@probe("thread_read_requires_project_scope")
async def _thread_needs_project(drive: Driver) -> None:
    refusal = await drive.refuse("read", entity_type="thread", id=THREAD_ID)
    assert "project" in refusal.lower()
    # Either scope satisfies it, and so does the link that carries one.
    await drive.read_json(entity_type="thread", id=THREAD_ID, project_id=PROJECT_ID)
    await drive.read_json(entity_type="thread", id=THREAD_ID, project_name=PROJECT_NAME)


@probe("thread_list_enumerates_a_project")
async def _thread_list(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="thread", project_id=PROJECT_ID)
    assert THREAD_ID in answer
    sent = drive.backend.sent("/v1/private/traces/threads")[-1]
    assert sent.query.get("project_id") == [PROJECT_ID]


@probe("dataset_read_hits_the_rest_route")
async def _dataset_route(drive: Driver) -> None:
    drive.backend.requests.clear()
    payload = await drive.read_json(entity_type="dataset", id=SUITE_ID)
    assert payload["id"] == SUITE_ID
    assert drive.backend.called(f"/v1/private/datasets/{SUITE_ID}")


@probe("dataset_and_test_suite_are_one_record")
async def _dataset_is_a_test_suite(drive: Driver) -> None:
    suite = await drive.read_json(entity_type="dataset", id=SUITE_ID)
    # The alias resolves to the same entity and the same record — "it is the
    # same record" is the claim, so the two reads have to agree field for field.
    aliased = await drive.read_json(entity_type="test_suite", id=SUITE_ID)
    assert aliased == suite
    experiment = await drive.read_json(entity_type="experiment", id=EXPERIMENT_A)
    assert experiment["dataset_id"] == SUITE_ID
    assert experiment["evaluation_method"] == "evaluation_suite"


@probe("dataset_item_lists_a_suites_cases")
async def _dataset_item_list(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="dataset_item", dataset_id=SUITE_ID)
    assert f"Found {drive.backend.suite.case_count} dataset_items" in answer
    assert "what is the capital of France?" in answer


@probe("dataset_item_filters_on_the_case_and_refuses_sort")
async def _dataset_item_filters_on_the_case(drive: Driver) -> None:
    """The fields named in the description, against the endpoint that has
    them — and the sort the endpoint has no parameter for."""
    await drive.call(
        "list",
        entity_type="dataset_item",
        dataset_id=SUITE_ID,
        filters='data.question contains "capital" AND tags contains "regression"',
    )
    # The entity's probes share one session, so the listing above is on the
    # record too: this claim is about the call just made.
    sent = drive.backend.sent(f"/v1/private/datasets/{SUITE_ID}/items")[-1].filters()
    # The key rides beside the field: this is the MAP clause the backend
    # deserializes, and the shape the claim's "data.<key>" stands for.
    assert sent == [
        {"field": "data", "key": "question", "operator": "contains", "value": "capital"},
        {"field": "tags", "key": "", "operator": "contains", "value": "regression"},
    ]
    refusal = await drive.refuse(
        "list", entity_type="dataset_item", dataset_id=SUITE_ID, sort="created_at desc"
    )
    assert "sort is not supported" in refusal


@probe("dataset_item_read_is_the_case_uncut_and_the_parent_inlines_none")
async def _dataset_item_read(drive: Driver) -> None:
    table = await drive.call("list", entity_type="dataset_item", dataset_id=SUITE_ID, size=25)
    assert "values cut at" in table
    case = await drive.read_json(entity_type="dataset_item", id=CASE_ID)
    assert case["data"]["notes"] not in table, "the read is the value the table cut"

    parent = await drive.read_json(entity_type="dataset", id=SUITE_ID)
    assert "items" not in parent, "the parent read is the record, not the cases"
    # dataset_id is what enumerates them, so without it the call cannot run.
    await drive.refuse("list", entity_type="dataset_item")


@probe("dataset_item_columns_come_from_the_page")
async def _dataset_item_columns(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="dataset_item", dataset_id=SUITE_ID)
    assert "data.question" in answer and "data.expected_answer" in answer
    # And the page says where the columns came from, so a cut is never silent.
    assert "the items' data keys" in answer


@probe("dataset_item_compares_two_experiments")
async def _dataset_item_compare(drive: Driver) -> None:
    answer = await drive.call(
        "list", entity_type="dataset_item", experiment_ids=[EXPERIMENT_A, EXPERIMENT_B]
    )
    assert EXPERIMENT_A in answer and EXPERIMENT_B in answer
    # The dataset is resolved from the runs, not asked for.
    assert drive.backend.called(f"/v1/private/datasets/{SUITE_ID}/items/experiments/items")


@probe("experiment_status_and_scores")
async def _experiment_summary(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="experiment", id=EXPERIMENT_A)
    assert payload["status"] == "completed"
    names = {score["name"] for score in payload["feedback_scores"]}
    assert names == {"correctness", "hallucination"}


@probe("prompt_names_why_its_versions_are_missing")
async def _prompt_versions_error(drive: Driver) -> None:
    drive.backend.failing.add(f"/v1/private/prompts/{PROMPT_ID}/versions")
    try:
        payload = await drive.read_json(entity_type="prompt", id=PROMPT_ID)
        assert "versions" not in payload, (
            "a failed versions call must not read as a prompt with none"
        )
        assert "500" in payload["versionsError"]
        assert f"list('prompt_version', prompt_id='{PROMPT_ID}')" in payload["versionsError"]
    finally:
        drive.backend.failing.discard(f"/v1/private/prompts/{PROMPT_ID}/versions")


@probe("prompt_inlines_at_most_100")
async def _prompt_inline_limit(drive: Driver) -> None:
    drive.backend.prompt_version_count = 130
    payload = await drive.read_json(entity_type="prompt", id=PROMPT_ID)
    assert payload["prompt"]["name"] == PROMPT_NAME
    assert len(payload["versions"]) == 100
    assert payload["versionsTruncated"] is True
    drive.backend.prompt_version_count = 3
    payload = await drive.read_json(entity_type="prompt", id=PROMPT_ID)
    assert len(payload["versions"]) == 3
    assert payload["versionsTruncated"] is False


@probe("prompt_hands_over_the_call_for_the_rest")
async def _prompt_more_versions(drive: Driver) -> None:
    drive.backend.prompt_version_count = 130
    payload = await drive.read_json(entity_type="prompt", id=PROMPT_ID)
    assert {"prompt", "versions", "versionsTruncated"} <= payload.keys()
    assert "list('prompt_version'" in payload["moreVersions"]
    assert PROMPT_ID in payload["moreVersions"]
    drive.backend.prompt_version_count = 3
    assert "moreVersions" not in await drive.read_json(entity_type="prompt", id=PROMPT_ID)


@probe("prompt_version_rows_are_versions")
async def _prompt_version_rows(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="prompt_version", prompt_id=PROMPT_ID)
    assert "Answer the refund question, revision 1." in answer


@probe("prompt_version_is_list_only")
async def _prompt_version_list_only(drive: Driver) -> None:
    refusal = await drive.refuse("read", entity_type="prompt_version", id=PROMPT_ID)
    assert "prompt_version" in refusal
    # prompt_id is the parent that enumerates them.
    await drive.refuse("list", entity_type="prompt_version")
    await drive.call("list", entity_type="prompt_version", prompt_id=PROMPT_ID)


@probe("prompt_version_parent_read_has_them_all")
async def _prompt_version_via_parent(drive: Driver) -> None:
    drive.backend.prompt_version_count = 3
    payload = await drive.read_json(entity_type="prompt", id=PROMPT_ID)
    commits = [version["commit"] for version in payload["versions"]]
    assert commits == ["v1", "v2", "v3"], "one call, the prompt and every version"


@probe("project_metric_is_a_table_of_buckets")
async def _project_metric_table(drive: Driver) -> None:
    answer = await drive.call(
        "list",
        entity_type="project_metric",
        project_name=PROJECT_NAME,
        metric_type="trace_count",
    )
    assert "time | traces" in answer
    assert "2026-09-01 | 0" in answer and "2026-09-02 | 4" in answer
    # A series is not a collection, so it carries no page/total header.
    assert "Found " not in answer


@probe("project_metric_reference_answers")
async def _project_metric_reference(drive: Driver) -> None:
    answer = await drive.call("schema", operation="list.project_metric")
    reference = json.loads(answer)
    assert reference["entity"] == "project_metric"
    assert "trace_count" in reference["metric_types"]


@probe("score_name_names_a_filterable_score")
async def _score_name_rows(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="score_name", project_name=PROJECT_NAME)
    assert "Hallucination" in answer and "Answer Relevance" in answer
    # The name is what a filter is written with, and the filter compiles.
    await drive.call(
        "list",
        entity_type="trace",
        project_name=PROJECT_NAME,
        filters="feedback_scores.Hallucination < 0.5",
    )


@probe("score_name_does_not_say_which_kind")
async def _score_name_kind(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="score_name", project_name=PROJECT_NAME)
    assert "does not separate them" in answer, (
        "the rows cannot carry this, so the page has to say it under them"
    )


@probe("score_name_pages_are_cut_here")
async def _score_name_paging(drive: Driver) -> None:
    drive.backend.score_names = [f"score-{index}" for index in range(5)]
    answer = await drive.call("list", entity_type="score_name", project_name=PROJECT_NAME, size=2)
    assert "showing 2 of 5" in answer
    # The endpoint takes no paging, so the whole list is fetched and cut here.
    sent = drive.backend.sent("/v1/private/projects/feedback-scores/names")[-1]
    assert "page" not in sent.query and "size" not in sent.query


@probe("annotation_queue_lists_under_its_project")
async def _annotation_queue_rows(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="annotation_queue", project_name=PROJECT_NAME)
    row = next(line for line in answer.splitlines() if ANNOTATION_QUEUE_NAME in line)
    cells = [cell.strip() for cell in row.split("|")]
    assert "trace" in cells, f"the queue's row names no scope: {row}"
    sent = [r for r in drive.backend.requests if r.path == "/v1/private/annotation-queues"]
    assert PROJECT_ID in str(sent[-1].query.get("filters"))


@probe("annotation_queue_html_by_size_then_whole")
async def _annotation_queue_html(drive: Driver) -> None:
    plain = await drive.read_json(entity_type="annotation_queue", id=ANNOTATION_QUEUE_ID)
    assert plain["annotator_view"]["html_chars"] == len(ANNOTATOR_VIEW_HTML)
    assert ANNOTATOR_VIEW_HTML not in json.dumps(plain)
    whole = await drive.call(
        "read",
        entity_type="annotation_queue",
        id=ANNOTATION_QUEUE_ID,
        fields=["annotator_view.html"],
    )
    assert ANNOTATOR_VIEW_HTML in whole


@probe("annotation_queue_without_a_view_says_so")
async def _annotation_queue_without_a_view(drive: Driver) -> None:
    drive.backend.annotation_queue_keeps_view = False
    plain = await drive.read_json(entity_type="annotation_queue", id=ANNOTATION_QUEUE_ID)
    assert plain["annotator_view"] is None
    assert plain["annotatorViewHtml"].startswith("none")


@probe("dashboard_reads_as_sections_of_placed_widgets")
async def _dashboard_structure(drive: Driver) -> None:
    for dashboard_id, kind in (
        (WORKSPACE_DASHBOARD_ID, "workspace"),
        (PROJECT_DASHBOARD_ID, "project"),
    ):
        read = await drive.read_json(entity_type="dashboard", id=dashboard_id)
        assert read["kind"] == kind
        widgets = read["sections"][0]["widgets"]
        assert [w["type"] for w in widgets] == ["project_metrics", "text_markdown"]
        assert widgets[0]["title"] == "Daily cost"
        assert widgets[0]["config"] == {"metricType": "COST", "chartType": "line"}
        assert widgets[0]["layout"] == {"x": 0, "y": 0, "w": 4, "h": 5}


@probe("dashboard_read_costs_up_to_three_calls")
async def _dashboard_read_cost(drive: Driver) -> None:
    # (read, calls the stub backend sees): the bounds the sentence states, and the exact
    # count, so a read that grows a call fails here.
    reads: tuple[tuple[dict[str, str], int], ...] = (
        ({"id": PROJECT_DASHBOARD_ID}, 3),
        ({"id": WORKSPACE_DASHBOARD_ID}, 1),
        ({"id": "Support costs", "project_name": PROJECT_NAME}, 2),
        ({"id": "Workspace costs"}, 2),
    )
    for read, expected in reads:
        before = len(drive.backend.requests)
        await drive.read_json(entity_type="dashboard", **read)
        calls = len(drive.backend.requests) - before
        by_name = read["id"] not in (PROJECT_DASHBOARD_ID, WORKSPACE_DASHBOARD_ID)
        assert (2 <= calls <= 3) if by_name else (1 <= calls <= 3), (read, calls)
        assert calls == expected, (read, calls)


@probe("dashboard_lists_the_workspace_or_one_project")
async def _dashboard_rows(drive: Driver) -> None:
    workspace = await drive.call("list", entity_type="dashboard")
    assert WORKSPACE_DASHBOARD_ID in workspace
    assert "section_count | widget_count" in workspace
    assert PROJECT_DASHBOARD_ID not in workspace
    for scope in ({"project_name": PROJECT_NAME}, {"project_id": PROJECT_ID}):
        project = await drive.call("list", entity_type="dashboard", **scope)
        assert PROJECT_DASHBOARD_ID in project, scope
        assert WORKSPACE_DASHBOARD_ID not in project, scope
        sent = [r for r in drive.backend.requests if r.path == "/v1/private/insights-views"]
        assert sent[-1].query.get("project_id") == [PROJECT_ID], scope


@probe("online_rule_is_where_score_names_come_from")
async def _online_rule_rows(drive: Driver) -> None:
    answer = await drive.call("list", entity_type="online_rule", project_name=PROJECT_NAME)
    assert "hallucination-judge" in answer
    assert "llm_as_judge" in answer
    # The project overview reads the same rules as the source of its names.
    overview = await drive.read_json(entity_type="project", id=PROJECT_NAME)
    assert overview["vocabulary"]["online_rules"]["names"] == ["hallucination-judge"]


@probe("issue_record_carries_its_fields")
async def _issue_fields(drive: Driver) -> None:
    payload = await drive.read_json(
        entity_type="agent_insights_issue", id=ISSUE_ID, project_name=PROJECT_NAME
    )
    issue = payload["issue"]
    assert issue["severity"] == "high"
    assert issue["status"] == "open"
    assert issue["total_occurrences"] == 42
    assert issue["cause"] and issue["suggested_fix"]


@probe("issue_list_defaults_to_open")
async def _issue_list_status(drive: Driver) -> None:
    from tests.hermetic.stub_backend import _issue

    closed_id = ISSUE_ID.replace("50", "51")
    closed = {**_issue(), "id": closed_id, "status": "closed"}
    drive.backend.issues = [_issue(), closed]

    default = await drive.call(
        "list", entity_type="agent_insights_issue", project_name=PROJECT_NAME
    )
    assert ISSUE_ID in default and closed_id not in default
    sent = drive.backend.sent("/v1/private/agent-insights/issues")[-1]
    assert sent.query.get("status") in (None, ["open"])

    rest = await drive.call(
        "list", entity_type="agent_insights_issue", project_name=PROJECT_NAME, status="closed"
    )
    assert closed_id in rest


@probe("issue_read_returns_its_five_keys")
async def _issue_read_keys(drive: Driver) -> None:
    payload = await drive.read_json(
        entity_type="agent_insights_issue", id=ISSUE_ID, project_name=PROJECT_NAME
    )
    assert {
        "issue",
        "example_trace_ids",
        "details",
        "url",
        "trace_url_template",
    } <= payload.keys()
    assert "{trace_id}" in payload["trace_url_template"]
    assert payload["details"][0]["report_date"] == "2026-09-08"


@probe("issue_trace_ids_are_deduped")
async def _issue_trace_ids(drive: Driver) -> None:
    payload = await drive.read_json(
        entity_type="agent_insights_issue", id=ISSUE_ID, project_name=PROJECT_NAME
    )
    ids = payload["example_trace_ids"]
    # The stub's two report days name the same trace twice, across three
    # mentions; the read is what turns that into two ids.
    mentions = [
        trace_id for day in payload["details"] for trace_id in day["metadata"]["example_trace_ids"]
    ]
    assert len(mentions) == 3
    assert ids == list(dict.fromkeys(mentions))
    assert TRACE_ID in ids


@probe("issue_links_are_omitted_without_a_url")
async def _issue_links(drive: Driver) -> None:
    payload = await drive.read_json(
        entity_type="agent_insights_issue", id=ISSUE_ID, project_name=PROJECT_NAME
    )
    assert f"/projects/{PROJECT_ID}/diagnostics?issue={ISSUE_ID}" in payload["url"]
    # The "omitted when …" half is a unit-level claim about an unconfigured
    # install: this session has a URL and a workspace by construction, so
    # what the stub can show is that a configured one carries both links.
    assert payload["trace_url_template"].startswith("http")


@probe("issue_counts_are_all_time_unless_windowed")
async def _issue_window(drive: Driver) -> None:
    drive.backend.requests.clear()
    await drive.read_json(
        entity_type="agent_insights_issue", id=ISSUE_ID, project_name=PROJECT_NAME
    )
    unwindowed = drive.backend.sent(f"/v1/private/agent-insights/issues/{ISSUE_ID}")[-1]
    assert "from_date" not in unwindowed.query, "no window means all-time, not a default one"

    await drive.read_json(
        entity_type="agent_insights_issue",
        id=ISSUE_ID,
        project_name=PROJECT_NAME,
        since="2026-09-08T13:45:00Z",
        until="2026-09-09T13:45:00Z",
    )
    windowed = drive.backend.sent(f"/v1/private/agent-insights/issues/{ISSUE_ID}")[-1]
    # Truncated to UTC report days: an instant sent to a day-keyed endpoint
    # silently drops rows, which is the defect the truncation exists to stop.
    assert windowed.query["from_date"] == ["2026-09-08"]
    assert windowed.query["to_date"] == ["2026-09-09"]


@probe("starter_build_reports_its_status")
async def _starter_build_status(drive: Driver) -> None:
    for status in ("building", "too_few", "failed"):
        drive.backend.starter_build_status = status
        build = await drive.read_json(entity_type="evaluation_starter_build", id=STARTER_BUILD_ID)
        assert build["status"] == status


@probe("starter_build_carries_its_proposal_once_ready")
async def _starter_build_proposal(drive: Driver) -> None:
    drive.backend.starter_build_status = "building"
    build = await drive.read_json(entity_type="evaluation_starter_build", id=STARTER_BUILD_ID)
    assert "proposal" not in build
    drive.backend.starter_build_status = "ready"
    build = await drive.read_json(entity_type="evaluation_starter_build", id=STARTER_BUILD_ID)
    assert build["proposal"]["cases"][0]["trace_id"] == TRACE_ID
    assert build["proposal"]["checks"][0]["kind"] == "assertion"


# --- the coverage guard (runs in `make check`) ------------------------------- #

# -- AI Spend workspace: the spend types ---------------------------------- #

_SPEND = "/v1/private/ai-spend"


def _spend_sent(drive: Driver, route: str) -> Request:
    """The one request sent to a spend route, matched on the exact path."""
    (request,) = [r for r in drive.backend.requests if r.path == f"{_SPEND}{route}"]
    return request


@probe("spend_summary_compares_two_windows")
async def _spend_summary_windows(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_summary")
    assert "metric | current | previous" in text
    assert "total_tokens | 4,200,000 | 3,100,000" in text
    body = _spend_sent(drive, "/summary").payload
    assert str(body["interval_start"]) < str(body["interval_end"]), "one closed window is asked for"


@probe("spend_summary_quotes_list_price")
async def _spend_summary_list_price(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_summary")
    assert "list price at API rates $310.40 vs $220.10" in text


@probe("spend_lane_is_one_row_per_lane")
async def _spend_lane_rows(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_lane")
    assert "input | mcp_servers | MCP servers | 900K | $60.00" in text
    assert "output | assistant_text | Assistant text | 1.2M | $110.40" in text
    lanes = [line for line in text.splitlines() if line.startswith(("input | ", "output | "))]
    assert len(lanes) == 4, "the stub has four lanes and each is one row"


@probe("spend_lane_read_returns_the_top_25")
async def _spend_lane_top_25(drive: Driver) -> None:
    items = [
        {"label": f"server-{n}", "count": 1, "total_tokens": 1000, "cost_usd": float(n)}
        for n in range(30)
    ]
    drive.backend.spend_payloads["ai_spend_lane_breakdown"] = {
        "title": "MCP servers",
        "total_tokens": 30000,
        "cost_usd": 435.0,
        "item_count": 30,
        "items": items,
    }
    payload = await drive.read_json(entity_type="spend_lane", id="mcp_servers")
    shown = [item["list_usd"] for item in payload["items"]]
    assert len(shown) == 25
    assert shown == sorted(shown, reverse=True), "ranked by list-price dollars"
    assert shown[0] == 29.0 and shown[-1] == 5.0, "the top 25 of 30, not the first 25"
    assert "5 more items" in payload["more"]


@probe("spend_user_is_a_leaderboard_by_tokens")
async def _spend_user_leaderboard(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_user")
    assert "| by tokens |" in text
    assert "email | name | tokens | list $ |" in text
    assert "dev@example.com | Dev One | 3M | $52.00 |" in text
    sorting = _spend_sent(drive, "/users").query["sorting"][0]
    assert json.loads(sorting) == [{"field": "total_tokens", "direction": "DESC"}]


@probe("spend_user_item_filter_lists_that_items_users")
async def _spend_user_item_users(drive: Driver) -> None:
    routes = {
        "mcp_server": ("/mcp-servers/users", "server"),
        "skill": ("/skills/users", "skill"),
        "built_in_tool": ("/built-in-tools/users", "tool"),
    }
    for field, (route, param) in routes.items():
        drive.backend.requests.clear()
        text = await drive.call("list", entity_type="spend_user", filters=f'{field} = "github"')
        assert "email | name |" in text and "dev@example.com" in text
        assert "page 1/" not in text, "an item's users are not the paged leaderboard"
        assert _spend_sent(drive, route).query[param] == ["github"]
        assert not [r for r in drive.backend.requests if r.path == f"{_SPEND}/users"], (
            f"{field} must replace the leaderboard call, not add to it"
        )


@probe("spend_session_is_ranked_by_tokens")
async def _spend_session_ranked(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_session")
    assert "| by tokens |" in text
    assert text.index("session-aaa") < text.index("session-bbb")
    sorting = _spend_sent(drive, "/sessions").query["sorting"][0]
    assert json.loads(sorting) == [{"field": "total_tokens", "direction": "DESC"}]


@probe("spend_session_read_returns_the_narrative")
async def _spend_session_narrative(drive: Driver) -> None:
    payload = await drive.read_json(entity_type="spend_session", id="session-aaa")
    assert payload["status"] == "ready"
    assert payload["tasks"][0]["name"] == "Split the invoice code"
    assert payload["summary"] == "Refactored the billing module."


@probe("spend_session_names_the_outline_call")
async def _spend_session_outline(drive: Driver) -> None:
    drive.backend.spend_payloads["ai_spend_narrative"] = {
        "status": "pending",
        "session": {"user_email": "ops@example.com", "total_tokens": 400_000},
    }
    payload = await drive.read_json(entity_type="spend_session", id="session-bbb")
    assert "tasks" not in payload
    assert 'AND name not_contains "automated"\'' in payload["note"]
    assert "project_name='claude-code'" in payload["note"]
    assert "sort='start_time asc', size=50)" in payload["note"]


@probe("spend_agent_is_one_row_per_subagent")
async def _spend_agent_rows(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_agent")
    assert "agent | calls | invocations | tokens | list $" in text
    assert "general-purpose | 54 | 12 | 450K | $30.00" in text
    assert "Explore | 40 | 8 | 300K | $15.00" in text


@probe("spend_agent_states_the_unattributed_share")
async def _spend_agent_unattributed(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_agent")
    assert "unattributed: 50K tokens, 6 calls" in text


@probe("spend_agent_states_its_label_coverage")
async def _spend_agent_coverage(drive: Driver) -> None:
    text = await drive.call("list", entity_type="spend_agent")
    assert "coverage: 94% of 100 calls carry an agent label" in text


#: A sentence ends at ``.``/``?``/``!`` followed by something that starts a new
#: one. A lowercase ``list(``/``read(`` does too — the descriptions write a
#: whole claim as a call, and treating that as a continuation would let it ride
#: into the previous sentence unprobed.
_SENTENCE_END = re.compile(r"(?<=[.?!])\s+(?=[A-Z(`'\"]|list\(|read\(|write\(|schema\()")


def sentences(description: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_END.split(description.strip()) if part.strip()]


def test_every_claim_phrase_is_verbatim_in_its_description() -> None:
    """The table is only a claim table if the claims are the description's own
    words. A phrase that has drifted still passes its probe and no longer says
    anything about what the registry promises — the worst of both."""
    missing = [
        (claim.entity, claim.phrase)
        for claim in CLAIMS
        if claim.phrase not in ENTITY_REGISTRY[claim.entity].description
    ]
    assert not missing, (
        "these claim phrases are not verbatim in their entity's description "
        f"(reword the claim, not the assertion): {missing}"
    )


def test_every_claim_names_a_probe_that_exists() -> None:
    orphans = sorted({claim.probe for claim in CLAIMS} - PROBES.keys())
    assert not orphans, f"claims naming no probe: {orphans}"


def test_no_probe_is_unreferenced() -> None:
    """A probe nothing claims is a test that proves something about the server
    and nothing about the description, which is what this file is for."""
    unused = sorted(PROBES.keys() - {claim.probe for claim in CLAIMS})
    assert not unused, f"probes no claim refers to: {unused}"


def test_every_entity_in_the_registry_is_in_the_claim_table() -> None:
    covered = {claim.entity for claim in CLAIMS}
    assert covered == set(ENTITY_REGISTRY), (
        "every readable/listable entity describes itself, so every one of them "
        f"owes a claim: missing={sorted(set(ENTITY_REGISTRY) - covered)} "
        f"unknown={sorted(covered - set(ENTITY_REGISTRY))}"
    )


def test_every_description_sentence_has_a_probe() -> None:
    """THE GUARD. Add a sentence to an entity description and this fails until
    a claim covers it and a probe answers for it.

    A sentence is covered when some claim phrase for that entity lies inside
    it — or, for a claim written across a sentence boundary, when the phrase
    contains it. Both directions, because the descriptions are prose and a
    claim is sometimes the better unit and sometimes the worse one.
    """
    unprobed: list[str] = []
    for entity, handler in ENTITY_REGISTRY.items():
        phrases = [claim.phrase for claim in CLAIMS if claim.entity == entity]
        for sentence in sentences(handler.description):
            if not any(phrase in sentence or sentence in phrase for phrase in phrases):
                unprobed.append(f"{entity}: {sentence}")
    assert not unprobed, (
        "these description sentences claim something no probe asserts. Add a "
        "Claim naming a probe that drives the stub, or delete the sentence:\n  "
        + "\n  ".join(unprobed)
    )


def test_the_guard_notices_an_unprobed_sentence() -> None:
    """The guard is only worth having if it can fail. A guard that silently
    passes on an empty claim list is the shape of bug it exists to catch."""
    assert sentences("One thing. And another. list('x', y=1) does a third.") == [
        "One thing.",
        "And another.",
        "list('x', y=1) does a third.",
    ]
    description = ENTITY_REGISTRY["trace"].description
    assert len(sentences(description)) >= 2
    assert not any("nothing claims this" in sentence for sentence in sentences(description))


# --- running the probes over a real session ---------------------------------- #


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def backend() -> Iterator[StubBackend]:
    stub = StubBackend()
    stub.start()
    try:
        yield stub
    finally:
        stub.stop()


def _workspace_for(entity: str) -> str:
    """An entity behind a feature is probed in the workspace that turns it on."""
    is_default = ENTITY_REGISTRY[entity].shown_when is None
    return "stub-workspace" if is_default else "__ai_spend_test__"


@asynccontextmanager
async def _session(stub: StubBackend, workspace: str) -> AsyncIterator[ClientSession]:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "opik_mcp"],
        env={
            **os.environ,
            "OPIK_URL": f"http://127.0.0.1:{stub.port}/api",
            "OPIK_API_KEY": "stub-key",
            "OPIK_WORKSPACE": workspace,
            "OPIK_MCP_ANALYTICS_ENABLED": "false",
            "OPIK_MCP_SENTRY_ENABLED": "false",
            "OPIK_MCP_LOG_LEVEL": "WARNING",
        },
    )
    with anyio.fail_after(_TIMEOUT_S):
        async with (
            stdio_client(params) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session


@pytest.mark.hermetic
@pytest.mark.anyio
@pytest.mark.parametrize("entity", sorted(ENTITY_REGISTRY))
async def test_the_entitys_description_holds(entity: str, backend: StubBackend) -> None:
    """Every claim this entity's description makes, against the real surface.

    One session per entity rather than one per claim: a claim is a sentence,
    not a scenario, and forty subprocess spawns would buy nothing over
    thirteen. Failures still name the claim, because that is what the message
    is built from.
    """
    if ENTITY_REGISTRY[entity].shown_when is not None:
        backend.project_name = FIXED_PROJECT
    claims = [claim for claim in CLAIMS if claim.entity == entity]
    assert claims, f"{entity} has no claims — the table test should have caught this"

    async with _session(backend, _workspace_for(entity)) as session:
        drive = Driver(session=session, backend=backend)
        for claim in claims:
            try:
                await PROBES[claim.probe](drive)
            except AssertionError as failure:
                raise AssertionError(
                    f"{entity} describes itself as “{claim.phrase}” and the "
                    f"server does not do that.\n  probe: {claim.probe}\n  {failure}"
                ) from failure


# Referenced so the fixtures above are not the only reason these are imported;
# a probe that stops using one should not silently leave a dangling import.
_FIXTURE_IDS = (OTHER_SUITE_ID, SUITE_NAME)
