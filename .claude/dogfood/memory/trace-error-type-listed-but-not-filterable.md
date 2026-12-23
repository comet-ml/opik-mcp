---
kind: backlog
flow: errors-last-hour
symptom: "list('trace') names error_info.exception_type among the available fields, but a filter on it is refused with 'error_info does not take a key'"
decided: 2026-12-18, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/oql_fields.py
---
Same on main. The field can be projected with fields=[…], not filtered on; the two lists should say so or agree.
