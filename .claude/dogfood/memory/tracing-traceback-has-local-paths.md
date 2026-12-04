---
kind: backlog
flow: tool-tracing
symptom: "with tool-call tracing on in a local install, error_info.traceback holds absolute file paths, including the home directory and username"
decided: 2026-12-02, found by /dogfood, OPIK-9529
recheck_when: src/opik_mcp/tool_tracing.py
---
The hosted image's paths are /app/.venv/..., so only local installs are affected; paths relative to site-packages or the package would remove it.
