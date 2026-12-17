---
kind: backlog
flow: build-dashboard
symptom: "opik-build-dashboards has no stop for a session where the MCP is connected but write is not offered, so its SDK path could still write"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: plugins/opik/skills/opik-build-dashboards/SKILL.md
---
Seen in a read-only dogfood session; the agent stopped on its own.
