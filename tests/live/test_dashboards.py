"""Dashboards of both kinds, read and listed against what the seed stored."""

from __future__ import annotations

import pytest
from scripts.seed_e2e_backend import DashboardCase, Manifest

from tests.live.conftest import Live

pytestmark = [pytest.mark.live, pytest.mark.anyio]


def _structure(record: dict[str, object]) -> tuple[list[object], list[object]]:
    sections = record["sections"]
    assert isinstance(sections, list)
    titles = [section["title"] for section in sections]
    types = [widget["type"] for section in sections for widget in section["widgets"]]
    return titles, types


def _shape(case: DashboardCase) -> tuple[list[object], list[object]]:
    """The seed puts widgets into sections round-robin; read them back in that order."""
    per_section: list[list[object]] = [[] for _ in case.section_titles]
    for n, widget_type in enumerate(case.widget_types):
        per_section[n % len(per_section)].append(widget_type)
    return list(case.section_titles), [t for section in per_section for t in section]


async def test_a_workspace_dashboard_reads_as_seeded(mcp: Live, manifest: Manifest) -> None:
    board = manifest.workspace_dashboard
    record = (await mcp.read("dashboard", board.id)).record()

    assert record["kind"] == "workspace"
    assert _structure(record) == _shape(board)


async def test_a_project_dashboard_reads_by_name_in_its_project(
    mcp: Live, manifest: Manifest
) -> None:
    board = manifest.project_dashboard
    record = (await mcp.read("dashboard", board.name, project_name=manifest.project_name)).record()

    assert record["id"] == board.id
    assert record["kind"] == "project"
    assert record["project_id"] == manifest.project_id
    assert _structure(record) == _shape(board)
    sections = record["sections"]
    assert isinstance(sections, list)
    layouts = [widget["layout"] for section in sections for widget in section["widgets"]]
    assert all(set(layout) == {"x", "y", "w", "h"} for layout in layouts)


async def test_the_workspace_list_finds_the_workspace_dashboard_by_name(
    mcp: Live, manifest: Manifest
) -> None:
    board = manifest.workspace_dashboard
    answer = await mcp.list("dashboard", name=board.name)

    assert answer.column("id") == [board.id]
    assert answer.column("widget_count") == [str(len(board.widget_types))]


async def test_a_project_list_holds_only_that_projects_dashboards(
    mcp: Live, manifest: Manifest
) -> None:
    answer = await mcp.list("dashboard", project_name=manifest.project_name)

    # A project dashboard stored with no project lists under every project, so
    # only the rows that name this project are counted.
    rows = [r for r in answer.rows() if r["project_id"] == manifest.project_id]
    assert [r["id"] for r in rows] == [manifest.project_dashboard.id]
    assert manifest.workspace_dashboard.id not in answer.column("id")
