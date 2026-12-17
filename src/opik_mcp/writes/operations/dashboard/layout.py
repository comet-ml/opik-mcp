"""The dashboard grid as the Opik UI lays it out (opik-frontend ``lib/dashboard/layout.ts``)."""

# The UI compacts a section's layout upwards on load and saves what it compacted, so
# a layout written with a gap or an overlap is rewritten by the first open tab.

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

GRID_COLUMNS: Final = 6
MAX_HEIGHT: Final = 12


@dataclass(frozen=True)
class SizeRule:
    w: int
    h: int
    min_w: int
    min_h: int


_SIZES: Final[dict[str, SizeRule]] = {
    "project_metrics": SizeRule(w=2, h=4, min_w=2, min_h=4),
    "project_stats_card": SizeRule(w=1, h=2, min_w=1, min_h=2),
    "text_markdown": SizeRule(w=2, h=4, min_w=1, min_h=4),
    "experiments_feedback_scores": SizeRule(w=2, h=4, min_w=2, min_h=4),
    "experiment_leaderboard": SizeRule(w=6, h=6, min_w=4, min_h=4),
    "ollie_chart": SizeRule(w=2, h=4, min_w=2, min_h=3),
    "view": SizeRule(w=2, h=4, min_w=1, min_h=1),
}
_DEFAULT_SIZE: Final = SizeRule(w=2, h=2, min_w=1, min_h=1)
BUILT_IN_TYPES: Final = (
    "project_metrics",
    "project_stats_card",
    "text_markdown",
    "experiments_feedback_scores",
    "experiment_leaderboard",
)
"""The widget types this server writes; the others in ``_SIZES`` are Ollie's."""


def size_minimums() -> str:
    """The smallest size of each built-in type, for the size field's schema."""
    return "A widget's size; the smallest each type takes, w x h: " + ", ".join(
        f"{widget_type} {size_rule(widget_type).min_w}x{size_rule(widget_type).min_h}"
        for widget_type in BUILT_IN_TYPES
    )


def size_rule(widget_type: object) -> SizeRule:
    return _SIZES.get(str(widget_type), _DEFAULT_SIZE)


def size_problem(widget_type: object, *, w: int, h: int) -> str | None:
    """Why ``w`` by ``h`` is outside what the UI lets this widget take, or ``None``."""
    rule = size_rule(widget_type)
    if not rule.min_w <= w <= GRID_COLUMNS or not rule.min_h <= h <= MAX_HEIGHT:
        return (
            f"a {widget_type} widget takes w {rule.min_w}-{GRID_COLUMNS} and "
            f"h {rule.min_h}-{MAX_HEIGHT}; got w {w}, h {h}"
        )
    return None


def _int(item: Mapping[str, object], key: str) -> int:
    value = item.get(key)
    return value if isinstance(value, int) else 0


def _overlap(first: Mapping[str, object], second: Mapping[str, object]) -> bool:
    return (
        _int(first, "x") < _int(second, "x") + _int(second, "w")
        and _int(second, "x") < _int(first, "x") + _int(first, "w")
        and _int(first, "y") < _int(second, "y") + _int(second, "h")
        and _int(second, "y") < _int(first, "y") + _int(first, "h")
    )


def overlapping(item: Mapping[str, object], others: list[dict[str, object]]) -> list[object]:
    """The ids of the layout entries ``item`` would cover."""
    return [
        other.get("i")
        for other in others
        if other.get("i") != item.get("i") and _overlap(item, other)
    ]


def first_free_place(layout: list[dict[str, object]], *, w: int) -> tuple[int, int]:
    """Where the UI's ``findFirstAvailablePosition`` puts a widget: the leftmost run of
    ``w`` columns whose tallest column is lowest; a gap under a widget is not free."""
    heights = [0] * GRID_COLUMNS
    for item in layout:
        bottom = _int(item, "y") + _int(item, "h")
        for column in range(_int(item, "x"), min(_int(item, "x") + _int(item, "w"), GRID_COLUMNS)):
            heights[column] = max(heights[column], bottom)
    width = min(w, GRID_COLUMNS)
    best_x, best_y = 0, max(heights[:width])
    for x in range(1, GRID_COLUMNS - width + 1):
        top = max(heights[x : x + width])
        if top < best_y:
            best_x, best_y = x, top
    return best_x, best_y


def placed(
    widget_id: str, widget_type: object, *, x: int, y: int, w: int, h: int
) -> dict[str, object]:
    """A new layout entry, with the limits the UI stores beside the place."""
    rule = size_rule(widget_type)
    return {
        "i": widget_id,
        "x": x,
        "y": y,
        "w": w,
        "h": h,
        "minW": rule.min_w,
        "minH": rule.min_h,
        "maxW": GRID_COLUMNS,
        "maxH": MAX_HEIGHT,
    }


def compact(layout: list[dict[str, object]]) -> list[dict[str, object]]:
    """Every entry moved up until it meets one above it, in the UI's order (top to bottom, left
    to right); only ``y`` changes. As react-grid-layout's ``compactItem``, an entry starts no
    lower than the bottom of those already settled, and one that collides jumps below what it
    hits, so a stored ``y`` far down costs nothing."""
    settled: list[dict[str, object]] = []
    moved: dict[int, int] = {}
    for index in sorted(
        range(len(layout)),
        key=lambda position: (_int(layout[position], "y"), _int(layout[position], "x")),
    ):
        item = dict(layout[index])
        bottom = max((_int(other, "y") + _int(other, "h") for other in settled), default=0)
        item["y"] = min(max(_int(item, "y"), 0), bottom)
        while _int(item, "y") > 0 and not any(
            _overlap({**item, "y": _int(item, "y") - 1}, other) for other in settled
        ):
            item["y"] = _int(item, "y") - 1
        while hit := next((other for other in settled if _overlap(item, other)), None):
            item["y"] = _int(hit, "y") + _int(hit, "h")
        settled.append(item)
        moved[index] = _int(item, "y")
    return [{**item, "y": moved[position]} for position, item in enumerate(layout)]


__all__ = [
    "BUILT_IN_TYPES",
    "GRID_COLUMNS",
    "MAX_HEIGHT",
    "SizeRule",
    "compact",
    "first_free_place",
    "overlapping",
    "placed",
    "size_minimums",
    "size_problem",
    "size_rule",
]
