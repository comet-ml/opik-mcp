"""What the dashboard write modules share: the JSON they edit and the one refusal."""

from __future__ import annotations

Json = dict[str, object]


def objects(value: object) -> list[Json]:
    """The objects of a stored list, skipping anything else it holds."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


class EditRefused(Exception):
    """A dashboard write this server will not make; ``field_path`` is relative to the input."""

    def __init__(self, field_path: str, *, message: str, code: str) -> None:
        super().__init__(message)
        self.field_path = field_path
        self.message = message
        self.code = code


__all__ = ["EditRefused", "Json", "objects"]
