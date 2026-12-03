# tool-tracing

## Purpose

An operator can send one Opik trace for each tool call, to see which tools
agents call, how long they take and which fail. This doc says what a trace
carries, what it never carries, and how the optional `intent` argument works.

## What it does now

Tracing is off by default. It is on when `OPIK_MCP_API_KEY` is set and the
`opik` SDK is installed beside the server, for example with
`uvx --with opik opik-mcp`. The SDK is not a dependency of `opik-mcp`; it is
the `tracing` dependency group in `pyproject.toml`, which only the Docker image
syncs. With the key set and the SDK missing, the server logs one warning and
serves without tracing.

The traces use their own settings, never the caller's credentials:
`OPIK_MCP_API_KEY`, `OPIK_MCP_WORKSPACE` (default `default`),
`OPIK_MCP_TRACING_URL` (default Opik Cloud) and `OPIK_MCP_PROJECT_NAME`
(default `opik-mcp`). The data the tools read still uses `OPIK_API_KEY` or the
inbound bearer.

### What a trace carries

A trace records the shape and the size of a call, in the server's own
vocabulary, and never a value the caller or the backend wrote.

- `name`: the tool name.
- `input`: `intent` when it is on, then the tool's analytics labels (its
  `props_fn`): for example `entity_type`, `filter_fields` and `has_window` for
  `list`, `operation` and `is_batch` for `write`. They are the labels the
  `tool_called` event carries, on a failed call too. A label the caller typed
  that is not in our vocabulary is recorded as `unknown`.
- `output`: `answer_tokens` (the estimate the size header uses), `answer_chars`
  and `is_error`, for the answer the agent received, error text included. None
  when the host cancelled the call.
- `metadata`: the opik-mcp version, `mcp_host`, `mcp_client` and
  `mcp_client_version` bucketed as analytics buckets them,
  `transport` (`stdio` or `streamable-http`), `thread_source`, and on a failure
  `error_kind` and `http_status`, the buckets analytics uses.
- `thread_id`: the agent conversation, so one conversation is one Opik thread.
  It is the first of: the host's conversation id from the environment
  (`CLAUDE_CODE_SESSION_ID`, which Claude Code gives the stdio servers it
  starts; `thread_source` `claude_code`), the HTTP transport's
  `Mcp-Session-Id` (`mcp_session`), or an id minted once per MCP session
  (`minted`).
- `start_time` and `end_time` of the call.
- `tags`: `opik-mcp`, plus `cancelled` when the host cancels the call and
  `intent_missing` when intent is on and the call has none.
- `error_info` when the call fails: the type of the exception that caused it,
  and the traceback as exception types and frames only. It has no message:
  the error text repeats what the caller asked for, such as a project name or
  an id.

### Intent

`OPIK_MCP_INTENT=true`, with tracing on, adds a required `intent` string to
every tool's advertised input schema: what the agent is trying to achieve in
its current turn and how the call helps, in 30 words or fewer, at most 300
characters. The description asks for the user's goal, not a restatement of the
call: the trace already records the tool and the shape of its arguments. The
server removes `intent` before the tool runs, so no tool, analytics event or
Sentry report sees it. A call without `intent` still runs; its trace has the
`intent_missing` tag.

The cost is about 220 bytes per tool on the advertised surface, and the
agent's own output tokens for each `intent`. The surface budget in
`tests/conformance/test_tool_inventory.py` measures the default surface, with
intent off.

## How it works

`install_tool_tracing` in `src/opik_mcp/tool_tracing.py` runs in
`build_server`, after the tools are registered. It registers a `CallToolRequest`
handler on the low-level server, the way FastMCP registers its own, and that
handler calls `FastMCP.call_tool`, so every tool, present and future, is
traced. The labels come from `instrument_tool` through
`capture_call_props` in `src/opik_mcp/analytics/wrappers.py`: the tool runs in
the handler's task, so the block sees the labels of the call it wraps.

The SDK is imported only when tracing is on. Before the import the module sets
`OPIK_SENTRY_ENABLE=false`, since the SDK's own Sentry would replace the
server's, and `OPIK_ANALYTICS_ENABLE=false`, since the SDK's usage events would
count every server pod as an SDK user.
The client is built with `_show_misconfiguration_message=False`, because that
message prints to stdout, the stdio transport's channel. The SDK sends from a
background queue. `end_tool_tracing` sends what is left, once: on HTTP the
app's lifespan calls it at shutdown, and on stdio an `atexit` hook does. On HTTP
`atexit` is too late: after a graceful stop uvicorn sends SIGTERM to its own
process again, and the process dies before the hooks run. A trace that fails to
send never changes the tool's answer.

## Decisions

- One handler for all tools, not a decorator on each. FastMCP's argument model
  drops a key the tool signature lacks, so a decorator never sees `intent`.
  The handler is registered through the low-level server's own `call_tool`,
  because FastMCP registers its bound `call_tool` at construction and a patch
  on the instance after that has no effect.
- The `opik` SDK sends the traces, not a client of our own: it brings the
  batching, retries and the error-info shape. It pulls in litellm, openai and
  about 50 more packages, so it is a dependency group, not a dependency or an
  extra: a group is not in the wheel's metadata, so no local install gets it,
  and `uv.lock` still pins every package the image gets, with hashes. An
  unlocked `pip install opik` in the image would take each package's newest
  release on every build, into the process that holds users' tokens. The tests
  use a stand-in `opik` module.
- Separate settings from `OPIK_API_KEY`, so an operator's traces never use a
  caller's credentials and can go to another workspace.
- A call without `intent` runs. A tracing feature must not break a tool call.
- The input reuses the analytics labels rather than a second list, so one
  privacy contract (`tests/analytics/test_privacy.py`) covers both. Tracing
  records failed calls, where a label can still hold what the caller typed, so
  `known_label` in `src/opik_mcp/analytics/events.py` maps a value outside the
  vocabulary to `unknown`.
- `intent` is on for the hosted server. Every agent that uses it, claude.ai
  and Claude Code included, sees a required `intent` argument on each tool,
  and each agent's reason for each call goes to Comet's tracing workspace.
  The traces themselves are internal; the argument is not.
- No error message and a bucketed client on the trace, because on the hosted
  server a trace describes a customer's call: the error text repeats their
  project names and ids, and a raw client name can carry a user's id.

### Traps

- The tests never run with the real SDK: no CI job syncs the `tracing` group.
  A Dependabot bump of `opik` is checked only by building the image.
- No version floor holds a local install's SDK to the API the module calls
  (`Opik(...)`, `trace(...)`, `end(timeout=...)`); `--with opik` installs the
  latest.
- `mcp_client_version` keeps any semver-shaped version, prerelease suffix
  included, as the analytics events do.

## Proven by

`tests/server/test_tool_tracing.py`: a trace has the call's shape and size and
not its answer; a value the caller typed never reaches it; a failed call's
trace has the error type, frames, size and `error_kind` but not the error
text; the client recorded as analytics buckets it; one thread per session;
the thread from the host's id, from `Mcp-Session-Id` over HTTP and from
`CLAUDE_CODE_SESSION_ID` on stdio; a failing sink leaves the answer unchanged;
intent required on every tool and absent when off; intent first in the input;
a call without intent still runs; no tracing without the key; the client
built from the tracing settings; the HTTP app sends the queued traces when it
stops, once.

## Log

- 2026-12-02: tool-call tracing added.
