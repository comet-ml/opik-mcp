---
kind: backlog
flow: build-dashboard
symptom: "schema('dashboard.create') on a build without dashboards suggests score.create"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/writes/schema_tool.py
---
Seen on main. The suggestion matches the .create suffix only.
