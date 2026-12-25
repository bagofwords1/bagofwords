"""Unit tests for the durable eval run-finished wake dispatch.

The wake is delivered as a one-shot APScheduler job (durable jobstore) rather
than an in-process asyncio task, so a worker crash before it runs recovers on
restart. These tests cover the dispatch/claim wiring deterministically; the
create-then-clear ordering and the actual completion are exercised in the
sandbox loop.
"""
from unittest.mock import AsyncMock, patch

import pytest

from app.services.test_run_service import (
    TestRunService,
    run_eval_wake,
)


def test_schedule_never_raises_on_scheduler_error():
    # A scheduler hiccup must not block run finalization.
    with patch("app.core.scheduler.scheduler") as sched:
        sched.add_job.side_effect = RuntimeError("scheduler down")
        TestRunService()._schedule_eval_wake("run-1")  # should swallow


@pytest.mark.asyncio
async def test_run_eval_wake_claims_then_delivers():
    with patch("app.core.scheduler.claim_scheduled_run", return_value=True) as claim, \
         patch.object(TestRunService, "_fire_eval_wake", new=AsyncMock()) as fire:
        await run_eval_wake("eval_wake:run-1", "run-1")
    claim.assert_called_once_with("eval_wake:run-1")
    fire.assert_awaited_once_with("run-1")


@pytest.mark.asyncio
async def test_run_eval_wake_skips_when_claim_lost():
    # Another worker already claimed this fire — we must not deliver twice.
    with patch("app.core.scheduler.claim_scheduled_run", return_value=False), \
         patch.object(TestRunService, "_fire_eval_wake", new=AsyncMock()) as fire:
        await run_eval_wake("eval_wake:run-1", "run-1")
    fire.assert_not_awaited()
