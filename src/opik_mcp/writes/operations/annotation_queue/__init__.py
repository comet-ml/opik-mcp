"""Annotation queues: create one, change one, set or clear its custom annotator view,
and set, replace or stop the automation that routes matching traces or threads in.

Every released Opik before custom views ignores ``annotator_view``, and every one
before queue automation (2.2.67) ignores ``automation``, and answers 201 or 204
anyway, so a write that carried either reads the queue back and says which did not
stick. From 2.2.67 to 2.3.x automation takes score conditions, not filter groups,
and the backend answers 400, which ``retry`` names.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

import httpx
from pydantic import BaseModel

from opik_mcp.client.errors import OpikNotFoundError
from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.read_list.entities import thread, trace
from opik_mcp.read_list.entities.annotation_queue import annotator_page_url
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.handler import Vocabulary
from opik_mcp.read_list.oql import OQLError, compile_filters
from opik_mcp.read_list.project_scope import resolve_project_id
from opik_mcp.read_list.ui_links import project_page_url
from opik_mcp.writes.models import example_uuid
from opik_mcp.writes.operations.annotation_queue.models import (
    AnnotationQueueCreate,
    AnnotationQueueUpdate,
    QueueAutomation,
)
from opik_mcp.writes.wire import BuildContext, WireRequest, dump, prepared_id, refuse

if TYPE_CHECKING:  # pragma: no cover - typing only
    from opik_mcp.writes.registry import WriteOperation

logger = logging.getLogger("opik_mcp.writes.operations.annotation_queue")

_VIEW_DROPPED: Final = (
    "The queue was saved, but this Opik backend did not store the annotator view: "
    "custom views need an Opik version that supports them."
)
_VIEW_UNCONFIRMED: Final = (
    "The queue was saved; reading it back to confirm the annotator view failed. "
    "read('annotation_queue', id) shows whether the view is there."
)
_AUTOMATION_DROPPED: Final = (
    "The queue was saved, but this Opik backend did not store the automation: "
    "routing items into a queue needs Opik 2.4.0 or later."
)
_AUTOMATION_NEEDS_2_4: Final = (
    "Nothing was saved: routing by filter groups needs Opik 2.4.0 or later, and this "
    "backend takes only score conditions. Leave automation out, or set the routing in "
    "the queue's settings in the Opik UI."
)
_NO_STORED_RULES: Final = (
    "This queue has no stored routing rules to turn on. Pass automation with filter_groups instead."
)
_AUTOMATION_UNCONFIRMED: Final = (
    "The queue was saved; reading it back to confirm the automation failed. "
    "read('annotation_queue', id) shows whether it is there."
)
_SCOPE_VOCABULARY: Final[dict[str, Vocabulary]] = {
    "trace": trace.VOCABULARY,
    "thread": thread.VOCABULARY,
}

_EXAMPLE_VIEW: Final = (
    "<script>kit.mount(({ trace }) => kit.card({ title: 'Reply', highlight: true, "
    "body: kit.h('div', { class: 'kit-text', text: kit.asText(trace.output) }) }));</script>"
)

ANNOTATION_QUEUE_CREATE_EXAMPLE: Final[dict[str, object]] = {
    "project_name": "support-bot",
    "name": "Reply review",
    "scope": "trace",
    "instructions": "Score whether the reply answers the customer's question.",
    "feedback_definition_names": ["helpfulness"],
    "annotator_view": {"html": _EXAMPLE_VIEW, "summary": "Annotators see the reply as a card."},
    "automation": {"filter_groups": ["feedback_scores.helpfulness < 0.5"]},
}

ANNOTATION_QUEUE_UPDATE_EXAMPLE: Final[dict[str, object]] = {
    "id": example_uuid("a001"),
    "instructions": "Score whether the reply answers the question and stays polite.",
    "clear_annotator_view": True,
    "automation": {"filter_groups": ["feedback_scores.helpfulness < 0.3"]},
}


async def prepare(op: WriteOperation, items: list[BaseModel], client: OpikClient) -> str | None:
    """The queue's project id, which the link needs: resolved from the caller's
    project on a create, read from the queue itself on an update."""
    item = items[0]
    if isinstance(item, AnnotationQueueUpdate):
        return await _project_of_queue(op, client, item)
    project_id = getattr(item, "project_id", None)
    if project_id is not None:
        return str(project_id)
    try:
        return await resolve_project_id(client, str(getattr(item, "project_name", None)))
    except EntityArgValidationError as e:
        raise refuse(op, "project_name", str(e), "project_scope_missing") from e


async def _project_of_queue(
    op: WriteOperation, client: OpikClient, item: AnnotationQueueUpdate
) -> str | None:
    """A missing queue, or new filter groups that do not fit its scope, are
    refused before the write; any other failure only costs the link and the
    scope check, which the backend repeats."""
    queue_id = str(item.id)
    try:
        queue = await client.get_annotation_queue(queue_id)
    except OpikNotFoundError as e:
        raise refuse(
            op,
            "id",
            f"No annotation queue {queue_id} in this workspace; "
            "list('annotation_queue', project_name=…) shows a project's queues.",
            "queue_not_found",
        ) from e
    except Exception:
        logger.debug("annotation queue update: project lookup failed", exc_info=True)
        return None
    vocabulary = _SCOPE_VOCABULARY.get(str(queue.get("scope")))
    if item.automation is not None and vocabulary is not None:
        try:
            _compile_groups(vocabulary, item.automation.filter_groups)
        except OQLError as e:
            raise refuse(
                op,
                "automation.filter_groups",
                f"This is a {queue.get('scope')} queue. {e}",
                "filters_invalid",
            ) from e
    project_id = queue.get("project_id")
    return project_id if isinstance(project_id, str) and project_id else None


def _compile_groups(vocabulary: Vocabulary, groups: list[str]) -> list[list[dict[str, str]]]:
    return [compile_filters(vocabulary, group) for group in groups]


def _compile_in_some_scope(group: str) -> list[dict[str, str]]:
    """An update does not carry the queue's scope, so a group compiles in the
    first scope that accepts it: a field both scopes know compiles the same in
    each, and ``prepare`` checks the group against the queue's own scope."""
    error: OQLError | None = None
    for vocabulary in _SCOPE_VOCABULARY.values():
        try:
            return compile_filters(vocabulary, group)
        except OQLError as e:
            error = e
    assert error is not None
    raise error


def _no_scope_fits(group: str) -> str:
    reasons = []
    for scope, vocabulary in _SCOPE_VOCABULARY.items():
        try:
            compile_filters(vocabulary, group)
        except OQLError as e:
            reasons.append(f"As a {scope} filter: {e}")
    return " ".join(reasons)


def validate_automation(
    op: WriteOperation, items: list[BaseModel], *, is_batch: bool, example: dict[str, object]
) -> None:
    """An OQL mistake in a filter group is refused before any call; on an update
    the fit to the queue's scope is checked in ``prepare``."""
    del is_batch, example
    item = items[0]
    automation = getattr(item, "automation", None)
    if not isinstance(automation, QueueAutomation):
        return
    if isinstance(item, AnnotationQueueCreate):
        try:
            _compile_groups(_SCOPE_VOCABULARY[item.scope], automation.filter_groups)
        except OQLError as e:
            raise refuse(op, "automation.filter_groups", str(e), "filters_invalid") from e
        return
    for group in automation.filter_groups:
        try:
            _compile_in_some_scope(group)
        except OQLError as e:
            raise refuse(
                op, "automation.filter_groups", _no_scope_fits(group), "filters_invalid"
            ) from e


def build(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    item = items[0]
    body = dump(item)
    if isinstance(item, AnnotationQueueUpdate):
        queue_id = body.pop("id")
        if body.pop("clear_annotator_view", False):
            body["annotator_view"] = {}
        is_enabling = body.pop("enable_automation", False)
        is_disabling = body.pop("disable_automation", False)
        is_clearing_ceiling = body.pop("clear_max_items_in_queue", False)
        # Without filter_groups the backend keeps the stored rules, so routing can
        # be turned off and on again without restating them.
        if is_enabling or is_disabling:
            body["automation"] = {"enabled": is_enabling}
        elif item.automation is not None:
            body["automation"] = {
                **body["automation"],
                "enabled": True,
                "filter_groups": [
                    _compile_in_some_scope(group) for group in item.automation.filter_groups
                ],
            }
        if is_clearing_ceiling:
            body["automation"]["clear_max_items_in_queue"] = True
        return WireRequest(f"{op.endpoint}/{queue_id}", body)
    body.pop("project_name", None)
    body["project_id"] = ctx.prepared_id or body.get("project_id") or "{project_id}"
    if isinstance(item, AnnotationQueueCreate) and item.automation is not None:
        body["automation"] = {
            **body["automation"],
            "enabled": True,
            "filter_groups": _compile_groups(
                _SCOPE_VOCABULARY[item.scope], item.automation.filter_groups
            ),
        }
    return WireRequest(op.endpoint, body)


async def retry(
    op: WriteOperation,
    _client: OpikClient,
    request: WireRequest,
    resp: httpx.Response,
) -> tuple[WireRequest, httpx.Response]:
    """Two 400s that name a fix: an Opik from 2.2.67 to 2.3.x takes score
    conditions, not filter groups, and turning routing on needs stored rules."""
    if resp.status_code != 400 or "automation" not in request.body:
        return request, resp
    if "condition" in resp.text:
        raise refuse(op, "automation", _AUTOMATION_NEEDS_2_4, "automation_unsupported")
    if "requires filter groups" in resp.text:
        raise refuse(op, "enable_automation", _NO_STORED_RULES, "automation_missing")
    return request, resp


def decorate(
    _op: WriteOperation,
    items: list[BaseModel],
    out: dict[str, object],
    settings: Settings,
    prepared: object,
) -> None:
    """The queue's page when the caller named its id, else the project's queues;
    ``confirm_view`` links a queue the backend chose the id for."""
    project_id = prepared_id(prepared)
    queue_id = getattr(items[0], "id", None)
    if queue_id is not None:
        _add_annotator_url(out, settings, str(queue_id))
    if project_id is None:
        return
    url = project_page_url(
        settings,
        project_id,
        "annotation-queues",
        subpath=str(queue_id) if queue_id is not None else None,
    )
    if url is not None:
        out["url"] = url


def _add_annotator_url(out: dict[str, object], settings: Settings, queue_id: str) -> None:
    annotator_url = annotator_page_url(settings, queue_id)
    if annotator_url is not None:
        out["annotator_url"] = annotator_url


async def confirm_view(
    _op: WriteOperation,
    client: OpikClient,
    items: list[BaseModel],
    resp: httpx.Response,
    out: dict[str, object],
    settings: Settings,
    prepared: object,
) -> None:
    """Name and link a queue the backend chose the id for (``decorate`` links
    every other one), then, when the write carried html or an automation, read
    the queue back to see whether they were kept."""
    project_id = prepared_id(prepared)
    item = items[0]
    view = getattr(item, "annotator_view", None)
    carried_html = view is not None and bool(getattr(view, "html", None))
    carried_automation = getattr(item, "automation", None) is not None
    queue_id = getattr(item, "id", None)
    if queue_id is None:
        queue_id = _created_id(resp)
        if queue_id is not None:
            out["id"] = queue_id
            url = (
                project_page_url(settings, project_id, "annotation-queues", subpath=queue_id)
                if project_id is not None
                else None
            )
            if url is not None:
                out["url"] = url
            _add_annotator_url(out, settings, queue_id)
    unconfirmed = [
        message
        for carried, message in (
            (carried_html, _VIEW_UNCONFIRMED),
            (carried_automation, _AUTOMATION_UNCONFIRMED),
        )
        if carried
    ]
    if not unconfirmed:
        return
    if queue_id is None:
        out["warning"] = " ".join(unconfirmed)
        return
    try:
        queue = await client.get_annotation_queue(str(queue_id))
    except Exception:
        logger.debug("annotation queue write: read-back failed", exc_info=True)
        out["warning"] = " ".join(unconfirmed)
        return
    dropped = []
    stored_view = queue.get("annotator_view")
    if carried_html and not (isinstance(stored_view, dict) and stored_view.get("html")):
        dropped.append(_VIEW_DROPPED)
    stored_automation = queue.get("automation")
    if carried_automation and not (
        isinstance(stored_automation, dict) and stored_automation.get("filter_groups")
    ):
        dropped.append(_AUTOMATION_DROPPED)
    if dropped:
        out["warning"] = " ".join(dropped)


def _created_id(resp: httpx.Response) -> str | None:
    location = resp.headers.get("location", "")
    return location.rstrip("/").rsplit("/", 1)[-1] or None


def dry_run_note(_op: WriteOperation, items: list[BaseModel], _prepared: object) -> str | None:
    item = items[0]
    if isinstance(item, AnnotationQueueUpdate):
        if item.automation is None:
            return None
        return (
            "The filter groups are checked against the queue's trace or thread fields at execution."
        )
    if getattr(item, "project_id", None) is not None:
        return None
    return (
        "project_name is resolved to the project's UUID at execution; the live body "
        "will carry that id."
    )


__all__ = [
    "ANNOTATION_QUEUE_CREATE_EXAMPLE",
    "ANNOTATION_QUEUE_UPDATE_EXAMPLE",
    "build",
    "confirm_view",
    "decorate",
    "dry_run_note",
    "prepare",
    "validate_automation",
]
