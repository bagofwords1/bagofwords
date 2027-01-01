"""Regression tests for cron day-of-week handling.

Standard cron numbers weekdays 0=Sun..6=Sat, but APScheduler's numeric
day_of_week is 0=Mon..6=Sun. Feeding the raw number to APScheduler shifted
every weekday by one (a Sunday "0" task fired on Monday). We translate the
day-of-week to APScheduler's weekday NAMES at registration time; the stored
cron string stays in standard convention. These tests pin both the translation
and the resulting real fire day.
"""
from datetime import datetime, timedelta

import pytest
from apscheduler.triggers.cron import CronTrigger

from app.core.scheduler import validate_cron
from app.services.scheduled_prompt_service import _parse_cron_expression

# 2026-06-06 is a Saturday — a fixed reference for "next fire" assertions.
SATURDAY_MIDNIGHT = datetime(2026, 6, 6, 0, 0, 0)


def _next_weekday(cron: str) -> str:
    params = _parse_cron_expression(cron)
    assert params is not None
    trigger = CronTrigger(**params)
    nxt = trigger.get_next_fire_time(None, SATURDAY_MIDNIGHT)
    return nxt.strftime("%A")


@pytest.mark.parametrize(
    "cron,weekday",
    [
        ("0 9 * * 0", "Sunday"),    # standard-cron Sunday must fire Sunday
        ("0 9 * * 1", "Monday"),
        ("0 9 * * 6", "Saturday"),
        ("0 9 * * 1-5", "Monday"),  # weekdays: next after Saturday is Monday
        ("0 9 * * 0,6", "Saturday"),  # next after Saturday-midnight is Saturday 09:00
        ("0 9 * * 1,3,5", "Monday"),  # Mon/Wed/Fri: next after Saturday is Monday
    ],
)
def test_parsed_cron_fires_on_expected_day(cron, weekday):
    assert _next_weekday(cron) == weekday


@pytest.mark.parametrize("cron", [
    "*/5 * * * *", "0 9 * * 0-6", "0 9 * * 5-7", "30 8 1 * *", "0 0 29 2 *", "15 6 * 1,7 mon-fri",
])
def test_five_fields_in_range_are_accepted(cron):
    assert validate_cron(cron) is not None


@pytest.mark.parametrize("cron", [
    "not a cron", "* * * *", "61 * * * *", "0 25 * * *", "0 9 * * 8", "0 9 32 * *", "0 9 * 13 *",
    "*/1 * * * * *",  # a seconds field: below a minute
    "0 0 31 2 *",     # never comes
])
def test_anything_else_is_refused(cron):
    with pytest.raises(ValueError):
        validate_cron(cron)


@pytest.mark.parametrize("nothing", [None, "", "  ", "none", "null"])
def test_no_schedule_is_not_an_error(nothing):
    assert validate_cron(nothing) is None


def test_every_day_written_from_sunday_fires_every_day():
    trigger = CronTrigger(**_parse_cron_expression("0 9 * * 0-6"))
    fires, at = [], SATURDAY_MIDNIGHT
    for _ in range(7):
        at = trigger.get_next_fire_time(at, at + timedelta(seconds=1))
        fires.append(at.strftime("%A"))
    assert len(set(fires)) == 7
