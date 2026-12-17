---
kind: context
flow: errors-last-hour
symptom: "list('trace', filters='error_info is_not_empty') matches trace-level errors only; failed tool spans under a clean trace do not match"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/oql_fields.py
---
Same on main. Ask list('span') for span errors.
