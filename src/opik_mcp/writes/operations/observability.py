"""Traces, spans, and the annotations that hang off them.

Four operations that share one shape of problem: the backend's batch route
takes an envelope keyed by the collection name, and the singleton route
encodes an id in the path.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

from opik_mcp.client.base import log_refused_id, uuid_segment
from opik_mcp.client.errors import (
    OpikAuthError,
    OpikNotFoundError,
    OpikServerError,
    OpikValidationError,
)
from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.read_list.entities.thread import thread_page_url
from opik_mcp.read_list.entities.trace import trace_page_url
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.project_scope import resolve_project_id
from opik_mcp.read_list.ui_links import project_page_url
from opik_mcp.writes.errors import BackendError, ValidationFailedError, ValidationIssue
from opik_mcp.writes.models import (
    EXAMPLE_TIME,
    InputOutput,
    Metadata,
    _ClientIdMixin,
    _ProjectMixin,
    _RequiredProjectMixin,
    _StrictBase,
    _TagsMixin,
    example_uuid,
)
from opik_mcp.writes.wire import BuildContext, WireRequest, dump, prepared_id, refuse

if TYPE_CHECKING:  # pragma: no cover - typing only
    from opik_mcp.writes.registry import WriteOperation


ScoreTarget = Literal["trace", "span", "thread"]
"""Targets supported by ``score.create`` / ``comment.create``. ``thread``
forces the batch shape on the score endpoint — see spec §3.2."""


class TraceCreate(_StrictBase, _ClientIdMixin, _TagsMixin, _ProjectMixin):
    """``POST /v1/private/traces`` — log a single trace."""

    name: str = Field(min_length=1, max_length=200, description="Display name.")
    start_time: datetime = Field(description="ISO-8601 timestamp; required by the BE.")
    end_time: datetime | None = Field(default=None, description="ISO-8601; set when finalizing.")
    input: InputOutput = Field(default=None)
    output: InputOutput = Field(default=None)
    metadata: Metadata = Field(default=None)
    thread_id: str | None = Field(default=None, max_length=200)
    last_updated_at: datetime | None = Field(default=None)


class TraceUpdate(_StrictBase, _TagsMixin, _ProjectMixin):
    """``PATCH /v1/private/traces/{id}`` — finalize or amend a trace.

    Project context (``project_name`` or ``project_id``) must match the
    trace's current project — the BE rejects mismatches with a 409.
    """

    id: UUID = Field(description="UUID of the trace to update.")
    end_time: datetime | None = Field(default=None)
    output: InputOutput = Field(default=None)
    metadata: Metadata = Field(default=None)
    thread_id: str | None = Field(default=None, max_length=200)
    last_updated_at: datetime | None = Field(default=None)


SpanType = Literal["general", "llm", "tool"]


class SpanCreate(_StrictBase, _ClientIdMixin, _TagsMixin, _ProjectMixin):
    """``POST /v1/private/spans`` — log a single span on an existing trace."""

    trace_id: UUID = Field(description="UUID of the parent trace.")
    parent_span_id: UUID | None = Field(default=None)
    name: str = Field(min_length=1, max_length=200)
    type: SpanType = Field(default="general")
    start_time: datetime
    end_time: datetime | None = Field(default=None)
    input: InputOutput = Field(default=None)
    output: InputOutput = Field(default=None)
    metadata: Metadata = Field(default=None)
    model: str | None = Field(default=None, max_length=200)
    provider: str | None = Field(default=None, max_length=200)
    usage: dict[str, Any] | None = Field(default=None)


_TARGET_ID_DESC = (
    "Identifier of the thing being annotated. For target='trace'/'span': the "
    "entity UUID. For target='thread': the thread_id STRING — the value shown "
    "as `id` in list('thread', project_id=…) and read('thread', …). Threads are "
    "keyed by that string, not a UUID."
)


class _AnnotationTarget(_StrictBase):
    """Shared target fields + per-target id validation for score/comment.

    One uniform contract for the LLM: ``target_id`` is a UUID for trace/span
    and the ``thread_id`` string for thread. Thread annotations also need a
    project (a thread_id is unique only within a project); a trace or span needs
    one only in a list of scores. The dispatcher turns the string thread_id
    into whatever each BE route needs (score sends it as-is; comment resolves it
    to the thread's model UUID), so callers never juggle two identifiers.
    """

    target: ScoreTarget = Field(description="What the annotation attaches to.")
    target_id: str = Field(min_length=1, max_length=200, description=_TARGET_ID_DESC)
    project_name: str | None = Field(default=None, max_length=200)
    project_id: UUID | None = Field(default=None)

    @model_validator(mode="after")
    def _validate_target(self) -> _AnnotationTarget:
        if self.target in ("trace", "span"):
            try:
                # Normalize to canonical dashed form: Python's UUID() also
                # accepts braces / urn: / dashless hex, but the Java BE's
                # `UUID.fromString` path param does not — canonicalize so a
                # locally-valid id is always BE-valid on the wire.
                self.target_id = str(UUID(self.target_id))
            except ValueError:
                log_refused_id(self.target_id)
                raise ValueError(
                    f"target_id_not_uuid: target={self.target!r} needs a UUID "
                    f"target_id; got {self.target_id!r}."
                ) from None
        else:  # thread — keyed by the thread_id string, scoped to a project
            if self.project_name is None and self.project_id is None:
                raise ValueError(
                    "thread_project_missing: annotating a thread needs "
                    "project_name or project_id (a thread_id is unique only "
                    "within a project)."
                )
        return self


class ScoreCreate(_AnnotationTarget):
    """Attach a numeric feedback score to a trace, span, or thread.

    trace/span -> ``PUT /v1/private/{traces|spans}/{id}/feedback-scores``.
    thread -> ``PUT /v1/private/traces/threads/feedback-scores`` (batch-only on
    the BE, so the dispatcher requires the array form for target='thread').
    In a list of several scores, every item needs project_name or project_id.
    """

    name: str = Field(min_length=1, max_length=200)
    value: float = Field(ge=-1e9, le=1e9)
    source: Literal["sdk", "ui", "online_scoring"] = "sdk"
    category_name: str | None = Field(default=None, max_length=200)
    reason: str | None = Field(default=None, max_length=2000)


class CommentCreate(_AnnotationTarget):
    """Attach a free-text comment to a trace, span, or thread.

    trace/span -> ``POST /v1/private/{traces|spans}/{id}/comments``.
    thread -> ``POST /v1/private/traces/threads/{thread_model_id}/comments``;
    the dispatcher resolves the thread_id string to the model UUID first, so the
    caller passes the same thread_id string used everywhere else.
    """

    text: str = Field(min_length=1, max_length=10_000)


TRACE_CREATE_EXAMPLE: Final[dict[str, Any]] = {
    "name": "openai.chat",
    "start_time": EXAMPLE_TIME,
    "project_name": "demo",
    "input": {"messages": [{"role": "user", "content": "hi"}]},
}

TRACE_UPDATE_EXAMPLE: Final[dict[str, Any]] = {
    "id": example_uuid("01"),
    "end_time": EXAMPLE_TIME,
    "output": {"text": "hello!"},
    "tags_to_add": ["regression"],
}

SPAN_CREATE_EXAMPLE: Final[dict[str, Any]] = {
    "trace_id": example_uuid("01"),
    "name": "openai.chat",
    "type": "llm",
    "start_time": EXAMPLE_TIME,
    "model": "gpt-4o",
    "provider": "openai",
}

SCORE_CREATE_EXAMPLE: Final[dict[str, Any]] = {
    "target": "trace",
    "target_id": example_uuid("01"),
    "name": "helpfulness",
    "value": 0.8,
    "reason": "user-confirmed",
}

COMMENT_CREATE_EXAMPLE: Final[dict[str, Any]] = {
    "target": "span",
    "target_id": example_uuid("01"),
    "text": "retry with temperature=0",
}


# The thread lifecycle models sit here, not beside their builder in threads.py:
# mypy reads every Pydantic model as explicit Any, and threads.py is typed
# strictly while this module is still on the Any baseline.
class _ThreadLifecycle(_StrictBase, _RequiredProjectMixin):
    """Shared shape for thread status changes (close/open).

    A thread is keyed by ``thread_id`` within a project, so the BE's
    ``TraceThreadIdentifier`` body takes the id plus project scope, and its
    validator rejects a request with neither project field (400). Catching it
    locally with a recovery code gets the LLM to add a project instead of
    round-tripping a confusing 400. The model carries no ``target`` field, so
    the dispatcher's ``exclude_none`` dump is the wire body verbatim.
    """

    thread_id: str = Field(min_length=1, max_length=200)

    _missing_project_error: ClassVar[str] = (
        "thread_project_missing: pass `project_name` or `project_id` "
        "to identify the thread's project."
    )


class ThreadClose(_ThreadLifecycle):
    """``POST /v1/private/traces/threads/close`` — mark a thread inactive/done."""


class ThreadOpen(_ThreadLifecycle):
    """``POST /v1/private/traces/threads/open`` — reopen a thread (→ active)."""


THREAD_CLOSE_EXAMPLE: Final[dict[str, str]] = {
    "thread_id": "conversation-42",
    "project_name": "demo",
}

THREAD_OPEN_EXAMPLE: Final[dict[str, str]] = {
    "thread_id": "conversation-42",
    "project_name": "demo",
}


#: Path segment per annotation target, for the score and comment routes.
TARGET_PATH: Final[dict[str, str]] = {
    "trace": "traces",
    "span": "spans",
    "thread": "traces/threads",
}


def build_trace_create(
    op: WriteOperation, items: list[BaseModel], ctx: BuildContext
) -> WireRequest:
    if ctx.is_batch:
        return WireRequest(op.batch_endpoint or op.endpoint, {"traces": [dump(m) for m in items]})
    return WireRequest(op.endpoint, dump(items[0]))


def build_trace_update(
    op: WriteOperation, items: list[BaseModel], ctx: BuildContext
) -> WireRequest:
    """PATCH one trace by id, or POST the batch upsert.

    ``/v1/private/traces/batch`` is a POST-only upsert that handles create and
    update by matching on ``id``; sending PATCH there returns 405. The method
    override lives here rather than as a rule in the dispatcher.
    """
    if ctx.is_batch:
        return WireRequest(
            op.batch_endpoint or op.endpoint,
            {"traces": [dump(m) for m in items]},
            method="POST",
        )
    single = dump(items[0])
    trace_id = single.pop("id")
    return WireRequest(op.endpoint.format(id=trace_id), single)


def build_span_create(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    if ctx.is_batch:
        return WireRequest(op.batch_endpoint or op.endpoint, {"spans": [dump(m) for m in items]})
    return WireRequest(op.endpoint, dump(items[0]))


def _takes_score_batch_route(items: list[BaseModel]) -> bool:
    """One trace or span score takes the single route even when it came in a
    list: that route finds the project from the record, while the batch one
    files the score wherever the caller says and checks nothing. A suite
    assertion is the exception: the single route saves it as an ordinary score."""
    return (
        len(items) > 1
        or getattr(items[0], "target", None) == "thread"
        or getattr(items[0], "category_name", None) == "suite_assertion"
    )


def _given_project_name(item: BaseModel) -> str | None:
    """``None`` for a blank name too: the backend reads it as Default Project."""
    return (getattr(item, "project_name", None) or "").strip() or None


def _refuse_score_list(
    op: WriteOperation, field: str, message: str, code: str
) -> ValidationFailedError:
    """The example is a list whose score names its project; the operation's own is neither."""
    return ValidationFailedError.build(
        op.name,
        [ValidationIssue(field, "", code)],
        example=[{**op.example, "project_name": "demo"}],
        message=message,
    )


async def name_score_projects(
    op: WriteOperation, items: list[BaseModel], client: OpikClient
) -> dict[str, str]:
    """The project name behind each ``project_id`` in a score batch.

    The backend groups a batch by ``project_name`` alone. It accepts a
    ``project_id``, ignores it, files the score under Default Project and
    answers 204, so an id has to reach it as a name. For a name it does not
    know it creates a project and answers 204 too, so a name is looked up.
    """
    names: dict[str, str] = {}
    if not _takes_score_batch_route(items):
        return names
    for index, item in enumerate(items):
        project_id = _id_of(item, "project_id")
        given = _given_project_name(item)
        if project_id is None:
            if given:
                await _refuse_unknown_project(op, given, client, index=index)
            continue
        if project_id not in names:
            names[project_id] = await _project_name(op, project_id, client, index=index)
        # The backend matches a project name stripped and in any case.
        if given and given.casefold() != names[project_id].casefold():
            raise _refuse_score_list(
                op,
                f"[{index}].project_name",
                f"[{index}] names two projects: project_id {project_id} is "
                f"{names[project_id]!r}, not {given!r}. Pass the one its target is in.",
                "project_xor",
            )
    return names


async def _refuse_unknown_project(
    op: WriteOperation, project_name: str, client: OpikClient, *, index: int
) -> None:
    try:
        await resolve_project_id(client, project_name)
    except EntityArgValidationError as e:
        raise _refuse_score_list(op, f"[{index}].project_name", str(e), "project_not_found") from e
    except (OpikAuthError, OpikValidationError, OpikServerError) as e:
        raise BackendError.of_failed_read(op.name, e) from e


async def _project_name(
    op: WriteOperation, project_id: str, client: OpikClient, *, index: int
) -> str:
    try:
        name = (await client.get_project(project_id)).get("name")
    except OpikNotFoundError as e:
        raise _refuse_score_list(
            op,
            f"[{index}].project_id",
            f"No project {project_id} in this workspace; list('project') shows them.",
            "project_not_found",
        ) from e
    except (OpikAuthError, OpikValidationError, OpikServerError) as e:
        raise BackendError.of_failed_read(op.name, e) from e
    if not isinstance(name, str) or not name.strip():
        raise _refuse_score_list(
            op,
            f"[{index}].project_id",
            f"Opik gave no name for project {project_id}; pass its project_name instead.",
            "project_not_found",
        )
    return name.strip()


def score_dry_run_note(
    _op: WriteOperation, items: list[BaseModel], _prepared: object
) -> str | None:
    """A dry run looks nothing up, so its body still shows the project_id."""
    if not _takes_score_batch_route(items) or not any(_id_of(i, "project_id") for i in items):
        return None
    return "The live call looks up each project_id and sends the project's name in its place."


def _score_batch_item(item: dict[str, Any], target: str) -> dict[str, Any]:
    """Reshape a per-target batch item into the BE's expected per-target body.

    The trace/span batch endpoints take ``id`` (the trace/span id); the thread
    batch endpoint takes ``thread_id``. The discriminator ``target`` is dropped
    from the wire body — it is encoded in the path segment instead.
    """
    target_id = item.pop("target_id")
    item.pop("target", None)
    item["thread_id" if target == "thread" else "id"] = target_id
    return item


def build_score_create(
    _op: WriteOperation, items: list[BaseModel], ctx: BuildContext
) -> WireRequest:
    # All items share a target (enforced in Stage 2) so we read from item 0.
    first = items[0]
    assert isinstance(first, ScoreCreate)
    target = first.target
    target_path = TARGET_PATH[target]
    if ctx.is_batch and _takes_score_batch_route(items):
        scores = [_score_batch_item(dump(m), target) for m in items]
        if not ctx.dry_run:
            assert isinstance(ctx.prepared, dict)
            for score in scores:
                if "project_id" in score:
                    score["project_name"] = ctx.prepared[score.pop("project_id")]
        return WireRequest(f"/v1/private/{target_path}/feedback-scores", {"scores": scores})
    single = dump(first)
    target_id = single.pop("target_id")
    single.pop("target", None)
    # The single routes take the project from the record and ignore these two.
    single.pop("project_name", None)
    single.pop("project_id", None)
    target_segment = uuid_segment(target_id, what=target)
    return WireRequest(f"/v1/private/{target_path}/{target_segment}/feedback-scores", single)


def build_comment_create(
    op: WriteOperation, items: list[BaseModel], ctx: BuildContext
) -> WireRequest:
    """A thread comment's path takes the model UUID ``prepare_fn`` resolved.
    A dry run has none and shows the caller's thread_id in its place."""
    single = dump(items[0])
    target = single.pop("target")
    target_id = single.pop("target_id")
    if target == "thread" and ctx.dry_run:
        target_segment = ctx.prepared_id or target_id
    elif target == "thread" and ctx.prepared_id is None:
        raise refuse(
            op,
            "target_id",
            f"thread {target_id!r} was not resolved to its id; check the thread_id and "
            f"project, then retry write({op.name!r}, data=…).",
            "thread_not_found",
        )
    else:
        target_segment = uuid_segment(ctx.prepared_id or target_id, what=target)
    return WireRequest(
        f"/v1/private/{TARGET_PATH[target]}/{target_segment}/comments", {"text": single["text"]}
    )


def validate_scores(
    op: WriteOperation,
    items: list[BaseModel],
    *,
    is_batch: bool,
    example: dict[str, Any],
) -> None:
    """The three rules the score model cannot express on its own.

    A batch must be homogeneous by ``target``, because separate backend routes
    per target make a mixed batch structurally impossible to honour in one
    HTTP call. Every score in it must name its project, because the backend
    files one that does not under Default Project and still answers 204. And
    ``target='thread'`` has no singleton route at all, so the
    single-object form fails early and points at the array form; the example
    is rebuilt from the caller's own validated fields rather than the registry
    placeholder, so one extra turn truly recovers.
    """
    if is_batch:
        targets = {getattr(it, "target", None) for it in items}
        if len(targets) > 1:
            raise ValidationFailedError.build(
                op.name,
                [
                    ValidationIssue(
                        "target",
                        f"score.create batches must use a single target; got "
                        f"{sorted(str(t) for t in targets)}. "
                        "Split into one batch per target.",
                        "heterogeneous_targets",
                    )
                ],
                example=[example],
            )
        if not _takes_score_batch_route(items):
            return
        for index, item in enumerate(items):
            if _given_project_name(item) or _id_of(item, "project_id"):
                continue
            raise _refuse_score_list(
                op,
                f"[{index}].project_name",
                "A list of scores needs project_name or project_id on every item: the project "
                "its own trace or span is in. Without one Opik files the score under Default "
                "Project.",
                "batch_project_missing",
            )
        return

    model = items[0]
    if not isinstance(model, ScoreCreate) or model.target != "thread":
        return
    thread_example: dict[str, Any] = {
        "target": "thread",
        "target_id": model.target_id,
        "name": model.name,
        "value": model.value,
    }
    if model.project_name is not None:
        thread_example["project_name"] = model.project_name
    if model.project_id is not None:
        thread_example["project_id"] = str(model.project_id)
    if model.reason is not None:
        thread_example["reason"] = model.reason
    if model.category_name is not None:
        thread_example["category_name"] = model.category_name
    raise ValidationFailedError.build(
        op.name,
        [
            ValidationIssue(
                "target",
                "target='thread' requires the array form — wrap this object in a list.",
                "thread_requires_batch",
            )
        ],
        example=[thread_example],
    )


#: Which Logs view a write's change shows up on, when the link cannot name a
#: row. The two annotation ops are absent by decision, not omission: a batch
#: of them may name traces, spans and threads together, and no one view shows
#: all three, so their link is the Logs page itself.
_LOGS_VIEW: Final[dict[str, str]] = {
    "trace.create": "logsType=traces",
    "trace.update": "logsType=traces",
    "span.create": "logsType=spans",
    "thread.close": "logsType=threads",
    "thread.open": "logsType=threads",
}


def _id_of(item: BaseModel, field: str) -> str | None:
    """One id off a validated write model, as the string a URL is built from.

    The models type their ids as ``UUID``, not ``str``, so an
    ``isinstance(value, str)`` guard silently unlinked every real write while
    tests whose stand-in typed them as ``str`` passed. One accessor rather
    than that check repeated at each call site.
    """
    value = getattr(item, field, None)
    if value is None:
        return None
    text = str(value)
    return text or None


def _annotation_url(settings: Settings, project_id: str, item: BaseModel) -> str | None:
    """Where an annotation's target is visible.

    A score or a comment names what it is attached to and what kind of thing
    that is, so a trace or a thread is addressable outright. A span is not:
    it is only reachable inside its trace, and the annotation names the span
    without naming the trace. So a span annotation gets the page rather than
    the row — the same tier a score name gets, for the same reason.
    """
    target = getattr(item, "target", None)
    target_id = _id_of(item, "target_id")
    if not target_id:
        return None
    if target == "trace":
        return trace_page_url(settings, project_id, target_id)
    if target == "thread":
        return thread_page_url(settings, project_id, target_id)
    return project_page_url(settings, project_id, "logs", query="logsType=spans")


def decorate_with_page(
    op: WriteOperation,
    items: list[BaseModel],
    out: dict[str, Any],
    settings: Settings,
    prepared: object,
) -> None:
    """Where to go and look at what this write changed.

    One link per call and never one per item: a batch may have changed fifty
    rows, and most write targets — a score, a comment, an experiment item —
    have no page of their own. So a single write of one thing links to that
    thing, and a batch links to the page it landed on.

    The project must already be known, from the request or from what the
    dispatcher resolved before sending. Looking one up here would mean a call
    after the write has already succeeded, and a failure in it would turn a
    write that worked into an error — the price of a link is never the result.
    """
    project_id = prepared_id(prepared)
    # ``project_id`` is what the dispatcher resolved, where an operation
    # resolves anything; these do not, so the payload is the other source.
    # ``project_name`` is deliberately not one: turning it into an id is a
    # call, and this runs after the write has already succeeded.
    if not project_id:
        project_id = next(
            (found for item in items if (found := _id_of(item, "project_id"))),
            None,
        )
    if not project_id:
        return
    single = items[0] if len(items) == 1 else None
    url: str | None = None
    if single is not None:
        if op.name == "span.create":
            trace_id = _id_of(single, "trace_id")
            if trace_id:
                url = trace_page_url(settings, project_id, trace_id, span_id=_id_of(single, "id"))
        elif op.name in {"thread.close", "thread.open"}:
            thread_id = _id_of(single, "thread_id")
            if thread_id:
                url = thread_page_url(settings, project_id, thread_id)
        elif op.name in {"trace.create", "trace.update"}:
            trace_id = _id_of(single, "id")
            if trace_id:
                url = trace_page_url(settings, project_id, trace_id)
        elif op.name in {"score.create", "comment.create"}:
            url = _annotation_url(settings, project_id, single)
    if url is None:
        # A batch, or a single whose id the caller left to the backend: the
        # page is still the right answer, just not a row on it.
        url = project_page_url(settings, project_id, "logs", query=_LOGS_VIEW.get(op.name))
    if url is not None:
        out["url"] = url


def decorate_annotation(
    op: WriteOperation,
    items: list[BaseModel],
    out: dict[str, Any],
    settings: Settings,
    _prepared: object,
) -> None:
    """``decorate_with_page`` without the prepared value, which for a comment is
    a thread's model UUID and for a score its projects' names, not the project id
    that function expects there."""
    decorate_with_page(op, items, out, settings, None)


__all__ = [
    "build_comment_create",
    "build_score_create",
    "build_span_create",
    "build_trace_create",
    "build_trace_update",
    "decorate_annotation",
    "decorate_with_page",
    "name_score_projects",
    "score_dry_run_note",
    "validate_scores",
]
