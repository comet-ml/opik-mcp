---
kind: backlog
flow: list-dashboards
symptom: "list('dashboard', project_name=…) shows a project dashboard that names no project under every project, and the row does not say so"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/dashboard/listing.py
---
Opik's UI lists it under every project too; only read('dashboard') explains it, through url_absent.
