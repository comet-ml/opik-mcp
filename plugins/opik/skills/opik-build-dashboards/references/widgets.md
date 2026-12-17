# Dashboard widgets

What each built-in widget answers, its options, and how to lay a dashboard out.
The names in `code` are the stored field names.

## Choosing a widget

| The question | Widget | Settings |
|---|---|---|
| How much traffic, over time | `project_metrics` | `metricType: TRACE_COUNT` (or `THREAD_COUNT`, `SPAN_COUNT`) |
| How slow, over time | `project_metrics` | `metricType: DURATION`, `durationMetrics: ["p50", "p99"]` |
| What it costs, over time | `project_metrics` | `metricType: COST` (or `SPAN_COST`, `THREAD_COST`) |
| Which model costs most | `project_metrics` | `metricType: SPAN_COST`, `breakdown: {field: "model"}` |
| How a judge scores production | `project_metrics` | `metricType: FEEDBACK_SCORES`, `feedbackScores: ["<score>"]` |
| Tokens used | `project_metrics` | `metricType: TOKEN_USAGE`, `usageMetrics: ["total_tokens"]` |
| One number now (count, p50, cost, average score) | `project_stats_card` | `metric`, `source` |
| Errors | `project_stats_card` or `project_metrics` | `metric: error_count` on a card, or `TRACE_COUNT` with a `traceFilters` row `{field: "error_info", operator: "is_not_empty"}`. Dashboard widgets have no error rate. |
| Context, definitions, links | `text_markdown` | `content` |
| How experiments score against each other | `experiments_feedback_scores` | `feedbackScores`, `filters` |
| Which experiment is best | `experiment_leaderboard` | `enableRanking`, `rankingMetric` |

## Project widgets

`project_metrics` draws one metric over the dashboard's date range.

- `metricType` and its entity: trace metrics `TRACE_COUNT`, `DURATION`, `TOKEN_USAGE`, `COST`, `FEEDBACK_SCORES`, `GUARDRAILS_FAILED_COUNT`; thread metrics `THREAD_COUNT`, `THREAD_DURATION`, `THREAD_COST`, `THREAD_FEEDBACK_SCORES`; span metrics `SPAN_COUNT`, `SPAN_DURATION`, `SPAN_COST`, `SPAN_TOKEN_USAGE`, `SPAN_FEEDBACK_SCORES`.
- Filters go in the list of the metric's entity only: `traceFilters`, `threadFilters` or `spanFilters`.
- `feedbackScores` goes with the three feedback-score metrics, `durationMetrics` (`p50`, `p90`, `p99`) with the three durations, `usageMetrics` with the two token usages.
- `breakdown.field` splits the line: `model`, `provider`, `type` for span metrics only; `name`, `metadata` (with `metadataKey`), `error_info`, `error_type` for trace and span metrics; `tags` for all but `THREAD_COST`; `guardrail_name` for `GUARDRAILS_FAILED_COUNT`. A feedback-score, duration or token-usage chart breaks down exactly one series: send one `feedbackScores`, `durationMetrics` or `usageMetrics` pick with the breakdown.
- The default "Project overview" dashboard's "Trace duration" chart is stored with a breakdown and no percentile; it can be copied as is, and the answer says its breakdown shows once one `durationMetrics` pick is made.
- `chartType`: `line` or `bar`.

`project_stats_card` shows one number.

- `source: traces` takes `trace_count`, `thread_count`, `llm_span_count`, `span_count`, `total_estimated_cost`, `guardrails_failed_count`; `source: spans` takes `span_count`, `total_estimated_cost`; both take `duration.p50/p90/p99`, `error_count`, `total_estimated_cost_sum`, `usage.total_tokens` (and prompt, completion), `input`, `output`, `metadata`, `tags`, and `feedback_scores.<score>`.
- `total_estimated_cost` and `usage.*` are averages per trace, or per span with `source: spans`; `total_estimated_cost_sum` is the total. Title a card by which it is.
- Filters follow the source: `traceFilters` for traces, `spanFilters` for spans.

On a project's dashboard both show that project, whatever project settings they store. On a workspace dashboard they need `projectId`, or `projectIds` / `allProjects: true` for several (send one of the three; it replaces the others). Across several projects only span token usage adds up: a chart takes `metricType: SPAN_TOKEN_USAGE`; a stat card takes `metric: SPAN_TOKEN_USAGE` (not one of the metrics listed above), the total of a `usageMetric` such as `total_tokens` over spans, and `spanFilters` only. Picking several projects or all of them switches a widget with another metric to that one and empties its filters and picks, as the Opik editor does, unless the same change sends them.

## Experiment widgets

- `experiments_feedback_scores`: scores of up to `maxExperimentsCount` experiments, as `bar`, `line` or `radar`; `groups` by `dataset_id`, `tags` or `metadata` (with a key).
- `experiment_leaderboard`: a table of experiments; `selectedColumns` (`id`, `dataset_id`, `tags`, `created_at`, `created_by`, `duration.p50/p90/p99`, `prompt`, `trace_count`, `total_estimated_cost`, `total_estimated_cost_avg`, `pass_rate`, `feedback_scores.<score>`, `experiment_scores.<score>`, `metadata.<key>`), `enableRanking` with `rankingMetric` (a score column: `feedback_scores.<name>` or `experiment_scores.<name>`) and `rankingDirection` (true ranks high first), `maxRows`.
- Both take `filters` on `experiment_ids` (a list of ids, with `=`), `dataset_id` (with `=`), `tags` and `metadata`. A chart either picks its runs with `experiment_ids` or groups them; picking runs clears the groups.

## Filters

A filter is `{field, operator, value, key?}`. Durations are in seconds; time fields are matched to the minute. `metadata`, `feedback_scores` and `custom` need a `key`; a `custom` key is a path into the input or output, e.g. `input.message` or `output[0].text`. Trace fields: `id`, `name`, `start_time`, `end_time`, `input`, `output`, `duration`, `metadata`, `tags`, `thread_id`, `error_info`, `error_type`, `feedback_scores`, `custom`. Spans add `type` (`general`, `tool`, `llm`, `guardrail`) and drop `thread_id`. Threads: `id`, `first_message`, `last_message`, `number_of_messages`, `created_at`, `last_updated_at`, `duration`, `tags`, `start_time`, `end_time`, `feedback_scores`.

Operators by column: text (`name`, `input`, `output`, ids) `=`, `contains`, `not_contains`, `starts_with`, `ends_with`; numbers, durations and times `=`, `>`, `>=`, `<`, `<=`; `tags` `contains`; `metadata` and `custom` the text ones plus `>` and `<`; `feedback_scores` the number ones plus `is_empty`, `is_not_empty`; `error_info` `is_empty`, `is_not_empty`; a span `type`, `experiment_ids` and `dataset_id` `=`. A number, duration or score takes a number; a time an ISO 8601 time.

## Laying it out

- The grid is six columns wide. Default sizes: a chart 2×4, a stat card 1×2, a note 2×4, a leaderboard 6×6. The smallest: a chart 2×4, a stat card 1×2, a note 1×4, a leaderboard 4×4.
- One section per question ("Traffic", "Quality", "Cost", "Experiments"); the first section is what a reader sees without scrolling.
- Lead a section with stat cards for the numbers that matter now, then the charts that explain them.
- A note at the top of a section says what to look for and where the data comes from.
- Look up score names and usage keys before naming them: a widget on a name the project does not record stays empty.
