# runtime

## Purpose

Runtime is how the `opik-mcp` process starts, where its settings come from and
how a tool call reaches the Opik REST API. It answers: which credential and
workspace does a call use, what does a backend error or timeout turn into, when
does the process refuse to start, and why does no tool take a workspace?

## What it does now

### Start

- `main()` in `src/opik_mcp/__main__.py` serves stdio by default. Any other
  `OPIK_MCP_TRANSPORT` serves Streamable HTTP through uvicorn on
  `OPIK_MCP_HOST` (default loopback), with the access log off because OAuth
  query strings can carry tokens.
- The process refuses to start when a setting fails validation, when HTTP has
  `OPIK_MCP_AS_URL` but no `OPIK_MCP_RESOURCE_URI`, or when the HTTP port
  cannot be bound (`_preflight_bind_check`).
- A `COMET_URL_OVERRIDE` on this machine with no `OPIK_URL` logs a warning to
  set `OPIK_URL`: open-source Opik serves `/api`, not `/opik/api`.

### Command line

Settings come from env vars only; an MCP client starts the server with no
arguments. `src/opik_mcp/command_line.py` handles what a person or an agent
types anyway:

- `-h` / `--help` prints `HELP_TEXT`, the steps an agent follows to install
  the server, and exits 0. `-V` / `--version` prints `opik-mcp <version>`. Both
  answer before settings, Sentry and analytics, so a bad setting doesn't block
  them and a probe sends no event.
- `--check` makes one call with the settings in its own env (`run_check`):
  the smallest page of projects, with a 10 s timeout. It prints "OK: Opik at
  <url>, workspace <ws>, N projects visible." and exits 0, or the error a tool
  would give and exits 1; never the key. A 404 or a web page where the API
  should be says "No Opik API at <url>" with the path each kind of Opik
  serves on, and an unset workspace on a Comet platform is named as the
  account default. An agent runs it before registering
  the local server, with the env it is about to pass: it cannot see the env a
  client has stored. No Sentry, no analytics event.
- Any other argument is ignored, as before. One warning names each flag, with
  the env var for the TypeScript server's flags (`TYPESCRIPT_FLAG_ENV_VARS`),
  and counts the values without repeating them, since a value can be the API
  key.
- On stdio, a terminal on stdin means a person ran the command, so a warning
  points at `--help` before the server waits on stdin. Hosts start it on a pipe
  and never see it.

### Credential and workspace

`resolve_opik_config()` in `src/opik_mcp/client/base.py` returns
`(base_url, api_key, workspace)` for every call:

- Credential: the inbound `Authorization` header, else `OPIK_API_KEY`, else
  none. A self-hosted backend with auth disabled works without a key.
- Workspace for an OAuth bearer: only the inbound `Comet-Workspace` header,
  which may be absent. The backend takes the workspace from the token.
- Workspace otherwise: the inbound `Comet-Workspace` header, else
  `OPIK_WORKSPACE` (alias `COMET_WORKSPACE`, which loses when both are set),
  else `default`.
- A workspace that looks like an unfilled placeholder (`looks_unsubstituted`)
  raises `MissingConfigError` before any request, with a message that names
  the setting or header and the value.
- Base URL: `OPIK_URL`, else `COMET_URL_OVERRIDE` plus `/opik/api`
  (`opik_rest_base`). An empty result raises `MissingConfigError`.

`OpikClient._headers` sends the credential verbatim as `Authorization`: an
inbound header (OAuth or API key) as the host sent it, usually
`Bearer <token>`, and `OPIK_API_KEY` raw, with no `Bearer`. A missing
credential sends no `Authorization`. A missing workspace (an OAuth bearer and
no inbound header) sends no `Comet-Workspace`.

Open question: a hosted request with an API key and no `Comet-Workspace` falls
back to the process's `OPIK_WORKSPACE`. `.claude/rules/security.md` forbids an
environment fallback when the caller supplied a value; does a missing header count?

### Errors

Reads and lists map a non-2xx answer to a typed error in `raise_for_status`
(`src/opik_mcp/client/errors/__init__.py`),
with an entity hint and an excerpt of the backend's message.

| Status | Error | `error_kind` |
|---|---|---|
| 401 | `OpikAuthError` | `auth` |
| 403 | `OpikPermissionError` (subclass of `OpikAuthError`) | `permission` |
| 404 | `OpikNotFoundError` | `not_found` |
| 400, 422 | `OpikValidationError` | `validation` |
| 429 | `OpikRateLimitError` (subclass of `OpikServerError`) | `rate_limited` |
| 5xx, other | `OpikServerError` | `upstream_5xx` |

A 401 that no OAuth bearer explains says "Check OPIK_API_KEY and
OPIK_WORKSPACE", or, with no key sent to Opik Cloud, names the key page and the
keyless hosted server and says to restart the client (`credential_hint` in
`src/opik_mcp/client/errors/hints.py`).
Writes say the same. An error a setup change fixes (401, 403, no answer, a
missing or placeholder setting) links the docs page for it (`DOCS_*` in
`config.py`). A 2xx other than 200, or a body that is not a JSON object, is also
`OpikServerError`. Writes get the raw response from `OpikClient.write_json`,
which never raises on status; [writes](../writes/design-doc.md) builds the
error.

Transport errors stay `httpx` exceptions in the client. `list` turns a timeout
into a tool error that says how to narrow the call. `list`, `read` and `write`
turn any other `httpx.HTTPError` into "Could not reach Opik", which on a local
server names the base URL without any user:password and, on this machine, asks
whether Opik is running (`hints.unreachable`). The optional blocks of a
composite read also catch `httpx.HTTPError` and give up after
`DEADLINE_SECONDS` (`src/opik_mcp/read_list/decorations.py`).

### Rate limits

Opik limits some endpoints per workspace, for example 30 trace or span list
calls a minute, shared with the Opik UI and SDKs, and every request per API
key. Every request goes through `send_within_budget`
(`src/opik_mcp/client/rate_limit.py`):

- Each response's `Opik-<Bucket>-Remaining-Limit` and
  `-Remaining-Limit-TTL-Millis` are kept per bucket: by workspace, and the
  per-key `user` bucket by a digest of the credential. Opik charges every
  bucket one event per row a write carries, and one for any other request.
  When the last response said a bucket the endpoint spends holds fewer events
  than the request needs, the request first sleeps for its TTL. When that TTL
  is longer than the budget left, the request is not sent: the caller gets
  the 429 Opik would have answered, with the TTL as its wait.
- A 429 is sent again after its `RateLimit-Reset`.
- Both sleeps come out of `WAIT_BUDGET_SECONDS` per tool call, taken before
  the sleep so parallel requests of one call share it; a cancelled sleep gives
  back what it did not use. The budget covers sleeping, not the requests
  themselves. A sleep that does not fit is not taken.
- A 429 that remains is `OpikRateLimitError` for reads and lists, and a
  `BackendError` for writes. Both say which budget ran out (the workspace's or
  the API key's), the wait in seconds, and the call to repeat.

No read hides a failed backend call:

- A composite read whose child collection fails keeps the record, drops the
  collection and says why in `spansError`, `messagesError` or
  `versionsError`, with the one call that loads it
  (`describe_child_failure` in `src/opik_mcp/read_list/decorations.py`).
- A name lookup (`read('project', '<name>')` and the other nameable types)
  falls through to the read only when the search refuses the name (400, 404).
  Any other failure is the answer, so a rate limit never reads as "not found".
- A note that decorates an answer (counts, links, Diagnostics state) is left
  out when its call fails, as [the answer rules](../../.claude/rules/tool-surface.md) ask,
  except on a rate limit: then the note says what it could not check, and the
  wait (`rate_limit_note` in `src/opik_mcp/read_list/decorations.py`).

Tests: `tests/client/test_rate_limits.py`, and the `spansError`,
`messagesError` and `versionsError` probes in
`tests/hermetic/test_description_claims.py`.

### Timeouts and connections

- Each backend request has the client timeout `_DEFAULT_TIMEOUT`. A `list`
  call with free-text `search` uses `_SEARCH_TIMEOUT_S`, since a cold backend
  search was measured to outlast the default (#185).
- A read or list opens one `httpx.AsyncClient` for the whole call
  (`client_for_call`) and closes it when the call ends, also on error. A client
  passed in by the caller is never closed.
- A write builds its client with `make_opik_client()` and no shared
  connection, so each request opens its own. A dry run builds no client.

### Repeated reads

An agent in a loop sends the same `read` or `list` again and again, and some
endpoints behind them aggregate over a whole project with no backend rate
limit. `src/opik_mcp/server/repeat_reads.py` answers such a repeat from the
session:

- Same call: the same tool and the same arguments, an argument left at `None`
  counting as not passed, under the same key and workspace (both re-read on
  every HTTP call), in the same session: the `ServerSession` FastMCP hands the
  tool, one per `Mcp-Session-Id` on HTTP and one per process on stdio. A call
  with no session is never served from here.
- Within `WINDOW_SECONDS` of Opik's answer, the repeat gets that answer
  under one line: `[repeat: same call and arguments as Ns ago in this
  session; this is that answer, Opik was not called again. A fresh answer
  comes in Ms or after a write.]` Opik is not called.
- Only a whole answer is kept. An error raises and is never kept. Neither is
  an answer during which any request to Opik got a 429 (sent, or refused
  here before sending), a 5xx or no answer, even when the read answered
  anyway: `src/opik_mcp/client/backend_failures.py` counts the requests of
  the call as they go through the client.
- Any `write` call, dry runs included, drops every answer kept for its
  session before and after it runs, and a read that ran alongside a write is
  not kept. A write always reaches Opik.
- A read of an entity whose handler sets `is_read_to_wait` always reaches
  Opik and is not kept: the caller reads it again to see it change, as with
  a starter build that is still running
  ([experiment-flows](../experiment-flows/design-doc.md#evaluation-starters)).
- `read_skill` and `schema` serve local text and are not kept.
- Memory: capped in answers and characters for the process, oldest first
  out; a very long answer is not kept. Expired answers go on the next read,
  list or write of any session.

## How it works

```
read/list -> client_for_call -> make_opik_client -> resolve_opik_config
          -> OpikClient.get_* / list_* -> _get_json | _post_json -> errors.raise_for_status
write     -> writes/dispatch.py -> make_opik_client -> OpikClient.write_json
```

- To add a read endpoint, add a method to its group in `src/opik_mcp/client/`
  on `_get_json` (as `ProjectEndpoints.get_project` does for `read('project')`)
  or on `_post_json` for a POST read. Add it to the `OpikListClient` or
  `OpikReadClient` protocol so test fakes see it, and test it in
  `tests/client/test_read.py`.
- To change where the credential or workspace comes from, start in
  `resolve_opik_config`. For startup and its refusals, `_run_transport`.

- `client/` knows endpoints and wire formats. Answer shaping, project
  names and UI links live in the entity namespaces ([ADR 0004](../decisions/0004-entity-logic-in-its-namespace.md)).
- Bearer kinds, the middleware and the 401 cache drop (`note_backend_401`):
  [hosted-auth](../hosted-auth/design-doc.md).
- Startup events and the lifecycle sentinel: [analytics](../analytics/design-doc.md).
- The tools and composite-read blocks that call the client:
  [tool-surface](../tool-surface/design-doc.md).

## Decisions

- No tool takes a workspace; it is bound when the client is built. The
  workspace belongs to the credential and the session
  (`.claude/rules/security.md`), and a field on every tool costs surface bytes
  ([ADR 0001](../decisions/0001-context-budget-first.md)).
- An unset workspace falls back to `default`, as the Opik SDK does, so a local
  install runs without one. On cloud the backend reads it as the account's
  default workspace, which may not be the one meant (comment on
  `DEFAULT_WORKSPACE`) (#141).
- The placeholder detector stays narrow because workspace names have no
  charset limit and a false positive breaks a working install (#162).
- One connection per read or list call, since a composite read paid a
  handshake per backend request (measured in the `client_for_call`
  docstring). A process-wide client was left out so no client outlives its
  call (#187).
- Writes share `write_json` with templated paths, so a new write operation
  needs no client change ([ADR 0003](../decisions/0003-five-tool-surface.md)).
- Unknown arguments are warned about, not refused, so a client config migrated
  from `npx opik-mcp` with its flags still starts (#243).
- The help text is written for an agent asked to install the server. It
  repeats the README's install commands, and a test checks that each one is
  in the README (#243).
- The agent steps run `opik mcp configure`, which finds the Opik saved in
  `~/.opik.config` or running on localhost and installs the skill pack in the
  same run. The pack is always installed, so the agent doesn't ask about it:
  it passes `--skills` and, since the pack loads into later sessions as
  instructions, names it when it says what was installed. It asks which Opik
  only when the machine names none, and asks before the installer replaces an
  `opik-mcp` entry. All questions come before the run, one per message. The
  sign-in is left to the user, since it waits on the browser. The by-hand
  commands stay for clients the installer doesn't know. The #248 steps were
  checked by running agents on machines with a saved Cloud config, a
  self-hosted config with an old npx entry, nothing, and a server under
  another name.
- One-off commands in the steps and the help (`opik mcp configure`,
  `opik mcp status`, `--help`, `--check`) carry `@latest`. Without it uvx
  reuses the copy it cached on the first run, so a machine that ran an old
  release keeps printing its steps, and 3.0.0 serves on `--check` instead of
  checking. The launch command stays `uvx opik-mcp`, since `@latest` adds
  about a second and a half to every start.

### Traps

- The settings field is `Settings.comet_workspace`. `OPIK_WORKSPACE` reaches
  it through `AliasChoices`, so grepping `opik_workspace` finds no field.
- `get_settings()` is `lru_cache`d for the life of the process. A test that
  changes the environment must call `get_settings.cache_clear()`.
- `list_traces`, `list_spans`, `list_threads` and `get_thread` raise a plain
  `ValueError` without a project id or name, before any request. The tool
  layers do not translate it, so resolve the project first.
- Wire quirks are handled once each: `_search_params` (unset values are not
  sent, since an empty `filters=` is a 400), `_ids_param` (a JSON array) and
  the trailing slash in `list_automation_rules`.

## Proven by

- Credential, workspace, base URL and placeholders: `tests/client/test_client.py`.
- Settings and alias precedence: `tests/server/test_config.py`.
- Read paths, queries and the error mapping: `tests/client/test_read.py`, `tests/client/test_search.py`.
- One connection per call: `tests/client/test_connection_per_tool_call.py`.
- Repeated reads, the window, session and caller isolation, partial answers, writes and the read-to-wait exception: `tests/server/test_repeat_reads.py`.
- Timeout and unreachable messages in `list`: `tests/read_list/test_list_filters.py`.
- The decoration deadline: `test_a_slow_decoration_does_not_hold_up_the_answer`.
- Startup refusals: `tests/analytics/test_server_startup.py`, `tests/analytics/test_subprocess.py`.
- A real stdio handshake: `tests/hermetic/test_stdio_session.py`.
- The 401 hint: `test_a_401_with_no_key_for_opik_cloud__names_the_key_page_and_the_hosted_server`.
- Unreachable Opik, and the password kept out: `test_backend_unreachable__names_where_without_the_password`.
- Help, version, the flag warning and the terminal hint: `tests/server/test_command_line.py`.
  The real process exits on `--help` with stdin open and sends no event:
  `test_help_and_version_exit_with_stdin_open_and_send_no_event`. The help
  matches the README and names only real settings:
  `tests/repo/test_help_matches_readme.py`.
- One-off commands carry `@latest` and the launch command doesn't:
  `tests/repo/test_one_off_commands_use_latest.py`.
- `--check`, OK, rejected and unreachable, against the real process:
  `tests/hermetic/test_check.py`.

## Log

- 2026-12-15: a read of a record the caller reads to wait on (`EntityHandler.is_read_to_wait`) always reaches Opik; a kept answer would hide the change being waited for.
- 2026-12-09: a repeated identical `read` or `list` in one session within 60 s gets the earlier answer with a repeat note, without calling Opik; any write drops the session's kept answers (OPIK-9623).
- 2026-10-08: `--help` names the installer command, and the two rules agents broke most (printing config files, running the sign-in), before the steps, so `--help | head -30` shows them even after uv's download lines (#251).
- 2026-10-08: one-off commands (`opik mcp configure`, `opik mcp status`, `--help`, `--check`) carry `@latest`, since uvx otherwise runs the copy it cached first (#250).
- 2026-10-08: install steps for agents add the skill pack without asking, since it is always installed, and name it when they say what was installed (#249).
- 2026-10-07: install steps for agents run `opik mcp configure` after asking about the skill pack, and look for the user's Opik before asking which (#248).
- 2026-10-07: `opik-mcp --check` tries the settings in its env before the restart (#247).
- 2026-10-07: a 401 with no key for Opik Cloud and an unreachable Opik say what to fix; `read` and `write` catch connection errors (#245).
- 2026-10-05: `opik-mcp --help` and `--version` answer and exit instead of starting the server, and ignored arguments are named in a warning (#243).
- 2026-09-11: one HTTP connection per read or list call, closed with the call (#187).
- 2026-09-08: `list` search takes `_SEARCH_TIMEOUT_S`, since a cold backend search can outlast the default (#185).
- 2026-08-14: an unfilled workspace placeholder fails with a message that names the setting (#162).
- 2026-06-24: `OPIK_API_KEY` made optional for self-hosted backends with auth disabled (#150).
- 2026-06-04: `OPIK_WORKSPACE` added, `COMET_WORKSPACE` kept as an alias, `default` when unset (#141).
- 2026-06-03: HTTP start refused with `OPIK_MCP_AS_URL` but no `OPIK_MCP_RESOURCE_URI` (#139).
- 2026-05-22: bind preflight before uvicorn, since uvicorn hides a taken port (#117).
