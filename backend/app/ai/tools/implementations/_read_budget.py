"""How much of one file read the model is shown.

A read used to show 8,000 characters whatever the model, so a 36,000-character
page took five calls and the agent could stop after the first. The budget now
follows the model's context window, and is counted the way the transcript
counts it: in tokens (Hebrew or Chinese costs several times more per character
than English), and in the JSON a tool result is sent as (escaping makes some
text longer).
"""
from __future__ import annotations

import json
from typing import Any

from app.ai.context.parts import estimate_tokens

# Share of the context window for one read, and for all reads of one step (the
# planner can call several in parallel). The transcript never trims its last
# two steps, so two full steps must fit beside the prompt and the history.
_READ_WINDOW_SHARE = 0.15
_STEP_WINDOW_SHARE = 0.30
_ASSUMED_WINDOW_TOKENS = 128_000
# A read always shows this much, whatever the model or the step's other reads.
MIN_SHOWN_CHARS = 8_000
# The transcript cuts a rendered result at MAX_RESULT_CHARS (100,000) from the
# end, where the "continue from" note is; stay under it with room for both the
# note and the summary.
MAX_SHOWN_JSON_CHARS = 90_000

# runtime_ctx key: a dict shared by the reads of one step ({"tokens": used}).
STEP_LEDGER_KEY = "step_read_ledger"


def _window_tokens(runtime_ctx: dict[str, Any] | None) -> int:
    window = getattr((runtime_ctx or {}).get("model"), "context_window_tokens", None)
    if isinstance(window, int) and not isinstance(window, bool) and window > 0:
        return window
    return _ASSUMED_WINDOW_TOKENS


def fit_read(text: str, runtime_ctx: dict[str, Any] | None = None, *, max_chars: int | None = None) -> str:
    """The longest prefix of ``text`` this read may show.

    Charges the step's ledger, when there is one, for what it returns.
    """
    window = _window_tokens(runtime_ctx)
    ledger = (runtime_ctx or {}).get(STEP_LEDGER_KEY)
    ledger = ledger if isinstance(ledger, dict) else None
    used = int((ledger or {}).get("tokens") or 0)
    token_budget = int(min(window * _READ_WINDOW_SHARE, window * _STEP_WINDOW_SHARE - used))

    def fits(end: int) -> bool:
        part = text[:end]
        return (
            estimate_tokens(part) <= token_budget
            and len(json.dumps(part, ensure_ascii=False)) <= MAX_SHOWN_JSON_CHARS
        )

    # Nothing past MAX_SHOWN_JSON_CHARS can fit; bound the search by it.
    limit = min(len(text), MAX_SHOWN_JSON_CHARS)
    if max_chars is not None:
        limit = min(limit, max_chars)
    if limit > MIN_SHOWN_CHARS and not fits(limit):
        low, high = MIN_SHOWN_CHARS, limit
        while high - low > 1:
            mid = (low + high) // 2
            if fits(mid):
                low = mid
            else:
                high = mid
        limit = low
    shown = text[:limit]
    if ledger is not None:
        ledger["tokens"] = used + estimate_tokens(shown)
    return shown


def end_at_line(shown: str, *, more: bool) -> str:
    """``shown`` without its last, cut line, unless that would drop much of it."""
    if not more:
        return shown
    end = shown.rfind("\n") + 1
    return shown[:end] if end >= len(shown) * 0.8 else shown
