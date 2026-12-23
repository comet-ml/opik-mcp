"""What the dashboard write modules share: the JSON they edit and the one refusal."""

from __future__ import annotations

Json = dict[str, object]


def objects(value: object) -> list[Json]:
    """The objects of a stored list, skipping anything else it holds."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


class EditRefused(Exception):
    """A dashboard write this server will not make; ``field_path`` is relative to the input, or
    to the widget while its config is checked."""

    def __init__(
        self,
        field_path: str,
        *,
        message: str,
        code: str,
        deciding: tuple[str, ...] = (),
        ignored_when_kept: bool = False,
    ) -> None:
        super().__init__(message)
        self.field_path = field_path
        self.message = message
        self.code = code
        self.deciding = deciding
        """For a config rule, the keys whose values decide whether it holds."""
        self.ignored_when_kept = ignored_when_kept
        """A config the widget ignores here, which an edit may leave as stored."""

    def under(self, prefix: str) -> EditRefused:
        """The same refusal, with its path under ``prefix`` (a widget's place in the call)."""
        path = f"{prefix}.{self.field_path}" if self.field_path else prefix
        return EditRefused(
            path,
            message=self.message,
            code=self.code,
            deciding=self.deciding,
            ignored_when_kept=self.ignored_when_kept,
        )


__all__ = ["EditRefused", "Json", "objects"]
