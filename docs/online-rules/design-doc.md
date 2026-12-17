# online-rules

## Purpose

Let an agent put an LLM judge on a project's live traffic from the MCP alone:
"score every new conversation for completeness" becomes one write, with no
REST client and no request body worked out by hand. Reading the rules a
project already has is [project-overview](../project-overview/design-doc.md)'s
`list('online_rule')`.

## What it does now

`write('online_rule.create', data)` creates one LLM-as-judge rule on one
project:

- `project_id` or `project_name`, `name` (at most 150 characters).
- `scope`: `trace` (the default), `thread` or `span`, which picks the
  backend's rule type.
- `model` and an optional `temperature`; `messages` with roles `system`,
  `user` and `assistant`.
- `variables` maps each `{{variable}}` in the messages to a path in the
  scored record (`input`, `output.answer`, `metadata.x`). Trace and span rules
  need it; a thread rule judges the whole conversation and refuses it.
- `scores`: one entry per score the judge writes, each with a `type`
  (`boolean`, `integer`, `double`) and a `description` the judge reads.
- `sampling_rate` (default 1, every new record), `enabled` (default true),
  `trigger_scope` (`production`, `experiment`, `both`; the backend defaults to
  production), and `max_cost_usd` per judge call, which span rules refuse.
- `filters` is an OQL string in the language and fields of
  `list(<scope>, filters=…)`, so a filter tried on `list` works on a trace or
  span rule. A thread rule takes filters on `id`, `status`, `created_at` and
  `last_updated_at` only, and refuses the rest.

Everything above is checked before anything is sent: an OQL mistake comes
back with every issue at once, as on `list`. The answer carries the rule's
`id`, read from `Location`, and the project's Online evaluation page.

`write('online_rule.update', data)` changes an LLM-as-judge rule by `id`.
Every field above except the project and `scope` can be passed, and only the
fields passed change; `filters: ""` removes the filters. The backend replaces
the whole rule on an update, so the operation reads the rule first and sends
it back with the change applied. A rule on several projects keeps all of them,
and code fields the operation does not model are sent back as stored. The
change is checked against the stored rule's scope before the write: thread
rules refuse `variables`, span rules `max_cost_usd`, and filters must use the
scope's fields. A Python-metric rule is refused. A dry run reads nothing, so it
shows the change alone and says the live call sends the whole rule.

Not here: creating Python-metric rules, deleting a rule, and creating a rule
on several projects at once.

## How it works

```
write -> writes/registry.py ("online_rule.create", "online_rule.update")
      -> writes/operations/online_rule/__init__.py
         create: validate_filters, prepare, build, confirm, dry_run_note
         update: prepare_update, build_update, confirm_update, dry_run_note_update
      -> models in writes/operations/online_rule/models.py
```

- `validate_filters` compiles `filters` with `compile_filters` against the
  trace, thread or span vocabulary of the read entities; `build` compiles them
  again into the body.
- `prepare` resolves `project_name` to the project's id, which the body
  carries twice: `project_id` and `project_ids`.
- `build` translates the caller's words to the backend's: `assistant` is `AI`,
  score types are upper case, `scores` is `code.schema`.
- The endpoint keeps its trailing slash, the backend's mapped path; an update
  appends the id to it.
- `prepare_update` reads the rule (`client.get_automation_rule`), refuses a
  change that does not fit it, and returns the merged rule as JSON, since
  `prepare` hands its result to `build` as a string. `build_update` sends it;
  `confirm_update` links the rules page of the rule's first project from it.

## Decisions

- The operation is named after the read entity, `online_rule`, so the agent
  lists and creates the same thing under one name.
- Filters are OQL rather than the backend's filter array: one filter language
  across `list` and the rule, checked locally with the same messages.
- Messages are plain strings. The backend also takes multimodal content
  parts; no caller has needed them.
- `sampling_rate` defaults to 1 and is always sent: the backend reads an
  absent rate as 0 and would create a rule that scores nothing. An update
  sends the stored rate when the caller does not change it, for the same
  reason.
- An update is read, merge, send rather than a partial body: the backend has
  no partial update for rules, and a partial body would wipe the prompt and
  filters (OPIK-9725). The projects come from the stored `projects` list, so a
  rule on several projects keeps them all.
- A thread rule refuses filters on fields other than `id`, `status`,
  `created_at` and `last_updated_at`. Opik checks a new thread when its first
  trace arrives, before its tags, duration, scores and messages exist, so such
  a filter never matches (comet-ml/opik#9098). The list goes when that is fixed.
- The `initialize` instructions ask the agent to check with the user before
  `online_rule.create`, naming the model and sampling rate: a rule is a
  standing LLM spend, as `agent_insights_job.enable` is a standing scan.

## Proven by

- The body each scope sends, the role and type translation, the id and link,
  and every refusal before a send: `tests/writes/test_online_rule.py`.
- The same over stdio and HTTP against the stub backend:
  `tests/hermetic/writes/test_online_rule.py`.

## Log

- 2026-12-11: `online_rule.create` and `online_rule.update`, so an MCP-only agent can take a judge live and tune it (OPIK-9725).
- 2026-12-14: thread rules refuse filters that never match, an update keeps every project, and creating a rule asks the user first (OPIK-9725 review).
