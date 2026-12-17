---
kind: backlog
flow: compare-experiments
symptom: "the compare header prints 'avg cost 0; p50 0 ms' for runs that recorded no cost or duration"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/dataset
---
Same on main. Missing should read as not recorded, not zero.
