---
kind: context
flow: build-dashboard
symptom: "schema() answers are compact JSON, about half the characters of main's indented answers with the same content"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/server/tools/schema.py
---
Compare content, not bytes, against a build from before OPIK-9266.
