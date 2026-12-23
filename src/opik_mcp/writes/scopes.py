"""OAuth scope names for write operations (spec §5).

The names mirror Comet/Opik's existing permission grammar. Stage 3 of the
dispatcher checks each operation's required scope against the scopes carried
on the active session. In Phase 1 there is no OAuth wiring yet, so the server
hands the dispatcher ``ALL_WRITE_SCOPES`` and every call passes Stage 3; once
real session-bound scopes land, the server will pass the actual set and
nothing in the dispatcher has to change.
"""

from __future__ import annotations

from typing import Final

SCOPE_TRACE_SPAN_THREAD_LOG: Final = "trace_span_thread_log"
SCOPE_TRACE_SPAN_THREAD_ANNOTATE: Final = "trace_span_thread_annotate"
SCOPE_PROMPT_CREATE: Final = "prompt_create"
SCOPE_DATASET_CREATE: Final = "dataset_create"
SCOPE_DATASET_EDIT: Final = "dataset_edit"
SCOPE_EXPERIMENT_CREATE: Final = "experiment_create"
#: The permission opik-backend requires on every agent-insights *job* endpoint
#: (create, get, update, trigger) — the same one that gates reading issues, so
#: turning Diagnostics on through the MCP grants nothing the REST API doesn't.
SCOPE_PROJECT_DATA_VIEW: Final = "project_data_view"
SCOPE_ANNOTATION_QUEUE_CREATE: Final = "annotation_queue_create"
SCOPE_ANNOTATION_QUEUE_EDIT: Final = "annotation_queue_edit"
SCOPE_DASHBOARD_CREATE: Final = "dashboard_create"
SCOPE_DASHBOARD_EDIT: Final = "dashboard_edit"


ALL_WRITE_SCOPES: Final[frozenset[str]] = frozenset(
    {
        SCOPE_TRACE_SPAN_THREAD_LOG,
        SCOPE_TRACE_SPAN_THREAD_ANNOTATE,
        SCOPE_PROMPT_CREATE,
        SCOPE_DATASET_CREATE,
        SCOPE_DATASET_EDIT,
        SCOPE_EXPERIMENT_CREATE,
        SCOPE_PROJECT_DATA_VIEW,
        SCOPE_ANNOTATION_QUEUE_CREATE,
        SCOPE_ANNOTATION_QUEUE_EDIT,
        SCOPE_DASHBOARD_CREATE,
        SCOPE_DASHBOARD_EDIT,
    }
)


__all__ = [
    "ALL_WRITE_SCOPES",
    "SCOPE_ANNOTATION_QUEUE_CREATE",
    "SCOPE_ANNOTATION_QUEUE_EDIT",
    "SCOPE_DASHBOARD_CREATE",
    "SCOPE_DASHBOARD_EDIT",
    "SCOPE_DATASET_CREATE",
    "SCOPE_DATASET_EDIT",
    "SCOPE_EXPERIMENT_CREATE",
    "SCOPE_PROJECT_DATA_VIEW",
    "SCOPE_PROMPT_CREATE",
    "SCOPE_TRACE_SPAN_THREAD_ANNOTATE",
    "SCOPE_TRACE_SPAN_THREAD_LOG",
]
