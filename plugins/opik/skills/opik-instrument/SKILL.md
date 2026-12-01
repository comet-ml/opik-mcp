---
name: opik-instrument
description: Add Opik tracing to an existing app and verify a real trace lands. Installs the Opik package, detects the language and LLM framework, adds the minimum tracing, runs a safe representative path, confirms a trace in Opik, and returns the trace link. Use for "instrument my code", "add opik tracing", "add observability", "trace my agent". Not for building a new app from scratch, or a review-only pass with no code changes.
compatibility: Tested with Claude Code; works with any Agent Skills-compatible host (Cursor, VS Code Copilot, Codex). Requires a Python or TypeScript project. Works read from its GitHub URL with nothing installed; every reference below links its raw file. Reads the `opik` skill's shared SDK and integration references from beside this one when installed, else from GitHub.
metadata:
  last_updated: "2026-11-30"
  source_commit: "2.3.9"
  argument-hint: "[optional: file or directory path]"
---

# Instrument — Add Opik Tracing and Verify a Real Trace

**Definition of done:** a representative, safely-executed path produces a trace, with an LLM span for each model call on that path, confirmed in Opik and commented on, and a direct trace link is returned. If verification can't be completed safely or autonomously, stop at the **first** genuine blocker and return **exactly one** concrete next step. Code edits alone are not success.

Operate: **opinionated in execution, conservative in code changes, automatic in routine decisions, uncompromising about verifying value — but never by running something unsafe.**

## Inputs

The entry point is just `/opik-instrument` (optionally `/opik-instrument <path>`). Infer everything else; treat these only as **optional overrides** the user may pass, never as required setup:

- target path (default: project root) · project name (default: inferred from the repo) · run command (default: an inferred safe path) · `migrate_prompts` (default: **false**).

**Opik settings in the prompt.** The Opik onboarding page gives `OPIK_API_KEY`, `OPIK_WORKSPACE`, `OPIK_PROJECT_NAME` and, for self-hosted only, `OPIK_URL_OVERRIDE`. When they are present they win over inference and over any existing config, and `OPIK_PROJECT_NAME` is the project. That page watches the project and its first traces, and turns each step green as you go: project exists → trace arrived → LLM calls captured → trace has a comment. No `OPIK_URL_OVERRIDE` means Opik Cloud: both SDKs default to `https://www.comet.com/opik/api`.

Never turn inference into a questionnaire. Ask only when you hit a genuine, non-inferable blocker (see **Blockers**).

Links to reference files go to the raw files on GitHub, so this skill works with nothing installed. When it is installed, read the same relative path beside this file instead.

## Activation — the only in-scope work

### 1. Detect language & framework
Python (`*.py`, `pyproject.toml`) or TypeScript (`*.ts`, `package.json`). Identify the LLM framework from imports and pick its integration:

| Import | Integration |
|---|---|
| `openai` / `anthropic` | `track_openai` / `track_anthropic` |
| `langchain` / `langgraph` | `OpikTracer` callback |
| `crewai` / `dspy` / google-genai / bedrock / `llama_index` / `litellm` | `track_crewai` / `OpikCallback` / `track_genai` / `track_bedrock` / `LlamaIndexCallbackHandler` / `OpikLogger` |
| TS: `opik-openai` / `opik-vercel` / `opik-langchain` | `trackOpenAI` / `OpikExporter` / `OpikCallbackHandler` |

Full list: [`../opik/references/integrations.md`](https://raw.githubusercontent.com/comet-ml/opik-skills/main/skills/opik/references/integrations.md) (the `opik` skill). If it is unreachable, read <https://www.comet.com/docs/opik/integrations/overview> — never settle for manual spans on a framework that has a native integration just because the reference was unreachable. If the project is **already instrumented**, audit and add only what's missing — do not re-instrument.

### 2. Install the Opik package (by default)
Add **only** the required Opik package(s) via the repo's detected package manager (pip / uv / poetry / npm / pnpm / yarn), through normal project conventions. **Preserve the lockfile**; do not run generic upgrades; do not install globally; treat unusual lifecycle scripts cautiously. Surface it as a change (e.g. "added `opik` to `pyproject.toml`"). If the environment blocks installation → **Blocker** with the one exact command.

### 3. Configure Opik and create the project
- **Settings from the prompt:** store them once, before you run anything, so that no command carries the key: in `~/.opik.config` (`[opik]` section: `api_key`, `workspace`, `project_name`, `url_override`) when that file does not exist yet, else in the project's `.env` when the app already loads one and git ignores it (load it with `set -a; . ./.env; set +a`). If neither fits, ask before you replace an existing `~/.opik.config`. Never put the key in source code, a committed file, or a command or message you show — write `***`.
- **No settings in the prompt:** if `~/.opik.config` exists or `OPIK_API_KEY` is set, use it as-is. Otherwise run `opik configure` (Python) / the `opik-ts configure` CLI from the [TypeScript SDK docs](https://www.comet.com/docs/opik/reference/typescript-sdk/overview) (TypeScript). Only add project-local `.env` vars if the project **already** uses that pattern. Never introduce a second config mechanism; never copy secret values between mechanisms.
- **Verify the config before instrumenting:** Python: `opik healthcheck` (config, install, backend and workspace). TypeScript: the project call below is the check. A failure, or a 401/403, is a Blocker: fix the key, workspace or URL before adding any tracing.
- **Create the project now** (get-or-create; 409 means it exists). The onboarding page shows "connected" as soon as it exists.
  - Python:
    ```python
    import opik
    from opik.rest_api.core.api_error import ApiError

    client = opik.Opik()
    try:
        client.rest_client.projects.create_project(name=client.project_name)
    except ApiError as error:
        if error.status_code != 409:
            raise
    ```
  - TypeScript: `await client.api.projects.createProject({ name: "<project>" }).catch((e) => { if (e.statusCode !== 409) throw e; });`

### 4. Add the minimum tracing
Decision policy, in order:
1. Prefer the **framework-native integration** for provider LLM spans. **Each model call needs an `llm` span** — `@opik.track` on the top function alone gives none, and the onboarding page then warns "No LLM calls in the trace". With no supported provider (a local model, a raw HTTP call), put `@opik.track(type="llm")` on the function that calls the model. Never add an `llm` span where no model is called.
2. Add manual `@opik.track` spans only for orchestration/tools the integration doesn't cover (`type="tool"` / `"llm"` / `"guardrail"`). A bare `@opik.track` produces the default span type, **`general`** — the right choice for an entrypoint/orchestrator.
3. Never instrument the same operation twice (no `@opik.track(type="llm")` on top of `track_openai`).
4. Mark **one entrypoint per independently-runnable agent/service** — not necessarily one per repo.
5. Decorator order relative to framework decorators (e.g. `@app.route`) is **framework-dependent** — verify per framework; do not assume a universal order.
6. Scripts: flush at the end (`opik.flush_tracker()` / `await client.flush()`). LiteLLM inside `@opik.track`: pass `metadata={"opik": {"current_span_data": get_current_span_data()}}` or traces orphan.
7. If the app passes its own `project_name` (to `track`, `OpikTracer`, the client), make it match the configured project, or the trace lands elsewhere.

Make the **smallest change** that lets one representative path emit a trace.

### 5. Run a safe representative path
Infer a safe command — prefer an existing **test, example, or dev script**, then a bounded single-request entrypoint. **Never** run anything that looks like production or does irreversible/expensive work (writes, emails, purchases, mass API calls). If no safe path is inferable → **Blocker** ("which dev command safely exercises this agent?"). Print the command, then run it. If the app calls a model, prefer a path that does.

If the run needs an **LLM provider credential** (e.g. `OPENAI_API_KEY`) and it's absent, that's a Blocker — the app can't produce a trace. Note some SDK clients raise at **construction** (module load), before any span runs, so there is **no partial trace** to wait on: return blocked with the one next step, don't wait on a flush that never happened.

### 6. Verify ingestion
Confirm a trace actually arrived — don't assume. **Prefer the SDK for verification**: it's already installed as part of instrumenting (zero extra moving parts), whereas the Opik MCP is optional and may not be connected.

The SDK read of one trace and its spans: **SDK check** in [`references/verify-ingestion.md`](https://raw.githubusercontent.com/comet-ml/opik-skills/main/skills/opik-instrument/references/verify-ingestion.md).

To find the newest trace instead of using a known id, use the client's trace search (e.g. `search_traces`) scoped to the project. Optionally, if the Opik MCP is connected, `list` recent traces then `read` the newest.

Traces are asynchronous — allow a few seconds after the run and make sure the flush ran.

**Verify coverage, not just arrival.** A trace arriving is necessary but not sufficient — batching can silently drop or truncate spans, so a trace can land *incomplete* and still look fine. Before reporting `verified`:
- **Count vs. expected.** Compare `len(spans)` (the `search_spans` call in the SDK check, `project_name` included) against the call sites you instrumented on the path you ran (entrypoint + each traced tool/LLM). Fewer spans than expected means spans were dropped — do not report `verified`.
- **Every span is well-formed.** Each span has a non-empty `name` and `type`; LLM spans carry input/output (and usage where the integration provides it). A span returned with an empty `name`/`type` is the batching-race symptom in the SDK check's traps, not a real span.
- **LLM calls captured.** If the path called a model, the trace's `llm_span_count` is above 0; zero means a missing integration, so fix it before reporting `verified`. If the app calls no model, zero is correct: say so in the report.

**With the Opik MCP connected, verify there instead.** `read(entity_type="trace", id=tid)` returns `{trace, spans, spansTruncated}` with the span tree inlined (up to 200 spans), so both checks above run over that one call, no script needed: count the spans against the instrumented call sites, and confirm each has a `name`/`type` and the LLM spans carry input/output. If `spansTruncated` is true, count with the SDK instead. The SDK stays the default because it is already installed; the MCP is the shortcut when it is there.

If the trace is empty, partial, or has unnamed spans, check **Common ingestion traps** in the same file before changing the instrumentation.

### 7. Comment on the verified trace
Once the checks pass, add one comment to that trace saying what you checked, e.g. `Checked by <agent>: 4 spans, 2 LLM calls (openai), input and output present.` No secrets. The onboarding page shows "Agent checked the trace" when it sees it.
- Python: `client.rest_client.traces.add_trace_comment(tid, text=note)`
- TypeScript: `await client.api.traces.addTraceComment(tid, { body: { text: note } })`
- MCP connected: `write` with operation `comment.create`; `schema("comment.create")` gives its input.

### 8. Report
Return a short human result + the trace link (see **Output**), then make the single expansion offer.

## Blockers

When you genuinely can't proceed, stop at the **earliest** blocker and return **exactly one** next step — never a checklist — and still report the changes already made (`blocked` carries `changes`). An unsupported language or shape is `unsupported` and modifies nothing. Examples:
- "Run `opik configure`, then rerun `/opik-instrument`."
- "Install dependencies with `uv sync`, then rerun `/opik-instrument`."
- "Which dev command safely exercises this agent?"
- "Instrumented and installed, but the run needs a provider credential — set `OPENAI_API_KEY` (or the relevant provider key) and rerun."
- "Instrumented and ran, but this environment can't query Opik — open the project and confirm trace `<id>` arrived."

## Expansion — after the trace lands (one offer, not a funnel)

Do **not** migrate prompts, add threading, or broaden spans during activation. After verification, make a **single consolidated offer** of what you found, e.g.:

> Tracing is verified. I also found ways to deepen it: 3 Prompt Library candidates, missing conversation threading, and 2 untraced tools. Expand?

If you read this skill from its URL rather than an installed copy, add the full Opik skills pack to that offer (it debugs, evaluates and tests the agent next). Its install command is under **Install** in <https://raw.githubusercontent.com/comet-ml/opik-skills/main/README.md>; run it only when the user agrees, as it installs for every project.

When you add threading and the app already knows its stage (e.g. an `APP_ENV` or `NODE_ENV` value), set `environment` on the traces too, or `OPIK_ENVIRONMENT`. A thread takes the environment of its first trace, so every turn must use the same value. Never encode the stage in tags or metadata.

## Output

**User-facing:** a short human message — what was instrumented, the trace link, and the one expansion offer (or, if blocked, the single next step plus what changed). Not raw JSON.

**Underneath** (for composition / evals), a small state model, with its invariants: [`references/output-shape.md`](https://raw.githubusercontent.com/comet-ml/opik-skills/main/skills/opik-instrument/references/output-shape.md).

## Examples

Worked runs (no LLM framework, OpenAI, already instrumented): [`references/examples.md`](https://raw.githubusercontent.com/comet-ml/opik-skills/main/skills/opik-instrument/references/examples.md).

## Anti-patterns
Double-wrapping (integration + manual span on the same call); a model call with no LLM span, or an LLM span with no model call; orphaned LiteLLM traces (missing `current_span_data`); missing flush in scripts; overwriting or duplicating config; the API key in code or output; **running an unsafe/production path just to force a trace**; broad dependency upgrades when only `opik` is needed; migrating prompts during activation.

## References

SDK detail lives in the `opik` skill: [`../opik/references/tracing-python.md`](https://raw.githubusercontent.com/comet-ml/opik-skills/main/skills/opik/references/tracing-python.md), [`../opik/references/tracing-typescript.md`](https://raw.githubusercontent.com/comet-ml/opik-skills/main/skills/opik/references/tracing-typescript.md), [`../opik/references/observability.md`](https://raw.githubusercontent.com/comet-ml/opik-skills/main/skills/opik/references/observability.md), and the integrations list in step 1.

If they are unreachable, say so in the report and use <https://www.comet.com/docs/opik/> rather than working from memory.
