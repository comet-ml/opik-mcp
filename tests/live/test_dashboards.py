"""Dashboards of both kinds, read and listed against what the seed stored."""

from __future__ import annotations

import pytest
from scripts.seed_e2e_backend import Backend, DashboardCase, Manifest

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


def _write_project(backend: Backend, run_prefix: str) -> str:
    """The run's own project, where dashboard writes go so the counted fixture stays as seeded."""
    rows, _ = backend.page("/projects", name=run_prefix, size="100")
    found = next((row for row in rows if row.get("name") == run_prefix), None)
    if found is None:
        backend.call("POST", "/projects", {"name": run_prefix})
        rows, _ = backend.page("/projects", name=run_prefix, size="100")
        found = next(row for row in rows if row.get("name") == run_prefix)
    return str(found["id"])


async def test_a_created_project_dashboard_reads_back_with_its_sections(
    mcp: Live, run_prefix: str, backend: Backend
) -> None:
    project_id = _write_project(backend, run_prefix)
    name = f"{run_prefix}-created-board"
    out = await mcp.write(
        "dashboard.create",
        {
            "name": name,
            "project_id": project_id,
            "sections": [{"title": "Cost"}, {"title": "Quality"}],
        },
    )
    created = out["backend_body"]
    assert isinstance(created, dict)

    record = (await mcp.read("dashboard", str(created["id"]))).record()
    assert record["kind"] == "project"
    assert record["project_id"] == project_id
    assert _structure(record) == (["Cost", "Quality"], [])


async def test_an_update_moves_resizes_and_removes_widgets_and_returns_what_went(
    mcp: Live, manifest: Manifest, run_prefix: str, backend: Backend
) -> None:
    board = manifest.project_dashboard
    stored = backend.call("GET", f"/insights-views/{board.id}")
    assert isinstance(stored, dict)
    copy = backend.call(
        "POST",
        "/insights-views",
        {
            "name": f"{run_prefix}-edited-board",
            "project_id": _write_project(backend, run_prefix),
            "config": stored["config"],
        },
    )
    assert isinstance(copy, dict)
    first, second = (s for s in stored["config"]["sections"])
    moved, removed = first["widgets"][0]["id"], first["widgets"][1]["id"]

    out = await mcp.write(
        "dashboard.update",
        {
            "id": copy["id"],
            "sections": [{"id": second["id"], "title": "Notes and cost"}],
            "widgets": [{"id": moved, "section": second["id"], "size": {"w": 3, "h": 5}}],
            "remove_widgets": [removed],
        },
    )

    gone = out["removed_widgets"]
    assert isinstance(gone, list)
    assert [entry["widget"]["id"] for entry in gone] == [removed]
    record = (await mcp.read("dashboard", str(copy["id"]))).record()
    sections = record["sections"]
    assert isinstance(sections, list)
    assert [s["title"] for s in sections] == [first["title"], "Notes and cost"]
    assert sections[0]["widgets"] == []
    placed = {w["id"]: w["layout"] for w in sections[1]["widgets"]}
    assert placed[moved]["w"] == 3
    assert placed[moved]["h"] == 5


async def test_every_built_in_widget_type_is_created_and_reads_back_placed(
    mcp: Live, manifest: Manifest, run_prefix: str, backend: Backend
) -> None:
    out = await mcp.write(
        "dashboard.create",
        {
            "name": f"{run_prefix}-widgets-board",
            "project_id": _write_project(backend, run_prefix),
            "widgets": [
                {
                    "type": "project_metrics",
                    "title": "Traces",
                    "config": {"metricType": "TRACE_COUNT"},
                },
                {
                    "type": "project_stats_card",
                    "title": "Errors",
                    "config": {"metric": "error_count"},
                },
                {"type": "text_markdown", "title": "Notes", "config": {"content": "Read me."}},
                {
                    "type": "experiments_feedback_scores",
                    "title": "Scores",
                    "config": {
                        "filters": [
                            {
                                "field": "experiment_ids",
                                "operator": "=",
                                "value": [manifest.baseline.id],
                            }
                        ]
                    },
                },
                {"type": "experiment_leaderboard", "title": "Leaders"},
            ],
        },
    )
    created = out["backend_body"]
    assert isinstance(created, dict)

    record = (await mcp.read("dashboard", str(created["id"]))).record()
    _, types = _structure(record)
    assert types == [
        "project_metrics",
        "project_stats_card",
        "text_markdown",
        "experiments_feedback_scores",
        "experiment_leaderboard",
    ]
    sections = record["sections"]
    assert isinstance(sections, list)
    places = [(w["layout"]["x"], w["layout"]["y"]) for w in sections[0]["widgets"]]
    assert len(set(places)) == len(places)
