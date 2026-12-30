"""Worker memory in the log, so growth can be traced to what caused it.

A worker that keeps growing is otherwise invisible until Linux kills it. Every
worker logs one ``worker_memory`` line per interval (resident memory, live
Python objects, threads, the sizes of the process caches), and a
``worker_memory_growth`` warning each time resident memory has grown by a set
amount since its lowest reading after the previous warning, however slowly,
naming the requests and scheduled jobs that ran in that time.

Settings (environment, read at start):

- ``BOW_MEMORY_LOG_INTERVAL_S``  seconds between lines; 300 by default, 0 turns it off.
- ``BOW_MEMORY_GROWTH_WARN_MB``  growth that warns; 500 by default.
- ``BOW_MEMORY_DEBUG=1``         also log the allocation sites holding the most
  memory (tracemalloc). Slows the worker; for a diagnosis, not for everyday use.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
import time
import tracemalloc
from collections import Counter
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 300.0
DEFAULT_GROWTH_WARN_MB = 500.0
_MAX_ACTIVITY_KEYS = 200
_TOP_ACTIVITY = 10
_TOP_ALLOCATIONS = 15

# One key per route or job rather than per object: ids become ":id".
_ID_TOKEN = re.compile(
    r"(?<![A-Za-z0-9])(?:[0-9a-fA-F]{8}-[0-9a-fA-F-]{27}|[0-9a-fA-F]{24,}|\d+)(?![A-Za-z0-9])"
)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def normalize(name: str) -> str:
    return _ID_TOKEN.sub(":id", name)


def route_key(method: str, path: str) -> str:
    """API routes by name; everything else (the SPA's hashed asset files,
    health probes) by its first segment, so those cannot use up the names a
    window keeps and crowd an API route out of the warning."""
    if path.startswith("/api/"):
        return f"{method} {normalize(path)}"
    first = path.split("/", 2)[1] if path.count("/") > 1 else ""
    return f"{method} /{first}/*" if first else f"{method} {normalize(path)}"


def rss_mb() -> Optional[float]:
    """Resident memory of this process in MB; None where /proc is missing."""
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    return None


class _Activity:
    """What ran since the last sample: started requests and jobs by name, and
    the requests still running (a long stream that began before the window)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started: Counter = Counter()
        self._running: Counter = Counter()

    def note(self, key: str) -> None:
        with self._lock:
            if key in self._started or len(self._started) < _MAX_ACTIVITY_KEYS:
                self._started[key] += 1

    def begin(self, key: str) -> None:
        self.note(key)
        with self._lock:
            self._running[key] += 1

    def end(self, key: str) -> None:
        with self._lock:
            self._running[key] -= 1
            if self._running[key] <= 0:
                del self._running[key]

    def drain(self) -> Counter:
        """What started since the last call."""
        with self._lock:
            started, self._started = self._started, Counter()
        return started

    def running(self) -> Counter:
        with self._lock:
            return Counter(self._running)


activity = _Activity()


class MemoryActivityMiddleware:
    """Records which routes ran, for the growth warning. Pure ASGI: it never
    touches the request or response, streamed ones included."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        key = route_key(scope.get("method", ""), scope.get("path", ""))
        activity.begin(key)
        try:
            await self.app(scope, receive, send)
        finally:
            activity.end(key)


def watch_scheduler(scheduler) -> None:
    """Count scheduled jobs as activity too (they run outside any request)."""
    from apscheduler.events import EVENT_JOB_SUBMITTED

    def _on_submit(event) -> None:
        activity.note(f"job {normalize(str(event.job_id))}")

    scheduler.add_listener(_on_submit, EVENT_JOB_SUBMITTED)


def _cache_sizes() -> Dict[str, int]:
    sizes: Dict[str, int] = {}
    hub = sys.modules.get("app.ai.context.context_hub")
    if hub is not None:
        sizes["schema_cache"] = len(hub._SCHEMA_CACHE)
        sizes["instructions_cache"] = len(hub._INSTRUCTIONS_CACHE)
    return sizes


def sample() -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "pid": os.getpid(),
        "rss_mb": rss_mb(),
        "py_blocks": sys.getallocatedblocks(),
        "threads": threading.active_count(),
    }
    out.update(_cache_sizes())
    return out


def _top_allocations() -> List[str]:
    stats = tracemalloc.take_snapshot().statistics("lineno")[:_TOP_ALLOCATIONS]
    return [f"{s.traceback[0].filename}:{s.traceback[0].lineno} {s.size / 1e6:.1f}MB/{s.count}" for s in stats]


def _top(counter: Counter) -> str:
    return ", ".join(f"{k} x{n}" for k, n in counter.most_common(_TOP_ACTIVITY)) or "nothing"


class GrowthTracker:
    """Warns each time memory is ``warn_mb`` above its lowest reading since the
    last warning. Measuring from that low point rather than from the previous
    sample is what catches a worker that grows a little every interval."""

    def __init__(self, warn_mb: float, debug: bool = False, clock=time.monotonic) -> None:
        self.warn_mb = warn_mb
        self.debug = debug
        self._clock = clock
        self._baseline: Optional[float] = None
        self._baseline_at = clock()
        self._started: Counter = Counter()  # since the last warning

    def check(self) -> Optional[float]:
        """Log one sample, and the warning when due. Returns resident memory."""
        current = sample()
        for key, n in activity.drain().items():
            if key in self._started or len(self._started) < _MAX_ACTIVITY_KEYS:
                self._started[key] += n
        rss = current["rss_mb"]
        fields = " ".join(f"{k}={v:.0f}" if isinstance(v, float) else f"{k}={v}" for k, v in current.items())
        logger.info("worker_memory %s", fields)
        if rss is not None:
            if self._baseline is None or rss < self._baseline:
                self._baseline, self._baseline_at = rss, self._clock()
            elif rss - self._baseline >= self.warn_mb:
                logger.warning(
                    "worker_memory_growth pid=%s grew %.0f MB (%.0f -> %.0f MB) in %.0f min; "
                    "started since the last warning: %s; still running: %s",
                    current["pid"], rss - self._baseline, self._baseline, rss,
                    (self._clock() - self._baseline_at) / 60.0,
                    _top(self._started), _top(activity.running()),
                )
                self._baseline, self._baseline_at = rss, self._clock()
                self._started.clear()
        if self.debug:
            logger.info("worker_memory_top pid=%s %s", current["pid"], " | ".join(_top_allocations()))
        return rss


async def run(stop_event: Optional[asyncio.Event] = None) -> None:
    interval = _env_float("BOW_MEMORY_LOG_INTERVAL_S", DEFAULT_INTERVAL_S)
    if interval <= 0:
        return
    warn_mb = _env_float("BOW_MEMORY_GROWTH_WARN_MB", DEFAULT_GROWTH_WARN_MB)
    debug = os.environ.get("BOW_MEMORY_DEBUG", "").strip().lower() in ("1", "true", "yes")
    if debug and not tracemalloc.is_tracing():
        tracemalloc.start()
    tracker = GrowthTracker(warn_mb, debug)
    while stop_event is None or not stop_event.is_set():
        try:
            # The snapshot walks every traced block; keep it off the event loop.
            await asyncio.to_thread(tracker.check)
        except Exception:
            logger.exception("worker_memory sample failed")
        try:
            if stop_event is None:
                await asyncio.sleep(interval)
            else:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
