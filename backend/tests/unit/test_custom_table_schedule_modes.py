"""A custom table refreshes on a cron (the picker dashboards use) or on no
schedule at all: loaded once, then only on "Refresh now"."""
import pytest
from fastapi import HTTPException

from app.services import custom_query_service as cqs
from app.services.custom_query_service import CustomQueryService


class _Row:
    def __init__(self, **kw):
        self.id = "cq-1"
        self.refresh_schedule_mode = kw.get("mode")
        self.refresh_interval_minutes = kw.get("minutes")
        self.refresh_at_time = kw.get("at")
        self.refresh_cron = kw.get("cron")


@pytest.fixture
def jobs(monkeypatch):
    added, removed = [], []
    monkeypatch.setattr(cqs.scheduler, "add_job", lambda **kw: added.append(kw))
    monkeypatch.setattr(cqs.scheduler, "remove_job", lambda job_id: removed.append(job_id))
    return added, removed


def test_no_schedule_registers_no_job_and_drops_the_old_one(jobs):
    added, removed = jobs
    CustomQueryService()._schedule("conn", _Row(mode="none", minutes=60), timezone="Asia/Jerusalem")
    assert added == []
    assert removed == [cqs.job_id_for("cq-1")]


def test_a_cron_schedule_fires_in_the_org_timezone(jobs):
    added, _ = jobs
    CustomQueryService()._schedule("conn", _Row(mode="cron", cron="30 7 * * 1-5"), timezone="Asia/Jerusalem")
    (job,) = added
    assert job["trigger"] == "cron" and job["timezone"] == "Asia/Jerusalem"
    assert (job["minute"], job["hour"]) == ("30", "7")
    assert job["day_of_week"] in ("mon-fri", "0-4")  # cron's 1-5 in APScheduler's numbering


def test_cron_sunday_is_sunday(jobs):
    added, _ = jobs
    CustomQueryService()._schedule("conn", _Row(mode="cron", cron="0 6 * * 0"), timezone="UTC")
    from apscheduler.triggers.cron import CronTrigger
    from datetime import datetime
    import pytz
    fields = {k: v for k, v in added[0].items() if k in ("minute", "hour", "day", "month", "day_of_week")}
    nxt = CronTrigger(timezone=pytz.UTC, **fields).get_next_fire_time(None, datetime(2026, 12, 21, tzinfo=pytz.UTC))
    assert nxt.weekday() == 6  # Sunday


def test_the_old_modes_still_schedule_as_before(jobs):
    added, _ = jobs
    CustomQueryService()._schedule("conn", _Row(mode="interval", minutes=90))
    CustomQueryService()._schedule("conn", _Row(mode="time", at="03:00"), timezone="UTC")
    assert added[0]["trigger"] == "interval" and added[0]["minutes"] == 90
    assert added[1]["trigger"] == "cron" and (added[1]["hour"], added[1]["minute"]) == (3, 0)


@pytest.mark.parametrize("mode, minutes, at, cron, stored", [
    ("none", None, None, None, None),
    ("cron", None, None, "  0  8 * * 1-5 ", "0 8 * * 1-5"),
    ("interval", 30, None, None, None),
    ("time", None, "06:45", None, None),
])
def test_valid_schedules_are_accepted(mode, minutes, at, cron, stored):
    assert CustomQueryService.validate_schedule(mode, minutes, at, cron) == stored


@pytest.mark.parametrize("mode, minutes, at, cron", [
    ("weekly", None, None, None),          # unknown mode
    ("cron", None, None, None),            # cron mode without a cron
    ("cron", None, None, "0 8 * *"),       # too few fields
    ("cron", None, None, "0 8 * * * *"),   # seconds field not offered
    ("cron", None, None, "61 8 * * *"),    # out of range
    ("time", None, "25:00", None),
    ("interval", 0, None, None),
])
def test_invalid_schedules_are_refused(mode, minutes, at, cron):
    with pytest.raises(HTTPException) as e:
        CustomQueryService.validate_schedule(mode, minutes, at, cron)
    assert e.value.status_code == 400
