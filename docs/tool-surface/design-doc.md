# tool-surface

## Purpose

The tool surface is what every host session loads from this server: the
`read`, `list` and `schema` tools, the `initialize` instructions, and the wire
contract the conformance suite pins. `write` is in
[writes](../writes/design-doc.md) and `read_skill` in
[skills](../skills/design-doc.md). This doc answers what a host receives, what
a read or a list promises, what is refused, and which test holds each promise.

## What it does now

### The advertised surface

- Exactly `read`, `list`, `write`, `schema` and `read_skill`, each with a
  title and all four hints. The title is also in the annotations, where the
  Connectors Directory reads it. Only `write` is destructive (`reads`,
  `writes` in `src/opik_mcp/server/tools/hints.py`).
- `structured_output=False` everywhere: one text copy per answer.
- The surface and the instructions have byte ceilings (`SURFACE_BUDGET_BYTES`,
  `INSTRUCTIONS_BUDGET_BYTES` in `tests/conformance/test_tool_inventory.py`),
  with each raise recorded beside them. Input schemas are frozen in
  `tests/conformance/snapshots/` and change only with `UPDATE_SNAPSHOTS=1`.
- Claude Code cuts a description or the instructions at `DESCRIPTION_LIMIT`
  without warning. Tools over it today are strict expected failures in
  `OVER_THE_LIMIT` (`tests/conformance/test_tool_annotations.py`).

- An AI Spend workspace adds entity types, one sentence per tool description
  and one instructions paragraph; nothing is hidden and the default surface is
  unchanged ([cost-intelligence](../cost-intelligence/design-doc.md)).

### initialize

`initialize` returns the name `opik-mcp` and the text of `render_instructions`
(`src/opik_mcp/instructions.py`): workspace and UI address, the default
project if set, tool selection, the link rule, and today's UTC date.

- Workspace precedence: inbound `Comet-Workspace` header, then the name
  introspected from an OAuth bearer, then the configured workspace, then
  `"default"` (`current_workspace` in `src/opik_mcp/read_list/ui_links.py`).
- Without a UI address it says "(Opik URL not configured)", which no test checks.
- The default project (`opik_default_project_name`) reaches the agent only
  here, as a name. Tools keep no state and never fall back to it, so the
  agent passes `project_name` on every call.
- On stdio the text is rendered once at import, so its date is the day the
  process started. The HTTP app calls `install_session_instructions`, which
  renders it per session to name that session's OAuth workspace, and keeps
  the boot text if a render fails.

### read

`read(entity_type, id, project_id?, project_name?, since?, until?, fields?)`:

```
[read: trace <id> | 1,234 tok | open as a link named 'my-trace']
{"trace": {...}, "spans": [...], "spansTruncated": false, "spanBodies": "...", "url": "..."}
```

- The header gives an estimated token count (`size_header`, `_CHARS_PER_TOKEN`
  in `src/opik_mcp/read_list/size.py`) and, when there is a `url`, the link
  text to use.
- `id` takes a UUID, a name (project, experiment, prompt, dataset), an
  `opik://` URI or a pasted Opik link: each entity declares its `uri_patterns`,
  and `parse` in `src/opik_mcp/read_list/uri.py` tries them by `uri_precedence`. A
  URI or link overrides `entity_type`, and a project-scoped one the project.
  A name that matches exactly wins, by case first, then ignoring it
  (`named_exactly`, on one page of `NAME_LOOKUP_SIZE`; dashboards have their
  own rule). Several matches
  otherwise are refused with the candidates. No match falls through
  to a 404.
- Refused with the call that works: an unknown or list-only type, thread or
  agent_insights_issue without a project, and a window on an entity without
  `read_window`. The order is in `run_read`
  (`src/opik_mcp/read_list/read_tool.py`).
- The record asked for is never cut. Composite reads slim their children and
  count every cut, with the call that returns the rest:
  - `trace`: spans cut by the backend's `truncate=true`, bodies dropped past
    `SPANS_INLINE_CHARS` (the first span keeps its body), `spanBodies`, and
    `moreSpans` past `SPANS_INLINE_LIMIT`.
  - `thread`: one message per trace, sorted by `start_time`, same body budget,
    and `messagesError` when the traces call fails.
  - `prompt`: versions up to `VERSIONS_INLINE_LIMIT`, then `moreVersions`.
  - Others: [project-overview](../project-overview/design-doc.md), [experiment-flows](../experiment-flows/design-doc.md), [diagnostics](../diagnostics/design-doc.md).
- `fields=[…]` returns only the named dotted paths, uncut, and always keeps
  the id. It is marked `| projected` in the header and on the line under it.
  An unknown path is refused with the valid ones. A path the entity's schema
  declares and the record leaves out comes back `null`, and the marker says
  `not set: …` (see [Record shapes](#record-shapes)). A dotted path into a
  score list returns that entry whole (`trace.feedback_scores.helpfulness`).
  On `trace`, a `fields` list that names no span key (`spans`, `moreSpans`,
  `spanBodies`, `spansTruncated`, `spansError`) skips the spans call, and the
  marker lists `spans` as omitted
  (`test_a_trace_read_whose_fields_name_no_span_skips_the_spans_call`). The
  same holds for `thread` and its messages
  (`test_a_thread_read_whose_fields_name_no_message_skips_the_turns_call`) and
  `prompt` and its versions
  (`test_a_prompt_read_whose_fields_name_no_version_skips_the_versions_call`).
- A backend failure is one sentence: what was asked and what to change
  (`raise_for_status` in `src/opik_mcp/client/errors/__init__.py`). A missing record
  adds the `list('<type>', …)` call for a listable type
  (`_format_client_error`). A 400 or 422 ends with `Backend said: "…"`: the
  strings under the body's `errors` or `message`, on one line, cut at
  `_BACKEND_REASON_CHARS` (`backend_reason`). No other part of the body, and
  no REST path, reaches a refusal.

### list

```
[list: trace | 1,234 tok | filters: error_info is_not_empty AND source = "sdk" | sort: duration desc | since: 1h (2026-09-24T10:03Z)]
```

- Every list answer's first line states its size, the same estimate a read
  gives (`list_size_header` in `src/opik_mcp/read_list/size.py`). A runner's
  answer gets it put into the `[list: …]` line it wrote (`with_list_size`).
- The header then echoes filters, sort, since, until, search and fields, in that order.
- `filters` is OQL, the grammar of the SDK's `search_traces(filter_string=…)`,
  parsed by `src/opik_mcp/read_list/oql_parser.py` and checked in
  `src/opik_mcp/read_list/oql.py` against the entity's `Vocabulary`
  (`src/opik_mcp/read_list/handler.py`) and the backend's tables in
  `src/opik_mcp/read_list/oql_fields.py`. All problems in a string come
  back in one `OQLError`; an unknown field gets the closest name and the valid
  ones (`test_unknown_field_suggests_the_closest_name_and_lists_the_fields`).
  An emptiness check or a blank value on a whole body (`input`, `output`) is
  refused with the per-key filter that works, `output_json.<key>`. The backend
  reads a key holding an object or array as empty, so the refusal says so and
  gives the bracket form for a value inside an array, `"<key>[0].<leaf>"`
  (`test_a_whole_body_emptiness_refusal_points_at_a_per_key_filter_that_compiles`).
  Checked clauses go JSON-encoded in the `filters` query parameter, except
  the vocabulary's `param_fields`, which become parameters of their own.
  `schema("list.<entity>")` lists fields, operators and sortable names.
- `sort` is one field, `asc` or `desc`. `since`/`until` take `30m`, `1h`,
  `7d`, `2w` or an ISO-8601 instant with a zone. Only trace, span and thread
  take a window or `search`; other types refuse both and name what works.
- trace, span and thread need `project_id` or `project_name`. A misspelled
  name gets the closest project name back: on a 404 the projects endpoint is
  asked whether the name exists (`_refuse_unknown_project`).
- An explicit `project_id` that is not a UUID is refused before any call,
  naming `project_name` instead (`refuse_non_uuid_project_id`): the backend
  answers such an id with 404, which reads as "not found". On `read` this
  applies only to the types that need a project; the others ignore `project_id`.
- An entity with its own runner (`project_metric`, the dataset comparison) takes the call from `run_list`.
- Columns are id, name, `list_extra_fields`, then the sort and filter fields.
  Cells past `_TRUNCATE_AT` are cut and counted; `url` cells never are.
  `fields=[…]` picks the columns and lifts the cut. A declared column that no
  row fills is an empty column, named `not set` in the marker.
- No default column is a trace body: `list('thread')` leaves out
  `first_message`, and `fields=["first_message"]` still returns it.
- The order of checks and calls is in `run_list` (`src/opik_mcp/read_list/list_tool.py`);
  the argument checks are in `resolve_list_args` (`src/opik_mcp/read_list/list_args.py`).

An empty page with a zero total carries at most one hint, picked by
`empty_message` (`src/opik_mcp/read_list/list_empty_page.py`) in this order: the entity's `page_note_fn` note
(Diagnostics); with `since`, the project's last trace when it is before the
window; under the `sdk` default, the rows other sources hold; with `name`, the
rows without it; with `filters`, the rows without them. A failed probe is
skipped.

A read carries a `url`, a `url_absent` sentence when the record has no page,
or nothing when the UI base or workspace is unknown. A trace, span or thread
page carries one `url_template` filled from each row: the entity's
`row_link_template` hook, turned into a page note by `page_note_of` in
`src/opik_mcp/read_list/decorations.py`. An entity with no page of its own
declares a `view_page`, and a case or prompt version a `parent_page`.

## How it works

```
server/tools/ read / list (FastMCP tool, instrument_tool wrapper)
  -> read_list/read_tool.py run_read  |  read_list/list_tool.py run_list
  -> read_list/registry.py ENTITY_REGISTRY[entity_type]  (an EntityHandler)
  -> read_list/entities/<entity>.py  fetch_fn / list_fn / run_fn / link_fn / page_note_fn
  -> client/  -> Opik REST API
```

`schema("list.*")` goes `writes/schema_tool.py run_schema` → `read_list/reference.py list_reference`.

Where to start:

- A trace filter or sort field: add it to `filter_fields` and `sort_fields`
  of the `Vocabulary` in `src/opik_mcp/read_list/entities/trace.py`, mirroring
  opik-backend's `TraceField` enum and `TraceSortingFactory` (span and thread
  have their own). A field the backend takes as a query parameter also goes in
  `param_fields`. The registry indexes vocabularies by name (`VOCABULARIES`),
  and the `schema` reference follows by itself.
- An entity: a `HANDLER` (`EntityHandler` in `src/opik_mcp/read_list/handler.py`)
  in `read_list/entities/`, registered in `src/opik_mcp/read_list/registry.py`.
- A column: `src/opik_mcp/read_list/list_table.py`. An empty-page hint:
  `src/opik_mcp/read_list/list_empty_page.py`. An argument check:
  `src/opik_mcp/read_list/list_args.py`.

### Record shapes

The backend serialises with `NON_NULL`, so a record's JSON leaves out every
null field. A page of root spans has no `parent_span_id` key. The records alone
cannot tell an empty field from an unknown one.

- `src/opik_mcp/read_list/record_shapes.json` holds the fields of each schema
  an entity names, read from opik's OpenAPI spec: fixed fields, the sub-fields
  of a fixed object (`error_info.message`), open containers whose keys the
  user chose (`metadata`, `usage`), and score lists addressed by name
  (`feedback_scores`). Its `source` names the opik commit.
- An entity names its schemas on its `EntityHandler`: `list_record_schema`,
  `read_record_schema` with `read_record_key` when a read answer holds the
  record under a key (`trace` in `{trace, spans}`), and
  `list_derived_fields` for the columns `list_row_fn` adds, and
  `list_unsent_fields` for schema fields a list endpoint never sends (a span
  list has no `project_name`), which stay refused. A derived column
  replaces the schema's value of that name, so its sub-paths are not declared.
  `agent_insights_issue` names no read schema: its read moves `details` out
  of the `issue` block.
- `fields=` takes a path the rows carry, the schema declares, or the entity
  derives. A key one level under an open container that no record holds is
  `not set`, unless it is a near miss of a key the records hold; then it is
  refused with that key (`feedback_scores.gevl`). A deeper path must resolve.
- A dotted path goes into a list by entry name only for a declared score list;
  `spans.llm` is refused, since several spans can share a name.
- A key may hold dots (`gen_ai.request.model` from OpenTelemetry), so a read
  matches the dotted path against the record's keys at every level. When the
  path names two keys (`{"a.b": 1, "a": {"b": 2}}`), the read refuses it with
  each key in the Opik UI's quoted form, `metadata.["a.b"]` and
  `metadata.["a"]["b"]`, which `fields=` also takes. A list reads one level, so `metadata.<key>` already takes the key whole.
- `make record-shapes` regenerates the file (`scripts/generate_record_shapes.py`)
  and writes it only when a field changed.
  `.github/workflows/record-shapes.yaml` runs it on weekdays against opik
  `main` and opens or updates one PR with the field changes.

Root modules stay generic ([ADR 0004](../decisions/0004-entity-logic-in-its-namespace.md));
`entity_names_at_root` in `tests/repo/ratchets.json` is empty and stays so: a root table
for one entity is a missing hook on `EntityHandler`. One such hook is
`search_takes_project`: a handler that sets it gets the caller's `project_id` /
`project_name` in `search_by_name_fn`, so a name is looked up in the project
named (a dashboard's), and the read refuses a non-UUID `project_id` first
(`tests/read_list/test_name_search_scope.py`). A candidate a name search
returns may carry `fetch_args` (`FETCH_ARGS` in `handler.py`), keyword
arguments the read passes to the entity's fetch after a single match, so a
search that already has the record need not ask for it again; the candidates
refusal never prints them.

`decorations.block` runs an optional part of a read under a deadline. A
failure or timeout becomes `{"error": "Could not load …"}` and the read still
returns. Its main user is project-overview.

Boundaries:

- `client_for_call` and the longer `search` timeout:
  [runtime](../runtime/design-doc.md).
- Credentials and OAuth workspace resolution:
  [hosted-auth](../hosted-auth/design-doc.md).
- `instrument_tool` and the `_*_props` functions:
  [analytics](../analytics/design-doc.md). It buckets failures by the
  `EntityArgValidationError` subclass, so every argument error raises one.
- `project_scope.py`: [diagnostics](../diagnostics/design-doc.md).

## Decisions

- Every token on the surface and in an answer has to pay for itself, so both
  have ceilings and every read states its size
  ([ADR 0001](../decisions/0001-context-budget-first.md)).
- The record comes back whole and only children are slimmed. The one
  exception is a field an entity states by size through `read_view_fn` (an
  annotation queue's view html), which `fields` returns whole. Compression
  tiers were removed because they cut answers the caller could not get back.
  `fields=[…]` filters and always declares itself (#187, #197,
  [ADR 0002](../decisions/0002-layered-reads-no-silent-cuts.md)).
- One OQL grammar, the SDK's, with tables from the backend so a string that
  validates here does not return 400 (#185).
- trace, span and thread lists add `source = "sdk"`, like the Logs page, so
  evaluator, playground and experiment traffic does not crowd out the
  application. A filter on a parent id (`PARENT_ID_FIELDS`) turns it off:
  experiment traces never have source `sdk`, so the default hid a whole
  drill-in. The metric runner follows the same rule.
- `search` on a type without it is refused. It used to return an unfiltered
  page that an agent read as the result (`_search_refusal`).
- One copy of each answer, because `structuredContent` doubled every string
  on the wire. Links are never guessed (#201).
- A refusal carries no backend body and no REST path: the body is untrusted
  text and the path is not a name the caller can use. The one exception is
  the capped `errors`/`message` strings of a 400 or 422, labelled as the
  backend's, because a validation reason is what makes the retry right
  (OPIK-8496).
- A thread's `first_message` left the default columns because a table never
  echoes a trace body; rows stay distinct by id, status, size and time
  (OPIK-8496).
- Not built: a result cap through `_meta["anthropic/maxResultSizeChars"]`
  (open in ADR 0002).

### Traps

- The frozen schemas hold argument descriptions but not the `read` and `list`
  docstrings. Only the byte budget and the description limit check those.
- A trace with no `project_id`, or whose span call fails, comes back with
  empty `spans` and no notice.
- `from_time`/`to_time` are UUIDv7 bounds on the record id, so a list window
  filters on creation time. An exact `start_time` bound goes in OQL.
- The backend ignores an unknown sort field without an error, so sorts are
  checked locally. On a large workspace it can drop sorting and return an
  empty `sortable_by`; the header then calls the page unsorted.
- The last-trace hint reads one page of projects (`project_rows` in
  `src/opik_mcp/read_list/project_scope.py`). With only a `project_id`, a
  project outside that page gets the bare "No traces found."
- Under an OAuth bearer with no resolved workspace, `link_workspace` returns
  `None` and project-scoped links are left out, because the configured
  workspace would point into the wrong one.
- `opik.yaml` on opik `main` changes only when its own nightly PR merges, so
  Cloud can send a field before `record_shapes.json` has it. A key the rows
  carry is taken anyway; the live suite flags the gap
  (`tests/live/test_record_shapes.py`).
- An older self-hosted backend may lack a field the spec declares. It comes
  back `not set`, which is true for that backend.
- A score asked for by a name close to one the records hold is refused
  (`accuracy_v2` on a page holding only `accuracy_v1`), even when it is a real
  score with no value there.
- The record-shapes PR is opened with a comet-public-ci App token, so its CI starts.
- The UI serves retired link shapes through a shim that fills in the
  reader's last project, so an old-shape link opens the wrong project. Every
  link goes through `project_page_url`, which accepts only `ProjectArea`.

## Proven by

- Tool set, hints, budgets, description limit, no entity resources: `tests/conformance/`,
  `test_no_entity_resources_advertised`.
- Instructions: `tests/server/test_instructions.py`; per session,
  `test_initialize_names_oauth_workspace`; agreeing with `tools/list`,
  `tests/hermetic/test_stdio_session.py`.
- Reads and slimming: `tests/read_list/test_read_tool.py`; the uncut
  record, `test_a_huge_record_comes_back_whole`.
- Lists, the `sdk` default and empty-page hints:
  `tests/read_list/test_list_tool.py`, `tests/read_list/test_list_filters.py`;
  the size on every page, `test_a_page_states_its_size_on_the_first_line`,
  `test_a_series_states_its_size_on_the_first_line`; no thread body,
  `test_a_thread_page_does_not_echo_the_first_message_body`.
- Refusals: `test_a_refused_read_carries_neither_the_backend_body_nor_the_rest_path`
  and the backend-reason cases in `tests/client/test_read.py`
  (`test_a_400_quotes_the_backends_error_strings_after_the_fix`,
  `test_the_quoted_backend_text_is_capped`,
  `test_the_quoted_backend_text_is_one_line_without_double_quotes`,
  `test_only_a_400_or_422_quotes_the_backend`).
- OQL, its reference and `fields`: `tests/read_list/test_oql.py`,
  `tests/read_list/test_list_schema.py`, `tests/read_list/test_fields.py`.
- Record shapes: `tests/read_list/test_fields_declared.py`
  (`test_a_page_of_root_spans_takes_parent_span_id_and_says_no_row_sets_it`,
  `test_a_misspelt_score_is_refused_with_the_score_the_records_hold`,
  `test_a_key_that_holds_dots_under_a_nested_object_is_found`,
  `test_a_path_naming_a_flat_and_a_nested_key_is_refused_with_both_quoted`,
  `test_each_option_the_refusal_names_reads_one_key`),
  `tests/read_list/test_record_shapes.py`
  (`test_every_entity_that_lists_backend_rows_names_its_schema`), and against a
  real backend `tests/live/test_record_shapes.py`
  (`test_a_list_never_reports_unset_a_field_the_read_fills`).
- Links: `tests/read_list/test_link_shape.py`, `tests/read_list/test_ui_links.py`,
  and each entity's file in `tests/hermetic/reads/`, which also checks the size
  header and that a refusal carries no backend body or REST path
  (`tests/hermetic/reads/answers.py`).
- Namespaces and description claims: `tests/read_list/test_modular.py`,
  `tests/hermetic/test_description_claims.py`.

## Log

- 2026-12-28: an exact name wins over longer names that contain it, for projects, datasets, experiments, prompts and annotation queues (OPIK-9738).
- 2026-12-28: a cell of a named list whose entries have no `value`, such as a case's `evaluators`, shows the entry (OPIK-9738).
- 2026-12-22: `starter` joins the `read` enum, `starter.create` and `starter.dismiss` the `write` and `schema` enums. To fit, the `write` description no longer repeats the payload shape its `data` argument states (OPIK-9738).
- 2026-12-17: `search_takes_project` passes the caller's project to an entity's name search, and a candidate may carry `fetch_args` for the fetch, so a dashboard name is found inside a project and read from its search row without a root table (OPIK-9266).
- 2026-12-10: a projected trace read whose fields name no span no longer calls the spans endpoint; instructions and skills send many-trace questions to `list` (OPIK-9681).
- 2026-12-11: projected thread and prompt reads skip the messages and versions calls the same way (OPIK-9681).
- 2026-11-23: `fields=` takes the fields of each entity's schema from opik's OpenAPI spec, so a field the backend left out is `not set` instead of refused; a daily workflow keeps the spec copy current (OPIK-8948).
- 2026-11-06: each tool's title is repeated in its annotations, for the Connectors Directory listing; +158 bytes (#272).
- 2026-10-23: `read_view_fn` lets an entity state a long field of its own by size on a read without `fields`; "covered by Phase 1" left the instructions (OPIK-8951).
- 2026-09-25: list answers state their size; `first_message` left `list('thread')`; refusals lost the backend body and path, keeping a capped reason on 400/422 (OPIK-8496).
- 2026-09-25: `read_skill` names skills only; each `SKILL.md` footer lists its references (OPIK-8496).
- 2026-09-24: description-limit check; titles and hints counted in the surface budget (#202).
- 2026-09-23: a UI link on every answer; the duplicate `structuredContent` copy removed (#201).
- 2026-09-22: inline budget on children's bodies, stated in the answer (#199).
- 2026-09-21: `fields=[…]` on `read` and `list`, so the caller names what comes back (#197).
- 2026-09-11: compression tiers removed, since they cut answers the caller could not get back (#187).
- 2026-09-08: `filters`, `sort`, `since`/`until` and `search` on `list`, so one call answers most questions (#185).
- 2026-09-01: `read_skill` added; the instructions stopped describing an unadvertised tool (#175).
- 2026-06-25: instructions rendered per session, to name the OAuth workspace (#151).
