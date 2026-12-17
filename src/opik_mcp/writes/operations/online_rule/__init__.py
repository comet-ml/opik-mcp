"""Online evaluation rules: an LLM-as-judge that scores a project's new traces,
threads or spans. Create one, or change one by id.

The backend's update replaces the whole rule, so an update reads the rule in
``prepare_update`` and sends it back with only the caller's fields changed.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

import httpx
from pydantic import BaseModel

from opik_mcp.client.errors import OpikNotFoundError
from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.read_list.entities import span, thread, trace
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.handler import Vocabulary
from opik_mcp.read_list.oql import OQLError, compile_filters
from opik_mcp.read_list.project_scope import resolve_project_id
from opik_mcp.read_list.ui_links import project_page_url
from opik_mcp.writes.models import example_uuid
from opik_mcp.writes.operations.online_rule import models
from opik_mcp.writes.wire import BuildContext, WireRequest, refuse

if TYPE_CHECKING:  # pragma: no cover - typing only
    from opik_mcp.writes.registry import WriteOperation

_RULE_TYPE: Final = {
    "trace": "llm_as_judge",
    "thread": "trace_thread_llm_as_judge",
    "span": "span_llm_as_judge",
}
_VOCABULARY: Final[dict[str, Vocabulary]] = {
    "trace": trace.VOCABULARY,
    "thread": thread.VOCABULARY,
    "span": span.VOCABULARY,
}
# The backend takes langchain4j's message types, which call the assistant AI.
_WIRE_ROLE: Final = {"system": "SYSTEM", "user": "USER", "assistant": "AI"}

ONLINE_RULE_CREATE_EXAMPLE: Final[dict[str, object]] = {
    "project_name": "support-bot",
    "name": "Reply answers the question",
    "model": "gpt-4o-mini",
    "messages": [
        {
            "role": "user",
            "content": "Question: {{input}}\nReply: {{output}}\nDoes the reply answer it?",
        }
    ],
    "variables": {"input": "input", "output": "output"},
    "scores": [
        {"name": "answered", "type": "boolean", "description": "The reply answers the question."}
    ],
    "sampling_rate": 1.0,
    "filters": 'name = "support_turn"',
}

ONLINE_RULE_UPDATE_EXAMPLE: Final[dict[str, object]] = {
    "id": example_uuid("e001"),
    "sampling_rate": 0.25,
    "filters": 'name = "support_turn" AND tags contains "prod"',
}
_SCOPE_OF_TYPE: Final = {rule_type: scope for scope, rule_type in _RULE_TYPE.items()}
# The backend checks a thread rule's filters when the thread's first trace
# arrives, on a model that carries only these fields; a filter on any other
# field never matches (comet-ml/opik#9098).
_THREAD_RULE_FILTER_FIELDS: Final = ("id", "status", "created_at", "last_updated_at")


def _rule(items: list[BaseModel]) -> models.OnlineRuleCreate:
    item = items[0]
    if not isinstance(item, models.OnlineRuleCreate):  # pragma: no cover - registry wiring
        raise TypeError(f"online_rule hooks got {type(item).__name__}")
    return item


def _compiled_filters(rule: models.OnlineRuleCreate) -> list[dict[str, str]]:
    return compile_filters(_VOCABULARY[rule.scope], rule.filters) if rule.filters else []


def _refuse_filters_a_thread_rule_never_matches(
    op: WriteOperation, compiled: list[dict[str, str]]
) -> None:
    dead_fields = sorted({f["field"] for f in compiled} - set(_THREAD_RULE_FILTER_FIELDS))
    if dead_fields:
        raise refuse(
            op,
            "filters",
            f"A thread rule filter on {', '.join(dead_fields)} never matches: Opik checks a "
            "new thread before its tags, duration, scores and messages exist "
            "(comet-ml/opik#9098). Thread rules can filter on "
            f"{', '.join(_THREAD_RULE_FILTER_FIELDS)}; drop the rest, or score traces instead.",
            "thread_rule_filter_unsupported",
        )


def validate_filters(
    op: WriteOperation, items: list[BaseModel], *, is_batch: bool, example: dict[str, object]
) -> None:
    """An OQL mistake is refused before anything is sent, every issue at once."""
    del is_batch, example
    rule = _rule(items)
    try:
        compiled = _compiled_filters(rule)
    except OQLError as e:
        raise refuse(op, "filters", str(e), "filters_invalid") from e
    if rule.scope == "thread":
        _refuse_filters_a_thread_rule_never_matches(op, compiled)


async def prepare(op: WriteOperation, items: list[BaseModel], client: OpikClient) -> str | None:
    rule = _rule(items)
    if rule.project_id is not None:
        return str(rule.project_id)
    try:
        return await resolve_project_id(client, str(rule.project_name))
    except EntityArgValidationError as e:
        raise refuse(op, "project_name", str(e), "project_scope_missing") from e


def _wire_messages(messages: list[models.JudgeMessage]) -> list[dict[str, str]]:
    return [{"role": _WIRE_ROLE[m.role], "content": m.content} for m in messages]


def _wire_schema(scores: list[models.JudgeScore]) -> list[dict[str, str]]:
    return [{"name": s.name, "type": s.type.upper(), "description": s.description} for s in scores]


def build(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    rule = _rule(items)
    project_id = ctx.prepared or (str(rule.project_id) if rule.project_id else "{project_id}")
    model: dict[str, object] = {"name": rule.model}
    if rule.temperature is not None:
        model["temperature"] = rule.temperature
    code: dict[str, object] = {
        "model": model,
        "messages": _wire_messages(rule.messages),
        "schema": _wire_schema(rule.scores),
    }
    if rule.variables is not None:
        code["variables"] = rule.variables
    if rule.max_cost_usd is not None:
        code["max_cost_usd"] = rule.max_cost_usd
    body: dict[str, object] = {
        "type": _RULE_TYPE[rule.scope],
        "name": rule.name,
        "project_id": project_id,
        "project_ids": [project_id],
        "sampling_rate": rule.sampling_rate,
        "enabled": rule.enabled,
        "filters": _compiled_filters(rule),
        "code": code,
    }
    if rule.trigger_scope is not None:
        body["trigger_scope"] = rule.trigger_scope
    return WireRequest(op.endpoint, body)


async def confirm(
    _op: WriteOperation,
    _client: OpikClient,
    _items: list[BaseModel],
    resp: httpx.Response,
    out: dict[str, object],
    settings: Settings,
    project_id: str | None,
) -> None:
    """The rule's id, from ``Location``, and the project's rules page, where it is a row."""
    rule_id = resp.headers.get("location", "").rstrip("/").rsplit("/", 1)[-1]
    if rule_id:
        out["id"] = rule_id
    if project_id is not None:
        url = project_page_url(settings, project_id, "online-evaluation")
        if url is not None:
            out["url"] = url


def dry_run_note(_op: WriteOperation, items: list[BaseModel], _prepared: str | None) -> str | None:
    if _rule(items).project_id is not None:
        return None
    return (
        "project_name is resolved to the project's UUID at execution; the live body "
        "will carry that id."
    )


def _change(items: list[BaseModel]) -> models.OnlineRuleUpdate:
    item = items[0]
    if not isinstance(item, models.OnlineRuleUpdate):  # pragma: no cover - registry wiring
        raise TypeError(f"online_rule update hooks got {type(item).__name__}")
    return item


async def prepare_update(
    op: WriteOperation, items: list[BaseModel], client: OpikClient
) -> str | None:
    """The whole rule to send, as JSON: the stored rule with the caller's fields
    changed, refused here when the change does not fit the rule's scope."""
    change = _change(items)
    try:
        stored = await client.get_automation_rule(str(change.id))
    except OpikNotFoundError as e:
        raise refuse(
            op,
            "id",
            f"No online rule {change.id} in this workspace; "
            "list('online_rule', project_name=…) shows a project's rules.",
            "rule_not_found",
        ) from e
    scope = _SCOPE_OF_TYPE.get(str(stored.get("type")))
    if scope is None:
        raise refuse(
            op,
            "id",
            f"Rule {change.id} is a {stored.get('type')} rule; online_rule.update changes "
            "LLM-judge rules only. Change it on the project's Online evaluation page.",
            "rule_type_unsupported",
        )
    if scope == "thread" and change.variables is not None:
        raise refuse(
            op,
            "variables",
            "A thread rule judges the whole conversation and takes no variables; drop them.",
            "thread_rule_variables",
        )
    if scope == "span" and change.max_cost_usd is not None:
        raise refuse(
            op, "max_cost_usd", "Span rules take no max_cost_usd; drop it.", "span_rule_cost_limit"
        )
    if change.filters is None:
        return json.dumps(_merged(stored, change, filters=stored.get("filters", [])))
    try:
        filters = compile_filters(_VOCABULARY[scope], change.filters)
    except OQLError as e:
        raise refuse(op, "filters", f"This is a {scope} rule. {e}", "filters_invalid") from e
    if scope == "thread":
        _refuse_filters_a_thread_rule_never_matches(op, filters)
    return json.dumps(_merged(stored, change, filters=filters))


def _merged(
    stored: dict[str, object], change: models.OnlineRuleUpdate, *, filters: object
) -> dict[str, object]:
    """Read-only fields (id, projects, created_*) are not sent back; every code
    field the operation does not model is, unchanged."""
    stored_code = stored.get("code")
    code: dict[str, object] = dict(stored_code) if isinstance(stored_code, dict) else {}
    stored_model = code.get("model")
    model: dict[str, object] = dict(stored_model) if isinstance(stored_model, dict) else {}
    if change.model is not None:
        model["name"] = change.model
    if change.temperature is not None:
        model["temperature"] = change.temperature
    code["model"] = model
    if change.messages is not None:
        code["messages"] = _wire_messages(change.messages)
    if change.scores is not None:
        code["schema"] = _wire_schema(change.scores)
    if change.variables is not None:
        code["variables"] = change.variables
    if change.max_cost_usd is not None:
        code["max_cost_usd"] = change.max_cost_usd
    projects = stored.get("projects")
    project_ids = [
        str(project["project_id"])
        for project in (projects if isinstance(projects, list) else [])
        if isinstance(project, dict) and project.get("project_id")
    ] or ([str(stored["project_id"])] if stored.get("project_id") else [])
    body: dict[str, object] = {
        "type": stored.get("type"),
        "name": change.name if change.name is not None else stored.get("name"),
        "project_ids": project_ids,
        # Absent, the backend reads the rate as 0 and the rule scores nothing.
        "sampling_rate": (
            change.sampling_rate
            if change.sampling_rate is not None
            else stored.get("sampling_rate", 1.0)
        ),
        "enabled": change.enabled if change.enabled is not None else stored.get("enabled", True),
        "filters": filters,
        "code": code,
    }
    trigger_scope = change.trigger_scope or stored.get("trigger_scope")
    if trigger_scope is not None:
        body["trigger_scope"] = trigger_scope
    if project_ids:
        body["project_id"] = project_ids[0]
    return body


def build_update(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    """On a dry run, which reads nothing, the body is the change alone; the live
    body is the whole rule with it applied."""
    change = _change(items)
    path = f"{op.endpoint}{change.id}"
    if ctx.prepared is not None:
        stored_body: dict[str, object] = json.loads(ctx.prepared)
        return WireRequest(path, stored_body)
    preview = change.model_dump(mode="json", exclude_none=True, exclude={"id"})
    if change.messages is not None:
        preview["messages"] = _wire_messages(change.messages)
    if change.scores is not None:
        del preview["scores"]
        preview["schema"] = _wire_schema(change.scores)
    return WireRequest(path, preview)


async def confirm_update(
    _op: WriteOperation,
    _client: OpikClient,
    _items: list[BaseModel],
    _resp: httpx.Response,
    out: dict[str, object],
    settings: Settings,
    prepared: str | None,
) -> None:
    """The rules page of the rule's first project, where the rule is a row."""
    if prepared is None:
        return
    project_ids = json.loads(prepared).get("project_ids") or []
    if project_ids:
        url = project_page_url(settings, str(project_ids[0]), "online-evaluation")
        if url is not None:
            out["url"] = url


def dry_run_note_update(
    _op: WriteOperation, _items: list[BaseModel], _prepared: str | None
) -> str | None:
    return (
        "The live call reads the rule, checks the change against its scope and sends the "
        "whole rule with only these fields changed."
    )


__all__ = [
    "ONLINE_RULE_CREATE_EXAMPLE",
    "ONLINE_RULE_UPDATE_EXAMPLE",
    "build",
    "build_update",
    "confirm",
    "confirm_update",
    "dry_run_note",
    "dry_run_note_update",
    "models",
    "prepare",
    "prepare_update",
    "validate_filters",
]
