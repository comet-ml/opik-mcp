# annotation-queues

## Purpose

This feature lets an agent work with a project's annotation queues and the
custom annotator view a queue can carry: list and read queues, create one,
change one, and set, replace or remove its view. It answers what a read of a
queue returns when its view is large, how a view is cleared, and what happens
on an Opik that predates custom views.

## What it does now

### Listing and reading

`list('annotation_queue', project_id=… | project_name=…)` returns one page of
the project's queues. Project scope is required, as on the queue pages of the
Opik UI.

- The backend's list endpoint has no project parameter, so the project travels
  as a `project_id =` clause added to the caller's `filters`.
- `filters` and `sort` take the backend's queue fields: name, description,
  instructions, `scope` (`trace` or `thread`), `feedback_definition_names`,
  created and updated time and user. `name` is a substring match.
- List rows never carry the view; the backend selects it only by id.

`read('annotation_queue', id_or_name)` returns the queue with a link to its
page under the project, and `annotator_url`, the page annotators work it on
(`/{workspace}/sme?queueId={id}`).

- A plain read does not inline `annotator_view.html`. `annotator_view` carries
  `summary`, `kit_version` and `html_chars`, and `annotatorViewHtml` states
  the size and the call that returns it:
  `read('annotation_queue', '<id>', fields=['annotator_view.html'])`.
- A queue with no view, never set or cleared, reads `annotator_view: null` and
  says so in `annotatorViewHtml`; `fields=['annotator_view.html']` answers
  `null` for it.
- `fields=[…]` sees the whole record, html included.

`list('trace' | 'thread', filters='annotation_queue_ids contains "<id>"')`
lists a queue's items. That filter names a parent, so the `source = "sdk"`
default is not added: a queue also holds playground and experiment traces.

### Writing

- `annotation_queue.create`: `name`, `scope`, project (`project_id` or
  `project_name`), optional `id`, instructions, feedback definitions,
  annotators per item, lock timeout, `annotator_view` and `automation`.
- `automation` is `{filter_groups, max_items_in_queue}`: one to five OQL
  strings in the language and fields of `list(<scope>, filters=…)`, for the
  queue's trace or thread scope. An item matching any one group is added as it
  is logged or scored (`feedback_scores.helpfulness < 0.5` routes low scores
  in), until the queue holds `max_items_in_queue`. A filter mistake is refused
  before the queue is created. Routing by filter groups needs Opik 2.4.0 or
  later.
- `annotation_queue.update`: `id` plus any of the editable fields. Only the
  fields passed change. `clear_annotator_view: true` removes the view.
  `automation` replaces the routing rules and turns routing on;
  `enable_automation: true` turns routing on with the stored rules;
  `disable_automation: true` stops routing and keeps the rules. There is no way
  to delete them. Passing more than one is refused (`automation_conflict`).
  `clear_max_items_in_queue: true` removes the item ceiling, together with one
  of those three. The groups are checked against the queue's own scope before
  the write; a dry run, which reads nothing, says they will be.
- `annotator_view` is `{html, kit_version, summary}`: html up to 200,000
  characters, `kit_version` 1 (the default). The limits are checked before
  anything is sent.
- `summary` is required with html: one line, at most 1,000 characters,
  starting "Annotators see…". The queue form in Opik shows it as written, and
  an update replaces the whole view, so html sent alone would erase it.
- The answer links the queue's page and its `annotator_url`. A create without
  an `id` answers with the `id` the backend chose, read from the response's
  `Location`.
- A name several projects share lists each queue with its project.
- A write that carried html or an automation reads the queue back. When
  either is not there, the answer is still `ok` and adds a `warning` that this
  Opik did not store it. When the read-back fails, the `warning` says it could
  not be confirmed.

There is no delete, for queues or their items, and no way to add items by hand
yet.

### Authoring a view

The `opik-annotate` skill holds the workflow: read the queue, sample real
items, write the view, save it, check it in the queue's Edit dialog under
Annotator view, Preview. Its `references/kit-v1.md` is a verbatim copy of the
kit reference in opik's frontend, the only API a view can use.

## How it works

```
read / list  -> read_list/entities/annotation_queue.py  -> client/annotation_queue.py
write        -> writes/registry.py ("annotation_queue.*")
             -> writes/operations/annotation_queue/__init__.py (prepare, build, decorate, confirm_view)
             -> models in writes/operations/annotation_queue/models.py
```

- What a plain read shows: `plain_read_view`, wired as the entity's
  `read_view_fn` (`read_list/handler.py`), which `read_tool.py` applies only
  when `fields` is not given.
- The project for a link: `prepare` resolves it before the write, from the
  caller's project on a create and from the queue itself on an update. A
  missing queue is refused there; any other failure only costs the link.
- Clearing: `build` sends `{"annotator_view": {}}`. `wire.dump` drops `None`,
  and the backend reads an absent view as "unchanged".
- The id and the read-back: `confirm_view`, wired as the operation's
  `confirm_fn`, which the dispatcher runs after a write the backend accepted.
  It takes the queue id from the request, or from the response's `Location`
  for a create without one, and adds it and its link; it reads the queue back
  only when html or an automation was sent.
- The automation's groups: `validate_automation` compiles each with
  `compile_filters` against the trace or thread vocabulary, and `build` sends
  them as the backend's `filter_groups` with `enabled: true`. An update does not
  carry the scope, so `validate_automation` only checks that some scope accepts
  each group, `prepare` checks them against the scope of the queue it already
  reads for the link, and `build` compiles each in the first scope that accepts
  it: a field both scopes know compiles the same in each.
- Turning routing off or on: `build` sends `{"automation": {"enabled": false}}`
  or `true`. The backend keeps the stored groups when `filter_groups` is
  absent, and refuses to turn on a queue with none stored.
- Two 400s name their fix in `retry`: an Opik from 2.2.67 to 2.3.x takes score
  `conditions`, ignores `filter_groups` and answers "requires conditions"
  (`automation_unsupported`, needs 2.4.0); turning on a queue with no stored
  rules answers "requires filter groups" (`automation_missing`). An Opik before
  2.2.67 ignores `automation` and answers 2xx, which the read-back names.

## Decisions

- A plain read states the html by size instead of returning it. Most
  questions about a queue need none of it, and a view near the backend's cap is
  more than Claude Code accepts in one answer. Logged in
  [ADR 0002](../decisions/0002-layered-reads-no-silent-cuts.md) (OPIK-8951).
- The read-back after a write: every released Opik before custom views ignores
  `annotator_view` and answers 2xx, so without it an agent reports a dropped
  view as saved. It runs only when html was sent (OPIK-8951).
- On an update the scope check runs in `prepare`, not before any call: the
  scope picks the filter fields and only the queue knows it. The backend
  checks again, so a failed lookup costs the early refusal, not correctness
  (OPIK-9726).
- Filter groups are OQL strings, as on `list`, rather than the backend's
  filter arrays, so a filter tried on `list` works on the queue (2026-12-11).
- Removing the ceiling has to come with an on or off: the backend reads an
  automation without `enabled` as off, so `clear_max_items_in_queue` alone would
  stop routing (OPIK-9726).
- Write scope is create and update. Adding items is a separate change; delete
  stays out, as for every other operation ([writes](../writes/design-doc.md)).
- The models sit in `annotation_queue/models.py`, a module of models only on
  the `Any` baseline, so the hooks module stays typed strictly. See the writes
  doc for why.
- The kit reference is a copy pinned to the `kit_version` the writes send,
  re-copied by hand when Opik changes the kit (`test_annotate_kit.py`).

## Proven by

- Reads, the html notice, the project clause, the links:
  `tests/read_list/test_annotation_queue.py`,
  `test_a_read_view_shapes_a_read_without_fields_only`.
- The queue filter keeps every source:
  `test_a_filter_on_an_annotation_queue_gets_no_sdk_default_on_top`.
- Writes, clearing, the automation, the read-back, refusals:
  `tests/writes/test_annotation_queue.py`, and over stdio and HTTP
  `tests/hermetic/writes/test_annotation_queue.py`.
- The description's claims: `tests/hermetic/test_description_claims.py`.
- The kit copy's version: `tests/skills/test_annotate_kit.py`.
- Against a real Opik:
  `test_an_annotation_queue_view_is_set_read_back_by_size_and_cleared`.

## Log

- 2026-12-11: `annotation_queue.create` and `.update` take `automation`, and `.update` takes `disable_automation`, so low judge scores can be routed into a queue from the MCP (OPIK-9726).
- 2026-10-23: annotation queues readable and writable, with custom annotator views and the `opik-annotate` skill (OPIK-8951).
- 2026-12-14: `.update` takes `enable_automation` and `clear_max_items_in_queue`, and the 2.4.0 minimum is named when an older Opik refuses filter groups (OPIK-9726 review).
