"""Creating a dataset or test suite from an evaluation starter.

One backend call does what used to take three (create, add items, attach
assertions) and decides the type itself: the caller names a starter and the
backend knows whether that starter is a dataset or a test suite. The cases
here come from the user's code, which is the one flow that needs no build on
the backend, so the flow is a constant of this operation and not a field the
caller could get wrong.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import httpx
from pydantic import BaseModel

from opik_mcp.client.dataset import TEST_SUITE_ON_WIRE
from opik_mcp.client.errors import (
    OpikAuthError,
    OpikNotFoundError,
    OpikServerError,
    OpikValidationError,
)
from opik_mcp.client.opik import OpikClient
from opik_mcp.config import Settings
from opik_mcp.read_list.errors import EntityArgValidationError
from opik_mcp.read_list.project_scope import resolve_project_id
from opik_mcp.read_list.ui_links import project_page_url
from opik_mcp.writes.operations.starters import models
from opik_mcp.writes.wire import BuildContext, WireRequest, dump, refuse

NO_STARTERS: Final = (
    "This Opik has no evaluation starters: they are turned off, or its backend predates them. "
    "Build the set with the SDK instead: read_skill('opik-evaluate') from step 2."
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from opik_mcp.writes.registry import WriteOperation

#: How the cases were produced. This operation carries cases written from the
#: user's code; the trace-based flows go through a build on the backend.
FLOW_FROM_CODE: Final = "code"


EVALUATION_STARTER_DISMISS_EXAMPLE: Final[dict[str, str]] = {"project_name": "demo"}

EVALUATION_STARTER_BUILD_START_EXAMPLE: Final[dict[str, object]] = {
    "project_name": "demo",
    "starter_id": "find_and_fix",
    "harness": "claude_code",
}

EVALUATION_STARTER_CREATE_EXAMPLE: Final[dict[str, object]] = {
    "project_name": "demo",
    "name": "follows-the-system-prompt",
    "starter_id": "follows_prompt",
    "harness": "claude_code",
    "cases": [{"input": {"messages": [{"role": "user", "content": "When will my order arrive?"}]}}],
    "checks": [{"kind": "assertion", "text": "Does not promise a delivery date."}],
}


async def prepare_scope(
    op: WriteOperation, items: list[BaseModel], client: OpikClient
) -> str | None:
    """The backend takes the project as a UUID in the body."""
    item = items[0]
    project_id = getattr(item, "project_id", None)
    if project_id is not None:
        return str(project_id)
    try:
        return await resolve_project_id(client, str(getattr(item, "project_name", None)))
    except EntityArgValidationError as e:
        raise refuse(op, "project_name", str(e), "project_scope_missing") from e


async def _has_no_starters(client: OpikClient, project_id: str) -> bool:
    """After a 404 from a starters route: is it the route that is missing?"""
    # A 404 also comes from an unknown project or build. Only a project that reads, on a
    # backend whose offer route does not, proves starters are off.
    unreadable = (OpikAuthError, OpikValidationError, OpikServerError, httpx.HTTPError)
    try:
        await client.get_evaluation_starters(project_id)
        return False
    except OpikNotFoundError:
        pass
    except unreadable:
        return False
    try:
        await client.get_project(project_id)
    except (OpikNotFoundError, *unreadable):
        return False
    return True


async def retry(
    op: WriteOperation,
    client: OpikClient,
    request: WireRequest,
    resp: httpx.Response,
) -> tuple[WireRequest, httpx.Response]:
    """A 404 that means "no starters here" says so, in place of "check the id"."""
    if resp.status_code != 404:
        return request, resp
    body = request.body if isinstance(request.body, dict) else {}
    project_id = body.get("project_id") or request.path.partition("project_id=")[2]
    if isinstance(project_id, str) and project_id and await _has_no_starters(client, project_id):
        raise refuse(op, "", NO_STARTERS, "starters_unavailable")
    return request, resp


def build_create(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    body = dump(items[0])
    passed = body.pop("project_id", None)
    body.pop("project_name", None)
    body["project_id"] = ctx.prepared or (str(passed) if passed is not None else "{project_id}")
    # With a build the backend takes the build's own flow, which this call cannot know.
    if body.get("build_id") is None:
        body["flow"] = FLOW_FROM_CODE
    body.setdefault("checks", [])
    return WireRequest(op.endpoint, body)


def build_dismiss(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    """The backend takes the project as a query parameter and no body; undoing is a DELETE."""
    passed = getattr(items[0], "project_id", None)
    project_id = ctx.prepared or (str(passed) if passed is not None else "{project_id}")
    is_dismissal = getattr(items[0], "dismissed", True)
    return WireRequest(
        f"{op.endpoint}?project_id={project_id}", method=None if is_dismissal else "DELETE"
    )


def build_start(op: WriteOperation, items: list[BaseModel], ctx: BuildContext) -> WireRequest:
    body = dump(items[0])
    passed = body.pop("project_id", None)
    body.pop("project_name", None)
    body["project_id"] = ctx.prepared or (str(passed) if passed is not None else "{project_id}")
    return WireRequest(op.endpoint, body)


async def confirm_start(
    _op: WriteOperation,
    _client: OpikClient,
    _items: list[BaseModel],
    resp: httpx.Response,
    out: dict[str, object],
    _settings: Settings,
    _project_id: str | None,
) -> None:
    """Say how to wait: the build answers through a read, not through this call."""
    started = resp.json()
    build_id = started.get("id") if isinstance(started, dict) else None
    if not isinstance(build_id, str):
        return
    # The record is the request echoed with a status; what the caller needs is below.
    out.pop("backend_body", None)
    out["id"] = build_id
    if started.get("status") == "failed":
        out["next"] = (
            f"The build did not start ({started.get('failure_reason')}). Say so, and offer to "
            "write the cases from the code instead."
        )
        return
    out["next"] = (
        f"read('evaluation_starter_build', '{build_id}') in about 20 seconds, and again until "
        "its status leaves 'building'. Tell the user it takes one to three minutes."
    )


async def confirm(
    _op: WriteOperation,
    _client: OpikClient,
    items: list[BaseModel],
    resp: httpx.Response,
    out: dict[str, object],
    settings: Settings,
    project_id: str | None,
) -> None:
    """Hand back what the next step needs: the id and name to run against, and
    the metric checks, which the backend does not keep."""
    created = resp.json()
    dataset_id = created.get("dataset_id") if isinstance(created, dict) else None
    if not isinstance(dataset_id, str):
        return
    item = items[0]
    # Only a test suite keeps checks, and only its assertions.
    stored_assertions = created.get("dataset_type") == TEST_SUITE_ON_WIRE
    # Read from the backend's record of what it created, not from the request, and before
    # the answer is touched: a body in another shape leaves the answer as it was.
    proposal = created.get("proposal")
    checks = proposal.get("checks") if isinstance(proposal, dict) else None
    stored_checks = [
        check["text"]
        for check in (checks if isinstance(checks, list) else [])
        if isinstance(check, dict) and check.get("kind") == "assertion" and check.get("text")
    ]
    # The body is the proposal the caller just sent; what it needs is below.
    out.pop("backend_body", None)
    out["id"] = dataset_id
    out["name"] = getattr(item, "name", None)
    if project_id is not None:
        url = project_page_url(settings, project_id, "datasets", subpath=dataset_id)
        if url is not None:
            out["url"] = url
    if stored_assertions:
        out["stored_checks"] = stored_checks
        own = sum(1 for case in getattr(item, "cases", []) if case.assertions)
        if own:
            out["cases_with_own_assertions"] = own
    unstored = [
        dump(check)
        for check in getattr(item, "checks", [])
        if not (stored_assertions and check.kind == "assertion")
    ]
    if unstored:
        out["run_yourself"] = {
            "checks": unstored,
            "note": (
                "These checks are not stored with the set: pass them to evaluate() when you "
                "run it, a metric by name and an assertion as a judge metric."
            ),
        }


__all__ = [
    "EVALUATION_STARTER_BUILD_START_EXAMPLE",
    "EVALUATION_STARTER_CREATE_EXAMPLE",
    "EVALUATION_STARTER_DISMISS_EXAMPLE",
    "build_create",
    "build_dismiss",
    "build_start",
    "confirm",
    "confirm_start",
    "models",
    "prepare_scope",
    "retry",
]
