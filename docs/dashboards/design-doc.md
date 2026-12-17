# dashboards

## Purpose

This feature lets an agent read and list Opik dashboards: the workspace's own
dashboards and each project's. It answers what a read of a dashboard shows and
how a name or a link finds one of either kind.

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
  record names a project. A workspace page also says that a project's
  dashboards are listed with `project_name`.

`read('dashboard', id)` takes a UUID, `opik://dashboards/<id>`, a pasted
dashboard link of either kind, or a name.

- The backend keeps the two kinds on two paths, and an id answers on its own
  kind's path only, so a read by id tries the workspace path and then the
  project path, then looks up the project's name: up to three calls. A miss on
  both is one "not found" with the `list` call to use. A list row is the whole
  record, so a name that matches one dashboard is read from the search's row:
  one call for a workspace name, three with `project_name` or in the
  one-project fallback. The root passes what a search learned to the fetch
  through a candidate's `fetch_args`. The project's stored name goes with a
  row only when the row belongs to the project searched (the backend's project
  list also returns dashboards that have no project); otherwise the fetch looks
  it up, so a name read answers exactly as an id read does.
- A name is looked up among the workspace's dashboards, or the project's when
  the call names one. With no project named and no workspace match, a
  workspace with exactly one project is searched there, and a miss there names
  both places searched and the project's id. Otherwise the miss says to pass
  the project; a read never searches every project. Several
  matches come back as candidates to retry by id.
- The answer is the structure only: name, description, kind, project, created
  and updated time and user, `config_version`, and each section with its
  widgets. A widget is returned as stored (`id`, `type`, `title`, `config`,
  any other key) with its `layout` entry `{x, y, w, h}`. No widget value is
  computed and no query runs; a custom widget shows its stored config only.
- A config is returned as stored, with a `configNote` that says what the Opik
  UI does with it on open (`migrateDashboardConfig`): one with no version or a
  whole version below 4 is an older format it upgrades; one that is not an
  object it opens empty; any other version is one this server does not know.
- A project dashboard with no project, which the backend lists under every
  project, has no link; the read says why in `url_absent`.

### What it costs

- The surface grows only by the entity name and a clause each on `read` and
  `list`; the shape and cost of a read sit in the entity's description.
- A read of a dashboard with nine widgets is about 1,500 tokens, one with a
  single widget about 400. A list row costs about 40 to 75 tokens by the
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
- The config's age (current, older, unknown, not an object) is one rule in
  `read_list/entities/dashboard/structure.py`.

## Decisions

- Config field names are the UI's camelCase, so a read's config can be edited
  and sent back as is (OPIK-9266).

## Proven by

- Client calls: `tests/client/test_dashboard.py`.
- Reads, lists, names, links, older configs: `tests/read_list/test_dashboard.py`.
- The name search scope: `tests/read_list/test_name_search_scope.py`.
- The description's claims: `tests/hermetic/test_description_claims.py`.
- Against a real Opik: `tests/live/test_dashboards.py`.

## Log

- 2026-12-17: shared groundwork: a name search's candidate can carry `fetch_args` for the fetch, a name search can take the caller's project, and `prepare_fn` can hand any object to the later hooks (OPIK-9266).
- 2026-12-17: dashboards readable and listable, by id, link or name, for workspaces and projects, so an agent can find and inspect them (OPIK-9266).
