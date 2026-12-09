"""Serve a repeated identical read from the session instead of Opik (OPIK-9623).

An agent stuck in a loop sends the same ``read`` or ``list`` call again and
again. Some of the endpoints behind them aggregate over a whole project and
have no backend rate limit, so each repeat is real load. Within one MCP
session, a call with the same tool and the same arguments as one answered
less than ``WINDOW_SECONDS`` ago gets that answer back, with a note on top,
and Opik is not called.

What counts as the same session: the ``ServerSession`` object FastMCP hands
the tool in ``ctx``. Streamable HTTP keeps one per ``Mcp-Session-Id``, stdio
has one per process. A call without a session (a direct call, a test) is
never served from here.

What is kept: only an answer that came back whole. A raised error (a 429, a
5xx, a refused argument) is never kept, so a repeat tries Opik again. Neither
is an answer that says part of it failed to load (``_DEGRADED_MARKERS``),
since the repeat is the caller's way to get the missing part.

What drops it: the window, counted from when Opik answered, so a served
answer is never older than ``WINDOW_SECONDS``; and any ``write`` in the same
session, since the write may change what the read returned.

Memory: at most ``MAX_ENTRIES`` answers and ``MAX_TOTAL_CHARS`` characters
for the whole process, oldest dropped first; an answer longer than
``MAX_ANSWER_CHARS`` is not kept. Entries expire with the window, so the
store empties itself when the calls stop.
"""

from __future__ import annotations

import functools
import json
import time
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final, ParamSpec
from weakref import WeakKeyDictionary

P = ParamSpec("P")

WINDOW_SECONDS: Final = 60.0
MAX_ENTRIES: Final = 2_000
MAX_ANSWER_CHARS: Final = 200_000
MAX_TOTAL_CHARS: Final = 50_000_000

#: Text that only an answer with a failed part carries: the decorations'
#: "Could not load …" / "Could not check …" and the thread's messagesError.
_DEGRADED_MARKERS: Final = ("Could not load", "Could not check", "Failed to load")

#: Seam for tests; monotonic so a clock change never extends the window.
_now: Callable[[], float] = time.monotonic


@dataclass(frozen=True, slots=True)
class _Entry:
    answer: str
    answered_at: float


# Session -> opaque token. Weak, so a closed session leaves nothing behind;
# the token, not ``id(session)``, keys the store because ids are reused.
_session_tokens: WeakKeyDictionary[object, str] = WeakKeyDictionary()
# (session token, call key) -> answer, oldest first. Insertion order is
# answer order, so expired entries are always at the front.
_answers: OrderedDict[tuple[str, str], _Entry] = OrderedDict()
_total_chars = 0

# Whether the call that just returned was answered from here, for the analytics
# props the tool wrapper adds after the call. A ContextVar because two calls
# can be in flight on one server; every call sets it before it returns.
_served_repeat: ContextVar[bool] = ContextVar("served_repeat", default=False)


def served_repeat_props() -> dict[str, str]:
    """``served_repeat`` for the read or list call that just returned."""
    return {"served_repeat": str(_served_repeat.get()).lower()}


def reset_repeat_reads_for_tests() -> None:
    """Forget every session and answer. Test-only."""
    global _total_chars
    _session_tokens.clear()
    _answers.clear()
    _total_chars = 0


def _session_token(ctx: object) -> str | None:
    session = getattr(ctx, "session", None)
    if session is None:
        return None
    try:
        token = _session_tokens.get(session)
        if token is None:
            token = uuid.uuid4().hex
            _session_tokens[session] = token
    except TypeError:
        # Not weak-referenceable: not a real ServerSession. Serve nothing
        # rather than key on an id() that can be reused.
        return None
    return token


def _call_key(tool: str, kwargs: dict[str, object]) -> str | None:
    """Tool name plus the arguments the caller set, in a stable order.

    An argument left at None is the same call as one not passed. ``None``
    when an argument does not serialize, which then is never served from here.
    """
    args = {k: v for k, v in kwargs.items() if k != "ctx" and v is not None}
    try:
        return tool + json.dumps(args, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return None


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


def _keep(key: tuple[str, str], answer: str, now: float) -> None:
    global _total_chars
    if len(answer) > MAX_ANSWER_CHARS or any(m in answer for m in _DEGRADED_MARKERS):
        return
    _drop(key)
    _answers[key] = _Entry(answer, now)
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


def forget_session_reads(ctx: object) -> None:
    """Drop every answer kept for this call's session."""
    token = _session_token(ctx)
    if token is None:
        return
    for key in [k for k in _answers if k[0] == token]:
        _drop(key)


def serves_repeats(
    tool: str,
) -> Callable[[Callable[P, Awaitable[str]]], Callable[P, Awaitable[str]]]:
    """Wrap a read tool so a repeat within the window is answered from here."""

    def decorator(fn: Callable[P, Awaitable[str]]) -> Callable[P, Awaitable[str]]:
        @functools.wraps(fn)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> str:
            _served_repeat.set(False)
            token = _session_token(kwargs.get("ctx"))
            call = _call_key(tool, dict(kwargs)) if token is not None else None
            if token is None or call is None:
                return await fn(*args, **kwargs)
            key = (token, call)
            now = _now()
            _prune(now)
            entry = _answers.get(key)
            if entry is not None:
                _served_repeat.set(True)
                return _repeat_note(now - entry.answered_at) + entry.answer
            answer = await fn(*args, **kwargs)
            _keep(key, answer, _now())
            return answer

        return wrapper

    return decorator


def forgets_session_reads[**Q, T](fn: Callable[Q, Awaitable[T]]) -> Callable[Q, Awaitable[T]]:
    """Wrap a write tool so every call drops its session's kept reads first.

    First, not after: a write that fails half way may still have changed
    something, and a dry run is dropped too, to keep the rule one line.
    """

    @functools.wraps(fn)
    async def wrapper(*args: Q.args, **kwargs: Q.kwargs) -> T:
        forget_session_reads(kwargs.get("ctx"))
        return await fn(*args, **kwargs)

    return wrapper
