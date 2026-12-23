"""The input models of the evaluation starter operations.

Apart from their hooks in ``__init__.py``: mypy reads every Pydantic model as
explicit Any, and the hooks are typed strictly.
"""

from __future__ import annotations

from typing import ClassVar, Literal
from uuid import UUID

from pydantic import Field, model_validator

from opik_mcp.writes.models import InputOutput, _RequiredProjectMixin, _StrictBase

StarterId = Literal[
    "find_and_fix",
    "prompt_regression",
    "compare_models",
    "follows_prompt",
    "right_tools",
    "grounded",
    "correct_answer",
    "remembers",
    "no_personal_data",
]


class StarterCase(_StrictBase):
    input: dict[str, object] | list[object] | str | None = Field(
        default=None, description="What the agent receives, for a case written from the code."
    )
    expected_output: InputOutput | str = Field(
        default=None,
        description=(
            "The correct answer, when the starter compares against one. Goes with `input` only."
        ),
    )
    trace_id: UUID | None = Field(
        default=None,
        description="The trace to use as the case.",
    )
    reason: str | None = Field(
        default=None, max_length=500, description="Why this trace was picked."
    )
    assertions: list[str] = Field(
        default_factory=list,
        max_length=5,
        description=(
            "Assertion sentences checked on this case alone, next to the set's checks. "
            "Test suites only."
        ),
    )

    @model_validator(mode="after")
    def _require_one_source(self) -> StarterCase:
        if (self.input is None) == (self.trace_id is None):
            raise ValueError(
                "case_source_invalid: a case has either `input` or `trace_id`, not both."
            )
        if self.trace_id is not None and self.expected_output is not None:
            raise ValueError(
                "case_source_invalid: a `trace_id` case keeps no `expected_output`. "
                "Send the trace's input as `input` next to it instead."
            )
        return self


class StarterCheck(_StrictBase):
    kind: Literal["assertion", "metric"] = Field(
        description=(
            "`assertion`: a sentence an LLM judge checks, stored on a test suite. "
            "`metric`: a built-in metric you run yourself; dataset starters only, not stored."
        )
    )
    text: str | None = Field(default=None, max_length=1000, description="The assertion sentence.")
    name: str | None = Field(default=None, max_length=100, description="The metric name.")
    params: dict[str, object] | None = Field(default=None, description="Metric parameters.")

    @model_validator(mode="after")
    def _require_subject(self) -> StarterCheck:
        if self.kind == "assertion" and not (self.text and self.text.strip()):
            raise ValueError("check_text_missing: an assertion check needs `text`.")
        if self.kind == "metric" and not (self.name and self.name.strip()):
            raise ValueError("check_name_missing: a metric check needs `name`.")
        return self


class EvaluationStarterCreate(_StrictBase, _RequiredProjectMixin):
    """``POST /v1/private/evaluation-starters/proposals``."""

    name: str = Field(
        min_length=1, max_length=150, description="Name of the dataset or test suite to create."
    )
    description: str | None = Field(default=None, max_length=255)
    starter_id: StarterId = Field(
        description="The starter this set is for; it decides dataset or test suite."
    )
    harness: str = Field(
        min_length=1,
        max_length=50,
        description="The coding agent running the flow, e.g. `claude_code`, `cursor`, `codex`.",
    )
    cases: list[StarterCase] = Field(min_length=1, max_length=100)
    checks: list[StarterCheck] = Field(default_factory=list, max_length=20)

    _missing_project_error: ClassVar[str] = (
        "project_scope_missing: pass `project_id` or `project_name` to "
        "identify the project the set is for."
    )

    @model_validator(mode="after")
    def _cases_match_source(self) -> EvaluationStarterCreate:
        if len({case.trace_id is None for case in self.cases}) > 1:
            raise ValueError(
                "case_source_invalid: either every case has `trace_id` or every case has `input`."
            )
        return self


class EvaluationStarterDismiss(_StrictBase, _RequiredProjectMixin):
    """``PUT`` or ``DELETE /v1/private/evaluation-starters/dismissal`` for one project."""

    dismissed: bool = Field(
        default=True,
        description="False offers the project's starters again, after the user changed their mind.",
    )

    _missing_project_error: ClassVar[str] = (
        "project_scope_missing: pass `project_id` or `project_name` to "
        "identify the project to stop offering starters for."
    )


__all__ = [
    "EvaluationStarterCreate",
    "EvaluationStarterDismiss",
    "StarterCase",
    "StarterCheck",
    "StarterId",
]
