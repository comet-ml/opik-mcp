---
kind: backlog
flow: project-health
symptom: "read('project') lists experiment_metadata_keys sampled from every experiment in the workspace, for every project: a project with its own experiments gets the same keys and sampled_from as one with none"
decided: 2026-12-17, found by /dogfood, OPIK-9266
recheck_when: src/opik_mcp/read_list/entities/project/vocabulary.py
---
Same on main. The backend's experiment filters have no project field, so the sample cannot be narrowed to the project.
