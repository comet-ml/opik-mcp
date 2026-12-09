"""Whether a backend request in this tool call failed, even when the answer hides it.

A composite read catches a failed child request and still answers, with an
empty child list, so the answer alone cannot say it is partial.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import httpx


@dataclass(slots=True)
class RequestLedger:
    unanswered: int = 0
    has_failed: bool = False

    @property
    def is_whole(self) -> bool:
        """Every request got an answer, and none was a 429 or a 5xx."""
        return self.unanswered == 0 and not self.has_failed


# Holds a mutable ledger, so requests made in tasks forked from the tool call
# (a gather of child requests) count in the same one.
_ledger: ContextVar[RequestLedger | None] = ContextVar("opik_request_ledger", default=None)


@contextmanager
def watching_requests() -> Iterator[RequestLedger]:
    ledger = RequestLedger()
    token = _ledger.set(ledger)
    try:
        yield ledger
    finally:
        _ledger.reset(token)


async def note_request(_request: httpx.Request) -> None:
    ledger = _ledger.get()
    if ledger is not None:
        ledger.unanswered += 1


async def note_response(response: httpx.Response) -> None:
    # A request that raises (a timeout, a refused connection) never gets
    # here, so it stays unanswered.
    ledger = _ledger.get()
    if ledger is None:
        return
    ledger.unanswered -= 1
    # A 404 or a 400 is Opik's answer; a 429 or a 5xx is a part not loaded.
    if response.status_code == 429 or response.status_code >= 500:
        ledger.has_failed = True
