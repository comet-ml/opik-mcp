"""Datasets, their items, and items compared across experiments."""

from __future__ import annotations

from typing import Any, Final

from opik_mcp.client.base import OpikClientBase, _ids_param, _search_params, uuid_segment

#: The backend's ``DatasetType`` still spells a test suite ``evaluation_suite``.
TEST_SUITE_ON_WIRE: Final = "evaluation_suite"


def dataset_type_from_wire(wire_type: object) -> object:
    """The type in this server's words: the backend's name for a test suite is its old one."""
    return "test_suite" if wire_type == TEST_SUITE_ON_WIRE else wire_type


class DatasetEndpoints(OpikClientBase):
    async def list_datasets(
        self,
        *,
        name: str | None = None,
        page: int = 1,
        size: int = 10,
    ) -> dict[str, Any]:
        """``GET /v1/private/datasets`` — Spring Page envelope.

        ``name`` is a substring filter used for name-lookup in the read tool.
        """
        params: dict[str, Any] = {"page": page, "size": size}
        if name is not None:
            params["name"] = name
        return await self._get_json(
            "/v1/private/datasets",
            params=params,
            entity_hint="datasets",
        )

    async def get_dataset(self, dataset_id: str) -> dict[str, Any]:
        """``GET /v1/private/datasets/{id}`` — one dataset record."""
        return await self._get_json(
            f"/v1/private/datasets/{uuid_segment(dataset_id, what='dataset')}",
            params=None,
            entity_hint=f"dataset {dataset_id!r}",
        )

    async def get_dataset_latest_version(self, dataset_id: str) -> dict[str, Any] | None:
        """``GET /v1/private/datasets/{id}/versions`` — the newest version, which
        is where a test suite keeps its assertions."""
        page = await self._get_json(
            f"/v1/private/datasets/{dataset_id}/versions",
            params={"page": 1, "size": 1},
            entity_hint=f"dataset {dataset_id!r} versions",
        )
        content = page.get("content") or []
        return content[0] if content else None

    async def list_dataset_items(
        self,
        dataset_id: str,
        *,
        filters: str | None = None,
        page: int = 1,
        size: int = 10,
    ) -> dict[str, Any]:
        """``GET /v1/private/datasets/{id}/items`` — paginated item list.

        ``filters`` is the compiled ``DatasetItemFilter`` array, JSON-encoded:
        the cases' own keys (``data`` with the key beside it), the whole
        payload, the id, tags, source and the trace or span each case came
        from. The endpoint has no ``search`` and no ``sorting`` to pass.
        """
        params: dict[str, Any] = {"page": page, "size": size}
        if filters is not None:
            params["filters"] = filters
        return await self._get_json(
            f"/v1/private/datasets/{uuid_segment(dataset_id, what='dataset')}/items",
            params=params,
            entity_hint=f"dataset {dataset_id!r} items",
        )

    async def get_dataset_item(self, item_id: str) -> dict[str, Any]:
        """``GET /v1/private/datasets/items/{itemId}`` — one case, whole.

        Addressed under ``/datasets/items``, not under the dataset: the id is
        unique on its own, so a caller holding one from a listing needs
        nothing else to read the values the page cut.
        """
        return await self._get_json(
            f"/v1/private/datasets/items/{uuid_segment(item_id, what='dataset item')}",
            params=None,
            entity_hint=f"dataset item {item_id!r}",
        )

    async def list_compared_dataset_items(
        self,
        dataset_id: str,
        /,
        *,
        experiment_ids: list[str],
        filters: str | None = None,
        sorting: str | None = None,
        search: str | None = None,
        page: int = 1,
        size: int = 10,
    ) -> dict[str, Any]:
        """``GET /v1/private/datasets/{id}/items/experiments/items``.

        One row per case with every named experiment's run attached. Filters,
        sorting and search are evaluated on the joined row.
        """
        params: dict[str, Any] = {
            "page": page,
            "size": size,
            "experiment_ids": _ids_param(experiment_ids),
        }
        params.update(
            _search_params(
                filters=filters,
                sorting=sorting,
                search=search,
                from_time=None,
                to_time=None,
                # Bodies never reach the table; let the backend trim them.
                should_truncate=True,
            )
        )
        dataset_segment = uuid_segment(dataset_id, what="dataset")
        return await self._get_json(
            f"/v1/private/datasets/{dataset_segment}/items/experiments/items",
            params=params,
            entity_hint=f"dataset {dataset_id!r} items compared",
        )

    async def list_compared_output_columns(
        self,
        dataset_id: str,
        /,
        *,
        experiment_ids: list[str],
    ) -> dict[str, Any]:
        """``GET /v1/private/datasets/{id}/items/experiments/items/output/columns``.

        The keys the runs' outputs carry, which is what ``output.<key>``
        filters can name. The dataset's own ``data`` keys come off the page.
        """
        dataset_segment = uuid_segment(dataset_id, what="dataset")
        return await self._get_json(
            f"/v1/private/datasets/{dataset_segment}/items/experiments/items/output/columns",
            params={"experiment_ids": _ids_param(experiment_ids)},
            entity_hint=f"dataset {dataset_id!r} output columns",
        )
