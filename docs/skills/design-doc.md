# skills

## Purpose

This repo authors the Opik agent skills. The server serves them through the
`read_skill` tool and as MCP resources, and CI publishes the same bytes as the
pack that `npx skills add comet-ml/opik-skills` installs, and the Claude Code
plugin `opik` installs them from this repo. This doc answers how an agent gets
a skill, how the pack and the plugin are built, and how to add a skill.

## What it does now

### The tree

- A skill is a directory under `plugins/opik/skills/` that holds a `SKILL.md`.
  That folder is the Claude Code plugin folder, so it holds real files.
  `src/opik_mcp/skills` is a symlink to it, so an editable install reads the
  skills live; the wheel maps the folder in with `force-include`.
  Its `name` is `opik` or starts with `opik-`, and matches the directory.
- `opik` is the SDK reference. Each `opik-<verb>` skill does one task. Rules for
  the frontmatter `description` are in `.claude/rules/skills.md`.
- Only this tree is served (`_skills_root`) and packed (`DEFAULT_SRC`). A skill
  authored elsewhere is in neither, but can still ship; see Traps.
- A skill's evals live in `evals/skills/<skill>/`, outside the plugin folder,
  and are run by hand (see its `HARNESS.md`). A file under the skills tree is
  served and packed unless one rule, `EXCLUDED_DIRS` plus dotfiles, in
  `src/opik_mcp/skills_catalog.py`, drops it; the pack builder imports it.
  The plugin installs the folder as is, with no rule.

### read_skill

`read_skill(skill_name)` returns one document. `resolve` accepts a skill name
(`opik-instrument`, meaning its `SKILL.md`), a path (`opik/references/tracing-python.md`)
or a URI (`opik://skills/opik/SKILL.md`). These three are advertised. It also
tolerates a sibling path as a `SKILL.md` cites it (`../opik/references/integrations.md`)
and a bare reference name: `opik/tracing-python` drops the `references/` folder
and the `.md` suffix, and resolves to `opik/references/tracing-python.md`.

The answer is a header, then the file byte for byte:

```
[read_skill: opik path=SKILL.md bytes=<n> uri=opik://skills/opik/SKILL.md]
```

The header names the resolved file, whatever form the caller used. A
`SKILL.md` with references ends with a footer listing their paths.

An unknown skill raises `UnknownSkillError` (kind `validation`) listing every
skill; an unknown document lists that skill's documents, in the caller's form.

`read_skill_tool_description` renders the tool description: a routing line
per skill from `SKILL_SUMMARIES`, and the name and path forms; the URI form
is documented on the `skill_name` argument. It fits the host's
description cut-off, so no host drops its tail
(`test_the_description_arrives_whole`). It names no reference file; an agent learns a reference's path from the footer of the
`SKILL.md` that cites it, so adding a reference costs no session anything
until that skill is read (`test_tool_description_names_no_reference_path`,
`test_every_skill_md_footer_lists_its_references`).

- In an AI Spend workspace `read_skill` also serves the cost intelligence
  guide, which lives outside this tree (see
  [cost-intelligence](../cost-intelligence/design-doc.md)); every bundled skill
  and the skill resources are unchanged.

### Resources

Each served file is a resource at `opik://skills/<skill>/<path>`, with one
template. List and read results carry `ttlMs` (`SKILLS_TTL_MS`) and
`cacheScope` (`SKILLS_CACHE_SCOPE`, `public`) on the result and in each
content's `_meta`. An unknown `opik://skills/` URI is an error listing what exists.

### The pack

`make skills-pack` builds `dist/opik-skills/` with `README.md` and `index.json`.
It copies files byte for byte and validates each skill with `skills_ref` (the
spec's reference implementation) before and after. The build fails on an empty
source, an invalid skill, or a `SKILL.md` path that dangles or escapes the pack.

In CI the `skills-pack` job runs `make skills-verify` and
`make skills-verify-source`. On a push to `main`, `publish-skills-pack` uploads
the verified artifact to the pre-release tag `skills-pack`, where
`comet-ml/opik-skills` pulls it. This repo holds no credentials for that repo.

### The Claude Code plugin

`plugins/opik/` is the plugin folder. It holds `.claude-plugin/plugin.json`,
`.mcp.json`, a `README.md`, `skills/` and `assets/icon.png`, and nothing it
loads lives outside it, because Anthropic's directory installs and scans only
that folder.

- The directory listing reads `displayName`, `description`, `keywords`,
  `icon`, `privacyPolicyUrl` and `termsOfServiceUrl` from `plugin.json`.
  Claude Code ignores `icon` and the two URLs. The icon is a square PNG,
  1024 px, of `Opik-Icon-Primary` from the Opik Design System in Figma. The
  directory accepts only PNG or JPEG, 512 to 2048 px, and reads the icon
  once, on the first save in the developer portal.

- `/plugin install opik --marketplace comet-ml/opik-mcp` installs it from
  `.claude-plugin/marketplace.json`. The skills load as `opik:<skill>`.
- `.mcp.json` registers `opik-cloud` (`type: http`, OAuth, no key) at the
  fixed URL `https://www.comet.com/opik/api/v1/mcp`. `/mcp` shows it as
  `plugin:opik:opik-cloud`. A server the user added by hand at the same URL
  wins, and Claude Code skips the plugin's. A self-hosted user adds their own
  server by hand and disables the plugin's in `/mcp`.
- This repo's marketplace serves `main`. Anthropic's directory tracks the
  `claude-plugin` branch, which each release moves forward (see
  [release](../release/design-doc.md)).
- `plugin.json` carries the version in `version.txt`. `bump-version` in
  `release.yaml` moves both, and the `version` job in `ci.yaml` fails when
  they differ.
- An Opik that serves no MCP server over HTTP, such as open source today,
  uses the local server: `uvx opik@latest mcp configure`.

### Adding a skill

1. Create `plugins/opik/skills/opik-<verb>/SKILL.md` with `last_updated` and
   `source_commit` under `metadata:`. `tests/skills/test_spec_compliance.py`
   checks the name and the provenance.
2. Add a line to `SKILL_SUMMARIES`, or the skill is missing from the routing
   list and `test_every_bundled_skill_has_a_summary` fails.
3. The budget tests fail only if the new lines push a total over its cap:
   `test_tool_description_stays_within_a_sane_budget`, `SURFACE_BUDGET_BYTES`
   and `INSTRUCTIONS_BUDGET_BYTES`. Trim the summary, or raise the budget and
   record why in the comment next to it (AGENTS.md).
4. Run `scripts/skills_trigger_eval.py` (needs a judge API key, not in CI) and
   `make skills-verify-source`.
5. Restart the server to see the new files. The listing is cached per process,
   and hosts may keep the old set for `SKILLS_TTL_MS`.

## How it works

```
read_skill(name)  -> server.read_skill -> skills_catalog.run_read_skill
                     -> resolve -> read_skill_file (importlib.resources)
resources/*       -> skills_resources handlers -> skills_catalog.resolve_uri
                     -> read_skill_file
make skills-pack  -> scripts/build_skills_pack.py -> dist/opik-skills/
```

- Resolution, errors, the answer and the description: start in
  `src/opik_mcp/skills_catalog.py`, the only runtime reader of the tree.
- Resource handlers and cache metadata: `install_skill_resources` in
  `src/opik_mcp/skills_resources.py`. HTTP installs it in `build_app`, stdio in
  `_run_transport` in `src/opik_mcp/__main__.py`.
- The pack: `scripts/build_skills_pack.py` and the `skills-*` targets in
  `Makefile`. `tests/hermetic/test_stdio_session.py` checks the forms over stdio.
- Budgets: [tool-surface](../tool-surface/design-doc.md). Analytics:
  [analytics](../analytics/design-doc.md). Evaluation reads: [experiment-flows](../experiment-flows/design-doc.md).

## Decisions

- One source for the MCP and the pack, so a skill read over MCP matches the
  installed one byte for byte (OPIK-7471, #163).
- Resources let a host cache the tree. The tool exists because many hosts
  show resources to the user and never to the model (#175).
- `skill_name` has no `enum` because it accepts paths and URIs; an enum would
  reject valid calls at the host's schema check (#175).
- The description names skills, not reference files. A path inventory cost
  context in every session and grew with each reference file
  ([ADR 0001](../decisions/0001-context-budget-first.md)); the `SKILL.md`
  footer lists the paths to the agent that is about to need one (OPIK-8496).
- Names resolve by lookup in the enumerated file set, never by a path join, so
  `..` and absolute paths find nothing. `read_skill_file` rechecks the set.
- Exclusion is by rule, so a new `scripts/` folder ships without editing an
  allow-list. Evals stay out of the skills tree because the pack installs with
  `--all` and the plugin installs the whole folder, so fixtures would land on
  every user's machine (#176).
- `content_digest` leaves out `pack_version` and `source_commit`, so a merge
  that changes no skill opens no pull request in the consumer (#163).
- The `opik-` prefix exists because the installer overwrites a same-named
  skill without asking (#171).
- The skills live in the plugin folder, with a symlink back from the package,
  and not the other way round. The directory blocks a symlink the plugin
  loads, and a Claude Code install from GitHub drops a link that leaves the
  plugin folder (OPIK-8848).
- The plugin registers one remote server at a fixed URL, the hosted server.
  The directory matches a remote server to a registered connector by its URL.
  The portal showed the `${user_config.KEY}` URL as unregistered, with a
  warning at install, and claude.ai chat ignored the server. A self-hosted
  user adds their own server by hand. An env var URL such as
  `${OPIK_MCP_URL:-https://…}` works in Claude Code, but the directory accepts
  only an `https://` URL, a `${user_config.KEY}` reference or `""`.
  `${user_config.KEY:-default}` is not a fallback either: the validator
  rejects it and the loader drops the server.
- The plugin runs no `uvx`, because the directory holds every version of a
  plugin that does for a reviewer (OPIK-8848).

### Traps

- `SKILL_SUMMARIES` may differ from the frontmatter on purpose. No test ties
  them; see the comment in `tests/skills/test_catalog.py` for why.
- `install_skill_resources` catches only a missing `_mcp_server`; other errors
  while installing raise. A second install is a no-op.
- `npx skills add` run against this repo resolves `.claude/skills/` and
  `.agents/skills/` first, so a skill committed there, or at any other path the
  installer searches, ships instead of the authored ones. `.gitignore`,
  `.claude/hooks/protect_paths.py` and deny rules block the usual ways in, but
  not `cp` or a script. `make skills-verify-source` compares the installed
  names with `plugins/opik/skills/` and fails CI on any difference.
- A build from the source tree follows the `src/opik_mcp/skills` symlink and
  adds each skill twice, which fails the build. The wheel `exclude` in
  `pyproject.toml` skips it; `tests/hermetic/test_wheel_contents.py` builds
  that way. The Docker build copies `plugins/opik/skills` for the same map.

## Proven by

- Resolution, errors, header and footer, ordering, the description and the
  summaries: `tests/skills/test_catalog.py`.
- Resources over a real session, and over stdio:
  `tests/conformance/test_skill_resources.py`, `tests/hermetic/test_stdio_session.py`.
- The pack is verbatim, excludes evals, fails on bad references and has a
  stable digest: `tests/skills/test_pack_build.py`. Each skill passes the
  reference validator: `tests/skills/test_spec_compliance.py`.
- The hook blocks writes to the skill folders: `tests/repo/test_agent_hooks.py`.
- The installer reproduces the pack and finds only the authored skills:
  `make skills-verify`, `make skills-verify-source`.
- Evals stay out of the plugin folder: `tests/skills/test_catalog.py`.
- The manifests pass `claude plugin validate --strict`: `make plugin-validate`.
- The `opik-price` script previews with a dry run, saves only at the previewed
  version and reads the rows back: `tests/skills/test_price_script.py`.

## Log

- 2026-12-17: `opik-build-dashboards` added, MCP first with an SDK fallback, so agents can build Opik dashboards; its `references/widgets.md` names no tool so another host can reuse it, and the `read_skill` intro says the same in fewer words so the skill's line fits (OPIK-9266).
- 2026-12-09: `opik-price` added, the first skill with a script: `plugins/opik/skills/opik-price/scripts/model_prices.py` uploads a price sheet through the Opik REST API, as the MCP has no price tools (OPIK-9112).
- 2026-11-30: `opik-instrument` follows the agent-first onboarding prompt: it uses the prompt's settings, creates the project before it instruments, gives each model call an LLM span, comments on the verified trace and offers the pack. Its links are raw GitHub URLs, so it works read from its URL.
- 2026-11-06: the plugin's server is `opik-cloud` at the fixed hosted URL, with no `opik_mcp_url` option, so the directory can match it to the Opik connector; self-hosted users add their server by hand (OPIK-9161).
- 2026-10-23: `opik-annotate` added; the `read_skill` intro says "if not already loaded" once to fit its line (OPIK-8951).
- 2026-10-21: the plugin's server URL becomes the `opik_mcp_url` option, default the hosted server, so a self-hosted Comet can use the plugin (OPIK-8848).
- 2026-10-17: the plugin folder gains `plugin.json`, `.mcp.json` with the hosted server, and a README, so it can be listed in Anthropic's directory (OPIK-8848).
- 2026-10-17: skills moved to `plugins/opik/skills` and evals to `evals/skills`, so the Claude Code plugin folder holds the skills as real files (OPIK-8848).
- 2026-09-24: a hook and deny rules block writes to `.claude/skills/` and `.agents/skills/`, which would ship to users (#202).
- 2026-09-23: skill `evals/` excluded from the wheel so eval fixtures do not ship (#176).
- 2026-09-21: quality-drop questions routed to `opik-compare` (#198).
- 2026-09-01: skills served as MCP resources and through `read_skill`, so a host without the pack can read them (#175).
- 2026-08-28: skills renamed with the `opik-` prefix, so the installer cannot overwrite another skill (#171).
- 2026-08-19: pack generated from this repo and published for `comet-ml/opik-skills` (#163).
