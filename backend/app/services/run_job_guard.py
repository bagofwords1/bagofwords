"""Keep a run job from writing a result it must discard.

A run job (app/services/dashboard_run_jobs.py) sets a guard for the duration
of its run. Every place that writes a run's result -- a reader's row
(viewer_result_store.store_viewer_result) or the conversation owner's shared
rows (StepService.rerun_step) -- asks it first. It answers "discard" when the
job was cancelled (a cancelled job never writes a result) or when the run
failed only because the connection was busy (the job is queued again, and
the reader keeps their previous values meanwhile).
"""
from contextvars import ContextVar
from typing import Awaitable, Callable, Optional

Guard = Callable[[Optional[str]], Awaitable[bool]]

_guard: ContextVar[Optional[Guard]] = ContextVar("bow_run_job_guard", default=None)


class RunDiscarded(Exception):
    """The run's result must not be written; the job decides what happens next."""


def set_guard(guard: Guard):
    return _guard.set(guard)


def reset_guard(token) -> None:
    _guard.reset(token)


async def check(status: Optional[str]) -> None:
    """Raise RunDiscarded when the active job must not write a result with
    this status ('success' / 'error'). No job: always allowed."""
    guard = _guard.get()
    if guard is not None and await guard(status):
        raise RunDiscarded()
