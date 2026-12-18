"""``thread`` — a conversation, assembled from the traces that make it up.

A thread has no body of its own on the backend: it is metadata plus the
traces carrying its ``thread_id``, so the read projects each trace to one
turn and sorts them into conversation order.

Both halves are asked for slim, and this entity is the reason the rule is
"slim the children" rather than "slim everything but the parent". A thread
record has no body of its own: ``first_message`` is ``argMin(t.input,
t.start_time)``, the very bytes ``messages[0].input`` already carries. Leaving
the record whole while cutting the turns would ship one payload twice, once
short and once long, with nothing saying which is authoritative — worse than
either choice made consistently. ``read('trace', trace_id)`` returns any turn
in full. See ``read_list/slim.py``.
"""

from __future__ import annotations

import json
from typing import Any, Final

from opik_mcp.client.protocols import OpikListClient, OpikReadClient
from opik_mcp.config import Settings
from opik_mcp.read_list.decorations import BLOCK_ERRORS, describe_child_failure
from opik_mcp.read_list.entities import SOURCE_VALUES
from opik_mcp.read_list.handler import EntityHandler, Vocabulary
from opik_mcp.read_list.oql_fields import TIMING_FIELDS
from opik_mcp.read_list.paging import (
    collection_total,
    collection_truncated,
    continuation,
    page_items,
    rest_of,
)
from opik_mcp.read_list.slim import count_cut, drop_bodies_past, dropped_notice, slim_notice
from opik_mcp.read_list.ui_links import logs_page_url
from opik_mcp.read_list.uri import opik_uri, web_link

MESSAGES_INLINE_LIMIT = 200

#: Character ceiling on inlined turn bodies — the same one a trace puts on
#: its spans, and a thread is likelier to reach it.
MESSAGES_INLINE_CHARS = 14_000

#: ``as_messages`` projects a trace down to input and output, so those are
#: the only cut fields a caller can see on a turn.
SLIM_TURN_FIELDS = ("input", "output")

MESSAGES_KEYS: Final = (
    "messages",
    "messagesTruncated",
    "moreMessages",
    "messageBodies",
    "messagesError",
)


def as_messages(traces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project each trace to one conversation turn, sorted by ``start_time`` asc.

    Ascending order is conversation order. Each turn keeps a ``trace_id`` so the
    agent can ``read('trace', id)`` to drill into spans/metadata.
    """
    ordered = sorted(traces, key=lambda t: t.get("start_time") or "")
    messages: list[dict[str, Any]] = []
    for t in ordered:
        msg: dict[str, Any] = {
            "trace_id": t.get("id"),
            "name": t.get("name"),
            "input": t.get("input"),
            "output": t.get("output"),
            "start_time": t.get("start_time"),
            "end_time": t.get("end_time"),
            "duration": t.get("duration"),
            "usage": t.get("usage"),
            "total_estimated_cost": t.get("total_estimated_cost"),
            "feedback_scores": t.get("feedback_scores"),
        }
        error_info = t.get("error_info")
        if error_info is not None:
            msg["error_info"] = error_info
        messages.append(msg)
    return messages


async def fetch(
    client: OpikReadClient,
    entity_id: str,
    *,
    project_id: str | None = None,
    project_name: str | None = None,
    with_on_demand: bool = True,
) -> dict[str, Any]:
    """Thread metadata + its messages (traces filtered by ``thread_id``).

    Two project-scoped calls reproduce the UI's Thread panel: ``get_thread``
    for metadata, then ``list_traces`` filtered by ``thread_id`` for the turns.
    If the messages call fails, the metadata comes back with ``messagesError``
    in place of the messages rather than failing the whole read.
    """
    thread = await client.get_thread(
        entity_id, project_id=project_id, project_name=project_name, should_truncate=True
    )
    if not with_on_demand:
        return {"thread": thread}
    filters = json.dumps([{"field": "thread_id", "operator": "=", "value": entity_id}])
    scope = f"project_id='{project_id}'" if project_id else f"project_name='{project_name}'"
    try:
        traces_page = await client.list_traces(
            project_id=project_id,
            project_name=project_name,
            filters=filters,
            page=1,
            size=MESSAGES_INLINE_LIMIT,
            should_truncate=True,
        )
    except BLOCK_ERRORS as exc:
        # An empty list here would read as "no messages"; the error says why
        # there are none and how to load them.
        call = f"list('trace', {scope}, filters='thread_id = \"{entity_id}\"')"
        return {
            "thread": thread,
            "messagesError": describe_child_failure("thread messages", exc, call=call),
        }
    traces = page_items(traces_page)
    truncated = collection_truncated(traces_page, inlined=len(traces), limit=MESSAGES_INLINE_LIMIT)
    turns = as_messages(traces)
    cut = count_cut(turns, SLIM_TURN_FIELDS)
    messages, dropped = drop_bodies_past(turns, MESSAGES_INLINE_CHARS, SLIM_TURN_FIELDS)
    result: dict[str, Any] = {
        "thread": thread,
        "messages": messages,
        "messagesTruncated": truncated,
    }
    if truncated:
        result["moreMessages"] = rest_of(
            "turns",
            inlined=len(messages),
            total=collection_total(traces_page),
            call=(
                f"list('trace', {scope}, filters='thread_id = \"{entity_id}\"', "
                f"{continuation(MESSAGES_INLINE_LIMIT)})"
            ),
        )
    if messages:
        notice = slim_notice(
            cut=cut,
            total=len(messages),
            noun="turn",
            whole="read('trace', trace_id)",
        )
        if dropped:
            spent = dropped_notice(
                dropped=dropped,
                total=len(messages),
                noun="turn",
                budget=MESSAGES_INLINE_CHARS,
            )
            notice = f"{notice} {spent}"
        result["messageBodies"] = notice
    return result


async def list_page(client: OpikListClient, **kw: Any) -> dict[str, Any]:
    # Thread listing is project-scoped — the ``list`` tool enforces project_id
    # via ``list_required_kwargs``. ``name`` filtering on threads isn't
    # supported by opik-backend; drop it if passed.
    kw.pop("name", None)
    return await client.list_threads(**kw)


def thread_page_url(settings: Settings, project_id: str, thread_id: str) -> str | None:
    """The Logs page on the threads view, with this thread open."""
    if not thread_id:
        return None
    return logs_page_url(settings, project_id=project_id, logs_type="threads", thread=thread_id)


def row_link_template(settings: Settings, project_id: str | None) -> str | None:
    if not project_id:
        return None
    return logs_page_url(settings, project_id=project_id, logs_type="threads", thread="{id}")


def thread_links(settings: Settings, data: dict[str, Any]) -> dict[str, Any]:
    """The Logs page on the threads view, with this thread open.

    A thread read cannot happen without project scope — the tool refuses
    otherwise — so the project is always in hand here, and the only reason
    this could come back empty is a session that cannot name its workspace.
    """
    thread = data.get("thread")
    if not isinstance(thread, dict):
        return {}
    thread_id = thread.get("id")
    project_id = thread.get("project_id")
    if not all(isinstance(v, str) and v for v in (thread_id, project_id)):
        return {}
    url = thread_page_url(settings, str(project_id), str(thread_id))
    return {"url": url} if url is not None else {}


VOCABULARY = Vocabulary(
    name="thread",
    filter_fields={
        "id": "string",
        "first_message": "string",
        "last_message": "string",
        "number_of_messages": "number",
        "duration": "number",
        **TIMING_FIELDS,
        "feedback_scores": "feedback_scores",
        "status": "enum",
        "tags": "list",
        "annotation_queue_ids": "list",
        "source": "enum_legacy",
        "environment": "enum",
    },
    enum_values={
        "source": SOURCE_VALUES,
        "status": ("active", "inactive"),
    },
    is_source_defaulted=True,
    filter_examples=(
        'status = "active" AND number_of_messages > 20',
        "feedback_scores.helpfulness < 0.5 AND duration > 60000",
    ),
    sort_fields=(
        "id",
        "start_time",
        "end_time",
        "duration",
        "number_of_messages",
        "last_updated_at",
        "created_by",
        "created_at",
        "usage.*",
        "total_estimated_cost",
        "feedback_scores.*",
        "status",
        "tags",
        "environment",
    ),
)


HANDLER = EntityHandler(
    entity_type="thread",
    list_record_schema="TraceThread",
    read_record_schema="TraceThread",
    read_record_key="thread",
    is_windowed=True,
    uri_patterns=(
        opik_uri("projects/{project}/threads/{id}"),
        web_link("thread", is_project_scoped=True),
    ),
    uri_precedence=4,
    vocabularies=(VOCABULARY,),
    row_link_template=row_link_template,
    fetch_fn=fetch,
    link_fn=thread_links,
    list_fn=list_page,
    on_demand_keys=MESSAGES_KEYS,
    # No first_message: it is a trace body, and a table never echoes one. The
    # id is the caller's own thread id; fields=["first_message"] still asks.
    list_extra_fields=(
        "status",
        "number_of_messages",
        "duration",
        "last_updated_at",
    ),
    list_required_kwargs=("project_id",),
    list_has_name=False,
    id_only=True,
    needs_project=True,
    description=(
        "Conversation thread: metadata + messages list (each turn's trace "
        "input/output, up to 200 inlined, bodies slim). Returns {thread, "
        "messages, messagesTruncated}, plus messageBodies saying what the cut "
        "took when any turn was inlined, and moreMessages with the call for "
        "the rest past 200. Turns that fail to load come back as messagesError: "
        "the cause and the call that loads them. Requires project scope — pass a "
        "thread link/URI or project_id. list('thread', project_id=…) "
        "enumerates a project's threads."
    ),
)
