from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from scripts.seed_e2e_backend import Manifest

from tests.live.conftest import Live

pytestmark = [pytest.mark.live, pytest.mark.anyio]

SHAPES = Path(__file__).resolve().parents[2] / "src/opik_mcp/read_list/record_shapes.json"
_UNKNOWN_FIELDS = re.compile(r"Unknown fields? (.+?) in fields=")


def _declared(schema: str) -> set[str]:
    schemas: dict[str, dict[str, object]] = json.loads(SHAPES.read_text())["schemas"]
    return set(schemas[schema])


def _undeclared(record: object, schema: str, *, added: set[str] | None = None) -> list[str]:
    assert isinstance(record, dict), f"the {schema} record is not an object: {record!r}"
    return sorted(set(record) - _declared(schema) - (added or set()))


async def test_a_trace_and_its_span_carry_only_declared_fields(
    mcp: Live, manifest: Manifest
) -> None:
    trace = (await mcp.read("trace", manifest.typical.id)).record()
    extra = _undeclared(trace["trace"], "Trace_Public")
    assert not extra, f"Trace_Public in record_shapes.json lacks {extra}. Run make record-shapes."
    spans = trace["spans"]
    assert isinstance(spans, list), f"trace {manifest.typical.id} spans is not a list"
    assert spans, f"trace {manifest.typical.id} has no spans"
    span = (await mcp.read("span", str(spans[0]["id"]))).record()
    extra = _undeclared(span, "Span_Public", added={"url"})
    assert not extra, f"Span_Public in record_shapes.json lacks {extra}. Run make record-shapes."


async def test_a_thread_carries_only_declared_fields(mcp: Live, manifest: Manifest) -> None:
    thread = (
        await mcp.read("thread", manifest.long_thread.id, project_name=manifest.project_name)
    ).record()
    extra = _undeclared(thread["thread"], "TraceThread")
    assert not extra, f"TraceThread in record_shapes.json lacks {extra}. Run make record-shapes."


async def test_spans_take_fields_the_backend_left_out(mcp: Live, manifest: Manifest) -> None:
    answer = await mcp.list(
        "span",
        project_name=manifest.project_name,
        filters=f'trace_id = "{manifest.typical.id}"',
        fields=["parent_span_id", "error_info"],
        size=50,
    )
    assert not answer.is_error, f"{answer.call} was refused: {answer.text[:300]}"
    assert len(answer.rows()) == manifest.typical.span_count


async def _falsely_unset_in_list(
    mcp: Live, manifest: Manifest, entity_type: str, record: object, schema: str
) -> list[str]:
    assert isinstance(record, dict), f"the {schema} record is not an object: {record!r}"
    filled = sorted(
        key
        for key, value in record.items()
        if key in _declared(schema) and value not in (None, "", [], {})
    )
    scope = {"project_name": manifest.project_name, "filters": f'id = "{record["id"]}"'}
    # One call for all fields: cloud allows 30 trace and 30 span lists a minute
    # per workspace, and a call per field spent that budget for the whole suite.
    # A refusal names the fields the list does not take; ask again without them.
    answer = await mcp.list(entity_type, **scope, fields=filled, size=1)
    if answer.is_error:
        refused = _refused_fields(answer.text)
        assert refused, f"{answer.call} was refused: {answer.text[:300]}"
        filled = [key for key in filled if key not in refused]
        answer = await mcp.list(entity_type, **scope, fields=filled, size=1)
    rows = answer.rows()
    assert len(rows) == 1, f"{answer.call} did not list the record once: {answer.text[:300]}"
    # By position: the table labels some columns differently (duration_ms).
    columns = ["id", *(key for key in filled if key != "id")]
    cells = list(rows[0].values())
    assert len(cells) == len(columns), f"{answer.call} has columns {list(rows[0])}"
    return [key for key, cell in zip(columns, cells, strict=True) if not cell]


def _refused_fields(refusal: str) -> set[str]:
    match = _UNKNOWN_FIELDS.search(refusal)
    return set(re.findall(r"'([^']+)'", match.group(1))) if match else set()


async def test_a_list_never_reports_unset_a_field_the_read_fills(
    mcp: Live, manifest: Manifest
) -> None:
    trace = (await mcp.read("trace", manifest.typical.id)).record()
    unset = await _falsely_unset_in_list(mcp, manifest, "trace", trace["trace"], "Trace_Public")
    assert not unset, f"list('trace') says {unset} not set; add them to list_unsent_fields"
    spans = trace["spans"]
    assert isinstance(spans, list), f"trace {manifest.typical.id} spans is not a list"
    assert spans, f"trace {manifest.typical.id} has no spans"
    span = (await mcp.read("span", str(spans[0]["id"]))).record()
    unset = await _falsely_unset_in_list(mcp, manifest, "span", span, "Span_Public")
    assert not unset, f"list('span') says {unset} not set; add them to list_unsent_fields"
