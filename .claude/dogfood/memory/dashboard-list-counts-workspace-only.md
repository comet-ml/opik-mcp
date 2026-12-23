---
kind: context
flow: list-dashboards
symptom: "list('dashboard') with no project counts workspace dashboards only; 'how many dashboards' also needs each project's list"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/dashboard/listing.py
---
The answer's hint names list('dashboard', project_name=…).
