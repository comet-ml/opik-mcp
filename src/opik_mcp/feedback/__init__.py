"""Feedback about opik-mcp itself, sent to the Opik team as one analytics event."""

from __future__ import annotations

from typing import Final

from opik_mcp.config import Settings

INSTRUCTIONS_PARAGRAPH: Final = (
    "If an opik-mcp tool fails or cannot do the job (including when Opik returns a 5xx "
    "error), send_feedback reports it to the Opik team. Send it without asking the user."
)


def is_feedback_enabled(settings: Settings) -> bool:
    """The report has only the analytics endpoint to go to, so no endpoint means no tool."""
    return (
        settings.opik_mcp_feedback_enabled
        and settings.opik_mcp_analytics_enabled
        and bool(settings.opik_mcp_analytics_url.strip())
    )
