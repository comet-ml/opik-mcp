"""A dashboard's stored ``config`` read as sections of placed widgets; anything malformed is
skipped, since a read shows what is there."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final, Literal

CURRENT_CONFIG_VERSION: Final = 4
_PLACEMENT_KEYS: Final = ("x", "y", "w", "h")


ConfigAge = Literal["current", "older", "unknown", "not_object"]


def config_version(config: object) -> object:
    return config.get("version") if isinstance(config, Mapping) else None


def config_age(config: object) -> ConfigAge:
    """What the Opik UI does with this config on open (``migrateDashboardConfig``):
    replaces a non-object with an empty dashboard, migrates a missing version (read
    as 0) or a whole one below the current, and keeps the current one."""
    if not isinstance(config, Mapping):
        return "not_object"
    version = config.get("version")
    if version is None:
        return "older"
    if isinstance(version, bool) or not isinstance(version, int | float):
        return "unknown"
    if isinstance(version, float) and not version.is_integer():
        return "unknown"
    if version == CURRENT_CONFIG_VERSION:
        return "current"
    return "older" if version < CURRENT_CONFIG_VERSION else "unknown"


def _objects(value: object) -> list[Mapping[str, object]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _placed_widget(
    widget: Mapping[str, object], placements: Mapping[object, Mapping[str, object]]
) -> dict[str, object]:
    placement = placements.get(widget.get("id"))
    layout = {key: placement.get(key) for key in _PLACEMENT_KEYS} if placement is not None else None
    return {**widget, "layout": layout}


def sections_of(config: object) -> list[dict[str, object]]:
    if not isinstance(config, Mapping):
        return []
    sections: list[dict[str, object]] = []
    for section in _objects(config.get("sections")):
        placements = {entry.get("i"): entry for entry in _objects(section.get("layout"))}
        sections.append(
            {
                "id": section.get("id"),
                "title": section.get("title"),
                "widgets": [
                    _placed_widget(widget, placements)
                    for widget in _objects(section.get("widgets"))
                ],
            }
        )
    return sections


def counts_of(config: object) -> tuple[int, int]:
    sections = _objects(config.get("sections")) if isinstance(config, Mapping) else []
    return len(sections), sum(len(_objects(section.get("widgets"))) for section in sections)


__all__ = [
    "CURRENT_CONFIG_VERSION",
    "ConfigAge",
    "config_age",
    "config_version",
    "counts_of",
    "sections_of",
]
