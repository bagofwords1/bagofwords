"""One request limiter per (organization, model record), shared by every caller.

Every decision request (sandbox ``llm.*``, the Auto router, the tool judge)
and every batch the sandbox sends to a chat model takes a slot here first, so
parallel steps, refreshes and background work in one process together stay
under the model's configured throughput instead of each sending its own 16
at a time.

A limiter caps two things:

- ``max_concurrency``: requests in flight;
- ``max_rps``: requests started per second (optional). With several worker
  processes each takes ``max_rps / BOW_WORKERS`` (approximate but safe; a
  limiter shared across processes would need Redis or the database).

On a 429 it backs off AIMD-style: everyone waits out the provider's
Retry-After, and the limits are halved (down to 1/32), then doubled back after
each ``RECOVER_S`` without a 429, so a mis-set ``max_rps`` corrects itself.

Buckets are per org on purpose: one tenant's backfill can't drain another
tenant's share on a shared deployment.

asyncio primitives belong to one event loop, so the registry is keyed by
loop too (the app has one; tests create many).
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import time
import weakref
from contextlib import asynccontextmanager
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

MIN_FACTOR = 1.0 / 32
RECOVER_S = 30.0
BACKOFF_BASE_S = 0.5
BACKOFF_CAP_S = 8.0


def workers() -> int:
    try:
        return max(1, int(os.environ.get("BOW_WORKERS") or 1))
    except ValueError:
        return 1


class Limiter:
    def __init__(self, key: Tuple[str, str], max_concurrency: int, max_rps: Optional[float]):
        self.key = key
        self.max_concurrency = max(1, int(max_concurrency))
        self.max_rps = float(max_rps) if max_rps else None
        self._cond = asyncio.Condition()
        self._in_flight = 0
        self._next_start = 0.0
        self._pause_until = 0.0
        self._factor = 1.0
        self._last_429 = 0.0
        self._recover_from = 0.0
        # observability
        self.rate_limited = 0
        self.started = 0

    def configure(self, max_concurrency: int, max_rps: Optional[float]) -> None:
        self.max_concurrency = max(1, int(max_concurrency))
        self.max_rps = float(max_rps) if max_rps else None

    # ── effective limits ─────────────────────────────────────────────────
    def _recover(self, now: float) -> None:
        while self._factor < 1.0 and now - self._recover_from >= RECOVER_S:
            self._factor = min(1.0, self._factor * 2)
            self._recover_from += RECOVER_S

    @property
    def concurrency(self) -> int:
        self._recover(time.monotonic())
        return max(1, int(self.max_concurrency * self._factor))

    @property
    def rps(self) -> Optional[float]:
        if self.max_rps is None:
            return None
        self._recover(time.monotonic())
        return max(0.1, self.max_rps / workers() * self._factor)

    @property
    def in_flight(self) -> int:
        return self._in_flight

    # ── slots ────────────────────────────────────────────────────────────
    async def acquire(self) -> None:
        async with self._cond:
            while True:
                now = time.monotonic()
                if now < self._pause_until:
                    try:
                        await asyncio.wait_for(self._cond.wait(), self._pause_until - now)
                    except asyncio.TimeoutError:
                        pass
                    continue
                if self._in_flight >= self.concurrency:
                    await self._cond.wait()
                    continue
                break
            self._in_flight += 1
            self.started += 1
            delay = 0.0
            rps = self.rps
            if rps:
                start = max(now, self._next_start)
                self._next_start = start + 1.0 / rps
                delay = start - now
        if delay > 0:
            try:
                await asyncio.sleep(delay)
            except BaseException:
                await self.release()
                raise

    async def release(self) -> None:
        async with self._cond:
            self._in_flight = max(0, self._in_flight - 1)
            self._cond.notify_all()

    @asynccontextmanager
    async def slot(self):
        await self.acquire()
        try:
            yield
        finally:
            await self.release()

    def on_rate_limited(self, retry_after: Optional[float]) -> None:
        now = time.monotonic()
        self.rate_limited += 1
        # One halving per burst of 429s, not one per request that saw it.
        if now - self._last_429 > 1.0 or self._factor == 1.0:
            self._factor = max(MIN_FACTOR, self._factor / 2)
        self._last_429 = self._recover_from = now
        pause = retry_after if retry_after is not None else BACKOFF_BASE_S
        self._pause_until = max(self._pause_until, now + pause)
        logger.info("rate limit %s: 429, factor %.3f, pausing %.2fs", self.key, self._factor, pause)


_REGISTRY: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[Tuple[str, str], Limiter]]" = \
    weakref.WeakKeyDictionary()


def get_limiter(organization_id: Any, model_record_id: Any, *, max_concurrency: int,
                max_rps: Optional[float] = None) -> Limiter:
    loop = asyncio.get_running_loop()
    bucket = _REGISTRY.get(loop)
    if bucket is None:
        bucket = _REGISTRY[loop] = {}
    key = (str(organization_id or ""), str(model_record_id or ""))
    lim = bucket.get(key)
    if lim is None:
        lim = bucket[key] = Limiter(key, max_concurrency, max_rps)
    else:
        lim.configure(max_concurrency, max_rps)
    return lim


def limiter_for_model(model: Any) -> Limiter:
    """The limiter of an LLMModel row: decision settings for decision models,
    ``config.max_concurrency`` / ``config.max_rps`` (default 16 / none) for chat."""
    if (getattr(model, "model_kind", "chat") or "chat") == "decision":
        from app.ai.llm.decisions import decision_settings
        s = decision_settings(model)
        conc, rps = s["max_concurrency"], s["max_rps"]
    else:
        cfg = dict(getattr(model, "config", None) or {})
        conc = cfg.get("max_concurrency") or 16
        rps = cfg.get("max_rps") or None
    return get_limiter(getattr(model, "organization_id", None), getattr(model, "id", None),
                       max_concurrency=int(conc), max_rps=rps)


def backoff_delay(attempt: int, retry_after: Optional[float] = None) -> float:
    if retry_after is not None:
        return retry_after
    return min(BACKOFF_CAP_S, BACKOFF_BASE_S * (2 ** attempt)) * (0.5 + random.random() / 2)


async def call_with_retries(limiter: Optional[Limiter], fn: Callable[[], Awaitable[T]], *,
                            max_attempts: int = 1, deadline: Optional[float] = None,
                            is_transient: Callable[[BaseException], bool],
                            retry_after_of: Callable[[BaseException], Optional[float]] = lambda e: None,
                            is_rate_limited: Callable[[BaseException], bool] = lambda e: False,
                            on_retry: Optional[Callable[[BaseException], None]] = None) -> T:
    """Run ``fn`` in a limiter slot, retrying transient failures (429, 5xx,
    timeouts) with backoff up to ``max_attempts``. The wait between attempts
    happens outside the slot. Gives up early when the next attempt would start
    after ``deadline`` (time.monotonic())."""
    attempt = 0
    while True:
        try:
            if limiter is None:
                return await fn()
            async with limiter.slot():
                return await fn()
        except Exception as exc:  # noqa: BLE001 - re-raised unless retried
            attempt += 1
            if attempt >= max_attempts or not is_transient(exc):
                raise
            ra = retry_after_of(exc)
            if limiter is not None and is_rate_limited(exc):
                limiter.on_rate_limited(ra)
            delay = backoff_delay(attempt - 1, ra)
            if deadline is not None and time.monotonic() + delay >= deadline:
                raise
            if on_retry is not None:
                on_retry(exc)
            await asyncio.sleep(delay)
