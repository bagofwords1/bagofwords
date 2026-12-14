"""A run that makes tens of thousands of LLM requests (llm.decide over a
table) buffers its usage per minute, not per request: the quota check that
runs before each request sums the buffer, and must not grow with it."""
from __future__ import annotations

from datetime import datetime, timedelta

from app.services import usage_policy_service as ups


def test_buffered_usage_is_merged_per_minute_and_the_daily_sum_stays_exact(monkeypatch):
    monkeypatch.setattr(ups, "has_feature", lambda name: True)
    clock = {"now": datetime(2026, 12, 14, 23, 58, 10)}
    monkeypatch.setattr(ups, "_utcnow", lambda: clock["now"])
    ctx = ups.UsageLimitContext(organization_id="o", user_id="u", source="sandbox_llm")
    for _ in range(30_000):
        ctx.add_tokens(100)
        ctx.add_cost(3)
    clock["now"] += timedelta(minutes=2)  # past midnight: a new day
    for _ in range(10):
        ctx.add_tokens(100)
    assert len(ctx._pending_token_log) == 2 and len(ctx._pending_cost_log) == 1
    assert ctx.pending_tokens == 30_010 * 100 and ctx.pending_cost_micro == 90_000
    ctx._cached_day_start = datetime(2026, 12, 15)
    ctx._cached_day_end = datetime(2026, 12, 16)
    assert ctx._in_cached_day(ctx._pending_token_log) == 1_000  # only today's
    ctx._cached_day_start, ctx._cached_day_end = datetime(2026, 12, 14), datetime(2026, 12, 15)
    assert ctx._in_cached_day(ctx._pending_token_log) == 3_000_000
