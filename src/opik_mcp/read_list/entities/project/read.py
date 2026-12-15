"""``read('project')`` — the record, plus what the question behind it needs.

The registry is a table of entities; this is one entity's read, and it is the
only one that fans out. Keeping it here leaves the registry entry a single
line, the way ``project_metric`` already delegates its whole runner, and keeps
the table from doubling as an orchestrator.

What the fan-out is for: the record alone carries no numbers — ``GET
/projects/{id}`` serves the ``View.Public`` projection and every aggregate
lives on ``View.Detailed`` — so "how is my project doing" needed a second call
whatever we did. Answering it here means the agent gets figures on the first
call instead of a name and a creation date, and gets the project's own
vocabulary with them, so the next question can be asked in the project's
terms rather than in guesses.
"""

from __future__ import annotations

import asyncio
from typing import Any

from opik_mcp.client.protocols import OpikReadClient
from opik_mcp.config import Settings
from opik_mcp.read_list.entities.project import vocabulary as project_vocabulary
from opik_mcp.read_list.entities.project.contents import UI_PAGE, project_contents
from opik_mcp.read_list.entities.project.starters import project_starters, with_set_links
from opik_mcp.read_list.entities.project.summary import trace_summary
from opik_mcp.read_list.ui_links import project_page_url


async def fetch_project(
    client: OpikReadClient,
    entity_id: str,
    *,
    since: str | None = None,
    until: str | None = None,
) -> dict[str, Any]:
    """Project record + the figures, the vocabulary and the freshest work."""
    # The record first, on its own: it is the primary payload, and a bad id or
    # a project in another workspace should cost one call rather than fanning
    # out four against something we cannot read. Everything after it is
    # decoration, so it goes out together — on the one connection this call
    # owns, that is a single round trip instead of four.
    project = await client.get_project(entity_id)
    # Every leg is wrapped in `decorations.block`, so a failure inside one
    # comes back as data. `return_exceptions` is still set: if a leg ever
    # raises something the block does not catch, the siblings must be
    # collected rather than left running against a connection this call is
    # about to close.
    legs = await asyncio.gather(
        trace_summary(client, entity_id, since=since, until=until),
        project_vocabulary.score_names(client, entity_id),
        project_vocabulary.usage_keys(client, entity_id),
        project_vocabulary.online_rules(client, entity_id),
        project_vocabulary.experiment_metadata_keys(client, entity_id),
        project_contents(client, entity_id),
        project_starters(client, entity_id),
        return_exceptions=True,
    )
    for leg in legs:
        if isinstance(leg, BaseException):
            raise leg
    # No exception is left among them: the filter only tells the type checker so. `gather` types
    # this many results as a union, and a cast would have to name `Any`.
    blocks = [leg for leg in legs if not isinstance(leg, BaseException)]
    summary, scores, usage, rules, metadata_keys, contents, starters = blocks

    data: dict[str, Any] = {
        "project": project,
        "summary": summary,
        # link_fn needs the project the read was addressed by; underscore keys
        # are stripped by the read tool once links are attached.
        "_project_id": entity_id,
    }
    vocabulary = project_vocabulary.assemble(scores, usage, rules, metadata_keys)
    if vocabulary is not None:
        data["vocabulary"] = vocabulary
    if contents is not None:
        data["contains"] = contents
    if starters is not None:
        data["evaluation_starters"] = starters
    return data


def project_links(settings: Settings, data: dict[str, Any]) -> dict[str, Any]:
    """Where the answer can be opened: the Logs page, and what ``contains``
    names but this tool cannot fetch.

    An entry in ``contains`` gives a kind, a name and an id. For an experiment
    that is enough — ``read('experiment', id)`` opens it. For an optimization
    run there is no such entity, so the read used to name a thing and leave
    the reader with nowhere to go. It gets its UI address instead.
    """
    project_id = data.get("_project_id")
    if not isinstance(project_id, str):
        return {}
    links: dict[str, Any] = {}
    page = project_page_url(settings, project_id, "logs")
    if page is not None:
        links["url"] = page

    starters = data.get("evaluation_starters")
    if isinstance(starters, dict):
        linked = with_set_links(settings, project_id, starters)
        if linked != starters:
            links["evaluation_starters"] = linked

    contains = data.get("contains")
    if not isinstance(contains, dict):
        return links
    # A new dict rather than an edit in place: a link_fn decorates the answer
    # and does not own it.
    decorated = {
        name: dict(entry) if isinstance(entry, dict) else entry for name, entry in contains.items()
    }
    for kind, ui_page in UI_PAGE.items():
        entry = decorated.get(kind)
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            continue
        url = project_page_url(settings, project_id, ui_page, subpath=entry["id"])
        if url is not None:
            entry["url"] = url
    if decorated != contains:
        links["contains"] = decorated
    return links


__all__ = ["fetch_project", "project_links"]
