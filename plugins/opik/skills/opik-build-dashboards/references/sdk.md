# The Opik SDK path

For when the Opik MCP is not connected. The Opik SDK (`opik>=2.0.67`, the first release with the dashboards API) writes dashboards through `opik.Opik()`, which takes the host, key and workspace from `~/.opik.config` or the environment.

## What it can and cannot do

| | Opik MCP | Opik SDK |
|---|---|---|
| A project's own dashboard (its Dashboards tab) | read, create, edit | no: the SDK reaches workspace dashboards only |
| A workspace dashboard | read, create, edit | read, create, edit |
| Project widgets | on any dashboard, each naming its project | only on a dashboard created with `project_id` or `project_name`; that is still a workspace dashboard, tagged with the project |
| Exact position | yes | no: a widget goes where the Opik UI adds one |
| Move a widget to another section | yes | only by rewriting the sections with `replace_sections`, keeping every widget and layout entry |
| The UI's pairing rules (metric and breakdown, source and metric, filter types) | checked before the write | not checked: follow `widgets.md` yourself |
| Projects and experiments a widget names exist | checked | not checked: look them up first |
| Custom widgets (view, ollie_chart) | refused with the sentence below | not offered |

Say which path you used. Never call `delete_dashboard` or `Dashboard.delete`: dashboards are not deleted in this work; remove widgets or sections instead.

Custom widgets: "Custom widgets are coming soon to Opik MCP. For now, create and edit them with Ollie in Opik."

## Calls

```python
import opik
from opik.api_objects.dashboard import (
    DashboardWidget,
    WidgetType,
    ProjectMetricsConfig,
    ProjectStatsCardConfig,
    TextMarkdownConfig,
    ExperimentsFeedbackScoresConfig,
    ExperimentLeaderboardConfig,
)

client = opik.Opik()
# Resolve the project first: given project_name, create_dashboard makes a project it does not find.
project_id = client.rest_client.projects.retrieve_project(name="<project>").id
board = client.create_dashboard(name="Support quality", description="…", project_id=project_id)
card_id = board.add_widget(
    DashboardWidget(
        type=WidgetType.PROJECT_STATS_CARD,
        title="p50 latency",
        config=ProjectStatsCardConfig(metric="duration.p50"),
    ),
    size={"w": 1, "h": 2},
)
section_id = board.add_section("Cost")
board.add_widget(
    DashboardWidget(
        type=WidgetType.PROJECT_METRICS,
        title="Daily cost",
        config=ProjectMetricsConfig(metric_type="COST", chart_type="bar"),
    ),
    section_id=section_id,
)
board.update_widget(
    card_id, title="Median latency", config={"metric": "duration.p90"}
)  # config is merged
board.remove_widget(card_id)
board.rename("Support quality (weekly)")
board.set_description("…")
```

- An existing dashboard: `client.get_dashboard(id)` or `client.get_dashboards(name="…")`; then `board.sections` lists sections, widgets and layout. Call `board.reload()` before changing a dashboard someone may have edited.
- Config fields are the snake_case of the stored camelCase names (`metric_type` for `metricType`); a plain dict in camelCase works too.
- The link: `<Opik UI>/<workspace>/dashboards/<id>`.
