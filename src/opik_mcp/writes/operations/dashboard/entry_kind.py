"""Which model a ``widgets`` entry of ``dashboard.update`` is read as."""

from __future__ import annotations


def widget_entry_kind(value: object) -> str:
    """An entry that names an ``id`` changes that widget; one without is a new widget."""
    return "change" if isinstance(value, dict) and "id" in value else "new"


__all__ = ["widget_entry_kind"]
