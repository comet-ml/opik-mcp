"""The dashboard writes over both transports.

Their hooks are ``src/opik_mcp/writes/operations/dashboard/__init__.py``. An
update reads the dashboard first, so the stub's stored project dashboard is
what it edits; the ids of new sections and the save time are the server's own.
"""

from __future__ import annotations

import pytest

from tests.hermetic.servers import WORKSPACE
from tests.hermetic.stub_records import (
    PROJECT_DASHBOARD_ID,
    PROJECT_ID,
    PROJECT_NAME,
    WORKSPACE_DASHBOARD_ID,
)
from tests.hermetic.writes.surface import (
    Sent,
    Wire,
    WriteCase,
    assert_refused_before_anything_is_sent,
    assert_the_write_lands_and_links,
    operations_of,
)

pytestmark = [pytest.mark.hermetic, pytest.mark.anyio]

DASHBOARD_PAGE = f"/{WORKSPACE}/projects/{PROJECT_ID}/dashboards/{PROJECT_DASHBOARD_ID}"
WORKSPACE_PAGE = f"/{WORKSPACE}/dashboards/{WORKSPACE_DASHBOARD_ID}"


class _AnyString:
    def __eq__(self, other: object) -> bool:
        return isinstance(other, str) and bool(other)

    def __hash__(self) -> int:
        return 0


class _AnyInt:
    def __eq__(self, other: object) -> bool:
        return isinstance(other, int)

    def __hash__(self) -> int:
        return 0


CASES: tuple[WriteCase, ...] = (
    WriteCase(
        case_id="dashboard.create-in-a-project",
        operation="dashboard.create",
        data={"name": "Support costs", "project_name": PROJECT_NAME},
        sent=(
            Sent(
                "POST",
                "/v1/private/insights-views",
                {
                    "name": "Support costs",
                    "project_id": PROJECT_ID,
                    "config": {
                        "version": 4,
                        "lastModified": _AnyInt(),
                        "sections": [
                            {"id": _AnyString(), "title": "Overview", "widgets": [], "layout": []}
                        ],
                    },
                },
            ),
        ),
        url_suffix=DASHBOARD_PAGE,
    ),
    WriteCase(
        case_id="dashboard.update-resizes-a-widget",
        operation="dashboard.update",
        data={
            "id": PROJECT_DASHBOARD_ID,
            "widgets": [{"id": "widget-notes", "size": {"w": 3, "h": 5}}],
        },
        sent=(
            Sent(
                "PATCH",
                f"/v1/private/insights-views/{PROJECT_DASHBOARD_ID}",
                {
                    "config": {
                        "version": 4,
                        "lastModified": _AnyInt(),
                        "sections": [
                            {
                                "id": "section-overview",
                                "title": "Overview",
                                "widgets": [
                                    {
                                        "id": "widget-cost",
                                        "type": "project_metrics",
                                        "title": "Daily cost",
                                        "config": {"metricType": "COST", "chartType": "line"},
                                    },
                                    {
                                        "id": "widget-notes",
                                        "type": "text_markdown",
                                        "title": "Notes",
                                        "config": {"content": "Cost is in USD."},
                                    },
                                ],
                                "layout": [
                                    {"i": "widget-cost", "x": 0, "y": 0, "w": 4, "h": 5},
                                    {"i": "widget-notes", "x": 3, "y": 5, "w": 3, "h": 5},
                                ],
                            }
                        ],
                    }
                },
            ),
        ),
        url_suffix=DASHBOARD_PAGE,
        extra_keys=frozenset({"changed", "note"}),
    ),
    WriteCase(
        case_id="dashboard.create-for-the-workspace",
        operation="dashboard.create",
        data={"name": "Workspace costs", "workspace": True},
        sent=(
            Sent(
                "POST",
                "/v1/private/dashboards",
                {
                    "name": "Workspace costs",
                    "config": {
                        "version": 4,
                        "lastModified": _AnyInt(),
                        "sections": [
                            {"id": _AnyString(), "title": "Overview", "widgets": [], "layout": []}
                        ],
                    },
                },
            ),
        ),
        url_suffix=WORKSPACE_PAGE,
    ),
    WriteCase(
        case_id="dashboard.update-edits-a-workspace-note",
        operation="dashboard.update",
        data={
            "id": WORKSPACE_DASHBOARD_ID,
            "widgets": [{"id": "widget-notes", "config": {"content": "Cost is in EUR."}}],
        },
        sent=(
            Sent(
                "PATCH",
                f"/v1/private/dashboards/{WORKSPACE_DASHBOARD_ID}",
                {
                    "config": {
                        "version": 4,
                        "lastModified": _AnyInt(),
                        "sections": [
                            {
                                "id": "section-overview",
                                "title": "Overview",
                                "widgets": [
                                    {
                                        "id": "widget-cost",
                                        "type": "project_metrics",
                                        "title": "Daily cost",
                                        "config": {"metricType": "COST", "chartType": "line"},
                                    },
                                    {
                                        "id": "widget-notes",
                                        "type": "text_markdown",
                                        "title": "Notes",
                                        "config": {"content": "Cost is in EUR."},
                                    },
                                ],
                                "layout": [
                                    {"i": "widget-cost", "x": 0, "y": 0, "w": 4, "h": 5},
                                    {"i": "widget-notes", "x": 4, "y": 0, "w": 2, "h": 5},
                                ],
                            }
                        ],
                    }
                },
            ),
        ),
        url_suffix=WORKSPACE_PAGE,
        extra_keys=frozenset({"changed", "note"}),
    ),
)


@pytest.mark.parametrize("case", CASES, ids=[case.case_id for case in CASES])
async def test_a_write_sends_its_request_and_answers_with_where_to_look(
    wire: Wire, case: WriteCase
) -> None:
    await assert_the_write_lands_and_links(wire, case)


@pytest.mark.parametrize("operation", operations_of(CASES))
async def test_a_payload_the_operation_does_not_accept_is_refused_before_anything_is_sent(
    wire: Wire, operation: str
) -> None:
    await assert_refused_before_anything_is_sent(wire, operation)
