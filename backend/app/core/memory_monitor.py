"""Worker memory in the log, so growth can be traced to what caused it.

A worker that keeps growing is otherwise invisible until Linux kills it. Every
worker logs one ``worker_memory`` line per interval (resident memory, live
Python objects, threads, the sizes of the process caches), and a warning when
resident memory grew sharply since the last line, naming the requests and
scheduled jobs that ran in between.

Settings (environment, read at start):

- ``BOW_MEMORY_LOG_INTERVAL_S``  seconds between lines; 300 by default, 0 turns it off.
- ``BOW_MEMORY_GROWTH_WARN_MB``  growth between two lines that warns; 500 by default.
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

    def drain(self) -> Dict[str, List[str]]:
        with self._lock:
            started = [f"{k} x{n}" for k, n in self._started.most_common(_TOP_ACTIVITY)]
            running = [f"{k} x{n}" for k, n in self._running.most_common(_TOP_ACTIVITY)]
            self._started.clear()
        return {"started": started, "running": running}


activity = _Activity()


class MemoryActivityMiddleware:
    """Records which routes ran, for the growth warning. Pure ASGI: it never
    touches the request or response, streamed ones included."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        key = f"{scope.get('method', '')} {normalize(scope.get('path', ''))}"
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


def check(previous_rss: Optional[float], warn_mb: float, debug: bool) -> Optional[float]:
    """Log one sample; warn when memory grew by ``warn_mb`` since
    ``previous_rss``. Returns the resident memory just read."""
    current = sample()
    seen = activity.drain()
    rss = current["rss_mb"]
    fields = " ".join(f"{k}={v:.0f}" if isinstance(v, float) else f"{k}={v}" for k, v in current.items())
    logger.info("worker_memory %s", fields)
    if rss is not None and previous_rss is not None and rss - previous_rss >= warn_mb:
        logger.warning(
            "worker_memory_growth pid=%s grew %.0f MB (%.0f -> %.0f MB) since the last sample; "
            "started in that time: %s; still running: %s",
            current["pid"], rss - previous_rss, previous_rss, rss,
            ", ".join(seen["started"]) or "nothing", ", ".join(seen["running"]) or "nothing",
        )
    if debug:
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
    previous: Optional[float] = None
    while stop_event is None or not stop_event.is_set():
        try:
            # The snapshot walks every traced block; keep it off the event loop.
            previous = await asyncio.to_thread(check, previous, warn_mb, debug)
        except Exception:
            logger.exception("worker_memory sample failed")
        try:
            if stop_event is None:
                await asyncio.sleep(interval)
            else:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
