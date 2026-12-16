"""The hourly LiteLLM sync job: how it is registered, and that one worker runs it."""
import asyncio

import pytest

from app.services import litellm_sync_service as service
from app.services.litellm_sync_service import (
    AUTO_SYNC_JOB_ID,
    register_auto_sync_job,
    scheduled_litellm_auto_sync,
)


class _Scheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, func, **kwargs):
        self.jobs.append((func, kwargs))


def test_the_job_is_registered_hourly_and_never_overlaps():
    scheduler = _Scheduler()
    register_auto_sync_job(scheduler)
    ((func, kwargs),) = scheduler.jobs
    assert func is scheduled_litellm_auto_sync
    assert kwargs["trigger"] == "interval" and kwargs["hours"] == 1
    assert kwargs["id"] == AUTO_SYNC_JOB_ID
    assert kwargs["max_instances"] == 1 and kwargs["coalesce"] is True and kwargs["replace_existing"] is True


@pytest.mark.parametrize("claimed,expected", [(True, 3), (False, 0)])
def test_only_the_worker_that_claims_the_run_syncs(monkeypatch, claimed, expected):
    runs = []

    async def body():
        runs.append(1)
        return 3

    monkeypatch.setattr("app.core.scheduler.claim_scheduled_run", lambda job_id: claimed and job_id == AUTO_SYNC_JOB_ID)
    monkeypatch.setattr(service, "sync_opted_in_providers", body)
    assert asyncio.run(scheduled_litellm_auto_sync()) == expected
    assert len(runs) == (1 if claimed else 0)


def test_a_job_that_fails_does_not_raise_into_the_scheduler(monkeypatch):
    async def body():
        raise RuntimeError("database is gone")

    monkeypatch.setattr("app.core.scheduler.claim_scheduled_run", lambda job_id: True)
    monkeypatch.setattr(service, "sync_opted_in_providers", body)
    assert asyncio.run(scheduled_litellm_auto_sync()) == 0
