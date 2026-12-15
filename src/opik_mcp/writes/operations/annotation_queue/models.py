"""The input models of ``annotation_queue.create`` and ``.update``.

Apart from their hooks in ``__init__.py``: mypy reads every Pydantic model as
explicit Any, and the hooks are typed strictly.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from opik_mcp.writes.models import _ClientIdMixin, _RequiredProjectMixin, _StrictBase

#: The view kit the backend accepts, ``LATEST_KIT_VERSION`` in opik-backend's
#: ``AnnotationQueueAnnotatorView``; ``opik-annotate/references/kit-v1.md``
#: documents this version.
KIT_VERSION: Final = 1

QueueText = Annotated[str | None, Field(default=None)]
QueueScoreNames = Annotated[
    list[Annotated[str, Field(min_length=1)]] | None,
    Field(default=None, description="Feedback definitions annotators score, by name."),
]
AnnotatorsPerItem = Annotated[int | None, Field(default=None, ge=1, le=1000)]
LockTimeoutSeconds = Annotated[int | None, Field(default=None, ge=1, le=3600)]


class AnnotatorView(_StrictBase):
    """A custom view annotators see in place of the default trace or thread blocks."""

    html: str = Field(
        min_length=1,
        max_length=200_000,
        description=(
            "One HTML document (inline <script>/<style>, no network) rendered in a "
            "sandboxed frame; read_skill('opik-annotate') has what it can rely on."
        ),
    )
    kit_version: int = Field(default=KIT_VERSION, ge=1, le=KIT_VERSION)
    summary: str = Field(
        min_length=1,
        max_length=1_000,
        description=(
            "One line starting 'Annotators see…' that describes the whole view; "
            "the queue form shows it as written."
        ),
    )

    @field_validator("summary")
    @classmethod
    def _one_line(cls, summary: str) -> str:
        if "\n" in summary or "\r" in summary:
            raise ValueError(
                "summary_multiline: summary is shown as one line; drop the line breaks."
            )
        return summary


class QueueAutomation(_StrictBase):
    """Rules that add matching traces or threads to the queue as they are scored or logged."""

    filter_groups: list[Annotated[str, Field(min_length=1)]] = Field(
        min_length=1,
        max_length=5,
        description=(
            "OQL strings in the language and fields of list(<scope>, filters=…); an item "
            "matching any one group is added, e.g. ['feedback_scores.helpfulness < 0.5']."
        ),
    )
    max_items_in_queue: int | None = Field(
        default=None, ge=1, description="Stop adding once the queue holds this many items."
    )


class AnnotationQueueCreate(_StrictBase, _ClientIdMixin, _RequiredProjectMixin):
    """``POST /v1/private/annotation-queues``: a queue of traces or threads to review."""

    name: str = Field(min_length=1)
    scope: Literal["trace", "thread"]
    description: QueueText
    instructions: QueueText
    comments_enabled: bool | None = None
    feedback_definition_names: QueueScoreNames
    annotators_per_item: AnnotatorsPerItem
    lock_timeout_seconds: LockTimeoutSeconds
    annotator_view: AnnotatorView | None = None
    automation: QueueAutomation | None = None


class AnnotationQueueUpdate(_StrictBase):
    """``PATCH /v1/private/annotation-queues/{id}``: only the fields passed change."""

    id: UUID
    name: str | None = Field(default=None, min_length=1)
    description: QueueText
    instructions: QueueText
    comments_enabled: bool | None = None
    feedback_definition_names: QueueScoreNames
    annotators_per_item: AnnotatorsPerItem
    lock_timeout_seconds: LockTimeoutSeconds
    annotator_view: AnnotatorView | None = None
    clear_annotator_view: bool = Field(
        default=False,
        description=(
            "Remove the custom view; annotators see the default one. Not with annotator_view."
        ),
    )
    automation: QueueAutomation | None = Field(
        default=None, description="Replace the routing rules and turn routing on."
    )
    enable_automation: bool = Field(
        default=False, description="Turn routing back on with the stored rules."
    )
    disable_automation: bool = Field(
        default=False, description="Stop routing items in; the rules are kept."
    )
    clear_max_items_in_queue: bool = Field(
        default=False,
        description=(
            "Remove the item ceiling. With automation, enable_automation or disable_automation."
        ),
    )

    @model_validator(mode="after")
    def _one_change_each(self) -> AnnotationQueueUpdate:
        if self.clear_annotator_view and self.annotator_view is not None:
            raise ValueError(
                "view_conflict: pass annotator_view to set the view or "
                "clear_annotator_view to remove it, not both."
            )
        routing_changes = [
            name
            for name, is_passed in (
                ("automation", self.automation is not None),
                ("enable_automation", self.enable_automation),
                ("disable_automation", self.disable_automation),
            )
            if is_passed
        ]
        if len(routing_changes) > 1:
            raise ValueError(
                f"automation_conflict: pass one of {', '.join(routing_changes)}: automation "
                "replaces the rules and turns routing on, enable_automation turns it on with "
                "the stored rules, disable_automation turns it off."
            )
        # The backend reads an automation without `enabled` as off, so removing the
        # ceiling alone would stop routing.
        if self.clear_max_items_in_queue and not routing_changes:
            raise ValueError(
                "automation_conflict: pass clear_max_items_in_queue with automation, "
                "enable_automation or disable_automation, so routing stays as you mean it."
            )
        if (
            self.clear_max_items_in_queue
            and self.automation is not None
            and self.automation.max_items_in_queue is not None
        ):
            raise ValueError(
                "automation_conflict: pass automation.max_items_in_queue to set the ceiling "
                "or clear_max_items_in_queue to remove it, not both."
            )
        return self
