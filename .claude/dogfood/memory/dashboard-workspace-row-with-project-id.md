---
kind: context
flow: list-dashboards
symptom: "some workspace dashboards carry a project_id next to kind=workspace and do not appear in that project's list"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/dashboard/listing.py
---
Locally these are the backend's experiments-type dashboards; the project_id is shown as stored.
