# experiment-flows

## Purpose

This feature lists and reads experiments and datasets, finds a case in a
dataset, compares experiments case by case, sends the writes an evaluation
needs, and creates a project's first dataset or test suite from an evaluation
starter. Open it to learn what a comparison page promises, how a case is
found, what the evaluation writes send to the backend, or how a starter
becomes a set.

## What it does now

### Experiments

- `list('experiment')` returns one row per run, newest first, and takes
  `filters` and `sort`. `since`/`until` are refused because the backend has
  no time window for experiments. The refusal says to page instead.
- Every row carries `trace_count` beside the scores. Other columns appear
  only when some row on the page has a value. The note names the omitted
  ones and every filterable field (`project_experiments`). A row missing its
  project, dataset or id gets no UI link (`experiment_links`).
- On a page sorted by a score, if either top row covers under `THIN_SAMPLE`
  cases, a note says the order is not settled (`_ranking_caveat`).
- `read('experiment', id)` adds `comparePerCase`, the comparison call to
  make next, when the run has a dataset.

### Datasets and cases

- `read('dataset')` returns the record without items. A dataset created at
  workspace level has no UI page, and the answer says so (`dataset_links`).
  A test suite also gets `assertions`: the sentences its newest version
  stores, read with one more call. If that call fails, `assertions` is
  `{"error": …}` and the record still arrives.
- `list('dataset_item', dataset_id=…)` lists the dataset's cases. Columns
  are the `data` keys found on the page, capped, with omitted keys named.
  Cells share a page budget and every cut is stated.
  `read('dataset_item', id)` returns one case uncut, without the dataset.
- Filters use the `dataset_item_case` vocabulary: `data.<key>`,
  `full_data`, `id`, `tags`, `source`, `trace_id`, `span_id`, timestamps,
  authors. A filter on `trace_id` finds the case built from that trace.
- Run fields (`duration`, `output`, `comments`, `feedback_scores`) are
  refused with the `experiment_ids` call that accepts them. Cost and usage
  are refused on both calls. Every `sort` is refused, since the endpoint has
  no sorting parameter.

### Comparing: `list('dataset_item', experiment_ids=[A, B])`

- One row per case, with each experiment's runs joined on by the backend, so
  a page costs the same at any dataset size. The first id is the baseline.
  The header gives the legend for `E1`, `E2`, ….
- Refused before any fetch: bad or repeated ids, more than
  `MAX_EXPERIMENTS`, `since`/`until`, experiments of different datasets or
  with none, a `dataset_id` other than theirs, a sort field the endpoint
  does not order by, and a run filter with `size` above `REFETCH_ROW_CAP`.
- `_guards` warns about different dataset versions, a running run, and
  different case counts. Columns: `id`, case keys, the most common scores,
  `worst_trace`, and `passed`/`reason` for a test suite. Those two read the
  assertion results that also set an item's `status`: passed/total runs per
  experiment, and the first failed assertion of the worst run.
- Experiments share one cell per score, separated by ` / `. A numeric value
  is the mean of that experiment's runs. With exactly two experiments it
  adds `Δ`, E2 minus E1, and the header says `direction unknown`. Three or
  more get no `Δ`. A categorical score shows labels. A score written by two
  authors shows both values with their source.
- `-` means the experiment did not run the case. `unscored` means it ran and
  recorded nothing for this score. `errored` is inferred from the row: the
  experiment's runs carry no score under any name, including scores not
  shown as columns, while another experiment scored the case
  (`_scoreless`). It does not prove the task raised. The note counts fully
  scored, errored and unscored cases (`_tally`).
- `worst_trace` is the run with the lowest sum of its scores, treating
  higher as better whatever the direction. In an assertion-only suite it is
  the last experiment's failed run (`_worst`).
- One line per experiment gives runs, mean scores, cost and median duration
  under the page's filters (`render_figures`). Labels are counted up to
  `CATEGORY_CALL_CAP` extra calls. A failed stats call keeps the page.
- A filter on `feedback_scores`, `output` or `duration` matches a case when
  any experiment matches. Each matched row is refetched to restore the other
  runs, and a row whose refetch fails is named in the note.
- A sort on a score, cost, usage or duration orders by the mean across runs.
  A sort on `output.*`, `input.*` or `metadata.*` uses the newest run. The
  note says which (`_sort_caveat`).
- `search` matches case data only. `fields=[…]` always keeps `worst_trace`,
  refuses unknown names, and drops the note listing output and case keys.

### Evaluation writes

- `prompt_version.save` nests `template`, `commit`, `tags` and `metadata`
  under `version`. `dataset.create` always sends `type`.
- `dataset_item.upsert` takes `{dataset_name | dataset_id, items: […]}`.
  Flat `input`, `expected_output` and `metadata` fold into `data`, and
  `source` defaults to `sdk`. A key set both flat and under `data` is
  `data_field_conflict`.
- The rest use the generic [writes](../writes/design-doc.md) pipeline. The
  [skills](../skills/design-doc.md) run evaluations; this server does not.

### Evaluation starters

A starter is a goal for a first dataset or test suite, from a fixed list
opik-backend keeps. The backend decides what a project is offered and whether
a starter makes a dataset or a test suite; this server passes that on and
sends the user's choice back. The steps an agent follows are in the
`opik-evaluate` skill, `references/starters.md`.

- `read('project')` carries the offer as `evaluation_starters`
  ([project-overview](../project-overview/design-doc.md)).
- `read('starter', id, project_name=…)` returns the guide the caller picks
  traces with: `pick` and `check` in the backend's words, `max_cases`, and
  `candidates`, recent trace ids with the `signal` that listed each. `next`
  names the cheapest calls that show what the starter is judged on: a trace
  page where a page can (`MAX_TRACES`), with scores where they tell a good
  case; a read each with spans for `right_tools` and `grounded`, a few of each
  signal, and a thread read for `remembers` (`MAX_WHOLE_READS`), by the
  candidate's `thread_id`; a backend from before that field gets one more call to find it. `find_and_fix` reads on to 60
  when its first page is small, as a wrong answer that logged no error is on
  no list of candidates. Where traces are long it reads one per conversation
  instead (`MAX_CONVERSATIONS_READING_ON`). For `remembers`, `next` also names
  the read for turns a long thread returns without their text.
  `trace_url` is one link template for all of them.
- A starter's name works in place of its id. Any other word is refused with the
  ids and names (`_starter_id_named`).
- `dataset_item.upsert` refuses `assertions` (`assertions_unsupported`): the
  backend would store the case without them.
- `write('starter.create', …)` creates the set with its cases and checks in
  one backend call. Every case is written from the code (`input`) or every
  case is a trace the caller picked (`trace_id`); mixing the two is
  `case_source_invalid`, and so is an `expected_output` on a trace case, which
  the backend would drop. The body's `flow` says which: `code` or `traces`. A
  case may carry its own `assertions`, which the backend stores on that case
  of a test suite.
- The create answer does not echo the proposal. It has the set's `id`, `name`
  and `url`; for a test suite `stored_checks`, the assertion sentences the
  backend kept, and `cases_with_own_assertions`; and `run_yourself`, the
  checks the set does not store: every check of a dataset. A test suite takes
  assertions only, and stores them.
- A create sent without an `idempotency_key` gets one made from its content
  (`content_key`), so the same call repeated answers with the set the first
  made. The backend refuses a key it saw with another project, starter or name.
- `write('starter.dismiss', …)` records that the user wants no
  starters offered for the project. The project is sent as a query parameter.
- On an Opik without starters, the guide read and both writes say so and point
  to the SDK path (`has_no_starters`).
- Both writes take `project_id` or `project_name`; a name is resolved to the id
  the backend requires, and an unknown one is refused before any write.

## How it works

```
read('starter') → entities/evaluation_starter.py fetch_guide
write starter.* → writes/operations/starters/ (models.py, hooks in __init__.py)
    prepare_scope (project name → id) → build_* → backend → confirm
list/read → read_list/registry.py → entities/experiment.py
                                   → entities/dataset/__init__.py
  dataset_item, no experiment_ids → items.py (list_items, fetch_item)
  dataset_item + experiment_ids   → compare.py run_compare
      → get_experiment per id, then one gather: rows, feedback
        definitions, stats per experiment, output columns (page 1)
      → compare_guards.py (same dataset, version, status, case count)
      → figures.py (per-experiment lines), compare_notes.py, layout.py render
        (compared_row.py: one case's runs and cells)
write → writes/registry.py → writes/operations/evaluation.py build hooks
```

- To add an experiment column, start at `_CONDITIONAL` and `derive_columns`
  in `src/opik_mcp/read_list/entities/experiment.py`. Dotted names such as
  `duration.p90` resolve through `columns.resolve`.
- For a comparison refusal or fetch, start in
  `src/opik_mcp/read_list/entities/dataset/compare.py`, and in
  `compare_guards.py` for what the experiments must agree on; for a cell,
  `compared_row.py`; for a column, `layout.py`; for a note, `layout.py` or
  `compare_notes.py`.
- The item vocabularies (`COMPARED` for the comparison, `CASES` for the
  dataset's own items) are in `src/opik_mcp/read_list/entities/dataset/vocabulary.py`.
  How filters and sort are checked against them, aliases, the `run_fn` handoff
  and link building are in [tool-surface](../tool-surface/design-doc.md).

## Decisions

- The comparison is a mode of `list('dataset_item')`, so it adds no tool
  ([ADR 0003](../decisions/0003-five-tool-surface.md), #190).
- `Δ` is plain arithmetic. Opik's feedback definitions have no direction
  field, and a name like `hallucination` can be scored either way (#195).
- `errored` is inferred from the row, with no trace query, because the
  compare endpoint returns no error (#195).
- A run filter refetches each row, capped by `REFETCH_ROW_CAP`, because the
  endpoint has no list operator for `id` (#190).
- Filters and sorts the backend accepts and then ignores are refused, or the
  page would look filtered or sorted when it is not (#190, #196).

- A starter's set is created by one backend route, not by `dataset.create`
  plus `dataset_item.upsert`, so the backend picks the type and a failed
  create leaves no half-made set.
- `stored_checks` is read from the backend's answer, not from the request, so
  it says what was stored.
- The two starter description lines on `write` are short on purpose: the
  surface budget in `tests/conformance/test_tool_inventory.py` had no room
  for more, and the flow is in the skill.

### Traps

- An experiment run with no scorers, compared with one that has scorers,
  shows every case as `errored`. The rule cannot tell a raised task from a
  missing judge.
- The caller writes `type="test_suite"`. The backend stores
  `evaluation_suite` (`TEST_SUITE_METHOD`, `DATASET_TYPE_TO_WIRE`).

## Proven by

- Comparison table, refusals, guards, refetch, sort notes and the tally:
  `tests/read_list/test_dataset_compare.py`.
- `Δ` and direction note, labels, two authors, figures and the label-count
  cap: `tests/read_list/test_dataset_compare_figures.py`.
- The comparison over stdio, including constant page cost
  (`test_a_comparison_costs_the_same_on_twenty_and_on_a_hundred_thousand_cases`):
  `tests/hermetic/reads/test_dataset_item.py`; the stub routes it runs on:
  `tests/hermetic/test_stub_backend.py`.
- Experiment columns, notes and ranking caveat:
  `tests/read_list/test_experiments.py`.
- Case listing, filters, refused sorts, one-case read, aliases:
  `tests/read_list/test_dataset_items.py`, `tests/hermetic/reads/test_dataset_item.py`.
- Links: `tests/read_list/test_link_shape.py`, `tests/hermetic/reads/test_experiment.py`,
  `tests/hermetic/reads/test_dataset.py`.
- Evaluation write bodies and their validation errors:
  `tests/writes/test_dispatch.py`, `tests/writes/test_models.py`; over stdio and
  HTTP: `tests/hermetic/writes/test_evaluation.py`.

- Starter writes, their bodies, the trimmed answer, validation codes and
  backend errors: `tests/writes/test_starters.py`; over stdio and HTTP:
  `tests/hermetic/writes/test_starters.py`.
- The guide read and its next step: `tests/read_list/test_evaluation_starter.py`;
  over stdio and HTTP: `tests/hermetic/reads/test_evaluation_starter.py`.
- A test suite's `assertions`: `tests/read_list/test_test_suite_assertions.py`,
  `tests/hermetic/reads/test_dataset.py`.

## Log

- 2026-12-28: a `remembers` candidate is a conversation with its `thread_id`; a starter reads by name; `dataset_item.upsert` refuses `assertions` instead of dropping them; "not now" no longer dismisses starters for the whole project.
- 2026-12-24: `find_and_fix` no longer stops at one page of long traces, which can hold only a few conversations; the `remembers` guide no longer says a thread read shows every turn whole.
- 2026-12-23: the guide's `next` follows the starter and not only the signals, so spans, conversations and scores are in what the caller reads; a page of a suite's cases no longer loads the suite's assertions.
- 2026-12-23: `starter.create` makes its own idempotency key. Agents in separate sessions made up nearly the same UUID, and a key that repeats would answer with the earlier set.
- 2026-12-22: the caller picks a starter's traces itself, with its own key, from a guide the backend keeps. An earlier draft had Opik's assistant build the proposal; that needed Ollie, ran with the workspace owner's key, and left the caller polling. The cost is that the caller reads the traces, so the guide caps how many and names the cheapest calls.
- 2026-12-15: evaluation starters: one write that creates the set with its cases and checks, a dismissal that the same operation undoes; `read('dataset')` shows a test suite's assertions.
- 2026-12-15: a starters write on an Opik without starters (turned off, or from before them) is refused with one sentence that points to the SDK path, told apart from an unknown project by reading the offer and the project.
- 2026-12-15: review follow-ups. A set a starter already has is linked in the project read. A dismissed project's block names no starter, which keeps about nine entries out of every read of that project. The starter ids are a fixed list here, so `schema()` can name them: a starter the backend adds is offered by the project read but refused by the writes until this server ships it. That is accepted; the alternative, a free string, would leave the agent to guess the ids.
- 2026-09-23: experiment rows and dataset reads carry a working UI link (#201).
- 2026-09-21: `direction unknown` marker and `errored` cells, so the table does not mislead (#195).
- 2026-09-21: full experiment record in `list('experiment')`, so no read per row is needed (#192).
- 2026-09-17: experiments compared case by case in `list('dataset_item')` (#190).
- 2026-09-03: `run_experiment` removed; the skills run evaluations (#181).
