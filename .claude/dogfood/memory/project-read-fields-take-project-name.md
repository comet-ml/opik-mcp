---
kind: context
flow: project-health
symptom: "read('project', <name>, fields=['name']) is refused; a project read takes 'project.name', and 'url' only when asked for by name"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/read_tool.py
---
Same on main; the refusal lists the valid paths.
