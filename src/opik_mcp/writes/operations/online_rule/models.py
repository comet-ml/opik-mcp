"""The input models of ``online_rule.create`` and ``.update``.

Apart from its hooks in ``__init__.py``: mypy reads every Pydantic model as
explicit Any, and the hooks are typed strictly.
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from opik_mcp.writes.models import _RequiredProjectMixin, _StrictBase


class JudgeMessage(_StrictBase):
    role: Literal["system", "user", "assistant"]
    content: str = Field(
        min_length=1,
        description="Text with {{variable}} slots, filled from `variables` (trace and span rules).",
    )


class JudgeScore(_StrictBase):
    name: str = Field(min_length=1, description="The feedback score name the rule writes.")
    type: Literal["boolean", "integer", "double"]
    description: str = Field(
        min_length=1, description="What the score means; the judge reads it when it answers."
    )


class OnlineRuleCreate(_StrictBase, _RequiredProjectMixin):
    """``POST /v1/private/automations/evaluators/``: an LLM judge scoring new records."""

    name: str = Field(min_length=1, max_length=150)
    scope: Literal["trace", "thread", "span"] = Field(
        default="trace", description="What each judge call scores."
    )
    model: str = Field(min_length=1, description="The judge model, as the playground names it.")
    temperature: float | None = Field(default=None, ge=0, le=2)
    messages: list[JudgeMessage] = Field(min_length=1)
    variables: dict[str, str] | None = Field(
        default=None,
        description=(
            "Prompt variable -> path in the scored record (input, output, metadata, "
            "input.question, …). Required for trace and span rules; thread rules see "
            "the conversation and take none."
        ),
    )
    scores: list[JudgeScore] = Field(min_length=1)
    sampling_rate: float = Field(
        default=1.0, ge=0, le=1, description="Fraction of new records scored; 1 scores every one."
    )
    filters: str | None = Field(
        default=None,
        description=(
            "Score only the records matching this OQL, the language and fields of "
            "list(<scope>, filters=…)."
        ),
    )
    enabled: bool = True
    trigger_scope: Literal["production", "experiment", "both"] | None = Field(
        default=None, description="Which traces fire the rule; the backend default is production."
    )
    max_cost_usd: float | None = Field(
        default=None, gt=0, description="Spend limit per judge call. Not for span rules."
    )

    @model_validator(mode="after")
    def _variables_match_scope(self) -> OnlineRuleCreate:
        if self.scope == "thread" and self.variables is not None:
            raise ValueError(
                "thread_rule_variables: a thread rule judges the whole conversation and "
                "takes no variables; drop `variables`."
            )
        if self.scope != "thread" and not self.variables:
            raise ValueError(
                "variables_missing: map each {{variable}} in the messages to a path, "
                'e.g. {"input": "input", "output": "output"}.'
            )
        if self.scope == "span" and self.max_cost_usd is not None:
            raise ValueError("span_rule_cost_limit: span rules take no `max_cost_usd`; drop it.")
        return self


class OnlineRuleUpdate(_StrictBase):
    """``PATCH /v1/private/automations/evaluators/{id}``: only the fields passed change.

    The backend replaces the whole rule, so the operation reads it and sends
    it back with these fields changed.
    """

    id: UUID
    name: str | None = Field(default=None, min_length=1, max_length=150)
    model: str | None = Field(default=None, min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    messages: list[JudgeMessage] | None = Field(default=None, min_length=1)
    variables: dict[str, str] | None = None
    scores: list[JudgeScore] | None = Field(default=None, min_length=1)
    sampling_rate: float | None = Field(default=None, ge=0, le=1)
    filters: str | None = Field(
        default=None, description='OQL replacing the rule\'s filters; "" scores every record.'
    )
    enabled: bool | None = None
    trigger_scope: Literal["production", "experiment", "both"] | None = None
    max_cost_usd: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _changes_something(self) -> OnlineRuleUpdate:
        if not self.model_fields_set - {"id"}:
            raise ValueError(
                "nothing_to_change: pass the fields to change, e.g. sampling_rate or filters."
            )
        return self
