"""Cancel a running query on the *source* when BOW gives up on it.

`QueryCapturingClientWrapper` enforces a per-query wall-clock timeout by
running `execute_query` in a daemon thread and abandoning it on expiry. That
protects BOW, but it does nothing for the database: the statement keeps burning
CPU and I/O on the source until it finishes on its own. On the legacy on-prem
boxes this whole feature exists for, an abandoned 20-minute scan is exactly the
load we promised to stop generating — and an agent that retries a timing-out
query three times leaves three of them running.

So on timeout we also ask the source to stop. What "ask" means is per driver:

  * **Postgres** (psycopg2) — `connection.cancel()`. Documented as safe to call
    from another thread; sends a cancel request on a side channel. The statement
    aborts, the session survives.
  * **Oracle** (python-oracledb) — `connection.cancel()`, the OCI break. Same
    shape: statement aborts, session survives. This one matters most; Oracle
    forks a server process per session and an abandoned full scan pins it.
  * **MySQL / MariaDB** (pymysql) — no client-side cancel. `KILL QUERY <id>`
    from a side connection, which is what a DBA would do: it stops the statement
    and leaves the session alive. pymysql exposes the thread id locally, so
    there is no round trip to learn it.
  * **SQL Server** (pyodbc) — no cancel on the connection object (only on a
    cursor, which pandas owns). `KILL <spid>` from a side connection. Unlike the
    MySQL case this kills the *session*, not just the statement — noted in the
    outcome string so it is visible rather than surprising. The SPID is read
    once per physical connection and cached on it, so the cost is per pooled
    connection and not per query.
  * Trino / Starburst — the client keeps its driver cursor on the connection
    and `cursor.cancel()` is a cross-thread-safe HTTP DELETE.
  * **Teradata** (teradatasql) — `connection.cancel()`, documented as callable
    from another thread while the owning thread blocks in execute(). The
    request aborts, the session survives.
  * Everything else (Snowflake, …) — reported as unsupported. A client with
    no connection to register at all (Power BI's executeQueries is one HTTP
    call with no cancel) names why in `source_cancel_unsupported`.
    We deliberately do NOT close the connection out from under the driver: for
    the C-extension drivers that is a segfault risk, and the orphan thread ends
    up returning the connection to the pool by itself anyway.

The registry is keyed by (client, thread) rather than by client alone. One
client instance can have several queries in flight — an agent query and a
scheduled extraction, say — and a timeout on one must not shoot down the other.
The wrapper knows which thread it abandoned, so it can name it.

Cancellation is best effort by construction: the query may finish, the cancel
may lose a race, the side connection may fail. Every path returns a description
of what happened instead of raising, and callers record it.
"""

import logging
import threading
from contextlib import contextmanager, nullcontext
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

_lock = threading.Lock()
# (id(client), thread ident) -> live SQLAlchemy Connection
_active: Dict[Tuple[int, int], Any] = {}


@contextmanager
def track(client: Any, sa_conn: Any):
    """Register `sa_conn` as this thread's live connection for `client`.

    Also accepts a DuckDB connection or cursor, cancelled with `interrupt()`.

    Wraps the `yield` in every pooled client's `connect()`. Registration is
    cheap (a dict write) and unconditional; the per-driver work only happens if
    somebody actually calls `cancel_thread`.
    """
    key = (id(client), threading.get_ident())
    with _lock:
        _active[key] = sa_conn
    try:
        yield sa_conn
    finally:
        with _lock:
            _active.pop(key, None)


def cancel_thread(client: Any, thread_ident: int) -> str:
    """Cancel whatever `thread_ident` is running on `client`. Never raises.

    Returns a short human-readable outcome, which the caller logs and stores in
    the query timing record — "we timed out" and "the source stopped" are
    different facts and both belong in the trace.
    """
    with _lock:
        sa_conn = _active.get((id(client), thread_ident))
    if sa_conn is None:
        # A client whose source offers no cancel at all (an HTTP API that
        # runs the query to the end) says so: "not_running" would read as
        # "the query had already finished" in the history.
        reason = getattr(client, "source_cancel_unsupported", None)
        if reason:
            return f"unsupported: {reason}"
        # The query finished between the timeout firing and this call.
        return "not_running"
    try:
        return _cancel(sa_conn, client)
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("Query cancellation failed: %s", e)
        return f"failed: {type(e).__name__}"


# Outcome detail when the login may not KILL, per engine. Named, because the
# fix is a grant the customer's DBA has to make, and "failed:
# ProgrammingError" tells them nothing.
KILL_PERMISSION_DENIED = {
    "mssql": "permission denied (KILL needs ALTER ANY CONNECTION; "
             "KILL DATABASE CONNECTION on Azure SQL Database)",
    "mysql": "permission denied (KILL QUERY on another user's thread needs CONNECTION_ADMIN or SUPER)",
}
KILL_PERMISSION_DENIED["mariadb"] = KILL_PERMISSION_DENIED["mysql"]
KILL_PERMISSION_DENIED["sql server"] = KILL_PERMISSION_DENIED["mssql"]


def _is_kill_permission_error(e: BaseException) -> bool:
    """SQL Server 6102 ("User does not have permission to use the KILL
    statement"), MySQL 1095 ("You are not owner of thread")."""
    text = str(e).lower()
    return (
        "(6102)" in text                          # pyodbc: "... statement. (6102) (SQLExecDirectW)"
        or "permission to use the kill" in text
        or "(1095," in text                       # pymysql: "(1095, 'You are not owner ...')"
        or "not owner of thread" in text
    )


def cancellation_failed(outcome: Optional[str]) -> bool:
    """True when we tried to stop the query on the source and could not.

    Then the query is still running there, holding whatever it holds, and
    the user has to know: a retry adds another copy next to it. "not_running"
    and "unsupported" are not failures of an attempt, so they return False.
    """
    return isinstance(outcome, str) and outcome.startswith("failed")


def active_count() -> int:
    """Test/observability helper."""
    with _lock:
        return len(_active)


# --------------------------------------------------------------------------
# Per-driver dispatch
# --------------------------------------------------------------------------

def _dialect_name(sa_conn: Any) -> str:
    try:
        return (sa_conn.engine.dialect.name or "").lower()
    except Exception:
        return ""


def _dbapi_connection(sa_conn: Any):
    """The raw driver connection under a SQLAlchemy Connection (2.0 API)."""
    fairy = getattr(sa_conn, "connection", None)
    if fairy is None:
        return None
    return getattr(fairy, "dbapi_connection", None) or fairy


def _is_duckdb(obj: Any) -> bool:
    import sys
    duckdb = sys.modules.get("duckdb")
    return duckdb is not None and isinstance(obj, duckdb.DuckDBPyConnection)


def _cancel(sa_conn: Any, client: Any = None) -> str:
    if _is_duckdb(sa_conn):
        sa_conn.interrupt()
        return "cancelled (duckdb interrupt)"

    dialect = _dialect_name(sa_conn)
    raw = _dbapi_connection(sa_conn)
    if raw is None:
        return "unsupported: no driver connection"

    if dialect == "postgresql":
        return _cancel_postgres(sa_conn, raw, client)

    if dialect == "oracle":
        # Documented as callable from another thread while the owning thread
        # blocks in execute().
        raw.cancel()
        return f"cancelled ({dialect} cancel)"

    if dialect == "teradata":
        # teradatasql documents cancel() as callable from a thread other than
        # the one blocked in execute(); the request aborts, the session stays.
        raw.cancel()
        return "cancelled (teradata cancel)"

    if dialect in ("mysql", "mariadb"):
        thread_id = _pymysql_thread_id(raw)
        if thread_id is None:
            return "unsupported: no thread id"
        return _kill_via_side_connection(
            sa_conn, f"KILL QUERY {int(thread_id)}", f"statement killed (thread {thread_id})"
        )

    if dialect in ("mssql", "sql server"):
        spid = _mssql_spid(sa_conn)
        if spid is None:
            return "unsupported: no spid"
        return _kill_via_side_connection(
            sa_conn, f"KILL {int(spid)}", f"session killed (spid {spid})", client=client
        )

    if dialect == "trino":
        # The Trino client parks its live driver cursor on the pooled
        # connection's `info` for the duration of a statement (see
        # TrinoClient.execute_query). cursor.cancel() is a DELETE on the
        # query's nextUri — a separate HTTP request, safe from another
        # thread — and the coordinator then kills the query instead of
        # running it to completion for a client that stopped polling.
        cur = _trino_cursor(sa_conn)
        if cur is None:
            return "unsupported: no trino cursor"
        cur.cancel()
        return "cancelled (trino cursor cancel)"

    return f"unsupported: {dialect or 'unknown'}"


def _trino_cursor(sa_conn: Any):
    try:
        return sa_conn.info.get("bow_trino_cursor")
    except Exception:
        return None


def _pymysql_thread_id(raw: Any) -> Optional[int]:
    """pymysql caches the server thread id from the handshake — local read."""
    try:
        getter = getattr(raw, "thread_id", None)
        if callable(getter):
            return getter()
        return getattr(raw, "server_thread_id", None)
    except Exception:
        return None


def _mssql_spid(sa_conn: Any) -> Optional[int]:
    """Read @@SPID once per physical connection and cache it there.

    `Connection.info` belongs to the pooled DBAPI connection, so this survives
    check-in/check-out and costs one round trip per connection lifetime rather
    than one per query. We cannot read it now — the connection is mid-query —
    so it has to have been captured at checkout by `capture_identity`.
    """
    try:
        return sa_conn.info.get("bow_spid")
    except Exception:
        return None


def capture_identity(sa_conn: Any) -> None:
    """Learn whatever a later KILL will need, while the connection is idle.

    Only SQL Server needs this (its SPID is server-side); everything else either
    cancels client-side or reads the id locally from the driver. Called once per
    physical connection from the SQL Server client's `connect()`.
    """
    try:
        if sa_conn.info.get("bow_spid") is not None:
            return
        from sqlalchemy import text
        spid = sa_conn.execute(text("SELECT @@SPID")).scalar()
        if spid is not None:
            sa_conn.info["bow_spid"] = int(spid)
    except Exception as e:
        # Losing the SPID costs us cancellation, not correctness.
        logger.debug("Could not capture SQL Server SPID: %s", e)


# How long the cancel request to a PostgreSQL server may take to connect.
PG_CANCEL_CONNECT_SECONDS = 5


def _cancel_postgres(sa_conn: Any, raw: Any, client: Any = None) -> str:
    """Stop the statement `raw` is running, without freezing this process.

    psycopg2's `connection.cancel()` is safe from another thread, but it
    holds the interpreter lock for the whole request. Against a server that
    has gone silent (a dropped route, a frozen host) that request blocks
    until TCP gives up, and with it every thread of the worker: no requests
    served, no heartbeats, and a supervisor that kills the worker as hung.
    Measured: 60 s of a frozen process against a stalled proxy.

    So the cancel is `pg_cancel_backend(pid)` on a short-lived side
    connection, which releases the lock while it waits and gives up after
    PG_CANCEL_CONNECT_SECONDS. Same effect on the server: the statement
    aborts, the session survives. A role may always cancel its own backends.
    A driver connection that cannot name its backend (a test double, another
    driver) keeps the direct cancel.
    """
    try:
        pid = int(raw.info.backend_pid)
        url = sa_conn.engine.url
    except Exception:
        raw.cancel()
        return "cancelled (postgresql cancel)"

    import sqlalchemy
    from sqlalchemy.pool import NullPool

    side = None
    try:
        connect_args = {"connect_timeout": PG_CANCEL_CONNECT_SECONDS}
        sslmode = getattr(client, "sslmode", None)
        if isinstance(sslmode, str) and sslmode:
            connect_args["sslmode"] = sslmode
        side = sqlalchemy.create_engine(
            url, poolclass=NullPool, connect_args=connect_args,
        ).execution_options(isolation_level="AUTOCOMMIT")
        with side.connect() as c:
            c.exec_driver_sql(f"SET statement_timeout = {PG_CANCEL_CONNECT_SECONDS * 1000}")
            c.exec_driver_sql(f"SELECT pg_cancel_backend({pid})")
        return "cancelled (postgresql cancel)"
    except Exception as e:
        logger.warning("PostgreSQL cancel of backend %s failed: %s", pid, type(e).__name__)
        if "timeout" in str(e).lower():
            return "failed: the source did not answer the cancel request"
        return f"failed: {type(e).__name__}"
    finally:
        if side is not None:
            try:
                side.dispose()
            except Exception:
                pass


def _kill_via_side_connection(sa_conn: Any, statement: str, success: str, client: Any = None) -> str:
    """Issue `statement` on a fresh connection to the same server.

    Not from the pool: the pool may be saturated (that is often *why* we are
    cancelling), and waiting `pool_timeout` seconds to deliver a KILL defeats
    the point. One short-lived connection on an exceptional path is the cheaper
    trade.
    """
    import sqlalchemy
    from sqlalchemy.pool import NullPool

    side = None
    try:
        # The URL carries the credentials for both dialects that reach here
        # (MySQL/MariaDB in the DSN, SQL Server inside odbc_connect), so it is
        # enough on its own — no connect_args to reconstruct.
        #
        # AUTOCOMMIT is not optional. SQLAlchemy opens a transaction on connect,
        # and SQL Server refuses KILL inside one:
        #   "KILL command cannot be used inside user transactions." (6115)
        # Verified against SQL Server 2022 — every cancellation failed this way
        # until the isolation level was set.
        activation = nullcontext()
        if client is not None and getattr(client, "use_kerberos", False):
            from app.data_sources.kerberos import get_ticket_manager
            activation = get_ticket_manager().activate(client._kerberos_ccache())
        with activation:
            side = sqlalchemy.create_engine(
                sa_conn.engine.url, poolclass=NullPool
            ).execution_options(isolation_level="AUTOCOMMIT")
            c = side.connect()
        with c:
            if client is not None and getattr(client, "kerberos_impersonate", None):
                client.verify_directory_identity(c)
            c.exec_driver_sql(statement)
        return success
    except Exception as e:
        logger.warning("KILL failed (%s): %s", statement, e)
        if _is_kill_permission_error(e):
            detail = KILL_PERMISSION_DENIED.get(_dialect_name(sa_conn), "permission denied")
            return f"failed: {detail}"
        return f"failed: {type(e).__name__}"
    finally:
        if side is not None:
            try:
                side.dispose()
            except Exception:
                pass
