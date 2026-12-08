"""Which refresh failures a scheduled refresh retries (refretry01).

Retried: what may pass by waiting -- a source that could not be reached, a
timeout, a busy or locked database. Not retried: what will fail the same
way -- a refused or missing sign-in, no access, a query the source refuses.
A failure while reaching a source that says nothing either way is retried;
one in a query is not.
"""
import copy
import pickle
from datetime import timedelta

import pytest

from app.services.dashboard_publish import RunFailure
from app.services.dashboard_refresh_retry import clamp_delay, clamp_retries, delay_before, retryable

TRANSIENT = [
    "could not connect to server: Connection refused",
    "canceling statement due to statement timeout",
    "Read timed out. (read timeout=30)",
    "server closed the connection unexpectedly",
    "(sqlite3.OperationalError) database is locked",
    "(sqlite3.OperationalError) unable to open database file",
    "HTTP 503 Service Unavailable",
    "Too many connections",
    "Rate limit exceeded, try again later",
    "deadlock detected",
    # What real drivers say when the source is down (the sandbox loop's outage first).
    "database file not found: /mnt/share/warehouse.db",
    "[Errno 2] No such file or directory: '/mnt/share/warehouse.db'",
    'could not translate host name "db.internal" to address: Name or service not known',
    "Can't connect to MySQL server on 'db.internal' (111)",
    "HTTPSConnectionPool(host='x', port=443): Max retries exceeded with url: /api",
    "SSL: UNEXPECTED_EOF_WHILE_READING",
]
PERMANENT = [
    'syntax error at or near "SELEC"',
    "column \"revenue\" does not exist",
    'password authentication failed for user "reporting"',
    "Connect your account to see the data behind this query.",
    "You do not have access to the data behind this query.",
    "failed: HTTP 403 Forbidden",
    "The OAuth token has expired",
    "ZeroDivisionError: division by zero",
]


@pytest.mark.parametrize("reason", TRANSIENT)
@pytest.mark.parametrize("stage", ["connect", "query"])
def test_a_failure_that_may_pass_is_retried_wherever_it_happened(reason, stage):
    assert retryable(RunFailure("Sales", reason, stage=stage))
    assert retryable(f"Refresh failed: {reason}")  # a failure outside the copies' run


@pytest.mark.parametrize("reason", PERMANENT)
@pytest.mark.parametrize("stage", ["connect", "query"])
def test_a_failure_waiting_will_not_fix_is_never_retried(reason, stage):
    assert not retryable(RunFailure("Sales", reason, stage=stage))
    assert not retryable(f"Refresh failed: {reason}")


def test_an_unknown_failure_is_retried_only_when_reaching_a_source():
    assert retryable(RunFailure("warehouse", "SomethingOdd", stage="connect"))
    assert not retryable(RunFailure("Sales", "SomethingOdd", stage="query"))
    assert not retryable(None) and not retryable("")


def test_a_run_failure_keeps_its_parts_through_copy_and_pickle():
    failure = RunFailure("warehouse", "could not connect", stage="connect")
    for clone in (copy.deepcopy(failure), pickle.loads(pickle.dumps(failure))):
        assert (clone.source, clone.reason, clone.stage) == ("warehouse", "could not connect", "connect")
        assert str(clone) == "warehouse: could not connect"
    assert RunFailure("Sales", "x").stage == "query"


@pytest.mark.parametrize("base", [1, 5, 45])
def test_the_wait_doubles_and_never_passes_a_day(base):
    waits = [delay_before(n, base) for n in range(1, 8)]
    for earlier, later in zip(waits, waits[1:]):
        assert later == min(earlier * 2, timedelta(days=1))
    assert waits[0] == timedelta(minutes=base)
    assert max(waits) <= timedelta(days=1)


def test_settings_out_of_range_are_brought_within_it():
    assert (clamp_retries(None), clamp_retries(-2), clamp_retries(99)) == (3, 0, 5)
    assert (clamp_delay(None), clamp_delay(0), clamp_delay(10_000)) == (5, 5, 1440)
