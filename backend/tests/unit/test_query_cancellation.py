"""A timed-out query must be stopped on the source, not just abandoned.

The live proof runs against real Postgres/MariaDB (a `pg_sleep` cancelled and
then confirmed gone from `pg_stat_activity`). These are the parts that can be
pinned without a server: the registry's bookkeeping, the per-dialect dispatch,
and — most importantly — that nothing here can raise, because a failed
cancellation must never mask the timeout the caller is actually reporting.
"""

import sys
import threading
import time

import pytest

from app.data_sources import query_cancellation as qc


class FakeDialect:
    def __init__(self, name):
        self.name = name


class FakeEngine:
    def __init__(self, name):
        self.dialect = FakeDialect(name)
        self.url = f"{name}://u:p@h/d"


class FakeRaw:
    def __init__(self, thread_id=None, cancel_raises=False):
        self.cancelled = 0
        self._thread_id = thread_id
        self._cancel_raises = cancel_raises

    def cancel(self):
        if self._cancel_raises:
            raise RuntimeError("driver said no")
        self.cancelled += 1

    def thread_id(self):
        return self._thread_id


class FakeFairy:
    def __init__(self, raw):
        self.dbapi_connection = raw


class FakeConn:
    def __init__(self, dialect, raw=None, info=None):
        self.engine = FakeEngine(dialect)
        self.connection = FakeFairy(raw if raw is not None else FakeRaw())
        self.info = info if info is not None else {}


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------

def test_track_registers_and_always_releases():
    client = object()
    conn = FakeConn("postgresql")
    assert qc.active_count() == 0
    with qc.track(client, conn):
        assert qc.active_count() == 1
    assert qc.active_count() == 0


def test_track_releases_even_when_the_body_raises():
    client = object()
    with pytest.raises(ValueError):
        with qc.track(client, FakeConn("postgresql")):
            raise ValueError("query blew up")
    assert qc.active_count() == 0


def test_cancelling_a_finished_query_is_not_an_error():
    """The query can complete between the timeout firing and the cancel."""
    assert qc.cancel_thread(object(), threading.get_ident()) == "not_running"


def test_a_source_with_no_cancel_says_so_instead_of_reading_as_finished():
    """Power BI's executeQueries has no cancel: a stopped query keeps running
    on the capacity. The history must say that, not "not_running" (which
    reads as "it had already finished")."""
    from app.data_sources.clients.powerbi_client import PowerBIClient

    outcome = qc.cancel_thread(PowerBIClient.__new__(PowerBIClient), threading.get_ident())
    assert outcome.startswith("unsupported: ")
    assert "Power BI" in outcome
    assert not qc.cancellation_failed(outcome)


def test_the_registry_is_keyed_by_thread_not_just_client():
    """One client can have several queries in flight; cancelling a timed-out
    one must not touch the others."""
    client = object()
    other_raw = FakeRaw()
    done = threading.Event()
    started = threading.Event()

    def hold():
        with qc.track(client, FakeConn("postgresql", raw=other_raw)):
            started.set()
            done.wait(5)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    started.wait(5)
    try:
        # This thread has nothing registered, even though the client does.
        assert qc.cancel_thread(client, threading.get_ident()) == "not_running"
        assert other_raw.cancelled == 0
    finally:
        done.set()
        t.join(5)


# --------------------------------------------------------------------------
# Per-dialect dispatch
# --------------------------------------------------------------------------

def _cancel_in_place(conn):
    """Register `conn` for this thread, then cancel this thread."""
    client = object()
    with qc.track(client, conn):
        return qc.cancel_thread(client, threading.get_ident())


@pytest.mark.parametrize("dialect", ["postgresql", "oracle", "teradata"])
def test_drivers_with_a_native_cancel_use_it(dialect):
    raw = FakeRaw()
    outcome = _cancel_in_place(FakeConn(dialect, raw=raw))
    assert raw.cancelled == 1
    assert outcome == f"cancelled ({dialect} cancel)"


@pytest.mark.parametrize("dialect", ["mysql", "mariadb"])
def test_mysql_family_kills_the_statement_by_thread_id(dialect, monkeypatch):
    sent = {}

    def fake_kill(sa_conn, statement, success):
        sent["statement"] = statement
        return success

    monkeypatch.setattr(qc, "_kill_via_side_connection", fake_kill)
    outcome = _cancel_in_place(FakeConn(dialect, raw=FakeRaw(thread_id=4242)))
    # KILL QUERY, not KILL: the statement dies, the session lives.
    assert sent["statement"] == "KILL QUERY 4242"
    assert outcome == "statement killed (thread 4242)"


def test_mysql_without_a_thread_id_reports_unsupported():
    outcome = _cancel_in_place(FakeConn("mysql", raw=FakeRaw(thread_id=None)))
    assert outcome == "unsupported: no thread id"


def test_sql_server_kills_the_captured_spid(monkeypatch):
    sent = {}

    def fake_kill(sa_conn, statement, success, client=None):
        sent["statement"] = statement
        return success

    monkeypatch.setattr(qc, "_kill_via_side_connection", fake_kill)
    conn = FakeConn("mssql", info={"bow_spid": 77})
    outcome = _cancel_in_place(conn)
    assert sent["statement"] == "KILL 77"
    assert outcome == "session killed (spid 77)"


def test_sql_server_without_a_captured_spid_reports_unsupported():
    assert _cancel_in_place(FakeConn("mssql")) == "unsupported: no spid"


def test_unknown_dialect_reports_unsupported_rather_than_guessing():
    """Snowflake/etc. have no safe cross-thread cancel here. Reporting it
    is correct; closing the connection under a C driver is not."""
    assert _cancel_in_place(FakeConn("snowflake")) == "unsupported: snowflake"


def test_trino_without_a_parked_cursor_reports_unsupported_rather_than_guessing():
    """The Trino cancel path needs the cursor the client parks on the
    connection; a connection without one (a statement that did not go through
    execute_query) must not fall back to anything destructive."""
    assert _cancel_in_place(FakeConn("trino")).startswith("unsupported")


def test_a_driver_that_raises_during_cancel_does_not_propagate():
    """The caller is in the middle of raising QueryTimeoutError — a failed
    cancel must not replace it with a driver error."""
    conn = FakeConn("postgresql", raw=FakeRaw(cancel_raises=True))
    outcome = _cancel_in_place(conn)
    assert outcome == "failed: RuntimeError"


# --------------------------------------------------------------------------
# SPID capture
# --------------------------------------------------------------------------

def test_spid_is_captured_once_per_physical_connection():
    calls = []

    class SpidConn(FakeConn):
        def execute(self, stmt):
            calls.append(str(stmt))

            class R:
                def scalar(self_inner):
                    return 99
            return R()

    conn = SpidConn("mssql")
    qc.capture_identity(conn)
    qc.capture_identity(conn)   # info persists across pool checkouts
    assert conn.info["bow_spid"] == 99
    assert len(calls) == 1


def test_spid_capture_failure_is_swallowed():
    """Losing the SPID costs cancellation, not the query."""

    class Broken(FakeConn):
        def execute(self, stmt):
            raise RuntimeError("connection is busy")

    conn = Broken("mssql")
    qc.capture_identity(conn)
    assert "bow_spid" not in conn.info


# --------------------------------------------------------------------------
# The wrapper wires it up
# --------------------------------------------------------------------------

def test_timeout_asks_the_source_to_cancel_and_records_the_outcome(monkeypatch):
    from app.ai.code_execution.code_execution import (
        QueryCapturingClientWrapper, QueryTimeoutError,
    )

    class SlowClient:
        def execute_query(self, sql):
            threading.Event().wait(30)

    seen = {}

    def fake_cancel(client, thread_ident):
        seen["client"] = client
        seen["thread"] = thread_ident
        return "cancelled (postgresql cancel)"

    monkeypatch.setattr(qc, "cancel_thread", fake_cancel)

    client = SlowClient()
    timings = []
    w = QueryCapturingClientWrapper(client, [], timings, query_timeout_seconds=1)
    with pytest.raises(QueryTimeoutError):
        w.execute_query("SELECT pg_sleep(30)")

    assert seen["client"] is client
    # The abandoned worker, not the caller — the caller is still alive.
    assert seen["thread"] != threading.get_ident()
    assert timings[0]["error_type"] == "timeout"
    assert timings[0]["cancellation"] == "cancelled (postgresql cancel)"


def test_a_successful_query_never_touches_cancellation(monkeypatch):
    from app.ai.code_execution.code_execution import QueryCapturingClientWrapper

    def boom(*a, **k):
        raise AssertionError("cancel_thread called on a healthy query")

    monkeypatch.setattr(qc, "cancel_thread", boom)

    class FastClient:
        def execute_query(self, sql):
            return [1, 2, 3]

    timings = []
    w = QueryCapturingClientWrapper(FastClient(), [], timings, query_timeout_seconds=10)
    assert w.execute_query("SELECT 1") == [1, 2, 3]
    assert "cancellation" not in timings[0]


def test_the_kill_side_connection_runs_outside_a_transaction():
    """SQL Server rejects KILL inside a user transaction (error 6115), and
    SQLAlchemy opens one on connect. Verified against SQL Server 2022: every
    cancellation failed this way until the side connection was switched to
    AUTOCOMMIT, and the failure was invisible — the timeout still surfaced, the
    query just kept running on the server."""
    import inspect

    src = inspect.getsource(qc._kill_via_side_connection)
    assert "AUTOCOMMIT" in src, (
        "the KILL side connection no longer forces autocommit; SQL Server will "
        "reject it with 'KILL command cannot be used inside user transactions'"
    )


# --------------------------------------------------------------------------
# DuckDB cursors
# --------------------------------------------------------------------------

def test_cancel_interrupts_a_running_duckdb_query_from_another_thread():
    duckdb = pytest.importorskip("duckdb")
    client = object()
    cursor = duckdb.connect(":memory:").cursor()
    inside = threading.Event()
    outcome = {}

    def worker():
        outcome["ident"] = threading.get_ident()
        with qc.track(client, cursor):
            inside.set()
            try:
                # Not count(*): DuckDB can answer that from range()'s
                # cardinality without running anything to interrupt.
                cursor.execute("SELECT sum(i * i) FROM range(10000000000) t(i)").fetchall()
            except Exception as e:
                outcome["error"] = e

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    assert inside.wait(timeout=10)

    # `inside` is set just before execute(): an interrupt that lands before
    # the query starts is a no-op, so keep cancelling until the worker is out.
    result = ""
    deadline = time.monotonic() + 10
    while thread.is_alive() and time.monotonic() < deadline:
        result = qc.cancel_thread(client, thread.ident) or result
        thread.join(timeout=0.05)

    assert not thread.is_alive()
    assert result.startswith("cancelled")
    assert isinstance(outcome.get("error"), duckdb.InterruptException)
    assert qc.active_count() == 0


# --------------------------------------------------------------------------
# PostgreSQL: the cancel must not freeze the process
# --------------------------------------------------------------------------
# psycopg2's connection.cancel() holds the interpreter lock for the whole
# request. Against a server that has gone silent that freezes every thread of
# the worker (measured: 60 s against a stalled proxy; a supervisor kills the
# worker as hung). So the same cancel request is sent through libpq directly,
# which releases the lock, and is given a few seconds. It is still the cancel
# protocol on the connection's own address and key: the only form a pooler
# (pgbouncer, pooled endpoints) forwards to the right backend.

class _Libpq:
    """Stands for libpq: records the cancel requests it is asked to send."""

    def __init__(self, answer=1, hold=None):
        self.answer, self.hold, self.sent, self.freed = answer, hold, [], []

    def PQcancel(self, handle, buffer, size):
        self.sent.append(handle)
        if self.hold is not None:
            self.hold.wait(10)
        if not self.answer:
            buffer.value = b"could not connect to server"
        return self.answer

    def PQfreeCancel(self, handle):
        self.freed.append(handle)


class _PgConn(FakeConn):
    """A pooled PostgreSQL connection whose cancel handle was kept."""

    def __init__(self, raw, lib):
        super().__init__("postgresql", raw)
        self.info = {"bow_pg_cancel": qc._PgCancel(lib, 4242)}


def test_postgres_is_cancelled_with_its_own_cancel_request_not_the_lock_holding_call():
    lib, raw, client = _Libpq(), FakeRaw(), object()
    with qc.track(client, _PgConn(raw, lib)):
        outcome = qc.cancel_thread(client, threading.get_ident())
    assert outcome == "cancelled (postgresql cancel)"
    assert lib.sent == [4242], "the request names the connection's own backend key"
    assert raw.cancelled == 0, "the driver call that holds the interpreter lock is not used"


def test_a_postgres_server_that_does_not_answer_the_cancel_is_reported_not_waited_for(monkeypatch):
    silent = threading.Event()
    lib, raw, client = _Libpq(hold=silent), FakeRaw(), object()
    monkeypatch.setattr(qc, "PG_CANCEL_SECONDS", 0.1)
    try:
        with qc.track(client, _PgConn(raw, lib)):
            began = time.monotonic()
            outcome = qc.cancel_thread(client, threading.get_ident())
            waited = time.monotonic() - began
    finally:
        silent.set()
    assert outcome == "failed: the source did not answer the cancel request"
    assert qc.cancellation_failed(outcome)
    assert waited < 5, "the caller is not kept for as long as the server stays silent"
    assert raw.cancelled == 0


def test_a_postgres_cancel_request_that_cannot_be_sent_is_a_failure():
    lib, client = _Libpq(answer=0), object()
    with qc.track(client, _PgConn(FakeRaw(), lib)):
        outcome = qc.cancel_thread(client, threading.get_ident())
    assert outcome == "failed: the cancel request could not be sent"
    assert qc.cancellation_failed(outcome)


def test_a_postgres_connection_with_no_handle_keeps_the_drivers_cancel():
    """Another platform, a driver that is not psycopg2: nothing was kept at
    checkout, so the cancel is the driver's, as it was."""
    raw, client = FakeRaw(), object()
    conn = FakeConn("postgresql", raw)
    conn.info = {}
    with qc.track(client, conn):
        assert conn.info == {"bow_pg_cancel": None}, "looked for once per connection"
        outcome = qc.cancel_thread(client, threading.get_ident())
    assert outcome == "cancelled (postgresql cancel)"
    assert raw.cancelled == 1


def test_the_cancel_handle_is_freed_with_its_connection():
    lib = _Libpq()
    handle = qc._PgCancel(lib, 7)
    del handle
    assert lib.freed == [7]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="libpq is found among the mapped files on Linux")
def test_the_libpq_psycopg2_uses_is_the_one_loaded():
    pytest.importorskip("psycopg2")
    lib = qc._libpq()
    assert lib is not None
    assert all(hasattr(lib, name) for name in ("PQgetCancel", "PQcancel", "PQfreeCancel", "PQbackendPID"))
