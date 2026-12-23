# dashboards

## Purpose

This feature lets an agent read, list, create and edit Opik dashboards: the
workspace's own dashboards and each project's. An edit covers the name,
description, sections and layout, and the five built-in widget types. It
answers what a read of a dashboard shows, how an edit reaches a document the
backend stores as one blob, and what this server refuses so that the Opik UI
can still open what an agent wrote. Custom widgets (`view`, `ollie_chart`)
are coming soon here: they can be moved, resized, retitled and removed like any
widget, but they are created, and their config edited, with Ollie in Opik.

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
  Overview, as the UI makes. `widgets` take the same form as a new widget in
  an update. The answer has the link and `changed`, one line per widget added
  with its type, id and place.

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
  `size`, `position`, `title`, `subtitle`, or a partial `config` whose fields
  replace the stored ones. An entry without an `id` is a new widget of one of
  the five built-in types. `remove_widgets` removes widgets of any type.
- A widget section is named by id or title, a section added in the same call
  by title. Section titles the call sets must be distinct from every title the
  dashboard ends with (`section_exists`); titles of sections the call removes
  are free again, and two sections can swap titles.
- A section named twice in one call is refused (`section_repeated`); a section
  sent with its own stored title is no rename, even where the UI saved two
  sections of that title.
- An existing widget's `type` cannot be changed (`widget_type_fixed`); sent
  back equal to the stored type, as a read returns it, it is ignored; a
  widget named twice, or both changed and removed, is refused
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
   and add widgets, a resize without a position taking effect in place; remove
   the sections named, so a widget can move out of one first; then place the
   widgets that need a place (see Layout). Unknown keys in the config survive
   the write.
4. Check every project and experiment a new or changed widget names; an empty
   project id (a project dashboard's `projectId: ""`) names none.
5. Send with `PATCH` only what differs from the stored dashboard: the name or
   description when changed, and the whole config when it changed. Sections
   the update did not touch are sent exactly as read.

Anything refused in steps 1 to 4 sends nothing. The answer has the link, a
`changed` list of every real difference from the stored dashboard (sections
added, renamed or removed; per widget its section, title, subtitle (set or
cleared), the config fields the call changed apart from those a new metric or
run pick reset as the editor does, its size and its place after compaction,
including a neighbour a resize pushed, or the place a widget stored without one
was given; a title two widgets share is followed by the widget's id), after
it a line for each widget asked for below the others with the row it sits at
(a note only: a call whose widgets all pack back to where they were changes
nothing and is `update_empty`), `removed_widgets` with each widget
`remove_widgets` named in full (settings, layout entry and section) and each
widget of a removed section by section, id, type and title,
`removed_sections`, and a note to reload the
dashboard if it is open in a browser. A dry run makes no read. It checks the
input, including every size and column, and each new widget as a create
checks it on either kind of dashboard. It does not check a widget's section or
row, whether a widget covers another (two new widgets at one place included),
an existing widget's size against its type's minimum, or a config edit of an
existing widget, since those need the stored dashboard. Its note says where
the live request differs from the preview:
an update always says the path shown is a workspace dashboard's and a project's
is known only once the dashboard is read; one that touches sections or widgets
also says the live body carries the whole config with the change applied, and
that ids, sections, overlaps, the config fields of existing widgets and the
rules that depend on the dashboard's kind are checked when it is sent. A
create says a `project_name` becomes the project's id, and that the projects
and experiments its widgets name are checked when it is sent.

### Widgets

The five types and their config fields mirror the UI's widget editors
(`apps/opik-frontend/src/v2/pages-shared/dashboards/widgets/*/schema.ts`):
`project_metrics`, `project_stats_card`, `text_markdown`,
`experiments_feedback_scores`, `experiment_leaderboard`. `schema('dashboard.update')`
returns every field of each type with an example.

- A new widget gets the UI's default config and default size for its type.
- A filter row is stored as the UI stores it: an `id`, and the `type` of its
  column from the editors' own column tables. The type decides how the widget
  queries: a `duration` value is in seconds, a `date_time` one is widened to
  the minute. An unknown field, a keyed field without a key, a row without a
  value and a metadata group without a key are refused. Each column type takes
  the operators the UI's `OPERATORS_MAP` offers it (a text column `=`,
  `contains`, `not_contains`, `starts_with`, `ends_with`; a number, cost,
  duration or time column `=`, `>`, `>=`, `<`, `<=`; tags `contains`); the
  schema offers only operators some column takes. A number, cost, duration or
  score column takes a finite number, a time column an ISO 8601 time, and a
  value of only spaces is no value. A `custom` filter's key is a path into the
  input or output, as the UI's `CUSTOM_FILTER_VALIDATION_REGEXP` takes it
  (`filter_key_invalid`), and a span `type` filter takes `general`, `tool`,
  `llm` or `guardrail`. These two apply to rows a call adds or changes: a
  stored row sent back unchanged, in any form, is kept. A leaderboard's `selectedColumns` are its editor's
  fixed columns, `feedback_scores.<name>`, `experiment_scores.<name>` or
  `metadata.<key>`. The score names, usage keys and leaderboard columns
  point at `read('project', …)` or `list('experiment')` for their values.
  Picks (`feedbackScores`,
  `durationMetrics`, `usageMetrics`) name each item once, and `rankingMetric`
  is `feedback_scores.<name>` or `experiment_scores.<name>`. A value is stored
  as the UI stores what was typed, as text: `2` as `"2"`, `true` as `"true"`.
  `experiment_ids` takes a list of ids,
  stored comma-separated without spaces. A group row's direction is the one the
  call gives, or empty, as the UI's Add writes it.
- A filter or group list sent back unchanged keeps the stored list whole (its
  ids, a group's direction, keys the server does not model); any other list is
  written as sent, with new ids. A row's id is only the editor's handle on it
  while the editor is open (React keys, drag and drop), so nothing else refers
  to it. Rows compare in order on field, key (missing reads as `""`) and, for a
  filter, operator and value in the UI's text form (`2` and `2.0` are `"2"`;
  `"02"` is not `"2"`); for a group, on direction when the call gives one. Rows
  may carry the `id`, `type` and `direction` a read returns, and the `error`
  key the UI can leave on a row, which is dropped; a filter, group or sort row
  with any other key is refused, on a new widget as on an edit, naming the key
  and the fields that kind of row takes. A changed list is
  written from the modelled fields only. So a read's config can be edited and
  sent back as is. Only filter lists and groups compare this way; a
  leaderboard's `sorting` is replaced as sent.
- A config field sent back exactly as stored is no change and is not
  validated again, even in a form only the UI writes (a project dashboard's
  `projectId: ""`, an older widget's bare `projectId`). So a widget's config,
  as read or as rows in the input form, can be sent back unchanged.
- An edit changes nothing exactly when the merged config equals the stored
  one, key by key. A value sent for a key the widget was stored without is a
  change and is listed, even when the widget reads it as its default
  (`rankingDirection: true` on a leaderboard stored without it). `changed`
  lists every key the call writes.
- A refusal from inside a config (a metadata breakdown without its key, a
  value out of range, an unknown field) has the same code on an edit as on a
  new widget, and a size or place off the grid is `size_out_of_range` or
  `position_out_of_range` on both. `schema()`'s `failure_modes` list every
  dashboard code. Outside a config, a value of the wrong type (text for a
  number, a list for an object) gets Pydantic's own code (`string_type`,
  `list_type`, …), which no write operation lists; inside a config, and for a
  config that is not an object, it is `config_value_invalid`. Inside a
  widget's config, a refusal repeats at most 64 characters of any value, key
  or name that was sent, and lists at most five of them; outside it (section
  and widget ids, a widget's type, a filter's field, a stats card's metric,
  experiment ids, unknown fields of the call itself) the sent text is
  repeated as sent. A config refusal names the full path of each problem (a filter row by
  its place in the list) and lists up to five independent ones per widget
  config, on a create as on an edit, with a count of the rest; a value no
  member of a field's type takes is one problem (a list of non-text items is
  one per item), unknown top-level fields are one, an unknown nested key lists
  the fields of the object it is in, and a project name sent as `projectId` or
  `projectIds` points at `list('project')`. A new widget without a `type` is
  `widget_type_missing`, naming the five types; a `type` sent alone for an
  existing widget is `widget_type_fixed`.
- `experiment_ids` takes `=` or `in`, stored as the UI's `=`; `dataset_id`
  takes `=` only. An experiment chart picks its runs or groups them: sending
  both is refused (`groups_with_experiment_ids`), and picking runs clears the
  stored groups, as the editor does.
- A project widget on a workspace dashboard must name `projectId`,
  `projectIds` or `allProjects`. Sending one of the three replaces the other
  two, as the editors do. Only a key whose value differs from the stored one
  is a choice, and `allProjects: false` or an empty `projectIds` beside a real
  choice is none, so a read's config, with its project edited, can be sent
  back as is; two real choices are refused (`project_choice_conflict`). A
  `projectId` is stored as `projectIds: [id]` with `allProjects: false`, a
  project named twice in `projectIds` is stored once, and `changed` lists those
  keys. On a project's dashboard the page shows its own
  project whatever a widget stores (`resolveProjectSelection` pins to the
  runtime project), so a widget there may name another project or
  `allProjects` without effect.
- The pairings the editors allow are checked: a stat card's metric by its
  source (`metric_not_for_source`); a chart's breakdown, filter list and
  score, duration and usage picks by its metric type; across several projects
  only span token usage (`metric_not_for_projects`).
- A new `metricType` resets what the editor's `handleMetricTypeChange`
  resets (the three filter lists, the score, duration and usage picks, the
  breakdown) unless the call sends them, in any form, and `changed` names
  them as reset; a duration or token-usage metric gets the editor's default
  pick (`p50`, `total_tokens`). A reset skips a key that is absent or already
  empty when its default is empty, since writing it would show nothing. A
  stats card's `source` change resets nothing, as the editor's
  `handleSourceChange` does not. Picking runs clears groups the call does not
  send.
- `null` for an optional config field removes the key; on a project key it
  clears the project choice (`projectIds: []`, `allProjects: false`).
- Going across several projects (several `projectIds`, or `allProjects`, on a
  workspace dashboard) with a metric that cannot span them resets what the
  editor resets (`resetToWorkspaceMetric` for a chart: `SPAN_TOKEN_USAGE`,
  every filter list and pick empty, `usageMetrics` left empty on purpose, no
  breakdown; `enterMultiProjectMetric` for a stats card: `SPAN_TOKEN_USAGE`,
  `total_tokens`, both filter lists empty), unless the call sends them, and
  `changed` names them as reset.
- A feedback-score, duration or token-usage chart breaks down one series only:
  a breakdown needs exactly one pick of that kind
  (`breakdown_needs_one_pick`), as the editor clears it otherwise. A duration
  chart with a breakdown and no percentile is taken, since the UI's own Trace
  duration chart is stored that way: the chart draws without the breakdown
  until one percentile is picked, and the answer says so when the call sets
  the metric, the breakdown or the percentiles. That line is a note: it never
  makes a call that changes nothing into a change. A breakdown's
  `subMetric` is not taken from the caller: the chart sets it from the single
  pick at query time, and a stored one stays as stored.
- A stats card's `total_estimated_cost`, `usage.*`, `tags` and
  `feedback_scores.<name>` are averages per trace, or per span with source
  spans, and with source traces `span_count` and `llm_span_count` are averages
  per trace; `total_estimated_cost_sum` and the other counts are totals;
  `SPAN_TOKEN_USAGE` totals one usage key over spans and is the only card
  metric across several projects. The schema says which is which.
- The projects and experiments a call checks are the ones it adds: a widget
  whose stored filter names a deleted record can still be edited. The
  experiments are looked up in one call.
- The editors' pairings are one function, `violations(type, config, kind)`,
  which lists every one a whole config breaks, each with the config keys that
  decide it (a chart's breakdown: `metricType` and `breakdown`; a chart's
  filter list: `metricType` and that list; a card's metric: `metric`, `source`
  and whether the widget spans projects; the across-project metric and usage
  key: whether it spans projects, not which projects; ranking:
  `enableRanking` and `rankingMetric`; runs and groups: `filters` and
  `groups`). On a project's dashboard a widget never spans projects, so its
  project keys decide nothing. A new widget is refused for the first.
  An edit is refused for the first violation of the merged config unless the
  stored config had the same one and the call left every key deciding it as
  stored: a leftover the UI saved never blocks an edit that does not touch it,
  and a call that touches a deciding key owns the result. The refusal names the
  key to clear or change.
- What a call sent decides only what a reset keeps: a new `metricType` resets
  the filter lists, picks and breakdown the call does not send; picking runs
  clears groups the call does not send; two project choices sent in one call
  conflict unless both are the stored values.
- A stats card keeps the other source's filter list when its source changes,
  as the editor's `handleSourceChange` does; the card queries
  only its own list (`ProjectStatsCardWidget.tsx`), so that list is excused
  while it keeps its stored value, and `changed` names it as kept but not used;
  a call that changes the list itself is refused like any other. The invariant:
  an accepted edit changes no key that decides a violation of the merged
  config, except such a kept list.
- An edited config field is checked against the same limits a new widget's is
  (`maxRows`, `maxExperimentsCount`, an empty note, the number of groups, the
  duration picks the editor offers: `p50`, `p90`, `p99`).
- A custom widget's section, size, position, title and subtitle change like
  any widget's, and everything else it stores goes back untouched. Creating
  one, or sending a `config` for one (an empty one too; `null` means none
  sent), is refused with one fixed sentence:
  "Custom widgets are coming soon to Opik MCP. For now, create and edit them
  with Ollie in Opik." The schema does not offer the custom types; they are
  taken in only to be refused with that sentence.

### Layout

A section's layout is the UI's six-column grid.

- A section is named by its id, or by its exact title (titles match
  case-sensitively); `remove_sections` takes ids only.
- Sizes follow each type's minimum; the custom widgets' minimums (`view` 1×1,
  `ollie_chart` 2×3) are not in the schema, which describes the five built-in
  types.
- Places are settled in fixed steps after every other change of the call, so
  the order of a call's entries does not matter, except that new widgets are
  placed in the order the call lists them:
  1. A resize without a position takes effect where the widget is.
  2. Each exact `position` is checked against the other exact ones and every
     widget that keeps its place, at its new size; covering one is refused
     (`widgets_overlap`), naming it by title, and a new one by its entry too.
  3. Widgets without a position (new, or moved to another section) go where
     the Opik UI adds a widget
     (`findFirstAvailablePosition`): the leftmost run of columns whose tallest
     column is lowest, so a gap under a widget is not filled. Existing ones go in
     their dashboard order, then new ones in the call's order. So a create with
     one widget fixed at (0, 4) and another without a position puts the second
     beside the first, and the first then floats up to y 0, which the answer
     says.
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
- A section the update touches (a widget in it changed, added, moved or
  removed, or the section renamed) is compacted upwards. Where no widgets
  overlap, this is the layout the UI's grid makes, so the page renders it as
  stored. Where a
  resize or a stored layout leaves widgets overlapping, the result can differ
  from the UI's: react-grid-layout first pushes the later widgets down in a
  cascade and lifts only a widget that no longer collides, while this server
  places each widget at the first free row; the result never overlaps, and
  the page keeps it, though a widget can end on another row than a drag in
  the UI would give. A widget of such a section stored without a place gets
  the one the UI's grid gives it on load: x 0 below the others, at its type's
  minimum size (react-grid-layout adds a child it has no item for at the
  bottom, and the editor's `normalizeLayout` sizes it).

### Analytics

An accepted `dashboard.create` or `dashboard.update` adds to its `tool_called`
event the dashboard's scope, whether an update changed the name or
description, and counts up to 10: the sections it added, renamed and removed,
the widgets it added, changed and removed, and the widgets added per built-in
type. An update is counted from what it sent to Opik, so a widget removed with
its section counts, and a named widget counts as changed only when its
section, size, title, subtitle or config differ, or its place when the call
set a position. A refused
write carries its refusal code, as every write does
([analytics](../analytics/design-doc.md)).

### What it costs

- The surface grows only by the entity and operation names and a clause each
  on `read`, `list` and `write`; the widget fields sit behind `schema()`.
- `schema('dashboard.create')` answers about 12.6 KB and
  `schema('dashboard.update')` about 14.5 KB, sent as compact JSON. A new
  widget is one shape whose `allOf` names the config each type takes, and the
  schema carries no per-property titles.
- A read of a dashboard with nine chart and stat widgets is about 1,300
  tokens, one with a single widget about 400. A list row costs about 40 to 75
  tokens by the
  length of its name and description, a project's row more than a
  workspace's: forty workspace dashboards are about 1,700 to 2,600 tokens,
  forty of a project's about 2,300 to 3,100. A page holds 25 rows unless
  `size` asks otherwise.

### The skill

`opik-build-dashboards` tells an agent how to build a dashboard through these
tools: find or decide the dashboard, look up the score names, usage keys and
experiments a widget will name, write, and hand over the link and what
changed from the write's answer (only the SDK path reads the dashboard back).
Without the MCP it falls back to the Opik SDK (`opik>=2.0.67`), as the other
skills do, and says which path it used. With the MCP connected but no `write`
offered (a read-only session) it stops and says so rather than writing through
the SDK. Its `references/sdk.md` states what
that path cannot do: the SDK reaches workspace dashboards only, places widgets
itself, and makes none of the checks above.
Its `references/widgets.md` says which widget answers which question, each
type's options and the pairings the UI allows, and how to lay sections out; it
names no tool, so the same text can serve another host.

## How it works

- Reads: `src/opik_mcp/read_list/entities/dashboard/` (`__init__.py` the
  handler and links, `listing.py` the list and the name search,
  `structure.py` the config as sections of placed widgets) over
  `src/opik_mcp/client/dashboard.py`.
- A name search inside a project needs the caller's scope, which the root
  read tool passes only to a handler that sets `search_takes_project`.
- Writes: `src/opik_mcp/writes/operations/dashboard/`. `models.py` holds the
  input models only; `entry_kind.py` tells a new widget from a change;
  `edit.py` resolves an update against the state it ends in, builds a new
  config, refuses, and describes the changes; `layout.py` is the grid and the
  built-in types; `widgets.py` turns a widget config into what the UI stores,
  checks the editors' rules and collects what it names; `base.py` holds the
  config's JSON type and the one refusal; `wording.py` holds the custom-widget
  sentence; `facts.py` holds the analytics properties of a write.
- The config's age (current, older, unknown, not an object) is one rule in
  `read_list/entities/dashboard/structure.py`, used by the read and the write.
- `prepare_fn` reads the dashboard and computes the new config, and returns
  what it found (`Created` for a create, `Prepared` for an update, in
  `edit.py`); the dispatcher hands that object unopened to `build_fn` and
  `decorate_fn`. A dry run never reaches `prepare_fn`, so both build from the
  input alone.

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
- A widget's `generatedTitle` is not recomputed: the UI derives it from the
  config, and the server cannot. A new widget always has a `title`, which the
  UI shows first, so this matters only for an existing widget with an empty
  title whose config is edited here: it keeps the stale generated title until
  edited in Opik (known gap, OPIK-9266).
- No drift test against the frontend types for now; the models are copied
  from the editors' schemas by hand (2026-12-16).

## Proven by

- Client calls: `tests/client/test_dashboard.py`.
- Reads, lists, names, links, older configs: `tests/read_list/test_dashboard.py`.
- The name search scope: `tests/read_list/test_name_search_scope.py`.
- Edits, layout and refusals, and an edit resolved against the state it ends
  in: `tests/writes/test_dashboard_edit.py`.
- Widgets: `tests/writes/test_dashboard_widgets.py`.
- Writes through the dispatcher: `tests/writes/test_dashboard.py`, and over
  stdio and HTTP `tests/hermetic/writes/test_dashboard.py`.
- The description's claims: `tests/hermetic/test_description_claims.py`.
- Backend errors around the write, odd stored layouts, repeated ids, older
  configs on a name-only update, partial config merges:
  `tests/writes/test_dashboard_backend.py`. Every refusal through the
  dispatcher: `tests/writes/test_dashboard_refusals.py`.
- Random edit sequences keep the grid valid, and any order of a call's entries
  gives the same result: `tests/writes/test_dashboard_layout_properties.py`.
- A config edit lists all it writes, changes no key deciding a violation (with
  a table of deciding keys of its own), never leaves a config a new widget
  would be refused for, and gives the same outcome for rows as read or in the
  input form: `tests/writes/test_dashboard_edit_properties.py`.
- The skill's triggers: `evals/skills/opik-build-dashboards/cases.yaml`,
  scored by `scripts/skills_trigger_eval.py`, which is run by hand (it needs a
  judge key) and not in CI.
- Against a real Opik: `tests/live/test_dashboards.py`.
- The analytics properties of a dashboard write: `tests/writes/test_dashboard_facts.py`.

## Log

- 2026-12-18: a dashboard write reports its scope and bucketed counts to analytics (OPIK-9266).
- 2026-12-17: shared groundwork: a name search's candidate can carry `fetch_args` for the fetch, a name search can take the caller's project, and `prepare_fn` can hand any object to the later hooks (OPIK-9266).
- 2026-12-17: dashboards readable and listable, by id, link or name, for workspaces and projects, so an agent can find and inspect them (OPIK-9266).
- 2026-12-17: `dashboard.create` and `dashboard.update` with sections and layout, placed as the Opik UI places them, so an agent can build a dashboard's structure without the UI (OPIK-9266).
- 2026-12-17: the five built-in widgets, configured and checked as the Opik UI's editors configure them, so an agent can add and change charts, cards, notes and experiment views (OPIK-9266).
- 2026-12-17: the `opik-build-dashboards` skill, MCP first with an SDK fallback, so agents build dashboards the way the other skills work (OPIK-9266).
