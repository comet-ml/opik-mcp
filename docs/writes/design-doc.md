# writes

## Purpose

`write(operation, data)` is the only tool that changes anything in Opik;
`schema(operation)` returns an operation's input. This doc answers what a write
promises, what comes back on success and failure, and where to change or add an operation.

## What it does now

### Inputs

- `operation` is an entity and verb pair such as `thread.close`. An unknown
  name gets the `unknown_operation` error.
- `data` is an object for one write, or an array for a batch where the
  operation allows it (`supports_batch`). `dataset_item.upsert` and
  `experiment_item.create` carry their records inside an envelope object.
- `idempotency_key` is sent as the `Idempotency-Key` header. Without one, an
  operation with a `key_fn` makes its own from the request. If an item's own
  `id` differs, the tool-level key wins and a warning is logged.
- `dry_run` validates and checks scope, then returns the request unsent.
- `WRITE_OPERATIONS` in `src/opik_mcp/writes/registry.py` lists the operations.
  None deletes anything.

### Success

The answer is compact JSON, as are `schema()` answers and the error envelope.

```json
{"ok": true, "operation": "thread.close", "method": "PUT", "path": "/v1/private/traces/threads/close",
 "status": 204, "batch": false, "item_count": 1, "backend_body": "...", "url": "..."}
```

- `item_count` counts the records sent, inside the envelope where there is one.
- `url` is one UI link per call on observability, thread, annotation queue
  and dashboard writes: the row for a single write, the Logs view for a batch,
  the dashboard's page for a dashboard. A project-scoped link needs a known
  project id, so a `project_name` the write does not resolve gives none; a
  workspace dashboard's link needs no project, and a dashboard create resolves
  its `project_name`.
- `warning`, on an annotation queue write, says the backend accepted the write
  but did not keep the annotator view, or that the view could not be confirmed.
- A dry run returns `{"dry_run": true, "would_call": {...}}` with method, path,
  body, item count and a `note` where the preview cannot be exact.

### Failure

`dispatch.run_write` raises every failure as a `WriteError`;
`write_tool.run_write` turns it into a `ToolError` whose text is compact JSON.

```json
{"error": "validation_failed", "operation": "thread.close",
 "message": "data does not fit 'thread.close'; retry write('thread.close', data=…) shaped like example, and schema('thread.close') returns the full schema.",
 "issues": [{"field": "", "message": "thread_project_missing: ...", "code": "thread_project_missing"}],
 "example": {"thread_id": "...", "project_name": "..."}}
```

- `field` is a dotted path, prefixed with the index in a batch (`[3].name`).
  Validation stops at the first failing item.
- `code` is the Pydantic error type, unless a validator message starts with
  `<code>: `, which then becomes the code (`thread_project_missing`).
- `example` is a working payload. The JSON Schema is not inlined; `message`
  names `schema(operation)`, which returns it. A check made before sending,
  such as a thread that is not found, returns the same `validation_failed`
  shape (`refuse` in `wire.py`), but its `message` is the check's own sentence
  and fix rather than the schema-mismatch one, and its issue carries only
  `field` and `code`, so the sentence is said once.

```json
{"error": "backend_error", "operation": "trace.create",
 "message": "Opik rejected the data for 'trace.create' (400); fix it and retry write('trace.create', data=…).",
 "backend_error": {"status": 400}, "backend_message": "project not found"}
```

- `message` is one sentence per status and the call to retry
  (`_backend_sentence`); a 409 says the write conflicts with the record's
  current state and to check its ids and project, since the backend answers
  409 both for an existing id and for a trace updated under the wrong
  project. `backend_error` holds only the status, which
  analytics buckets on; the body, method and path are not carried.
- `backend_message` appears on a 400, 409 or 422 only: the strings under the
  body's `errors` or `message`, cut at `_BACKEND_REASON_CHARS`
  (`backend_reason` in `src/opik_mcp/client/errors/__init__.py`). A non-JSON body or any other status has none.
  A 400 or 422 while a comment resolves its thread carries it too.
- A Diagnostics enable whose 409 follow-up PATCH fails reports the PATCH's
  status, so a 401 keeps the credential hint and a 5xx says retry. A 401
  there also drops the cached OAuth validation (`note_backend_401`), as the
  main write path does.

Each code is a plain exception class in `src/opik_mcp/writes/errors.py`,
whose `args` rebuild it when pickled or copied. Other codes: `unknown_operation` (with
`valid_operations`, `did_you_mean`), `batch_too_large` (over `BATCH_LIMIT`) and
`authorization_denied` (`required_scope`). The OAuth 401 hint is in
[hosted-auth](../hosted-auth/design-doc.md).

### Scopes

Each operation declares a scope, and the dispatcher compares it with the
scopes it is given. The `write` tool in `src/opik_mcp/server/tools/write.py` gives none, so
the default `ALL_WRITE_SCOPES` applies and every call passes today.

## How it works

```
server.write                  src/opik_mcp/server/tools/write.py
  -> write_tool.run_write     src/opik_mcp/writes/write_tool.py  (WriteError -> ToolError)
  -> dispatch.run_write       src/opik_mcp/writes/dispatch.py
     lookup, validate, authorize, prepare, build, send, retry, finalize, decorate, confirm, facts
  -> OpikClient.write_json    src/opik_mcp/client/base.py
```

- prepare: live calls only; a hook resolves an id the caller did not pass, or
  returns any object of the operation's own, so an operation can carry what it
  read before the write to build and decorate. The dispatcher passes the value
  unopened (`BuildContext.prepared`); `prepared_id` reads it as an id and
  raises on anything else.
- retry: after the send, a hook may reread the answer and send a follow-up
  (a Diagnostics enable that gets 409 switches the existing job on).
- finalize: a non-2xx status becomes `backend_error`, a 2xx the success result.
- decorate: after a 2xx, a hook adds what the operation knows, such as a link.
  An error it raises is logged and dropped, since the write already happened
  and a failed answer would invite a repeat.
- confirm: after a 2xx, a hook adds what only the response or a read-back
  shows: the id in `Location` of a record created without one, or a `warning`
  when the backend did not keep what was sent. A backend that ignores unknown
  fields answers 2xx for a write it partly dropped (an annotator view on an
  Opik without custom views). It does not run on a dry run, and an error it
  raises is logged and dropped, since the write already happened.
- facts: after a 2xx, a hook returns analytics properties of what the write
  did, which the `write` tool adds to its `tool_called` event through
  `write_facts`. Allowlisted values, buckets and booleans only
  ([analytics](../analytics/design-doc.md)). Empty after a dry run, a failed
  write and an operation without the hook; an error it raises is dropped.

- To change an operation's endpoint, method, scope or batch support, start at
  `src/opik_mcp/writes/registry.py`. Each operation's model and example sit
  beside its builder in `src/opik_mcp/writes/operations/`, and the registry
  entry points at both. The thread lifecycle models are in `observability.py`
  instead of `threads.py`: mypy reads a Pydantic model as explicit `Any`, and
  `threads.py` is outside the `Any` baseline. The annotation queue and dashboard models have
  their own modules, `annotation_queue/models.py` and `dashboard/models.py`,
  on the baseline; the
  `explicit_any_findings` count skips a Pydantic model's class line, so such a
  module adds nothing to it. `src/opik_mcp/writes/models.py`
  keeps only the shared mixins, field types and example helpers.
- To change what one operation sends or resolves, start at its hook in
  `src/opik_mcp/writes/operations/`. Hook types are in
  `src/opik_mcp/writes/wire.py`. Without a `build_fn` the request is the
  endpoint plus `items[0]`.
- Which write gets which link is decided by `decorate_with_page` and
  `_LOGS_VIEW` in `src/opik_mcp/writes/operations/observability.py`; the URLs
  are built by `trace_page_url` and `thread_page_url` in the trace and thread
  entities, over `src/opik_mcp/read_list/ui_links.py`
  ([tool-surface](../tool-surface/design-doc.md)).

Evaluation hooks: [experiment-flows](../experiment-flows/design-doc.md).
Diagnostics hooks: [diagnostics](../diagnostics/design-doc.md). `write_json`:
[runtime](../runtime/design-doc.md). Error kinds:
[analytics](../analytics/design-doc.md). Every write against a real Opik:
[live-e2e](../live-e2e/design-doc.md).

### Adding an operation

Add a model and an example in its `writes/operations/` module, and a
registry entry that names both; the enum,
description and `schema` follow. Also:

- Regenerate the `write` input snapshot with `UPDATE_SNAPSHOTS=1`
  (`tests/conformance/test_schema_snapshots.py`) and say why in the PR.
- The longer description counts against `SURFACE_BUDGET_BYTES` in
  `tests/conformance/test_tool_inventory.py`.
- A new observability or thread operation needs `decorate_fn` set and its name
  in the `decorate_with_page` branches and `_LOGS_VIEW`, or it gets no link or
  only the bare Logs page. No test catches a missing entry.

## Decisions

- One `write` tool over a registry replaced the per-verb tools, so a new
  operation is a registry entry ([ADR 0003](../decisions/0003-five-tool-surface.md), #99).
  Its logic lives in hooks, so the dispatcher stays generic
  ([ADR 0004](../decisions/0004-entity-logic-in-its-namespace.md), #186).
- `operation` is advertised as an enum but typed `str`, so a wrong name reaches
  the dispatcher and gets the valid names back (#99).
- A validation error carries the issues and a working example, and names
  `schema(operation)` for the schema. Inlining the schema made a failed write
  cost up to 3,219 characters (OPIK-8496; it was inlined from #99).
- A backend error carries no body, method or path, since the body is
  untrusted text. The capped `backend_message` on a 400, 409 or 422 is the
  exception, in its own field so it is never read as ours (OPIK-8496).
- A link never costs a backend call after the write. A failed lookup would make
  a successful write look failed (#201).
- Thread writes take the `thread_id` string plus a project, and the comment
  hook resolves the model UUID, so callers use one identifier (#152).
- A list of scores names its project. The backend's batch score routes group by
  `project_name` alone: a score without one, or with only a `project_id`, goes to
  Default Project and the answer is still 204. So `score.create` refuses a list
  of several scores where an item has no project (`batch_project_missing`), and
  looks a `project_id` up to send its name, refusing one that disagrees with the
  `project_name` beside it (`project_xor`). A name is looked up too, and an
  unknown one is refused (`project_not_found`): the batch route creates a project
  for it and answers 204. A real project that is not the record's is not caught,
  since that would take a read per score: the answer is ok and the score does not
  show on its record. A list of one trace or span score goes to the single route
  and its project fields are dropped, as for a single object: that route finds
  the project from the record. A list of one `suite_assertion` still takes the
  batch route, the only one that stores it as an assertion result.

### Traps

- `experiment_item.create` has `supports_batch=True` and no `build_fn`, so for a
  top-level array of envelopes the default builder sends only `items[0]` and
  drops the rest without an error. Known bug, not fixed here.
- `BatchPartialFailureError` is defined but never raised; each batch is one
  request. Its error kind is `validation`, with no HTTP status.
- A `trace.update` batch goes out as a POST to the batch route, overriding
  the registry's PATCH (`test_trace_update_batch_coerces_patch_to_post`).
- Unverified: a live thread comment's link may carry the thread's model UUID,
  because `resolve_comment_thread_id` replaces `target_id` before the link is
  built. `test_commenting_on_a_thread_links_to_that_thread` skips that step.

## Proven by

- The request each operation sends, scope refusal, dry run, idempotency and
  backend errors: `tests/writes/test_dispatch.py`; the envelope shapes,
  `test_a_validation_failure_points_at_schema_instead_of_inlining_it`,
  `test_a_backend_rejection_is_one_sentence_and_the_retry_call`,
  `test_a_failed_follow_up_after_409_reports_its_own_status`,
  `test_a_409_write_says_it_conflicts_and_quotes_why`,
  `test_a_401_on_the_follow_up_drops_the_cached_oauth_validation`,
  `test_a_thread_resolve_400_carries_the_backends_reason`,
  `test_a_thread_with_no_model_id_names_the_retry`,
  `test_a_write_backend_message_is_one_line_without_double_quotes`,
  `test_a_write_backend_message_is_capped`, `test_a_500_write_has_no_backend_message`. Models and their issue
  codes: `tests/writes/test_models.py`, `tests/writes/test_data_rules.py`.
- Registry, enum, models and description agree: `tests/writes/test_registry.py`,
  and over a real MCP session `tests/conformance/test_write_tool_surface.py`.
- The dispatcher names no operation: `tests/writes/test_dispatch_stays_generic.py`.
- A score list keeps its project: `tests/writes/test_dispatch.py`
  (`test_a_score_batch_sends_a_project_id_as_the_projects_name` and the tests
  around it), and read back from a real Opik,
  `test_a_batch_of_scores_lands_on_its_traces_spans_and_threads` in
  `tests/live/test_writes.py`.
- Links: `tests/writes/test_write_links.py`. OAuth 401 hint: `tests/writes/test_backend_error_oauth_hint.py`.
- A retry built from an error's example succeeds: `tests/writes/test_recovery_envelope.py`.
- Every operation's request, link and refusal over stdio and HTTP, one file per
  module of `writes/operations/`: `tests/hermetic/writes/`; the case tables share
  `tests/hermetic/writes/surface.py`. A backend failure and rejection:
  `tests/hermetic/writes/test_dispatch.py`
  (`test_a_backend_rejection_quotes_only_its_error_strings`).
- An unknown `schema` key: `tests/writes/test_schema_tool.py`.
- A write's facts are set after an accepted write, empty after a dry run, a
  refusal and a backend error, and a failing `facts_fn` keeps an accepted
  write accepted: `tests/writes/test_dashboard_facts.py`.
- `schema()` and `write()` answer without indentation:
  `tests/conformance/test_no_duplicate_payload.py`
  (`test_a_json_answer_is_sent_without_indentation`). A failing decoration keeps
  an accepted write accepted: `tests/writes/test_dispatch.py`
  (`test_an_accepted_write_is_answered_as_accepted_when_its_decoration_fails`).

## Log

- 2026-12-29: a list of scores keeps its project; it used to land in Default Project with an ok answer (OPIK-10142).
- 2026-12-18: a `facts` stage lets an operation report analytics properties of an accepted write (OPIK-9266).
- 2026-12-17: `schema()` and `write()` answer as compact JSON, and a failing `decorate_fn` no longer turns an accepted write into an error (OPIK-9266).
- 2026-12-17: `prepare_fn` may return any object, passed unopened to the later hooks, so an operation can carry what it read before the write; `dashboard.create` and `.update` use it (OPIK-9266).
- 2026-10-23: `annotation_queue.create` and `.update`; a `confirm` stage reads a write back after the send (OPIK-8951).
- 2026-09-25: error envelopes shrink to a sentence and the retry call; the schema is behind `schema(op)`, `backend_error` is `{status}`, and a 400/409/422 adds a capped `backend_message` (OPIK-8496).
- 2026-09-25: operation models and examples moved from `models.py` into `writes/operations/`; write errors became plain classes (OPIK-8496).
- 2026-09-23: observability and thread writes return a UI link, so the caller knows where to look (#201).
- 2026-09-22: `item_count` counts records inside an envelope; a large upsert had reported 1 (#199).
- 2026-09-17: `test_suite.*` writes became `dataset.create` and `dataset_item.upsert`; a suite is a dataset (#190).
- 2026-09-10: operation logic moved into registry hooks; Diagnostics operations added (#186).
- 2026-05-18: one `write` tool and `schema` replaced the score and comment tools (#99).
