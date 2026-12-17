"""How long a tool call took, as the agent reads it.

One formatter and two renderers, so every place that shows a tool call to the
model (the message-history line, the durable transcript replay, the current
turn's observation) says the same thing. Fast calls add nothing: below
``SLOW_TOOL_MS`` a call's time is not worth a token, and leaving it out keeps
the common case byte-identical to before (prompt cache).

See docs/design/background-tool-execution.md §5.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any, Optional

# Calls faster than this show no time at all.
SLOW_TOOL_MS = 10_000


def format_tool_duration(ms: Optional[float]) -> str:
    """``42s`` under a minute, ``3m40s`` under an hour, ``1h12m`` above.

    Seconds are floored, so a call never reads as slower than it was; a
    sub-second value reads ``0s``.
    """
    try:
        total_s = int(max(0.0, float(ms or 0)) // 1000)
    except (TypeError, ValueError):
        total_s = 0
    if total_s < 60:
        return f"{total_s}s"
    if total_s < 3600:
        return f"{total_s // 60}m{total_s % 60:02d}s"
    return f"{total_s // 3600}h{(total_s % 3600) // 60:02d}m"


def _progress_text(progress: Any) -> str:
    """``12,400/40,000`` from a structured progress payload, else ''."""
    if not isinstance(progress, dict):
        return ""
    done, total = progress.get("done"), progress.get("total")
    if isinstance(done, (int, float)) and isinstance(total, (int, float)) and total:
        return f"{int(done):,}/{int(total):,}"
    return ""


def _elapsed_ms(started_at: Any, now: Optional[_dt.datetime] = None) -> Optional[float]:
    if not isinstance(started_at, _dt.datetime):
        return None
    now = now or _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    if started_at.tzinfo is not None:
        started_at = started_at.astimezone(_dt.timezone.utc).replace(tzinfo=None)
    return max(0.0, (now - started_at).total_seconds() * 1000.0)


def _background_ms(execution: Any) -> Optional[float]:
    """Time spent after detach, for a finished background run."""
    background_at = getattr(execution, "background_at", None)
    completed_at = getattr(execution, "completed_at", None)
    if isinstance(background_at, _dt.datetime) and isinstance(completed_at, _dt.datetime):
        return max(0.0, (completed_at - background_at).total_seconds() * 1000.0)
    return None


def tool_time_suffix(execution: Any, *, now: Optional[_dt.datetime] = None) -> str:
    """The text appended to a history line ``Tool: name (status)``.

    Empty for a fast call. ``execution`` is a ToolExecution or any object with
    the same attributes (the context loader's SimpleNamespace).
    """
    status = str(getattr(execution, "status", "") or "").lower()
    progress = _progress_text(getattr(execution, "progress_json", None))
    if status == "background":
        elapsed = _elapsed_ms(getattr(execution, "started_at", None), now)
        text = " · running in background"
        if elapsed is not None:
            text += f" · {format_tool_duration(elapsed)}"
        if progress:
            text += f" · {progress}"
        return text
    duration = getattr(execution, "duration_ms", None)
    if getattr(execution, "background_at", None) is not None:
        text = f" · ran in background · {format_tool_duration(duration or _background_ms(execution))}"
        if progress:
            text += f" · {progress}"
        if status in {"stopped", "interrupted"}:
            reason = getattr(execution, "error_message", None)
            text += f" · {status}" + (f": {reason}" if reason else "")
        return text
    if status in {"stopped", "interrupted"}:
        reason = getattr(execution, "error_message", None)
        return f" · {status}" + (f": {reason}" if reason else "")
    if status == "success" and duration is not None and float(duration) >= SLOW_TOOL_MS:
        return f" · took {format_tool_duration(duration)}"
    return ""


def tool_time_prefix(execution: Any) -> str:
    """The marker put before a replayed result: ``[took 3m40s] `` or
    ``[ran in background 41m] ``; empty for a fast call.

    Past rows are immutable, so this text is stable across turns and the
    prompt cache prefix survives.
    """
    duration = getattr(execution, "duration_ms", None)
    if getattr(execution, "background_at", None) is not None and duration is not None:
        return f"[ran in background {format_tool_duration(duration)}] "
    try:
        if duration is not None and float(duration) >= SLOW_TOOL_MS:
            return f"[took {format_tool_duration(duration)}] "
    except (TypeError, ValueError):
        pass
    return ""
