from __future__ import annotations

import json


def json_answer(value: object) -> str:
    """The answer as compact JSON text; FastMCP would indent a returned dict, which
    the host's model reads as tokens."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)
