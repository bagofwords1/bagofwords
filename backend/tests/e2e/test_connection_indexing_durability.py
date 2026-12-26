"""Indexing runs can be stopped from anywhere, and an interrupted run is not lost.

Two promises, for both the org-shared catalog run and a user's own catalog run:

* **Stop works.** A stop request stops the crawl and publishes nothing, whichever
  server worker it reached; a forced reindex stops the run it replaces; a user
  can stop their own catalog sync.
* **Durable progress.** What an interrupted run (stopped, failed, timed out)
  finished is kept, and the next run of the same crawl continues from it instead
  of reading the whole source again. A fresh start (forced reindex, or a changed
  connection) never reuses it, and nothing is reused across scopes.

The source is a real SQLite file. The crawl is slowed (or made to hang) at the
driver boundary so a run is reliably caught mid-crawl.
"""
import asyncio
import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.data_sources.clients import sqlite_client
from app.data_sources.clients.progress import IndexingCancelled
from app.models.connection_indexing import ConnectionIndexing
from app.settings.database import create_async_database_engine

TERMINAL = ("completed", "failed", "cancelled")


def _make_sqlite(path: Path, n_tables: int) -> Path:
    conn = sqlite3.connect(path)
    for i in range(n_tables):
        conn.execute(f"CREATE TABLE t_{i:04d} (id INTEGER PRIMARY KEY, label TEXT)")
    conn.commit()
    conn.close()
    return path


class Crawl:
    """Slows the SQLite catalog crawl at the driver boundary and records how each
    crawl ended. `pause_at` makes the first crawl stop at that table and wait
    (calling back so a stop can reach it); `hang_at` makes it go silent there
    (no progress at all) and moves the service's monotonic clock past the idle
    window, which trips the idle timeout. The clock is moved rather than the
    window shortened: a short window also covers the run's work before the
    crawl, and on a loaded runner that alone outlasted it, so the run timed
    out before the crawl began. The crawl stays silent until `released` is
    set, or for `hang_s` at most."""

    def __init__(self, monkeypatch, *, per_item_s=0.0, pause_at=None, hang_at=None, hang_s=0.0):
        self.attempts: list[dict] = []
        self.reached = threading.Event()
        self.released = threading.Event()
        original = sqlite_client.SqliteClient.get_tables
        crawl = self
        skew = [0.0]
        if hang_at is not None:
            from app.services import connection_indexing_service as svc

            # The service reads only perf_counter from `time`.
            monkeypatch.setattr(
                svc, "time", SimpleNamespace(perf_counter=lambda: time.perf_counter() + skew[0])
            )

        def get_tables(client, progress_callback=None, **kwargs):
            if progress_callback is None:  # connection test / non-indexing reads
                return original(client, **kwargs)
            attempt = {"outcome": "running", "items": 0}
            crawl.attempts.append(attempt)
            first = len(crawl.attempts) == 1

            def cb(phase, item, done, total):
                if phase == "tables" and item is not None:
                    attempt["items"] += 1
                    if per_item_s:
                        time.sleep(per_item_s)
                    if first and pause_at is not None and attempt["items"] == pause_at:
                        crawl.reached.set()
                        deadline = time.perf_counter() + 20
                        while time.perf_counter() < deadline:
                            progress_callback(phase, item, done, total)  # raises once stopped
                            time.sleep(0.05)
                    if first and hang_at is not None and attempt["items"] == hang_at:
                        crawl.reached.set()
                        skew[0] += svc._IDLE_TIMEOUT_SECONDS + 1
                        crawl.released.wait(hang_s)
                return progress_callback(phase, item, done, total)

            try:
                result = original(client, progress_callback=cb, **kwargs)
            except IndexingCancelled:
                attempt["outcome"] = "cancelled"
                raise
            attempt["outcome"] = "finished"
            return result

        monkeypatch.setattr(sqlite_client.SqliteClient, "get_tables", get_tables)

    def wait_started(self, n_attempts=1, timeout_s=15.0):
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            if len(self.attempts) >= n_attempts and self.attempts[n_attempts - 1]["items"] > 0:
                return
            time.sleep(0.02)
        pytest.fail(f"crawl {n_attempts} never started: {self.attempts!r}")

    def wait_outcome(self, index, timeout_s=15.0):
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            if self.attempts[index]["outcome"] != "running":
                return self.attempts[index]["outcome"]
            time.sleep(0.02)
        return self.attempts[index]["outcome"]


@pytest.fixture
def admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    return {
        "token": token,
        "org_id": org_id,
        "user_id": me["id"],
        "headers": {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)},
    }


def _latest(test_client, conn_id, headers, scope="org"):
    r = test_client.get(f"/api/connections/{conn_id}/indexing?scope={scope}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _wait_terminal(test_client, conn_id, headers, scope="org", timeout_s=30.0, not_id=None):
    deadline = time.perf_counter() + timeout_s
    last = None
    while time.perf_counter() < deadline:
        r = test_client.get(f"/api/connections/{conn_id}/indexing?scope={scope}", headers=headers)
        if r.status_code == 200:
            last = r.json()
            if last["status"] in TERMINAL and last["id"] != not_id:
                return last
        time.sleep(0.05)
    pytest.fail(f"indexing never settled: {last!r}")


def _table_names(test_client, conn_id, headers):
    r = test_client.get(f"/api/connections/{conn_id}/tables", headers=headers)
    assert r.status_code == 200, r.text
    return {t["name"] for t in r.json()}


def _set_status_directly(indexing_id: str, status: str):
    """What a stop served by ANOTHER worker process leaves behind: the shared
    row flipped, and no in-memory signal in the process running the crawl. No
    API in a single test process can produce that state, so write it."""

    async def _write():
        engine = create_async_database_engine()
        try:
            async with AsyncSession(engine) as db:
                await db.execute(
                    update(ConnectionIndexing)
                    .where(ConnectionIndexing.id == indexing_id)
                    .values(status=status, error="Cancelled by user")
                )
                await db.commit()
        finally:
            await engine.dispose()

    asyncio.new_event_loop().run_until_complete(_write())


def _staged_unit_count(connection_id: str) -> int:
    """Rows in the staging table for a connection — no API exposes them."""
    from sqlalchemy import func, select

    from app.models.connection_indexing import ConnectionIndexingUnit

    async def _count():
        engine = create_async_database_engine()
        try:
            async with AsyncSession(engine) as db:
                return (await db.execute(
                    select(func.count(ConnectionIndexingUnit.id)).where(
                        ConnectionIndexingUnit.connection_id == str(connection_id))
                )).scalar()
        finally:
            await engine.dispose()

    return asyncio.new_event_loop().run_until_complete(_count())


def _create_sqlite_connection(test_client, admin, db_path, name=None):
    r = test_client.post(
        "/api/connections",
        json={
            "name": name or f"durable-{uuid.uuid4().hex[:6]}",
            "type": "sqlite",
            "config": {"database": str(db_path)},
            "credentials": {},
        },
        headers=admin["headers"],
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ── Stop ─────────────────────────────────────────────────────────────────────


@pytest.mark.e2e
def test_stop_recorded_by_another_worker_stops_the_crawl_and_publishes_nothing(
    monkeypatch, tmp_path, test_client, admin
):
    db_path = _make_sqlite(tmp_path / "src.db", 300)
    crawl = Crawl(monkeypatch, per_item_s=0.03)
    conn_id = _create_sqlite_connection(test_client, admin, db_path)
    crawl.wait_started()

    run = _latest(test_client, conn_id, admin["headers"])
    _set_status_directly(run["id"], "cancelled")

    assert crawl.wait_outcome(0, timeout_s=8) == "cancelled", crawl.attempts
    final = _wait_terminal(test_client, conn_id, admin["headers"])
    assert final["status"] == "cancelled"
    assert _table_names(test_client, conn_id, admin["headers"]) == set()


@pytest.mark.e2e
def test_forced_reindex_stops_the_run_it_replaces(monkeypatch, tmp_path, test_client, admin):
    db_path = _make_sqlite(tmp_path / "src.db", 300)
    crawl = Crawl(monkeypatch, per_item_s=0.03)
    conn_id = _create_sqlite_connection(test_client, admin, db_path)
    crawl.wait_started()

    r = test_client.post(f"/api/connections/{conn_id}/reindex?force=true", headers=admin["headers"])
    assert r.status_code == 200, r.text
    replacement = r.json()["indexing"]["id"]

    assert crawl.wait_outcome(0, timeout_s=8) == "cancelled", crawl.attempts
    # Clean up the replacement so it doesn't outlive the test.
    test_client.post(f"/api/connections/{conn_id}/indexing/cancel", headers=admin["headers"])
    _wait_terminal(test_client, conn_id, admin["headers"])
    assert replacement


@pytest.mark.e2e
def test_user_can_stop_their_own_catalog_sync_without_touching_the_org_run(
    monkeypatch, tmp_path, test_client, admin, create_data_source
):
    db_path = _make_sqlite(tmp_path / "src.db", 300)
    ds = create_data_source(
        name=f"per-user-{uuid.uuid4().hex[:6]}",
        type="sqlite",
        config={"database": str(db_path)},
        auth_policy="user_required",
        user_token=admin["token"],
        org_id=admin["org_id"],
    )
    conn_id = ds["connections"][0]["id"]  # user_required: no org run is started

    crawl = Crawl(monkeypatch, per_item_s=0.03)
    r = test_client.post(
        f"/api/connections/{conn_id}/my-schema/refresh?background=true", headers=admin["headers"]
    )
    assert r.status_code == 200, r.text
    crawl.wait_started()

    # The org-scope stop has nothing active to stop: the user's run is theirs.
    r = test_client.post(f"/api/connections/{conn_id}/indexing/cancel", headers=admin["headers"])
    assert r.status_code == 404, r.text
    assert crawl.attempts[0]["outcome"] == "running"

    r = test_client.post(
        f"/api/connections/{conn_id}/my-schema/indexing/cancel", headers=admin["headers"]
    )
    assert r.status_code == 200, r.text
    assert r.json()["indexing"]["scope"] == "user"
    assert crawl.wait_outcome(0, timeout_s=8) == "cancelled", crawl.attempts
    assert _wait_terminal(test_client, conn_id, admin["headers"], scope="user")["status"] == "cancelled"


# ── Durable progress ─────────────────────────────────────────────────────────


def _interrupt_first_run(test_client, admin, conn_id, crawl, how, scope="org"):
    """Interrupt the run the crawl was caught in; returns the terminal row."""
    assert crawl.reached.wait(15), crawl.attempts
    if how == "stopped":
        path = (
            f"/api/connections/{conn_id}/my-schema/indexing/cancel"
            if scope == "user" else f"/api/connections/{conn_id}/indexing/cancel"
        )
        r = test_client.post(path, headers=admin["headers"])
        assert r.status_code == 200, r.text
    try:
        return _wait_terminal(test_client, conn_id, admin["headers"], scope=scope)
    finally:
        crawl.released.set()


@pytest.mark.e2e
@pytest.mark.parametrize("how", ["stopped", "timed_out"])
def test_interrupted_org_run_continues_from_what_it_finished(
    how, monkeypatch, tmp_path, test_client, admin
):
    total, cut = 60, 35
    db_path = _make_sqlite(tmp_path / "src.db", total)
    if how == "timed_out":
        crawl = Crawl(monkeypatch, hang_at=cut, hang_s=20.0)
    else:
        crawl = Crawl(monkeypatch, pause_at=cut)
    conn_id = _create_sqlite_connection(test_client, admin, db_path)

    first = _interrupt_first_run(test_client, admin, conn_id, crawl, how)
    assert first["status"] == ("cancelled" if how == "stopped" else "failed"), first
    assert _table_names(test_client, conn_id, admin["headers"]) == set()

    r = test_client.post(f"/api/connections/{conn_id}/reindex", headers=admin["headers"])
    assert r.status_code == 200, r.text
    second = _wait_terminal(test_client, conn_id, admin["headers"], not_id=first["id"])
    assert second["status"] == "completed", second
    stats = second["stats"] or {}
    # Everything the first run finished is reused; only the rest is read again.
    assert stats.get("units_reused", 0) >= cut - 1, stats
    assert stats.get("resumed_from") == first["id"], stats
    assert len(_table_names(test_client, conn_id, admin["headers"])) == total

    # A published run keeps no staged units (not even its last partial batch).
    assert _staged_unit_count(conn_id) == 0

    # A completed run leaves nothing behind to "resume".
    r = test_client.post(f"/api/connections/{conn_id}/reindex", headers=admin["headers"])
    third = _wait_terminal(test_client, conn_id, admin["headers"], not_id=second["id"])
    assert third["status"] == "completed", third
    assert not (third["stats"] or {}).get("units_reused"), third["stats"]


@pytest.mark.e2e
@pytest.mark.parametrize("fresh_start", ["forced_reindex", "connection_changed"])
def test_fresh_start_never_reuses_an_interrupted_run(
    fresh_start, monkeypatch, tmp_path, test_client, admin
):
    db_path = _make_sqlite(tmp_path / "src.db", 40)
    crawl = Crawl(monkeypatch, pause_at=20)
    conn_id = _create_sqlite_connection(test_client, admin, db_path)
    first = _interrupt_first_run(test_client, admin, conn_id, crawl, "stopped")

    if fresh_start == "forced_reindex":
        r = test_client.post(f"/api/connections/{conn_id}/reindex?force=true", headers=admin["headers"])
    else:
        moved = shutil.copy(db_path, tmp_path / "moved.db")
        r = test_client.put(
            f"/api/connections/{conn_id}",
            json={"config": {"database": str(moved)}},
            headers=admin["headers"],
        )
        assert r.status_code == 200, r.text
        r = test_client.post(f"/api/connections/{conn_id}/reindex", headers=admin["headers"])
    assert r.status_code == 200, r.text
    second = _wait_terminal(test_client, conn_id, admin["headers"], not_id=first["id"])
    assert second["status"] == "completed", second
    assert not (second["stats"] or {}).get("units_reused"), second["stats"]
    assert len(_table_names(test_client, conn_id, admin["headers"])) == 40


@pytest.mark.e2e
def test_interrupted_user_sync_resumes_for_that_user_only(
    monkeypatch, tmp_path, test_client, admin, create_data_source
):
    db_path = _make_sqlite(tmp_path / "src.db", 50)
    ds = create_data_source(
        name=f"per-user-{uuid.uuid4().hex[:6]}",
        type="sqlite",
        config={"database": str(db_path)},
        auth_policy="user_required",
        user_token=admin["token"],
        org_id=admin["org_id"],
    )
    conn_id = ds["connections"][0]["id"]  # user_required: no org run is started

    crawl = Crawl(monkeypatch, pause_at=30)
    r = test_client.post(
        f"/api/connections/{conn_id}/my-schema/refresh?background=true", headers=admin["headers"]
    )
    assert r.status_code == 200, r.text
    first = _interrupt_first_run(test_client, admin, conn_id, crawl, "stopped", scope="user")
    assert first["status"] == "cancelled", first

    # The org catalog run must not pick up the user's staged work.
    r = test_client.post(f"/api/connections/{conn_id}/reindex", headers=admin["headers"])
    assert r.status_code == 200, r.text
    org_second = _wait_terminal(test_client, conn_id, admin["headers"], scope="org")
    assert not (org_second["stats"] or {}).get("units_reused"), org_second["stats"]

    # The user's own next sync continues from it.
    r = test_client.post(
        f"/api/connections/{conn_id}/my-schema/refresh?background=true", headers=admin["headers"]
    )
    assert r.status_code == 200, r.text
    second = _wait_terminal(test_client, conn_id, admin["headers"], scope="user", not_id=first["id"])
    assert second["status"] == "completed", second
    assert (second["stats"] or {}).get("units_reused", 0) >= 29, second["stats"]


@pytest.mark.e2e
def test_stopped_run_is_not_restarted_by_the_scheduled_reindex(monkeypatch, tmp_path, test_client, admin):
    """A never-synced connection is always "due" for the scheduled sweep, so a
    stop used to be undone within a minute by the sweep's next tick."""
    from app.core import scheduler
    from app.ee import license
    from app.services import scheduled_reindex

    db_path = _make_sqlite(tmp_path / "src.db", 300)
    crawl = Crawl(monkeypatch, per_item_s=0.03)
    conn_id = _create_sqlite_connection(test_client, admin, db_path)
    crawl.wait_started()
    r = test_client.post(f"/api/connections/{conn_id}/indexing/cancel", headers=admin["headers"])
    assert r.status_code == 200, r.text
    stopped = _wait_terminal(test_client, conn_id, admin["headers"])
    assert stopped["status"] == "cancelled"

    # The sweep is licensed and this worker wins the tick.
    monkeypatch.setattr(license, "has_feature", lambda *_a, **_k: True)
    monkeypatch.setattr(scheduler, "claim_scheduled_run", lambda *_a, **_k: True)
    asyncio.new_event_loop().run_until_complete(scheduled_reindex.sweep_due_reindexes())

    assert _latest(test_client, conn_id, admin["headers"])["id"] == stopped["id"]
