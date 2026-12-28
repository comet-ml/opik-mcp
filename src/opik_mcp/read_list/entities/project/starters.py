"""The ``evaluation_starters`` block of a project read: what the project can be
offered as its first dataset or test suite.

The backend keeps the starter list and decides the state; this only trims the
answer to what a caller acts on. A starter that already has a set is moved out
of the offer, so an agent does not propose the same set twice.
"""

from __future__ import annotations

from typing import Final

from opik_mcp.client.dataset import dataset_type_from_wire
from opik_mcp.client.errors import OpikNotFoundError, OpikPermissionError
from opik_mcp.client.protocols import OpikReadClient
from opik_mcp.config import Settings
from opik_mcp.read_list.decorations import block
from opik_mcp.read_list.ui_links import project_page_url

#: The state of a project whose user said no: the block then names no starter to offer.
DISMISSED: Final = "dismissed"

HOW: Final = "read_skill('opik-evaluate'), then its references/starters.md"
#: Agents read past a bare list of starters, so the block says what it is for.
OFFER: Final = (
    "After you answer, offer the user the first of `suggested` by name with its reason, once. "
    "If they want no such offers, write('starter.dismiss', …) stops them for this project."
)


def distil(body: dict[str, object]) -> dict[str, object] | None:
    """The backend's offer, split into what it suggests first, the rest, and what exists."""
    rows = body.get("starters")
    if not isinstance(rows, list):
        return None
    suggested: list[dict[str, object]] = []
    more: list[dict[str, object]] = []
    created: list[dict[str, object]] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        dataset_id = row.get("dataset_id")
        if isinstance(dataset_id, str):
            created.append({"id": row["id"], "dataset_id": dataset_id})
            continue
        wire_type = row.get("type")
        starter_type = dataset_type_from_wire(wire_type) if isinstance(wire_type, str) else None
        entry: dict[str, object] = {"id": row["id"], "name": row.get("name"), "type": starter_type}
        if row.get("suggested") is True:
            # The order is the backend's ranking, most pressing first.
            entry["reason"] = row.get("reason")
            suggested.append(entry)
        else:
            more.append(entry)
    block_out: dict[str, object]
    if body.get("state") == DISMISSED:
        # Nothing is offered, so the list is left out of every read of the project. The skill
        # names the starters for a user who asks for one all the same.
        block_out = {"state": DISMISSED, "how": HOW}
    else:
        block_out = {
            "state": body.get("state"),
            "trace_count": body.get("trace_count"),
            "min_traces": body.get("min_traces"),
            **({"offer": OFFER} if suggested else {}),
            "suggested": suggested,
            "more": more,
            "how": HOW,
        }
    if created:
        block_out["created"] = created
    return block_out


async def project_starters(client: OpikReadClient, project_id: str) -> dict[str, object] | None:
    """The block for a project read, or ``None`` when Opik offers this caller no starters."""

    async def load() -> dict[str, object] | None:
        try:
            return distil(await client.get_evaluation_starters(project_id))
        except OpikNotFoundError:
            # The project itself was read a moment ago, so a 404 here is the
            # route: an Opik from before starters.
            return None
        except OpikPermissionError:
            # Starters are for a user who may create datasets. One who may not
            # is offered nothing, so the project reads as it did before them.
            return None

    return await block("the project's evaluation starters", load)


def with_set_links(
    settings: Settings, project_id: str, starters: dict[str, object]
) -> dict[str, object]:
    """The block with a page for each set a starter already has, as a copy."""
    created = starters.get("created")
    if not isinstance(created, list):
        return starters
    linked: list[object] = []
    for entry in created:
        dataset_id = entry.get("dataset_id") if isinstance(entry, dict) else None
        page = (
            project_page_url(settings, project_id, "datasets", subpath=dataset_id)
            if isinstance(dataset_id, str)
            else None
        )
        linked.append({**entry, "url": page} if isinstance(entry, dict) and page else entry)
    return {**starters, "created": linked}


__all__ = ["distil", "project_starters", "with_set_links"]
