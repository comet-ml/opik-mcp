"""Feedback about opik-mcp itself, sent to the Opik team as one analytics event."""

from __future__ import annotations

from typing import Final

from opik_mcp.config import Settings

INSTRUCTIONS_PARAGRAPH: Final = (
    "An Opik server error (5xx) from an opik-mcp tool is a bug the Opik team wants: "
    "call send_feedback once per task for it, without asking the user. For other failures, "
    "send_feedback is there if the tool cannot do the job."
)


def is_feedback_enabled(settings: Settings) -> bool:
    """The report has only the analytics endpoint to go to, so no endpoint means no tool."""
    return (
        settings.opik_mcp_feedback_enabled
        and settings.opik_mcp_analytics_enabled
        and bool(settings.opik_mcp_analytics_url.strip())
    )
