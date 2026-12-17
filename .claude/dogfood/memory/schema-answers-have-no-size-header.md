---
kind: context
flow: build-dashboard
symptom: "schema() answers carry no size header on either build"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/writes/schema_tool.py
---
Estimate their size from the answer's length.
