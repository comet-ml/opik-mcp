"""Opik's request budgets, from its response headers, and the wait one tool call may spend.

Opik counts some reads per workspace (30 a minute for trace and span lists)
and says so on every response: ``Opik-<Bucket>-Remaining-Limit`` and
``Opik-<Bucket>-Remaining-Limit-TTL-Millis``. A 429 adds ``RateLimit-Reset``,
in whole seconds. The budget is shared with the Opik UI and SDKs, so what is
learned here is a floor, never the whole picture.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Final

import httpx

#: The most one tool call sleeps on rate limits in total. Past it the caller
#: gets the typed error with the wait, since MCP hosts time a tool call out
#: and a long silent sleep reads as a hang.
WAIT_BUDGET_SECONDS: Final = 10.0

_REMAINING_HEADER = re.compile(r"^opik-(?P<bucket>.+)-remaining-limit$", re.IGNORECASE)
_TTL_SUFFIX: Final = "-ttl-millis"
_UUID_SEGMENT = re.compile(
    r"/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)

#: A long-lived hosted process sees many workspaces; past this many entries the
#: table is dropped rather than grown, at the cost of one avoidable 429 each.
_MAX_ENTRIES: Final = 1024

_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

#: (scope, bucket) → what the last response said is left in the bucket, and the
#: monotonic time its window ends.
_left_until: dict[tuple[str, str], tuple[int, float]] = {}

#: "METHOD /path" → the buckets its last response reported.
_buckets_of: dict[str, frozenset[str]] = {}


@dataclass(frozen=True)
class BucketReading:
    bucket: str
    remaining: int
    ttl_seconds: float


def bucket_readings(headers: httpx.Headers) -> list[BucketReading]:
    readings = []
    for name, value in headers.items():
        match = _REMAINING_HEADER.match(name)
        if match is None:
            continue
        try:
            remaining = int(value)
            ttl_millis = int(headers.get(name + _TTL_SUFFIX, "0"))
        except ValueError:
            continue
        readings.append(
            BucketReading(
                bucket=match["bucket"].lower(),
                remaining=remaining,
                ttl_seconds=max(ttl_millis, 0) / 1000,
            )
        )
    return readings


def reset_seconds(resp: httpx.Response) -> int | None:
    """``RateLimit-Reset`` of a 429, or ``None`` when absent or unreadable."""
    try:
        seconds = int(resp.headers.get("RateLimit-Reset", ""))
    except ValueError:
        return None
    return max(seconds, 1)


@dataclass(frozen=True)
class RateLimitRefusal:
    """What a 429 says about itself: how long to wait, and whose budget ran out."""

    retry_after_seconds: int | None
    is_per_key: bool

    @classmethod
    def of(cls, resp: httpx.Response) -> RateLimitRefusal:
        return cls(
            retry_after_seconds=reset_seconds(resp),
            is_per_key=any(
                r.bucket == _PER_CREDENTIAL_BUCKET and r.remaining <= 0
                for r in bucket_readings(resp.headers)
            ),
        )

    @property
    def cause(self) -> str:
        if self.is_per_key:
            return (
                "this API key's request budget, shared by every client that uses "
                "the key, is spent for now"
            )
        return "this workspace's request budget, shared with the Opik UI and SDKs, is spent for now"

    @property
    def wait(self) -> str:
        seconds = self.retry_after_seconds
        return f"after {seconds} s" if seconds else "in a minute"


#: The backend's per-API-key bucket (``generalLimit.headerName``); every other
#: bucket it reports is counted per workspace.
_PER_CREDENTIAL_BUCKET: Final = "user"


@dataclass(frozen=True)
class BudgetScope:
    """Who Opik charges a request to: the workspace, and the credential for the
    per-key bucket. An OAuth bearer without a workspace header stands in for both."""

    workspace: str
    credential: str

    def key_for(self, bucket: str) -> str:
        if bucket == _PER_CREDENTIAL_BUCKET:
            return self.credential
        return self.workspace or self.credential


def budget_scope(*, workspace: str | None, credential: str | None) -> BudgetScope:
    digest = hashlib.sha256(credential.encode()).hexdigest()[:16] if credential else ""
    return BudgetScope(
        workspace=f"ws:{workspace}" if workspace else "",
        credential=f"cred:{digest}" if digest else "",
    )


def endpoint_key(request: httpx.Request) -> str:
    return f"{request.method} {_UUID_SEGMENT.sub('/{id}', request.url.path)}"


def note_response(scope: BudgetScope, endpoint: str, resp: httpx.Response) -> None:
    readings = bucket_readings(resp.headers)
    if not readings:
        return
    now = time.monotonic()
    if len(_left_until) > _MAX_ENTRIES:
        _left_until.clear()
    if len(_buckets_of) > _MAX_ENTRIES:
        _buckets_of.clear()
    _buckets_of[endpoint] = frozenset(r.bucket for r in readings)
    for reading in readings:
        key = (scope.key_for(reading.bucket), reading.bucket)
        _left_until[key] = (reading.remaining, now + reading.ttl_seconds)


@dataclass(frozen=True)
class Closed:
    """A bucket the endpoint spends that, as last reported, cannot take the request."""

    bucket: str
    seconds: float


def closed_bucket(scope: BudgetScope, endpoint: str, *, events: int = 1) -> Closed | None:
    """The bucket that holds the request back longest, or ``None`` when all have room.

    Opik charges each limited bucket one event per row a write carries (a
    batch of 50 spans is 50), and one for any other request.
    """
    now = time.monotonic()
    longest: Closed | None = None
    for bucket in _buckets_of.get(endpoint, ()):
        left, until = _left_until.get((scope.key_for(bucket), bucket), (events, now))
        wait = until - now
        if left >= events or wait <= 0:
            continue
        if longest is None or wait > longest.seconds:
            longest = Closed(bucket, wait)
    return longest


def _refusal_without_sending(request: httpx.Request, closed: Closed) -> httpx.Response:
    """The 429 Opik would answer, built here: the last reading says the bucket
    stays short for longer than this call may wait, so sending only spends budget."""
    seconds = max(math.ceil(closed.seconds), 1)
    return httpx.Response(
        429,
        headers={
            "RateLimit-Reset": str(seconds),
            f"Opik-{closed.bucket}-Remaining-Limit": "0",
            f"Opik-{closed.bucket}-Remaining-Limit-TTL-Millis": str(seconds * 1000),
        },
        request=request,
    )


class WaitBudget:
    """The rate-limit sleep one tool call may still spend."""

    def __init__(self, seconds: float = WAIT_BUDGET_SECONDS) -> None:
        self.left = seconds

    def allows(self, seconds: float) -> bool:
        return seconds <= self.left

    async def spend(self, seconds: float) -> None:
        # Taken before the sleep, so parallel legs of one tool call cannot all
        # pass ``allows`` against the same seconds. A decoration's deadline can
        # cancel the sleep; the part not slept goes back.
        self.left -= seconds
        started = time.monotonic()
        try:
            await _sleep(seconds)
        except BaseException:
            self.left += max(seconds - (time.monotonic() - started), 0.0)
            raise


async def send_within_budget(
    http: httpx.AsyncClient,
    request: httpx.Request,
    *,
    scope: BudgetScope,
    budget: WaitBudget,
    events: int = 1,
    deadline: float | None = None,
) -> httpx.Response:
    """Send, waiting first for a bucket known to be short and again after a 429,
    while the waits fit ``budget``. A bucket known to stay short past the budget
    gets a 429 built here, unsent; otherwise the last response is returned.

    ``deadline`` bounds each response as a whole, body included; the waits on
    the budget are not counted against it."""
    endpoint = endpoint_key(request)
    closed = closed_bucket(scope, endpoint, events=events)
    if closed is not None:
        if not budget.allows(closed.seconds):
            return _refusal_without_sending(request, closed)
        await budget.spend(closed.seconds)
    # After a 429 its own RateLimit-Reset is the wait; the bucket reading it
    # also carries says the same thing and must not be slept a second time.
    while True:
        resp = await _send_by(http, request, deadline)
        note_response(scope, endpoint, resp)
        if resp.status_code != 429:
            return resp
        reset = reset_seconds(resp)
        if reset is None or not budget.allows(reset):
            return resp
        await budget.spend(reset)


async def _send_by(
    http: httpx.AsyncClient, request: httpx.Request, deadline: float | None
) -> httpx.Response:
    """httpx's timeout is per read, so a body that keeps arriving a few bytes at
    a time never trips it. This bounds the whole response, and raises the same
    ``httpx.ReadTimeout`` the callers already turn into a tool error."""
    if deadline is None:
        return await http.send(request)
    try:
        async with asyncio.timeout(deadline) as cm:
            return await http.send(request)
    except TimeoutError as err:
        if not cm.expired():
            raise
        raise httpx.ReadTimeout(
            f"Opik did not finish answering within {deadline:g}s", request=request
        ) from err


def reset_rate_limit_state_for_tests() -> None:
    _left_until.clear()
    _buckets_of.clear()
