"""When the schema build starts a member's missing catalog run (the backstop).

It closes one gap, a member signed in with no catalog of their own, without
re-crawling a source on every prompt: a run in flight, a finished catalog
(even an empty one) and a run someone stopped are all left alone, and a failed
run is retried only after a pause.
"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.services.member_catalog_sync import BACKSTOP_RETRY_AFTER, backstop_should_start

NOW = datetime(2026, 12, 16, 12, 0, 0)


def _run(status, finished_ago=None):
    finished = NOW - finished_ago if finished_ago is not None else None
    return SimpleNamespace(status=status, finished_at=finished, updated_at=finished)


def test_a_member_never_indexed_gets_a_run():
    assert backstop_should_start(None, now=NOW) is True


@pytest.mark.parametrize("status", ["pending", "running", "completed", "cancelled"])
@pytest.mark.parametrize("ago", [timedelta(seconds=1), BACKSTOP_RETRY_AFTER * 5])
def test_a_run_in_flight_finished_or_stopped_is_left_alone(status, ago):
    assert backstop_should_start(_run(status, ago), now=NOW) is False


@pytest.mark.parametrize("ago,expected", [
    (timedelta(seconds=1), False),
    (BACKSTOP_RETRY_AFTER - timedelta(seconds=1), False),
    (BACKSTOP_RETRY_AFTER, True),
    (BACKSTOP_RETRY_AFTER * 12, True),
])
def test_a_failed_run_is_retried_only_after_the_pause(ago, expected):
    assert backstop_should_start(_run("failed", ago), now=NOW) is expected
