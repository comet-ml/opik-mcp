---
kind: backlog
flow: read-dashboard
symptom: "read('dashboard') gives each widget's raw config (metric keys, x/y/w/h) with no plain-words line per widget and no grid width"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/dashboard/structure.py
---
An agent has to read the skill's widgets.md to say what each widget charts.
