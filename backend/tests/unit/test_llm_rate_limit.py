"""The shared per-(org, model) request limiter (app/ai/llm/rate_limit.py).

Contract: never more than max_concurrency requests in flight; starts spaced
to max_rps (split across BOW_WORKERS); a 429 pauses everyone for Retry-After
and halves the limits (down to 1/32), which double back after each quiet
RECOVER_S; transient failures retry with backoff, permanent ones do not, and
no retry is planned past the deadline. One limiter per org and model.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.ai.llm import rate_limit
from app.ai.llm.decisions import DecisionError, parse_retry_after
from app.ai.llm.rate_limit import Limiter, call_with_retries, get_limiter


def run(coro):
    return asyncio.run(coro)


def test_never_more_than_max_concurrency_in_flight():
    async def go():
        lim = Limiter(("o", "m"), max_concurrency=5, max_rps=None)
        peak = 0

        async def one():
            nonlocal peak
            async with lim.slot():
                peak = max(peak, lim.in_flight)
                await asyncio.sleep(0.01)

        await asyncio.gather(*(one() for _ in range(60)))
        return peak, lim.in_flight

    peak, left = run(go())
    assert peak == 5 and left == 0


def test_max_rps_spaces_request_starts(monkeypatch):
    monkeypatch.setenv("BOW_WORKERS", "2")

    async def go():
        lim = Limiter(("o", "m"), max_concurrency=100, max_rps=40)  # 20/s for this worker
        starts = []

        async def one():
            async with lim.slot():
                starts.append(time.monotonic())

        t0 = time.monotonic()
        await asyncio.gather(*(one() for _ in range(21)))
        return max(starts) - t0

    elapsed = run(go())
    assert 0.9 <= elapsed < 1.6


def test_a_429_pauses_everyone_and_halves_then_recovers(monkeypatch):
    async def go():
        lim = Limiter(("o", "m"), max_concurrency=32, max_rps=None)
        lim.on_rate_limited(0.3)
        assert lim.concurrency == 16
        lim.on_rate_limited(0.3)  # same burst: no second halving
        assert lim.concurrency == 16
        t0 = time.monotonic()
        async with lim.slot():
            waited = time.monotonic() - t0
        assert waited >= 0.25
        # Bursts further apart keep halving, never below 1/32.
        for _ in range(10):
            lim._last_429 -= 2
            lim.on_rate_limited(0)
        assert lim.concurrency == 1
        # Quiet periods double it back.
        lim._recover_from -= rate_limit.RECOVER_S * 2
        assert lim.concurrency == 4
        lim._recover_from -= rate_limit.RECOVER_S * 10
        assert lim.concurrency == 32

    run(go())


def test_retries_transient_errors_but_not_permanent_ones():
    calls = {"n": 0}

    async def flaky():
        calls["n"] += 1
        if calls["n"] < 3:
            raise DecisionError("busy", status_code=503, transient=True)
        return "ok"

    async def go():
        lim = Limiter(("o", "m"), 4, None)
        retried = []
        out = await call_with_retries(lim, flaky, max_attempts=5, is_transient=lambda e: e.transient,
                                      retry_after_of=lambda e: 0.01, on_retry=retried.append)
        return out, retried

    out, retried = run(go())
    assert out == "ok" and calls["n"] == 3 and len(retried) == 2

    async def bad():
        calls["n"] += 1
        raise DecisionError("bad request", status_code=400)

    calls["n"] = 0
    with pytest.raises(DecisionError):
        run(call_with_retries(None, bad, max_attempts=5, is_transient=lambda e: e.transient))
    assert calls["n"] == 1


def test_no_retry_is_planned_past_the_deadline():
    calls = {"n": 0}

    async def limited():
        calls["n"] += 1
        raise DecisionError("slow down", status_code=429, retry_after=5.0, transient=True)

    t0 = time.monotonic()
    with pytest.raises(DecisionError):
        run(call_with_retries(None, limited, max_attempts=5, deadline=time.monotonic() + 1.0,
                              is_transient=lambda e: e.transient, retry_after_of=lambda e: e.retry_after))
    assert calls["n"] == 1 and time.monotonic() - t0 < 0.5


def test_one_limiter_per_org_and_model_reconfigured_in_place():
    async def go():
        a = get_limiter("org1", "m1", max_concurrency=8)
        b = get_limiter("org1", "m1", max_concurrency=12, max_rps=50)
        c = get_limiter("org2", "m1", max_concurrency=8)
        return a, b, c

    a, b, c = run(go())
    assert a is b and b.max_concurrency == 12 and b.max_rps == 50
    assert c is not a


@pytest.mark.parametrize("raw,expected", [
    ("2", 2.0), ("0.5", 0.5), ("-3", 0.0), ("9999", 60.0), ("soon", None), (None, None),
])
def test_retry_after_is_parsed_and_bounded(raw, expected):
    assert parse_retry_after(raw) == expected
