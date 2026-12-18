from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.session import ServerSession
from pydantic import Field

from opik_mcp.analytics.events import bucket_count
from opik_mcp.analytics.wrappers import instrument_tool
from opik_mcp.server.repeat_reads import forgets_session_reads
from opik_mcp.server.tools.description import described
from opik_mcp.server.tools.hints import writes
from opik_mcp.server.tools.json_answer import json_answer
from opik_mcp.writes import (
    WRITE_TOOL_DESCRIPTION,
    BatchTooLargeError,
    ValidationFailedError,
    run_write,
)
from opik_mcp.writes.dispatch import write_facts
from opik_mcp.writes.registry import WRITE_OPERATIONS
from opik_mcp.writes.schema_tool import refusal_codes

TITLE = "Write to Opik"


def _write_props(_result: Any, kwargs: dict[str, Any]) -> dict[str, str]:
    """Analytics labels for the universal write tool.

    ``operation`` is the high-cardinality dimension that dashboards key off
    of; pair it with the boolean-ish shape signals so the (tool, operation)
    label set ADR §4.4 specifies stays useful as Phase 2 grows it.
    """
    props = _call_shape(kwargs)
    if _result is not None:
        props.update(write_facts())
    return props


def _call_shape(kwargs: Mapping[str, object]) -> dict[str, str]:
    """``operation`` is caller-supplied, so a value that is no operation
    collapses to ``other`` instead of reaching the event."""
    data = kwargs.get("data")
    is_batch = isinstance(data, list)
    batch_size = len(data) if isinstance(data, list) else 1
    operation = kwargs.get("operation")
    return {
        "operation": (
            operation if isinstance(operation, str) and operation in WRITE_OPERATIONS else "other"
        ),
        "is_batch": str(is_batch).lower(),
        "batch_size_bucket": bucket_count(batch_size),
        "dry_run": str(bool(kwargs.get("dry_run", False))).lower(),
        "had_idempotency_key": str(kwargs.get("idempotency_key") is not None).lower(),
    }


def _write_failure_props(cause: BaseException, kwargs: Mapping[str, object]) -> dict[str, str]:
    """A code can come from a message prefix, so ``refusal_code`` is the first issue's
    code only when it is one a refusal can carry, else ``other``."""
    props = _call_shape(kwargs)
    if isinstance(cause, BatchTooLargeError):
        props["refusal_code"] = cause.error
    elif isinstance(cause, ValidationFailedError):
        issues = cause.extra.get("issues")
        first = issues[0] if isinstance(issues, list) and issues else None
        code = first.get("code") if isinstance(first, dict) else None
        props["refusal_code"] = (
            code if isinstance(code, str) and code in refusal_codes() else "other"
        )
    return props


# --- write (universal write tool, supersedes score/comment) ------------- #
#
# Operation is advertised as a JSON-Schema enum but typed as ``str`` so the
# FastMCP/Pydantic boundary does NOT reject unknown values — we want those
# to flow into the dispatcher's Stage 1 which raises ``UnknownOperationError``
# with the full ``valid_operations`` list. The conformance test verifies
# the advertised enum matches ``WRITE_OPERATIONS`` so drift is caught.

WRITE_OPERATION_ENUM: list[str] = list(WRITE_OPERATIONS)


@instrument_tool("write", props_fn=_write_props, failure_props_fn=_write_failure_props)
@forgets_session_reads
async def write(
    operation: Annotated[
        str,
        Field(
            description=(
                "The entity/verb pair to invoke. See tool description for the list. "
                "Call schema(operation) for the JSON Schema, example, and required scope."
            ),
            json_schema_extra={"enum": WRITE_OPERATION_ENUM},
        ),
    ],
    data: Annotated[
        dict[str, Any] | list[Any],
        Field(
            description=(
                "Payload for the operation. Object for a single write, or array "
                "(max 1000 elements) for batch. Always-envelope operations "
                "(dataset_item.upsert, experiment_item.create) take their list "
                "inside the envelope, not at the top level."
            ),
        ),
    ],
    *,
    idempotency_key: Annotated[
        str | None,
        Field(
            description=(
                "Optional client-supplied UUID. Re-running with the same key is a "
                "no-op on the backend. Takes precedence over data.id when both are set."
            ),
            max_length=64,
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        Field(
            description=(
                "Validate against the operation's schema and OAuth scope without "
                "calling the backend. Returns {dry_run: true, would_call: ...}."
            ),
        ),
    ] = False,
    ctx: Context[ServerSession, None] | None = None,
) -> str:
    if ctx is not None:
        is_batch = isinstance(data, list)
        await ctx.info(f"write.called operation={operation} batch={is_batch} dry_run={dry_run}")
    return json_answer(
        await run_write(
            operation=operation,
            data=data,
            idempotency_key=idempotency_key,
            dry_run=dry_run,
        )
    )


def register(mcp: FastMCP[object], sentence: str | None = None) -> None:
    mcp.tool(
        description=described(sentence, WRITE_TOOL_DESCRIPTION),
        title=TITLE,
        annotations=writes(TITLE),
        structured_output=False,
    )(write)
