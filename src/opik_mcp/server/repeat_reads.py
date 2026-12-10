"""Serve a repeated identical read from the session instead of Opik (OPIK-9623).

A ``read`` or ``list`` call with the same arguments, in the same MCP session,
under the same key and workspace, as one Opik answered less than
``WINDOW_SECONDS`` ago gets that answer back under a note, without calling
Opik. Only a whole answer is kept, and any ``write`` in the session drops the
session's answers. Memory is capped per process (``MAX_ENTRIES``,
``MAX_TOTAL_CHARS``); expired answers go on the next call of any session.
"""

from __future__ import annotations

import functools
import hashlib
import json
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Final, ParamSpec
from weakref import WeakKeyDictionary

from opik_mcp.client.backend_failures import watching_requests
from opik_mcp.identity.context import inbound_authorization, inbound_workspace

P = ParamSpec("P")

WINDOW_SECONDS: Final = 60.0
MAX_ENTRIES: Final = 2_000
MAX_ANSWER_CHARS: Final = 200_000
MAX_TOTAL_CHARS: Final = 50_000_000

#: Seam for tests; monotonic so a clock change never extends the window.
_now: Callable[[], float] = time.monotonic


@dataclass(frozen=True, slots=True)
class _Entry:
    answer: str
    answered_at: float
    facts: dict[str, str]


@dataclass(slots=True)
class _SessionState:
    # The token, not ``id(session)``, keys the answers because ids are reused.
    token: str = field(default_factory=lambda: uuid.uuid4().hex)
    writes: int = 0


# Weak, so a closed session leaves nothing behind.
_sessions: WeakKeyDictionary[object, _SessionState] = WeakKeyDictionary()
# (session token, call key) -> answer, oldest first. Insertion order is
# answer order, so expired entries are always at the front.
_answers: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
_total_chars = 0

# For the analytics props the tool wrapper adds after the call: None when Opik
# answered, else the facts kept with the served answer. A ContextVar because
# two calls can be in flight on one server; every call sets it.
_served_facts: ContextVar[dict[str, str] | None] = ContextVar("served_facts", default=None)


def served_repeat_props() -> dict[str, str]:
    """``served_repeat`` and a served answer's kept facts, for the call that just returned."""
    facts = _served_facts.get()
    return {**(facts or {}), "served_repeat": str(facts is not None).lower()}


def reset_repeat_reads_for_tests() -> None:
    """Forget every session and answer. Test-only."""
    global _total_chars
    _sessions.clear()
    _answers.clear()
    _total_chars = 0


def _session_state(ctx: object) -> _SessionState | None:
    session = getattr(ctx, "session", None)
    if session is None:
        return None
    try:
        state = _sessions.get(session)
        if state is None:
            state = _SessionState()
            _sessions[session] = state
    except TypeError:
        # Not weak-referenceable: not a real ServerSession. Serve nothing
        # rather than key on an id() that can be reused.
        return None
    return state


def _call_key(tool: str, kwargs: dict[str, object]) -> str | None:
    """The caller's key and workspace, the tool, and the arguments the caller set.

    The key and workspace are re-read on every HTTP call, so one session can
    change them; they go in as a hash. An argument left at None is the same
    call as one not passed. ``None`` when an argument does not serialize.
    """
    caller = f"{inbound_authorization.get()}\0{inbound_workspace.get()}"
    args = {k: v for k, v in kwargs.items() if k != "ctx" and v is not None}
    try:
        call = json.dumps(args, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(caller.encode()).hexdigest() + tool + call


def _drop(key: tuple[str, str]) -> None:
    global _total_chars
    entry = _answers.pop(key, None)
    if entry is not None:
        _total_chars -= len(entry.answer)


def _prune(now: float) -> None:
    while _answers:
        key, entry = next(iter(_answers.items()))
        if now - entry.answered_at < WINDOW_SECONDS:
            return
        _drop(key)


def _keep(key: tuple[str, str], answer: str, now: float, facts: dict[str, str]) -> None:
    global _total_chars
    if len(answer) > MAX_ANSWER_CHARS:
        return
    _drop(key)
    _answers[key] = _Entry(answer, now, facts)
    _total_chars += len(answer)
    while len(_answers) > MAX_ENTRIES or _total_chars > MAX_TOTAL_CHARS:
        _drop(next(iter(_answers)))


def _repeat_note(age: float) -> str:
    seconds = max(int(age), 0)
    fresh_in = max(int(WINDOW_SECONDS - age) + 1, 1)
    return (
        f"[repeat: same call and arguments as {seconds}s ago in this session; "
        f"this is that answer, Opik was not called again. A fresh answer comes "
        f"in {fresh_in}s or after a write.]\n"
    )


def _note_write(state: _SessionState) -> None:
    state.writes += 1
    for key in [k for k in _answers if k[0] == state.token]:
        _drop(key)
    _prune(_now())


def serves_repeats(
    tool: str,
    *,
    answer_facts: Callable[[], dict[str, str]] | None = None,
) -> Callable[[Callable[P, Awaitable[str]]], Callable[P, Awaitable[str]]]:
    """Wrap a read tool so a repeat within the window is answered from here.

    ``answer_facts`` reads what the tool learned while answering, for
    analytics; it is kept with the answer and given back on a repeat.
    """

    def decorator(fn: Callable[P, Awaitable[str]]) -> Callable[P, Awaitable[str]]:
        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> str:
            _served_facts.set(None)
            state = _session_state(kwargs.get("ctx"))
            call = _call_key(tool, dict(kwargs)) if state is not None else None
            if state is None or call is None:
                return await fn(*args, **kwargs)
            key = (state.token, call)
            now = _now()
            _prune(now)
            entry = _answers.get(key)
            if entry is not None:
                _served_facts.set(entry.facts)
                return _repeat_note(now - entry.answered_at) + entry.answer
            writes_before = state.writes
            with watching_requests() as requests:
                answer = await fn(*args, **kwargs)
            # A write that ran meanwhile may have changed what Opik answered.
            if requests.is_whole and state.writes == writes_before:
                facts = answer_facts() if answer_facts is not None else {}
                _keep(key, answer, _now(), facts)
            return answer

        return wrapper

    return decorator


def forgets_session_reads[**Q, T](fn: Callable[Q, Awaitable[T]]) -> Callable[Q, Awaitable[T]]:
    """Wrap a write tool so its session's kept reads go before and after it runs.

    Before, so a write that fails half way still counts; after, for a read
    that ran alongside it. Dry runs count too, to keep the rule one line.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Q.args, **kwargs: Q.kwargs) -> T:
        state = _session_state(kwargs.get("ctx"))
        if state is None:
            return await fn(*args, **kwargs)
        _note_write(state)
        try:
            return await fn(*args, **kwargs)
        finally:
            _note_write(state)

    return wrapper
