"""``prompt`` and its versions — the template, and its history.

The read inlines the versions: "what does this prompt say" is answered by the
latest one and "what changed" by the list, and both in one call cost less than
a read plus a list of a collection this small.
"""

from __future__ import annotations

from typing import Any, Final

from opik_mcp.client.protocols import OpikListClient, OpikReadClient
from opik_mcp.config import Settings
from opik_mcp.read_list.decorations import BLOCK_ERRORS, describe_child_failure
from opik_mcp.read_list.handler import EntityHandler, ParentPage
from opik_mcp.read_list.paging import (
    NAME_LOOKUP_SIZE,
    collection_total,
    collection_truncated,
    continuation,
    name_candidates,
    named_exactly,
    page_items,
    rest_of,
)
from opik_mcp.read_list.ui_links import scoped_entity_links
from opik_mcp.read_list.unsupported import unsupported_fetch
from opik_mcp.read_list.uri import opik_uri

VERSIONS_INLINE_LIMIT = 100

VERSIONS_KEYS: Final = ("versions", "versionsTruncated", "moreVersions", "versionsError")


async def fetch(
    client: OpikReadClient, entity_id: str, *, with_on_demand: bool = True
) -> dict[str, Any]:
    """Prompt + full version list (up to ``VERSIONS_INLINE_LIMIT``)."""
    prompt = await client.get_prompt(entity_id)
    if not with_on_demand:
        return {"prompt": prompt}
    try:
        versions_page = await client.list_prompt_versions(
            entity_id, page=1, size=VERSIONS_INLINE_LIMIT
        )
    except BLOCK_ERRORS as exc:
        call = f"list('prompt_version', prompt_id='{entity_id}')"
        return {
            "prompt": prompt,
            "versionsError": describe_child_failure("versions", exc, call=call),
        }
    versions = page_items(versions_page)
    truncated = collection_truncated(
        versions_page, inlined=len(versions), limit=VERSIONS_INLINE_LIMIT
    )
    result: dict[str, Any] = {
        "prompt": prompt,
        "versions": versions,
        "versionsTruncated": truncated,
    }
    if truncated:
        result["moreVersions"] = rest_of(
            "versions",
            inlined=len(versions),
            total=collection_total(versions_page),
            call=(
                f"list('prompt_version', prompt_id='{entity_id}', "
                f"{continuation(VERSIONS_INLINE_LIMIT)})"
            ),
        )
    return result


async def search_by_name(client: OpikReadClient, name: str) -> list[dict[str, Any]]:
    return named_exactly(
        name_candidates(await client.list_prompts(name=name, size=NAME_LOOKUP_SIZE)), name
    )


async def list_page(client: OpikListClient, **kw: Any) -> dict[str, Any]:
    return await client.list_prompts(**kw)


async def list_versions(client: OpikListClient, **kw: Any) -> dict[str, Any]:
    prompt_id = kw.pop("prompt_id", None)
    if not prompt_id:
        raise ValueError("list prompt_version requires prompt_id")
    kw.pop("name", None)
    return await client.list_prompt_versions(prompt_id, **kw)


async def fetch_prompt_record(client: OpikReadClient, prompt_id: str) -> dict[str, Any]:
    return await client.get_prompt(prompt_id)


def prompt_links(settings: Settings, data: dict[str, Any]) -> dict[str, Any]:
    """The prompt's page under its project, or why there is none.

    Same shape as a dataset's: ``project_id`` is nullable on the backend, and
    a prompt created without project scope has no page in v2 at all.
    """
    prompt = data.get("prompt")
    record = prompt if isinstance(prompt, dict) else data
    return scoped_entity_links(settings, record, area="prompts", noun="prompt")


HANDLER = EntityHandler(
    entity_type="prompt",
    list_record_schema="Prompt_Public",
    read_record_schema="Prompt_Detail",
    read_record_key="prompt",
    is_name_searchable=True,
    uri_patterns=(opik_uri("prompts/{id}"),),
    link_fn=prompt_links,
    fetch_fn=fetch,
    on_demand_keys=VERSIONS_KEYS,
    search_by_name_fn=search_by_name,
    list_fn=list_page,
    list_extra_fields=("version_count", "created_at"),
    description=(
        "Prompt metadata + full version list (up to 100 inlined). Returns {prompt, "
        "versions, versionsTruncated}, plus moreVersions with the call for the rest "
        "past 100. Versions that fail to load come back as versionsError: the cause "
        "and the call that loads them."
    ),
)


VERSION_HANDLER = EntityHandler(
    entity_type="prompt_version",
    list_record_schema="PromptVersion_Public",
    fetch_fn=unsupported_fetch,
    parent_page=ParentPage(fetch=fetch_prompt_record, area="prompts", subpath="", noun="prompt"),
    list_fn=list_versions,
    list_extra_fields=("template", "created_at"),
    list_required_kwargs=("prompt_id",),
    id_only=True,
    description=(
        "Prompt version. Currently list-only — pass prompt_id to enumerate. "
        "Use read('prompt', id) to get the prompt + all versions in one call."
    ),
)
