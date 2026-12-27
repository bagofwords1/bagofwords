"""Telling the framing-sites refresh apart from the request under test."""
import asyncio


def is_framing_sites_refresh() -> bool:
    """Whether the current task is the security-headers middleware's
    background read of the allowed framing sites. Whichever request comes
    after that list turns stale (REFRESH_SECONDS) starts it, so it lands in a
    measured request by the clock alone. It runs in a task of its own.

    For tests that count a request's SQL statements: call it from the
    `before_cursor_execute` listener and leave the statement out when true."""
    from app.services.frame_ancestors_service import _refresh

    try:
        task = asyncio.current_task()
    except RuntimeError:  # no running loop on this thread
        return False
    return task is not None and getattr(task.get_coro(), "cr_code", None) is _refresh.__code__
