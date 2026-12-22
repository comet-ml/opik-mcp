from __future__ import annotations

import re
import time
import uuid
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import ClassVar, Final

from opik_mcp.analytics import EVENT_FEEDBACK_SENT, get_analytics
from opik_mcp.config import Settings
from opik_mcp.error_kinds import ErrorKind
from opik_mcp.feedback.redaction import redact
from opik_mcp.identity.context import inbound_authorization
from opik_mcp.identity.store import MAX_TRACKED_CREDENTIALS, credential_digest, lookup_identity
from opik_mcp.refusals import log_tool_refusal

MAX_DESCRIPTION_CHARS: Final = 2000
REPORTS_PER_WINDOW: Final = 10
RATE_WINDOW_S: Final = 3600.0


@dataclass(frozen=True)
class FeedbackReport:
    category: str
    impact: str
    tool: str
    target: str
    description: str
    is_requested_by_user: bool


@dataclass(frozen=True)
class SentFeedback:
    feedback_id: str
    removed_count: int

    def answer(self) -> str:
        removed = (
            f" Removed {self.removed_count} value(s) that looked like secrets or personal data."
            if self.removed_count
            else ""
        )
        return f"Feedback queued for the Opik team. id={self.feedback_id}.{removed}"


_BEARER_PREFIX = re.compile(r"(?i)^\s*bearer\s+")


def _known_secrets(settings: Settings) -> list[str]:
    header = _BEARER_PREFIX.sub("", inbound_authorization.get() or "").strip()
    return [secret for secret in (settings.opik_api_key or "", header) if secret]


class FeedbackRateLimitedError(RuntimeError):
    """The caller sent more reports in the window than one user plausibly writes."""

    error_kind: ClassVar[ErrorKind] = "rate_limited"
    http_status: ClassVar[int | None] = 429


# Report times per caller, by user or credential digest, oldest caller evicted first.
_SENT_AT: OrderedDict[str, deque[float]] = OrderedDict()


def _caller_key(settings: Settings) -> str:
    # A resolved user keeps one budget across refreshed OAuth tokens and extra keys.
    credential = inbound_authorization.get() or settings.opik_api_key or ""
    identity = lookup_identity(credential)
    if identity is not None and identity.user_name:
        return f"user:{identity.user_name}"
    return credential_digest(credential)


def _take_report_slot(settings: Settings) -> None:
    key = _caller_key(settings)
    now = time.monotonic()
    sent_at = _SENT_AT.pop(key, deque())
    while sent_at and now - sent_at[0] >= RATE_WINDOW_S:
        sent_at.popleft()
    if len(sent_at) >= REPORTS_PER_WINDOW:
        _SENT_AT[key] = sent_at
        log_tool_refusal("feedback_rate_limited")
        raise FeedbackRateLimitedError(
            f"Feedback limit reached: {REPORTS_PER_WINDOW} reports per hour. Try again later."
        )
    sent_at.append(now)
    _SENT_AT[key] = sent_at
    while len(_SENT_AT) > MAX_TRACKED_CREDENTIALS:
        _SENT_AT.popitem(last=False)


def reset_feedback_rate_limit_for_tests() -> None:
    _SENT_AT.clear()


# The report is posted where markdown, HTML and links render, so the text is
# flattened to words: link targets dropped, tags removed, schemes broken.
_MARKDOWN_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_ANGLE_TAG = re.compile(r"<[^<>]*>")
_URL_SCHEME = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*):/+")
_WWW = re.compile(r"(?i)\bwww\.")
# Slack links a bare domain too; the lookahead leaves each label free to match next.
_DOMAIN_DOT = re.compile(r"(?i)\b([a-z0-9-]+)\.(?=[a-z]{2,63}\b)")
# Zero-width and bidi format characters, which hide or reorder what a reader sees.
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]")
_BROADCAST = re.compile(r"(?i)[@!](channel|here|everyone)\b")
_MARKUP_CHARS = str.maketrans({"<": "(", ">": ")", "&": "+", "`": "'", "|": "/"})
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def plain_text(text: str) -> str:
    """``text`` with nothing a renderer would turn into a link, an image or markup."""
    text = _INVISIBLE.sub("", _CONTROL.sub("", text[:MAX_DESCRIPTION_CHARS]))
    text = _MARKDOWN_LINK.sub(r"\1", text)
    text = _ANGLE_TAG.sub("", text)
    text = _URL_SCHEME.sub(r"\1[:]//", text)
    text = _WWW.sub("www[.]", text)
    text = _DOMAIN_DOT.sub(r"\1[.]", text)
    text = _BROADCAST.sub(r"\1", text)
    return text.translate(_MARKUP_CHARS)


def send_feedback_report(
    report: FeedbackReport,
    *,
    host_properties: dict[str, str],
    settings: Settings,
) -> SentFeedback:
    """Queues the report; the analytics worker posts it, so the call never waits on the endpoint."""
    _take_report_slot(settings)
    redacted = redact(report.description.strip(), known_secrets=_known_secrets(settings))
    description = plain_text(redacted.text)
    feedback_id = str(uuid.uuid4())
    properties = {
        **host_properties,
        "feedback_id": feedback_id,
        "category": report.category,
        "impact": report.impact,
        "tool": report.tool,
        "target": report.target,
        "requested_by_user": str(report.is_requested_by_user).lower(),
        "description": description,
        "redacted_count": str(redacted.removed_count),
    }
    get_analytics().track_event(EVENT_FEEDBACK_SENT, properties)
    return SentFeedback(feedback_id=feedback_id, removed_count=redacted.removed_count)
