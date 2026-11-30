---
last_updated: "2026-11-30"
source_commit: "2.0.0"
---

# Examples

**Normal — no LLM framework.** A Python script with a `retrieve()` tool and a local `generate()`. No provider to wrap → add `@opik.track(type="tool")` on `retrieve`, `@opik.track(type="llm")` on `generate` (the trace needs an LLM span), bare `@opik.track` (→ `general`) on the entrypoint, flush in `__main__`; install `opik`; run it; confirm the `general → tool → llm` trace via the SDK; comment on it; return the link. → **`verified`**.

**Framework — OpenAI.** `from openai import OpenAI`. Use the native integration: `client = track_openai(OpenAI())`; **leave the LLM-calling function undecorated** (the integration traces it); mark the entrypoint; install `opik`; run; verify and comment on the trace. If `OPENAI_API_KEY` is missing, `OpenAI()` raises at construction → **`blocked`**: "set `OPENAI_API_KEY`, then rerun" (report the edits already made).

**Already instrumented.** `@opik.track` / `track_openai` already present. Audit only — add a missing entrypoint or flush, do **not** re-instrument; run + verify. → **`already_verified`**.
