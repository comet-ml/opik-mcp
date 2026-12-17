---
kind: backlog
flow: read-dashboard
symptom: "read('dashboard', <name>) with more than ten identical-name matches ends 'narrow the name to see them', though only project_name narrows them"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/paging.py, src/opik_mcp/read_list/entities/dashboard/listing.py
---
The text comes from the shared short_list helper that every entity's several-match refusal uses.
