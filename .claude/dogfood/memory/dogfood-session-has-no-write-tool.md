---
kind: context
flow: all
symptom: "the headless dogfood session offers list, read, read_skill and schema, but no write tool, on both servers"
decided: 2026-12-02, found by /dogfood, OPIK-9529
recheck_when: scripts/dev/install_branch.py
---
Write probes cannot run there; test a write change with the hermetic suite or a live script instead.
