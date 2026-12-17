---
kind: backlog
flow: whats-broken
symptom: "an empty agent_insights_issue list suggests write('agent_insights_job.enable'/'trigger') in a session that offers no write tool"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/agent_insights_issue/state.py
---
Same on main. Seen in a read-only dogfood session.
