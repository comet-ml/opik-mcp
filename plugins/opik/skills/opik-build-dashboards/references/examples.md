# Examples

## A new project dashboard

User: "make a dashboard for the support bot showing traffic, latency and cost".

1. No widget names a score, usage key or experiment, so nothing is looked up first.
2. `write('dashboard.create', {name: "Support bot", project_name: "support-bot", sections: [{title: "Traffic"}, {title: "Latency"}, {title: "Cost"}], widgets: [...]})` with a `project_stats_card` (`trace_count`) and a `project_metrics` (`TRACE_COUNT`) in Traffic, a `DURATION` chart with `durationMetrics: ["p50", "p99"]` in Latency, and a `COST` chart plus a `SPAN_COST` chart broken down by `model` in Cost.
3. Answer: the link, then `changed`: "widget 'Traces' (project_stats_card, id <id>) added to 'Traffic' at x 0, y 0", …

## An edit

User: "move the cost charts into their own section called Spend and drop the old Cost section".

One call: `sections: [{title: "Spend"}]`, `widgets: [{id: <cost>, section: "Spend"}, {id: <cost by model>, section: "Spend"}]`, `remove_sections: [<Cost id>]`. The widgets leave Cost before it goes; `changed` lists the new section, each move and the removed section.

## A refusal

User: "add a chart of errors by hour as custom HTML".

`write('dashboard.update', {id, widgets: [{type: "view", ...}]})` is refused with the custom-widget sentence. Pass it on as written; offer a `project_metrics` widget with `TRACE_COUNT` broken down by `error_type` instead.

## A blocked run

User: "add the latency chart to my dashboard" — the dashboard is stored in an older format and the write answers `config_outdated`. Stop: "Open this dashboard in Opik once, which upgrades it, then rerun."
