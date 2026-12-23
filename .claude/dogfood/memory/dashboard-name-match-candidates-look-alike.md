---
kind: backlog
flow: read-dashboard
symptom: "read('dashboard', <name>) candidates give their place as a project id, not the project's name, and two in the same project still look identical"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/dashboard/listing.py
---
The project's name, or a widget count or last_updated_at, would tell them apart.
