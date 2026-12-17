---
kind: backlog
flow: read-dashboard
symptom: "read('dashboard', <name>) with several matches lists candidates by id and the same name only, so they cannot be told apart"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/dashboard/__init__.py
---
A widget count or last_updated_at per candidate would tell them apart.
