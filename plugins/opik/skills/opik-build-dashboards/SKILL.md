---
name: opik-build-dashboards
description: Build and change Opik dashboards — a project's dashboard or the workspace's — with sections and the built-in widgets (trace, thread and span metrics over time, stat cards, markdown notes, experiment score charts and leaderboards), placed on the dashboard grid. Writes through the Opik MCP when connected, the Opik SDK otherwise. Returns the dashboard's link and what changed. Use for "make a dashboard for this project", "add a cost chart to my dashboard", "put latency and errors side by side", "add an experiment leaderboard", "reorganise this dashboard into sections", "remove this widget". Not for a one-off question about a project's numbers or why one moved (use diagnose or explain), or for comparing two runs (use compare); custom HTML charts are built with Ollie in Opik.
compatibility: Tested with Claude Code; works with any Agent Skills-compatible host (Cursor, VS Code Copilot, Codex). Requires Opik configured and a project with traces. Without the MCP, it needs the Opik SDK `opik>=2.0.67`, which reaches workspace dashboards only.
metadata:
  last_updated: "2026-12-17"
  source_commit: "a2c480f8b6d0579119db5653d71020137804a8bd"
  argument-hint: "[what the dashboard should show, or a dashboard name or link; optional project]"
---

# Build Dashboards — Widgets From What the Project Records

**Definition of done:** the dashboard exists with every widget the user asked for, the write returned `ok`, and the answer carries the dashboard's link and what changed. Widgets name the project's **real** score names, usage keys and experiments, never guessed ones. If a write is refused, fix what the refusal names and retry once; if it is refused again, stop at the **first** genuine blocker and return **exactly one** next step.

Operate: **look up names first, place only what was asked, never empty a dashboard to delete it.** This skill writes to Opik only and changes no application code.

With the Opik MCP connected, use the calls below. Without it, use the Opik SDK as `references/sdk.md` describes, and tell the user what that path cannot do (a project's own dashboards, exact places, the checks the MCP makes). Say which one you used.

## Inputs

`/opik-build-dashboards <what to show>` ("cost and latency of the support bot", "how the last experiments compare"), `/opik-build-dashboards <dashboard name, id or link>` (change that dashboard), or a request to move, resize or remove widgets. Infer the rest; optional overrides: project (default: the one the user named or is working in) · workspace dashboard (only when the user wants several projects together).

## Activation — the only in-scope work

### 1. Find or decide the dashboard
- An existing one: `list('dashboard', project_name=…)` lists a project's, `list('dashboard')` the workspace's; `read('dashboard', name_or_id_or_link, project_name=…)` returns its sections and each widget's id, type, title, settings and place.
- A new one belongs to a project unless the user asked for several projects together; if it is not clear which, ask.

### 2. Look up what the widgets will name
When a widget names a score, a usage key or an experiment, or a workspace widget needs a project id, look it up first: `read('project', <name>)` returns the project's id, score names and usage keys; `list('score_name', project_name=…)` has the names it does not list; `list('experiment', …)` the experiments, with their ids. A plain cost or latency chart needs none of this. Then choose the widgets with `references/widgets.md`.

### 3. Write
- New: `write('dashboard.create', {name, description?, project_name | workspace: true, sections?: [{title}], widgets?: [...]})`.
- Change: `write('dashboard.update', {id, name?, description?, sections?, widgets?, remove_widgets?, remove_sections?})`. `id` is the UUID a read or list returns; for a name or link, `read('dashboard', …)` first. In `widgets`, an entry with an `id` changes that widget (its `section`, `size`, `position`, `title`, `subtitle`, or the `config` fields sent); an entry without one is a new widget `{type, title, section?, size?, position?, config}`. A widget's `section` is named by id or by exact title, a section added in the same call by its title; a section to rename is named by id or by its exact stored title; `remove_sections` takes ids.
- Send every change to one dashboard in one call: two calls on the same dashboard at once overwrite each other.
- Changing a widget's `metricType` clears its filters, picks and breakdown unless the same change sends them: send back the ones that still fit, from the widget's settings.
- `schema('<the operation you call>')` has every field of each widget type, with an example. Leave `position` out unless the user asked for a place: the server puts a widget where the Opik UI would, and a place below the others moves up to where the grid packs it, which `changed` says.
- Every widget moves, resizes, takes a title and subtitle and is removed the same way. Creating a custom widget (`view`, `ollie_chart`) or sending one's `config` is refused with a fixed sentence; pass it on as written.

### 4. Hand over
The write's answer has the link and `changed`, each added widget with its id; an update's also has the full settings of each widget removed by id, the id, type and title of a removed section's widgets, and the reload note. The MCP checked the write, so no read-back is needed. On the SDK path, read the dashboard back once (`board.reload()`). Give the link, the changes, what was removed (with the settings the answer returned, for a widget removed by id), and tell the user to reload the dashboard if it is open in a browser: an open page saves its own copy over the change.

## Blockers

Stop at the **earliest** and return **exactly one** next step:
- The Opik MCP is connected but offers no `write` → "This session can read Opik but not change it; allow the Opik MCP's write tool, then rerun." Do not fall back to the SDK.
- "Connect the Opik MCP or run `opik configure`, then rerun `/opik-build-dashboards`."
- "Should this go on a project's dashboard or the workspace's? Pass the project, or say workspace." (the `place_missing` refusal)
- `config_outdated` → "Open this dashboard in Opik once, which upgrades it, then rerun."
- `config_unknown` → "This dashboard's format is one this server does not know; change it in Opik."
- `last_section` → when the request makes clear which section replaces the last one, add it in the same call and retry; otherwise "A dashboard keeps at least one section; add the new one in the same request."
- The custom-widget refusal → its sentence, as the answer gives it.
- SDK path, a project's own dashboard asked for → "A project's dashboards need the Opik MCP; connect it, or use a workspace dashboard."

## Output

**User-facing:** a short message — the dashboard as a link, what changed (one line each), what was removed as the answer listed it, the reload note, the next edits that fit. Not JSON, not the config.

**Underneath**, one shape:
- `status`: `saved` | `blocked`
- `dashboard`: `id`, `name`, `kind`, `url`
- `changed`: the lines the write returned
- `removed`: the widgets and sections removed, as the write returned them
- `source`: `mcp` | `sdk`
- `next_step`: exactly one

Invariants: `saved` means the write returned `ok`; every widget names only scores, keys and experiments looked up first; `blocked` carries exactly one `next_step`; every path leaves the codebase unchanged.

## Examples

A new dashboard, an edit, a refusal and a blocked run: `references/examples.md`.

## Anti-patterns
Guessing a score name, usage key or experiment id instead of looking it up; setting a `position` nobody asked for; removing every widget or section to "delete" a dashboard; reporting success without the dashboard's link; writing a custom widget's config by hand; reading the whole dashboard back after an MCP write.

## References

`references/widgets.md` — which widget answers which question, each type's options and the pairings the Opik UI allows, and how to lay a dashboard out. `references/sdk.md` — the Opik SDK path when the MCP is not connected, and what it cannot do. `references/examples.md` — worked runs. Score names, usage keys and the project read live in the `opik` skill, installed beside this one: `../opik/SKILL.md` (**How a project is doing**) and `../opik/references/observability.md`. If that skill isn't installed, use <https://www.comet.com/docs/opik/> rather than working from memory.
