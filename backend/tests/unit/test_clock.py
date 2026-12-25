"""Unit tests for the planner clock module (weekday + work-week convention).

The per-turn ``<time>`` block must spell out the weekday of "today" and the
week's date range, because LLMs are unreliable at deriving either from a bare
``YYYY-MM-DD`` — the root cause of the "wrong day of week / wrong week" bugs,
especially for Sunday-start (Hebrew/Arabic) work weeks.
"""

from app.ai.agents.planner.clock import (
    resolve_first_weekday,
    time_block,
)


def test_resolve_first_weekday_auto_from_locale():
    # Hebrew/Arabic -> Sunday (6); everything else -> Monday/ISO (0).
    assert resolve_first_weekday(None, "he") == 6
    assert resolve_first_weekday(None, "he-IL") == 6
    assert resolve_first_weekday("auto", "ar") == 6
    assert resolve_first_weekday(None, "en") == 0
    assert resolve_first_weekday(None, None) == 0


def test_invalid_timezone_falls_back_without_error():
    # Bad tz must not raise; it falls back to server-local and still renders.
    block = time_block("Not/AZone", "monday", "en")
    assert "<time>" in block
    assert "week starts on Monday" in block
