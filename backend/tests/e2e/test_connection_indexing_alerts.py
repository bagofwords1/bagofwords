"""Alerts when a shared connection's indexing fails, and when it recovers.

A source can be reachable (the health alert stays quiet) and still fail to
index, which leaves agents on a stale catalog with nobody told. The contract:

  - a failed run nobody was watching (scheduled, after create/edit, or one
    whose worker died) puts one error row in the inbox of the connection's
    admins, carrying the run's error; a run of failures is announced once;
  - a failed run a person started from the UI is not announced (they see it),
    unless its worker died;
  - the next successful run announces the recovery and retires the failure;
  - members who can't manage the connection are not told;
  - a connection already announced as down gets no indexing alert on top;
  - email follows the same switches as the down alert (org AND connection).
"""
import asyncio
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import update

from app.dependencies import async_session_maker
from app.models.connection import Connection
from app.models.connection_indexing import ConnectionIndexing
from app.services.connection_alerts import notify_indexing_outcome
from app.services.connection_indexing_service import ConnectionIndexingService
from app.services.connection_service import ConnectionService

CHINOOK_DB = (Path(__file__).resolve().parent.parent / "config" / "chinook.sqlite").resolve()

FAILED = "connection_indexing_failed"
RECOVERED = "connection_indexing_recovered"


def _run(coro):
    return asyncio.run(coro)


class _Outbox:
    """Stands in for the global SMTP transport and records what went out."""

    def __init__(self):
        self.sent = []

    async def send_message(self, message):
        self.sent.append(message)


@pytest.fixture
def outbox(monkeypatch):
    from app.settings.config import settings
    box = _Outbox()
    monkeypatch.setattr(settings, "email_client", box)
    return box


@pytest.fixture
def source(monkeypatch):
    """The data source behind the connection: reachable, and its indexing
    fails while ``fail`` holds an error message."""
    state = {"fail": None}
    original = ConnectionService.refresh_schema

    async def refresh(self, *args, **kwargs):
        if state["fail"]:
            raise TimeoutError(state["fail"])
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(ConnectionService, "refresh_schema", refresh)
    return state


@pytest.fixture
def ws(test_client, create_user, login_user, whoami, create_connection, source):
    """An admin, a plain member of the same organization, and a shared
    connection whose first (successful) indexing has finished."""
    if not CHINOOK_DB.exists():
        pytest.skip(f"SQLite test database missing at {CHINOOK_DB}")
    admin = create_user(email=f"idx-admin-{uuid.uuid4().hex[:6]}@test.com", password="test123")
    token = login_user(admin["email"], "test123")
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    member_email = f"idx-member-{uuid.uuid4().hex[:6]}@test.com"
    invite = test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": member_email, "role": "member"},
        headers=headers,
    )
    assert invite.status_code == 200, invite.text
    create_user(email=member_email, password="test123")
    member_headers = {
        "Authorization": f"Bearer {login_user(member_email, 'test123')}",
        "X-Organization-Id": str(org_id),
    }

    name = f"Warehouse {uuid.uuid4().hex[:6]}"
    connection = create_connection(
        name=name, type="sqlite", config={"database": str(CHINOOK_DB)},
        credentials={}, user_token=token, org_id=org_id,
    )
    ws = {
        "client": test_client, "headers": headers, "member_headers": member_headers,
        "org_id": org_id, "conn_id": connection["id"], "name": name,
    }
    _wait_terminal(ws)
    return ws


def _wait_terminal(ws, timeout_s=20.0):
    deadline = time.perf_counter() + timeout_s
    last = None
    while time.perf_counter() < deadline:
        r = ws["client"].get(f"/api/connections/{ws['conn_id']}/indexing", headers=ws["headers"])
        if r.status_code == 200:
            last = r.json()
            if last["status"] in ("completed", "failed", "cancelled"):
                return last
        time.sleep(0.05)
    pytest.fail(f"indexing did not finish; last={last!r}")


async def _start(conn_id, trigger, *, kick_off=True):
    async with async_session_maker() as db:
        conn = await db.get(Connection, conn_id)
        row = await ConnectionIndexingService().start(
            db=db, connection=conn, trigger=trigger, kick_off=kick_off,
        )
        return str(row.id)


async def _decide(run_id):
    """Run the alert decision for a finished run. It is idempotent, so calling
    it after the runner already has makes "no alert" a settled fact rather
    than a race with the background runner."""
    async with async_session_maker() as db:
        await notify_indexing_outcome(db, run_id)


def _index(ws, trigger):
    """One indexing run with the given trigger, to its end. Returns the run."""
    run_id = _run(_start(ws["conn_id"], trigger))
    final = _wait_terminal(ws)
    assert final["id"] == run_id, final
    _run(_decide(run_id))
    return final


def _alerts(ws, ntype, *, headers=None):
    r = ws["client"].get("/api/notifications?source=connection", headers=headers or ws["headers"])
    assert r.status_code == 200, r.text
    return [
        n for n in r.json()["items"]
        if n["type"] == ntype and (n.get("subject") or {}).get("connection_id") == ws["conn_id"]
    ]


def _wait_alerts(ws, ntype, count, timeout_s=10.0):
    """Delivery runs after the run on the background loop: wait for it."""
    deadline = time.perf_counter() + timeout_s
    rows = []
    while time.perf_counter() < deadline:
        rows = _alerts(ws, ntype)
        if len(rows) >= count:
            return rows
        time.sleep(0.05)
    return rows


def _wait_sent(outbox, count, timeout_s=10.0):
    """The email follows the inbox row on the background loop: wait for it."""
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline and len(outbox.sent) < count:
        time.sleep(0.05)


@pytest.mark.e2e
@pytest.mark.parametrize("trigger", ["schedule", "created", "edited"])
def test_a_failed_unattended_run_alerts_the_admins_once_until_it_recovers(ws, source, trigger):
    error = f"read timed out after {uuid.uuid4().hex[:4]}s on catalog"
    source["fail"] = error
    first = _index(ws, trigger)
    assert first["status"] == "failed"

    rows = _wait_alerts(ws, FAILED, 1)
    assert len(rows) == 1, rows
    assert rows[0]["severity"] == "error"
    assert rows[0]["link"].startswith("/agents")
    assert error in rows[0]["subject"]["i18n"]["error"]
    assert rows[0]["subject"]["i18n"]["name"] == ws["name"]
    # Members who can't fix the connection are not told.
    assert _alerts(ws, FAILED, headers=ws["member_headers"]) == []

    # Failing again announces nothing new.
    _index(ws, trigger)
    assert len(_alerts(ws, FAILED)) == 1

    # The next success announces the recovery and retires the failure.
    source["fail"] = None
    assert _index(ws, trigger)["status"] == "completed"
    assert len(_wait_alerts(ws, RECOVERED, 1)) == 1
    assert _alerts(ws, FAILED) == []

    # Recovered and still fine: nothing more.
    _index(ws, trigger)
    assert len(_alerts(ws, RECOVERED)) == 1


@pytest.mark.e2e
def test_a_failed_run_a_person_started_is_not_announced(ws, source):
    source["fail"] = "connection reset by peer"
    r = ws["client"].post(f"/api/connections/{ws['conn_id']}/reindex", headers=ws["headers"])
    assert r.status_code in (200, 202), r.text
    final = _wait_terminal(ws)
    assert final["status"] == "failed"
    _run(_decide(final["id"]))
    assert _alerts(ws, FAILED) == []

    # The same failure from the schedule is announced: it was the trigger.
    _index(ws, "schedule")
    assert len(_wait_alerts(ws, FAILED, 1)) == 1


@pytest.mark.e2e
def test_a_person_s_successful_run_announces_the_recovery(ws, source):
    source["fail"] = "permission denied for schema sales"
    _index(ws, "schedule")
    assert len(_wait_alerts(ws, FAILED, 1)) == 1

    source["fail"] = None
    r = ws["client"].post(f"/api/connections/{ws['conn_id']}/reindex", headers=ws["headers"])
    assert r.status_code in (200, 202), r.text
    assert _wait_terminal(ws)["status"] == "completed"
    assert len(_wait_alerts(ws, RECOVERED, 1)) == 1
    assert _alerts(ws, FAILED) == []


@pytest.mark.e2e
def test_a_connection_announced_down_gets_no_indexing_alert(ws, source):
    # The health sweep's outcome (three failed probes and its down alert);
    # written directly because probes are not part of this contract.
    async def mark_down():
        async with async_session_maker() as db:
            await db.execute(
                update(Connection).where(Connection.id == ws["conn_id"])
                .values(is_active=False, health_alert_state="down")
            )
            await db.commit()

    _run(mark_down())
    source["fail"] = "could not connect to server"
    assert _index(ws, "schedule")["status"] == "failed"
    assert _alerts(ws, FAILED) == []


@pytest.mark.e2e
def test_a_run_whose_worker_died_is_announced_whoever_started_it(ws, monkeypatch):
    # A run its worker never finished: queued and left (no runner), then
    # silent past the stale window. Backdated directly — a dead worker can't
    # be produced through the API.
    run_id = _run(_start(ws["conn_id"], "manual", kick_off=False))

    async def backdate():
        async with async_session_maker() as db:
            old = datetime.utcnow() - timedelta(hours=2)
            await db.execute(
                update(ConnectionIndexing).where(ConnectionIndexing.id == run_id)
                .values(updated_at=old, created_at=old)
            )
            await db.commit()

    _run(backdate())
    # Reading the run history reaps it.
    r = ws["client"].get(f"/api/connections/{ws['conn_id']}/indexing/runs", headers=ws["headers"])
    assert r.status_code == 200, r.text
    rows = _wait_alerts(ws, FAILED, 1)
    assert len(rows) == 1, rows
    assert rows[0]["subject"]["i18n"].get("error")


@pytest.mark.e2e
@pytest.mark.parametrize("org_on,conn_on,emailed", [
    (True, True, True),
    (False, True, False),
    (True, False, False),
])
def test_email_follows_the_org_and_connection_switches(ws, source, outbox, org_on, conn_on, emailed):
    client, headers = ws["client"], ws["headers"]
    r = client.put("/api/organization/connection-alerts", json={"email_enabled": org_on}, headers=headers)
    assert r.status_code == 200, r.text
    r = client.put(f"/api/connections/{ws['conn_id']}", json={"alert_emails_enabled": conn_on}, headers=headers)
    assert r.status_code == 200, r.text
    # Saving the connection may index it again; let that finish first.
    _wait_terminal(ws)
    outbox.sent.clear()

    error = f"statement timeout {uuid.uuid4().hex[:4]}"
    source["fail"] = error
    _index(ws, "schedule")
    assert len(_wait_alerts(ws, FAILED, 1)) == 1  # the inbox row always fires
    if emailed:
        _wait_sent(outbox, 1)
    source["fail"] = None
    _index(ws, "schedule")
    assert len(_wait_alerts(ws, RECOVERED, 1)) == 1
    if emailed:
        _wait_sent(outbox, 2)

    subjects = [m.subject for m in outbox.sent]
    if emailed:
        assert len(subjects) == 2, subjects
        assert all(ws["name"] in s for s in subjects), subjects
        assert error in str(outbox.sent[0].body)
    else:
        assert subjects == []
