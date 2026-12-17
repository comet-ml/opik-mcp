# dashboards

## Purpose

This feature lets an agent read, list, create and edit Opik dashboards: the
workspace's own dashboards and each project's. An edit covers the name,
description, sections and layout: widgets of any type are moved, resized,
retitled and removed. It answers what a read of a dashboard shows, how an edit
reaches a document the backend stores as one blob, and what this server
refuses so that the Opik UI can still open what an agent wrote. Adding widgets
and editing a widget's config are not available yet; they are done in Opik.

## What it does now

### Listing and reading

`list('dashboard')` returns the workspace's dashboards. With `project_id` or
`project_name` it returns that project's dashboards instead.

- `name` is a case-insensitive substring match, as on the Opik UI.
- Each row has the description, the kind (`workspace` or `project`), the
  project, how many sections and widgets the dashboard holds (`section_count`,
  `widget_count`, named as the other entities name counts, so they are not
  read's `sections`), and the last update. The counts come from the config the
  list endpoint already returns.
- The page ends with the template of a row's UI link, chosen by the page's
  kind: a workspace dashboard opens at the workspace address even when its
  record names a project. A workspace page, empty or not, also says it holds
  workspace dashboards only and that a project's are listed with
  `project_name`.

`read('dashboard', id)` takes a UUID, `opik://dashboards/<id>`, a pasted
dashboard link of either kind, or a name.

- The backend keeps the two kinds on two paths, and an id answers on its own
  kind's path only, so a read by id tries the workspace path and then the
  project path, then looks up the project's name: up to three calls. A miss on
  both is one "not found" with the `list` call to use. A list row is the whole
  record, so a name that matches one dashboard is read from the search's row:
  two or three calls, the two searches (with a project, the one search and
  resolving a `project_name`), then one more for the project's name when the
  dashboard names a project. The root passes what
  a search learned to the fetch through a candidate's `fetch_args`, and the
  fetch looks the project's name up from the row's own project, so a name read
  answers exactly as an id read does.
- A name is looked up among the project's dashboards when the call names one.
  Otherwise two calls search the workspace's dashboards and every project's
  (the backend lists them without a `project_id`), and a miss names both
  places searched. Each search takes up to 100 matches, since the backend
  lists the newest first and names share prefixes. A name matched exactly,
  ignoring case, wins wherever it sits; several exact matches, the same name in
  the workspace and a project included, come back as candidates and nothing
  else. With no exact match, every match is a candidate, and a search that
  holds more matches than it returned says how many there are and shows the
  newest ten. A candidate from a search of every place says where it is:
  `workspace`, `project <id>`, or no project.
- The answer is the structure: name, description, kind, project,
  created and updated time and user, `config_version`, and each section with
  its widgets. A widget is returned as stored (`id`, `type`, `title`,
  `config`, any other key) with its `layout` entry `{x, y, w, h}`. No widget
  value is computed and no query runs; a custom widget shows its stored config
  only. The configs stay in the default read: for nine chart and stat widgets
  they are about 200 of 1,300 tokens, and an edit needs them.
- A config is returned as stored, with a `configNote` that says what the Opik
  UI does with it on open (`migrateDashboardConfig`): one with no version or a
  whole version below 4 is an older format it upgrades; one that is not an
  object it opens empty; any other version is one this server does not know.
- A project dashboard with no project, which the backend lists under every
  project, has no link; the read says why in `url_absent`.

### Writing

`write('dashboard.create', …)` makes a dashboard.

- It is a project's (`project_id` or `project_name`) or the workspace's
  (`workspace=true`). Neither, or both, is refused so that the agent asks.
- `project_name` is resolved before the write: the backend creates a project
  it does not find by name. A `project_id` is sent as given; the backend's
  refusal of an unknown one comes back as a backend error.
- `sections` are titles in order, each its own; the default is one section,
  Overview, as the UI makes. The answer has the link.

`write('dashboard.update', …)` changes a dashboard by id, its UUID only: a
name, link or opik:// URI is refused saying to find the id with
`read('dashboard', …)` first. Every field is
optional and only what is sent changes; a call with nothing in it, or whose
every value the dashboard already has, is refused (`update_empty`) and sends
nothing. An empty `description` clears the stored one.

- `name`, `description`.
- `sections`: an entry with an `id` renames that section, named by its id or
  a title one section has; one without adds a section. `remove_sections`
  removes sections and their widgets. The last section cannot be removed.
- `widgets`: an entry with an `id` changes that widget: its `section` (move),
  `size`, `position`, `title` or `subtitle`. An entry without an `id`, or
  with a `type` or `config`, is refused as not available yet.
  `remove_widgets` removes widgets of any type.
- A widget section is named by id or title, a section added in the same call
  by title. Section titles the call sets must be distinct from every title the
  dashboard ends with (`section_exists`); titles of sections the call removes
  are free again, and two sections can swap titles.
- A section named twice in one call is refused (`section_repeated`); a section
  sent with its own stored title is no rename, even where the UI saved two
  sections of that title.
- A widget named twice, or both changed and removed, is refused
  (`widget_repeated`). Removing an id the stored config repeats removes every
  copy, and `removed_widgets` lists each.
- Every change to one dashboard goes in one call, and
  `schema('dashboard.update')` says so: two calls on the same dashboard at once
  both read it and the second overwrites the first. One call takes any number
  of changes.

The call is resolved against the state it ends in. What an update does, in
order:

1. Read the dashboard. A missing one is refused. When the update touches
   sections or widgets, a config with no version or a whole version below 4 is
   refused as an older format to open in Opik once (`config_outdated`); a
   config that is not an object (Opik opens it empty), or any other version, is
   refused as one this server does not change (`config_unknown`). A name or
   description only update goes through. The read side states the same rule.
2. Check what the call removes exists, and that nothing it removes is also
   edited or named as a target.
3. On a copy of the stored config: remove the widgets named in
   `remove_widgets`, so their places are free; add and rename sections; change
   widgets, a resize without a position taking effect in place; remove
   the sections named, so a widget can move out of one first; then place the
   widgets that need a place (see Layout). Unknown keys in the config survive
   the write.
4. Send with `PATCH` only what differs from the stored dashboard: the name or
   description when changed, and the whole config when it changed. Sections
   the update did not touch are sent exactly as read.

Anything refused in steps 1 to 3 sends nothing. The answer has the link, a
`changed` list of every real difference from the stored dashboard (sections
added, renamed or removed; per widget its section, title, subtitle (set or
cleared), its size and its place after compaction,
including a neighbour a resize pushed, or the place a widget stored without one
was given; a title two widgets share is followed by the widget's id), after
it a line for each widget asked for below the others with the row it sits at
(a note only: a call whose widgets all pack back to where they were changes
nothing and is `update_empty`), `removed_widgets` with each widget
`remove_widgets` named in full (settings, layout entry and section) and each
widget of a removed section by section, id, type and title,
`removed_sections`, and a note to reload the
dashboard if it is open in a browser. A dry run checks the input only and
makes no read. Its note says where the live request differs from the preview:
an update always says the path shown is a workspace dashboard's and a project's
is known only once the dashboard is read; one that touches sections or widgets
also says the live body carries the whole config with the change applied, and
that ids, sections and overlaps are checked when it is sent. A create says a
`project_name` becomes the project's id.

### Layout

A section's layout is the UI's six-column grid.

- A section is named by its id, or by its exact title (titles match
  case-sensitively); `remove_sections` takes ids only.
- Sizes follow each type's minimum; the custom widgets' minimums (`view` 1×1,
  `ollie_chart` 2×3) are not in the schema, which describes the five built-in
  types.
- Places are settled in fixed steps after every other change of the call, so
  the order of a call's entries does not matter:
  1. A resize without a position takes effect where the widget is.
  2. Each exact `position` is checked against the other exact ones and every
     widget that keeps its place, at its new size; covering one is refused
     (`widgets_overlap`), naming it by title and the moved one by its entry
     too.
  3. Widgets moved to another section without a position go where the Opik UI
     adds a widget (`findFirstAvailablePosition`): the leftmost run of columns
     whose tallest column is lowest, so a gap under a widget is not filled.
     They go in their dashboard order.
  4. The touched sections are compacted. A widget given an exact position must
     still be at its column: one the other changes would push down is refused
     (`widgets_overlap`) naming what is in the way and the row to ask for, and
     one asked for below the others sits where the grid packs it, which the
     answer says. As react-grid-layout's `compactItem`, a widget starts no
     lower than the bottom of those above it.
- A resize without a position keeps the widget's `x` unless the new width
  runs past the sixth column, when `x` moves left just enough. Compaction then
  settles the section top to bottom, left to right (stored order on a tie):
  of two widgets that now overlap, the one later in that order moves down,
  which can be the resized widget itself. A neighbour with an
  exact position in the same call is never moved: the call is refused, as in
  step 2.
- Sizes are refused outside the type's minimum and the grid (6 columns, 12
  rows).
- A section the update touches (a widget in it changed, moved or removed, or
  the section renamed) is compacted upwards. Where no widgets overlap, this is
  the layout the UI's grid makes, so the page renders it as stored. Where a
  resize or a stored layout leaves widgets overlapping, the result can differ
  from the UI's: react-grid-layout first pushes the later widgets down in a
  cascade and lifts only a widget that no longer collides, while this server
  places each widget at the first free row; the result never overlaps, and
  the page keeps it, though a widget can end on another row than a drag in
  the UI would give. A widget of such a section stored without a place gets
  the one the UI's grid gives it on load: x 0 below the others, at its type's
  minimum size (react-grid-layout adds a child it has no item for at the
  bottom, and the editor's `normalizeLayout` sizes it).

### What it costs

- The surface grows only by the entity and operation names and a clause each
  on `read`, `list` and `write`; the fields sit behind `schema()`.
- `schema('dashboard.create')` answers about 1.7 KB and
  `schema('dashboard.update')` about 4 KB, sent as compact JSON. The schema
  carries no per-property titles.
- A read of a dashboard with nine chart and stat widgets is about 1,300
  tokens, one with a single widget about 400. A list row costs about 40 to 75
  tokens by the
  length of its name and description, a project's row more than a
  workspace's: forty workspace dashboards are about 1,700 to 2,600 tokens,
  forty of a project's about 2,300 to 3,100. A page holds 25 rows unless
  `size` asks otherwise.

## How it works

- Reads: `src/opik_mcp/read_list/entities/dashboard/` (`__init__.py` the
  handler and links, `listing.py` the list and the name search,
  `structure.py` the config as sections of placed widgets) over
  `src/opik_mcp/client/dashboard.py`.
- A name search inside a project needs the caller's scope, which the root
  read tool passes only to a handler that sets `search_takes_project`.
- Writes: `src/opik_mcp/writes/operations/dashboard/`. `models.py` holds the
  input models only; `edit.py` resolves an update against the state it ends
  in, builds a new config, refuses, and describes the changes; `layout.py` is
  the grid and the widget types' sizes; `base.py` holds the config's JSON type
  and the one refusal.
- The config's age (current, older, unknown, not an object) is one rule in
  `read_list/entities/dashboard/structure.py`, used by the read and the write.
- `prepare_fn` resolves a create's project, or reads the dashboard and
  computes the new config, and returns what it found (`Created` for a create,
  `Prepared` for an update, in `edit.py`); the dispatcher hands that object
  unopened to `build_fn` and `decorate_fn`. A dry run never reaches
  `prepare_fn`, so both build from the input alone.

## Decisions

- No dashboard delete: an agent removing a user's dashboard is not worth the
  risk, and the UI does it in two clicks (2026-12-16, OPIK-9266).
- No per-widget operations: widgets and sections are part of editing the
  dashboard, as with prompts and annotation queues (OPIK-9266).
- Partial update with explicit removal, the shape most observability tools'
  dashboard APIs use; anything not sent stays as it was (OPIK-9266).
- The dispatcher's default dry run, with a note, rather than a preview that
  reads the dashboard: a full preview needs a framework change (2026-12-16).
- Config field names are the UI's camelCase, so a read's config can be edited
  and sent back as is (OPIK-9266).
- A write answer carries a summary of the dashboard (id, kind, project, and the
  name and section ids the backend sent back) in place of `backend_body`,
  which for a dashboard is the stored record with its whole config: a write
  would otherwise repeat the dashboard it just changed. The summary never
  carries a field the backend did not send (OPIK-9266).
- Last write wins. The backend has no version check, and an open dashboard tab
  autosaves its own copy, so every update answer says to reload it; a new
  dashboard has no open tab to warn about (OPIK-9266).

## Proven by

- Client calls: `tests/client/test_dashboard.py`.
- Reads, lists, names, links, older configs: `tests/read_list/test_dashboard.py`.
- The name search scope: `tests/read_list/test_name_search_scope.py`.
- Edits, layout and refusals, and an edit resolved against the state it ends
  in: `tests/writes/test_dashboard_edit.py`.
- Writes through the dispatcher: `tests/writes/test_dashboard.py`, and over
  stdio and HTTP `tests/hermetic/writes/test_dashboard.py`.
- The description's claims: `tests/hermetic/test_description_claims.py`.
- Backend errors around the write, odd stored layouts, repeated ids, older
  configs on a name-only update:
  `tests/writes/test_dashboard_backend.py`. Every refusal through the
  dispatcher: `tests/writes/test_dashboard_refusals.py`.
- Random edit sequences keep the grid valid, and any order of a call's entries
  gives the same result: `tests/writes/test_dashboard_layout_properties.py`.
- Against a real Opik: `tests/live/test_dashboards.py`.

## Log

- 2026-12-17: shared groundwork: a name search's candidate can carry `fetch_args` for the fetch, a name search can take the caller's project, and `prepare_fn` can hand any object to the later hooks (OPIK-9266).
- 2026-12-17: dashboards readable and listable, by id, link or name, for workspaces and projects, so an agent can find and inspect them (OPIK-9266).
- 2026-12-17: `dashboard.create` and `dashboard.update` with sections and layout, placed as the Opik UI places them, so an agent can build a dashboard's structure without the UI (OPIK-9266).
