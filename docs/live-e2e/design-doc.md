# live-e2e

## Purpose

Prove that each tool returns what the user asked for once a real Opik answers.
The unit, conformance and stdio e2e suites run against stubs; they prove the
wire contract and cannot see a filter that selects the wrong traces or a read
too large for the host to accept. When a user-flow evaluation fails, this suite
says whether the tool or the model was wrong.

## What it does now

- `scripts/seed_e2e_backend.py` writes a fixed fixture to any Opik over its
  REST API, verifies the backend holds it, and returns a manifest of every
  name, id and count a test may assert. It imports nothing from `opik_mcp`, so
  a bug in the server cannot corrupt the data that tests it.
- `tests/live/` drives `python -m opik_mcp` over stdio with a real MCP client
  and asserts exact values from the manifest. Marker `live`, run by `make live`.
- `.github/workflows/live.yaml` runs it on every pull request, on main and
  nightly, and posts failures on main, nightly and dispatched runs to Slack.
- `scripts/live_alert.py` builds that Slack message. Its first line says what
  to do: "Fix now" for a wrong answer or a 429 under the open source limit,
  "Infra or flaky, rerun" for network errors, timeouts, 5xx and a 429 on cloud
  alone. Each failure gets its kind from its whole error text. Then what
  failed on which backend and the likely cause, the buttons to the run, each
  failing job's log and the commits since the last green nightly, each
  failing test with its file and assertion, and the next steps, including a
  command that reruns exactly those tests.

## How it works

**A fresh fixture per run.** Every run seeds its own fixture: one project named
after the run, plus datasets, experiments, prompts and rules carrying the same
name, all under `mcp-live-run-<run>`. Dashboards are deleted through the
backend by that name, since the MCP never deletes one. It takes seconds locally and under a
minute on cloud, and the run deletes it at the end with everything its writes
created. No fixture outlives a run, so none can go stale or drift in a shared
workspace. The online rules are created disabled, so cloud never runs the
seeded LLM judges. The fixture has a content axis (errored traces, threads,
scores, two experiments with known regressions, Diagnostics issues, a workspace
and a project dashboard with widgets) and a size
axis: a tiny, a typical, a heavy and a wide trace, a short and a long thread, a
small and a wide dataset, a prompt with a long history, more rules and score
names than the project summary lists. Each large case crosses the limit a read
has for it.

**Ids carry time.** `since` and `until` filter on the time inside a record's
UUIDv7 id, not on `start_time`. The seed mints each id from its record's own
instant across two windows of one length: 7 days against a local backend,
10 hours against any other, because Opik cloud refuses an id more than about a
day old. The tests ask for the manifest's exact instants, so the window tests
run on both backends.

**Tests go in through the host's door only.** Nothing under `tests/live/`
imports `opik_mcp`. The suite depends on the tool names, their arguments and
the answer shapes, which the conformance snapshots pin, so moving modules
inside `src/` does not touch it.

**Writes never touch the fixture.** Every record a write test creates,
including the thread it closes and the issue it resolves, lives in a sibling
project of the fixture, `mcp-live-run-<run>-w`, so no write moves a count a
read asserts. Before it starts, a run sweeps what a crashed run left behind
more than two hours ago. Runs do not use the `e2e-cuj-` prefix, which the
shared cloud workspace's own cleanup sweeps on its own schedule and could take
mid-run.

**Sizes.** Every answer's size goes to the job summary. The size tests assert
that each answer stays under what Claude Code accepts, the ceiling defined in
`tests/live/conftest.py`, and that every cut states a count and the call that
gets the rest.

**Two jobs.** `live-local` starts an open source Opik at its latest release
from GHCR images with `opik.sh --backend --port-mapping`, seeds it and runs the
suite. It turns on the read limits cloud runs with (`RATE_LIMIT_ENABLED`, at
the backend's defaults) and checks they answer, so a suite that makes more
reads a minute than cloud allows one workspace fails on the PR. `live-prod` runs the same suite against a shared cloud workspace and
prints the cloud version next to the open source one. It skips with a notice
until `OPIK_E2E_API_KEY` and `OPIK_E2E_WORKSPACE` exist.

### Running it locally

Start an Opik backend, point `OPIK_URL` at it, run `make live`:

```bash
cd <opik checkout> && OPIK_VERSION=<release> ./opik.sh --backend --port-mapping
OPIK_URL=http://localhost:8080 make live
```

To run under cloud's read limits as CI does, set
`.services.backend.environment.RATE_LIMIT_ENABLED` to `"true"` in
`deployment/docker-compose/docker-compose.override.yaml` before starting.

On a machine that already runs other Opik stacks, use an isolated compose
project that publishes only the backend on loopback. On Apple Silicon the
minio image's arm64 build has no `wget`, so its healthcheck never passes; the
amd64 build under emulation does:

```yaml
# live.override.yaml, next to docker-compose.yaml
services:
  backend:
    ports: !override
      - "127.0.0.1:28080:8080"
  minio:
    platform: linux/amd64
```

```bash
cd <opik checkout>/deployment/docker-compose
OPIK_VERSION=<release> docker compose -p opik-mcp-live \
  -f docker-compose.yaml -f live.override.yaml --profile backend up -d
OPIK_URL=http://127.0.0.1:28080 make live
```

To seed a fixture by hand, to explore it or for another harness to reuse, and
to delete it again:

```bash
OPIK_URL=http://127.0.0.1:28080 uv run python scripts/seed_e2e_backend.py --prefix my-fixture
OPIK_URL=http://127.0.0.1:28080 uv run python scripts/seed_e2e_backend.py --prefix my-fixture --wipe
```

## Decisions

- A whole record comes back whole, and its size is stated
  ([ADR 0002](../decisions/0002-layered-reads-no-silent-cuts.md)). The heavy
  and wide trace reads are over the host's cap today; their size tests are
  strict xfails, so the day they fit, the marker has to go.
- Every token put into a host's context has to pay for itself
  ([ADR 0001](../decisions/0001-context-budget-first.md)); the size tests are
  where that is measured on real data.
- The local job runs on every pull request and is advisory. Whether it becomes
  a required check waits until it has a record of green runs on main.
- The Diagnostics job operations need Ollie, so their tests skip on an open
  source backend and run only against cloud.
- A test that pins what the backend computes, rather than the shape of our
  answer, lives here and not against the hermetic stub, where it would only
  check the stub against itself: the error-rate and cost arithmetic of
  `list('project_metric')` and where the backend cuts a span body. The
  comparison's constant cost on a 100,000-case suite stays hermetic: a run
  cannot seed a suite that size, and the claim is about our page, not the
  backend's data.

## Proven by

- Reads and lists per entity: `tests/live/test_traces.py`,
  `tests/live/test_threads.py`, `tests/live/test_project.py`,
  `tests/live/test_evaluation.py`.
- Every write operation, on both backends; the Diagnostics jobs only where
  Ollie runs: `tests/live/test_writes.py`.
- Answer sizes and declared cuts: `tests/live/test_sizes.py`, including
  `test_an_answer_fits_what_the_host_accepts`,
  `test_a_wide_trace_accounts_for_every_span` and
  `test_the_backend_cuts_a_span_body_where_the_read_counts_it`.
- The metric arithmetic: `test_an_error_rate_bucket_is_the_share_of_its_traces_that_errored`
  and `test_a_sub_cent_cost_survives_the_table` in `tests/live/test_project.py`.
- The seed's plan stays under its prefix and inside cloud's one-day id limit:
  `tests/repo/test_seed_e2e_backend.py`.
- What the Slack alert says for each way a run can fail:
  `tests/repo/test_live_alert.py`.

## Log

- 2026-12-17: the fixture seeds a workspace and a project dashboard and the wipe deletes both kinds by name, so the dashboard reads and writes are checked live (OPIK-9266).
- 2026-09-25: live tool e2e against a seeded open source Opik on every PR and a
  cloud workspace nightly, with a Slack alert (#211).
- 2026-12-09: open source runs under cloud's read limits, the record-shapes
  check lists a record once, and the alert says fix now or rerun; a call per
  field had spent cloud's limit and failed the nightly for two weeks.
