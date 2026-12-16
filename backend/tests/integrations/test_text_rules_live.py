"""The per-engine text rules on real engines: log only where the database
refuses writes, refuse everywhere else.

Contract, end to end on a SQLite file, Postgres 16 and SQL Server 2019
(containers): connections are seeded as rows, their clients come from
`construct_clients` (the one place every agent path gets them), and agent
code runs through `StreamingCodeExecutor`, the query wrapper every query
passes:

- an ordinary read runs everywhere; a write is refused everywhere, before
  it is sent, and the data is unchanged;
- on SQLite, whose file is opened read-only behind an authorizer, a read a
  text rule used to refuse runs and returns its rows; the rule is logged
  (rule, family, connection) and the query text is not; the client itself,
  bypassing the checks, cannot write;
- on Postgres the text is read by its lexer (core), and the client's
  read-only transaction refuses a write sent past the checks;
- on SQL Server, whose database does not refuse writes, a write a text rule
  hides from the core is refused, and the same text sent straight to the
  server does write (the proof the rule is needed there);
- while the table selection disables a table, every rule refuses again;
  `features.sql_text_rules_enforced` puts every rule back on.

Needs Docker. CI does not collect tests/integrations.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.ai.code_execution.code_execution import StreamingCodeExecutor, TableAccessError, UnsafeSQLError
from app.dependencies import async_session_maker
from app.models.connection import Connection
from app.models.connection_table import ConnectionTable
from app.models.data_source import DataSource
from app.models.datasource_table import DataSourceTable
from app.models.domain_connection import domain_connection
from app.models.organization import Organization
from app.models.user import User
from app.services.data_source_service import DataSourceService
from app.settings.config import settings

pytestmark = pytest.mark.integration

CR = chr(13)
LOG_LINE = "sql_guard.text_rule_log_only"
MSSQL_PASSWORD = "Bow_loop_Pass1!"


def _docker() -> bool:
    try:
        import docker

        docker.from_env().ping()
        return True
    except Exception:
        return False


def _run(coro):
    return asyncio.run(coro)


def _set_enforced(monkeypatch, value: bool) -> None:
    # The loop also runs on a revision without the setting (the "before" run).
    features = settings.bow_config.features
    if "sql_text_rules_enforced" in type(features).model_fields:
        monkeypatch.setattr(features, "sql_text_rules_enforced", value)


@pytest.fixture(autouse=True)
def _default_policy(monkeypatch):
    _set_enforced(monkeypatch, False)


# ---------------------------------------------------------------- engines

@pytest.fixture(scope="module")
def postgres():
    if not _docker():
        pytest.skip("Docker daemon not reachable")
    import psycopg2
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer("postgres:16", dbname="loop") as pg:
        dsn = {"host": pg.get_container_host_ip(), "port": int(pg.get_exposed_port(5432)),
               "user": pg.username, "password": pg.password, "dbname": "loop"}
        con = psycopg2.connect(**dsn)
        con.autocommit = True
        cur = con.cursor()
        cur.execute("CREATE TABLE orders (id int PRIMARY KEY, amount numeric)")
        cur.execute("INSERT INTO orders VALUES (1, 50), (2, 150), (3, 250)")
        cur.execute("CREATE TABLE secret (id int)")
        con.close()
        yield dsn


@pytest.fixture(scope="module")
def mssql():
    if not _docker():
        pytest.skip("Docker daemon not reachable")
    import pymssql
    from testcontainers.mssql import SqlServerContainer

    with SqlServerContainer("mcr.microsoft.com/mssql/server:2019-latest", password=MSSQL_PASSWORD) as ms:
        dsn = {"server": ms.get_container_host_ip(), "port": int(ms.get_exposed_port(1433)),
               "user": "sa", "password": MSSQL_PASSWORD}
        con = pymssql.connect(**dsn, autocommit=True)
        cur = con.cursor()
        cur.execute("CREATE DATABASE loop")
        cur.execute("USE loop")
        cur.execute("CREATE TABLE orders (id int PRIMARY KEY, amount money)")
        cur.execute("INSERT INTO orders VALUES (1, 50), (2, 150), (3, 250)")
        cur.execute("CREATE TABLE secret (id int)")
        con.close()
        yield dsn


def _sqlite_file(tmp_path) -> str:
    path = str(tmp_path / "wh.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, amount REAL)")
    con.executemany("INSERT INTO orders VALUES (?, ?)", [(1, 50), (2, 150), (3, 250)])
    con.execute("CREATE TABLE secret (id INTEGER)")
    con.commit()
    con.close()
    return path


# ---------------------------------------------------------------- seeding

async def _seed(type_, config, credentials, *, inactive=()):
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        org = Organization(name=f"Loop Org {suffix}")
        db.add(org)
        await db.flush()
        owner = User(name="Owner", email=f"owner-{suffix}@example.com", hashed_password="x",
                     is_active=True, is_superuser=False, is_verified=True)
        db.add(owner)
        await db.flush()
        conn = Connection(organization_id=org.id, name=f"wh-{suffix}", type=type_, config=config,
                          auth_policy="system_only")
        conn.encrypt_credentials(credentials)
        db.add(conn)
        await db.flush()
        ds = DataSource(name=f"agent-{suffix}", organization_id=org.id, is_active=True, owner_user_id=owner.id)
        db.add(ds)
        await db.flush()
        await db.execute(domain_connection.insert().values(data_source_id=ds.id, connection_id=conn.id))
        for name in ["orders", "secret"]:
            ct = ConnectionTable(name=name, connection_id=conn.id, columns=[{"name": "id", "dtype": "int"}],
                                 pks=[], fks=[], no_rows=3)
            db.add(ct)
            await db.flush()
            db.add(DataSourceTable(name=name, datasource_id=ds.id, connection_table_id=ct.id,
                                   is_active=name not in inactive, columns=[{"name": "id", "dtype": "int"}],
                                   pks=[], fks=[], no_rows=3))
        await db.commit()
        return str(ds.id), str(conn.id)


async def _clients(ds_id):
    async with async_session_maker() as db:
        ds = (await db.execute(
            select(DataSource).options(selectinload(DataSource.connections)).where(DataSource.id == ds_id))
        ).scalar_one()
        return await DataSourceService().construct_clients(db, ds, None)


def _clients_for(engine, tmp_path, postgres=None, mssql=None, inactive=()):
    if engine == "sqlite":
        seeded = _seed("sqlite", {"database": _sqlite_file(tmp_path)}, {}, inactive=inactive)
    elif engine == "postgres":
        seeded = _seed("postgresql", {"host": postgres["host"], "port": postgres["port"], "database": "loop",
                                      "sslmode": "disable"},
                       {"user": postgres["user"], "password": postgres["password"]}, inactive=inactive)
    else:
        seeded = _seed("MSSQL", {"host": mssql["server"], "port": mssql["port"], "database": "loop",
                                 "encrypt": False},
                       {"user": "sa", "password": MSSQL_PASSWORD}, inactive=inactive)
    ds_id, conn_id = _run(seeded)
    return _run(_clients(ds_id)), conn_id


def _query(clients, sql):
    """Run `sql` as agent code does, through the query wrapper. The text is
    built at run time (reversed in the source), so the code's own static
    check does not see it: what is under test is the query check."""
    key = next(k for k in clients if ":" in k)
    code = (
        "def generate_df(ds_clients, excel_files):\n"
        f"    return ds_clients[{key!r}].execute_query({sql[::-1]!r}[::-1])\n"
    )
    df, _, _ = StreamingCodeExecutor().execute_code(code=code, ds_clients=clients, excel_files=[])
    return df


def _raw_client(clients):
    """The connection's own client, as the wrapper holds it: no checks."""
    wrapper = next(v for k, v in clients.items() if ":" in k)
    return getattr(wrapper, "_original", wrapper)


def _count(clients) -> int:
    return int(_query(clients, "SELECT COUNT(*) AS n FROM orders")["n"].iloc[0])


ENGINES = ["sqlite", "postgres", "mssql"]


@pytest.fixture
def engine_clients(request, tmp_path):
    engine = request.param
    postgres = request.getfixturevalue("postgres") if engine == "postgres" else None
    mssql = request.getfixturevalue("mssql") if engine == "mssql" else None
    clients, conn_id = _clients_for(engine, tmp_path, postgres, mssql)
    return engine, clients, conn_id


# ------------------------------------------------------- every engine, core

@pytest.mark.parametrize("engine_clients", ENGINES, indirect=True)
def test_an_ordinary_read_runs_and_a_write_is_refused_before_it_is_sent(engine_clients):
    _engine, clients, _ = engine_clients
    assert _count(clients) == 3
    for write in ["DELETE FROM orders", "SELECT 1 AS a; DELETE FROM orders", "DROP TABLE orders",
                  "UPDATE orders SET amount = 0"]:
        with pytest.raises(UnsafeSQLError):
            _query(clients, write)
    assert _count(clients) == 3


# ------------------------------------------- SQLite: the database refuses writes

def test_sqlite_runs_a_read_a_text_rule_used_to_refuse_and_logs_the_rule(tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    clients, conn_id = _clients_for("sqlite", tmp_path)
    # A lone carriage return between words: whitespace to SQLite.
    df = _query(clients, "SELECT COUNT(*) AS n FROM orders" + CR + "WHERE amount > 100")
    assert int(df["n"].iloc[0]) == 2
    logged = [r.getMessage() for r in caplog.records if r.getMessage().startswith(LOG_LINE)]
    assert logged and all("family=SqliteClient" in m and f"connection={conn_id}" in m for m in logged)
    assert all("orders" not in m and "amount" not in m for m in logged)


def test_sqlite_itself_refuses_a_write_sent_past_every_check(tmp_path):
    clients, _ = _clients_for("sqlite", tmp_path)
    raw = _raw_client(clients)
    for write, refusal in [("DELETE FROM orders", "readonly database"),
                           ("ATTACH 'elsewhere.db' AS e", "not authorized"),
                           ("PRAGMA user_version(5)", "not authorized")]:
        with pytest.raises(RuntimeError, match=refusal):
            raw.execute_query(write)
    assert _count(clients) == 3


def test_sqlite_refuses_the_read_again_while_a_table_is_disabled(tmp_path):
    clients, _ = _clients_for("sqlite", tmp_path, inactive=("secret",))
    with pytest.raises((UnsafeSQLError, TableAccessError)):
        _query(clients, "SELECT COUNT(*) AS n FROM orders" + CR + "WHERE amount > 100")
    with pytest.raises(TableAccessError):
        _query(clients, "SELECT COUNT(*) AS n FROM secret")
    assert _count(clients) == 3


def test_the_setting_puts_every_rule_back_on(tmp_path, monkeypatch):
    _set_enforced(monkeypatch, True)
    clients, _ = _clients_for("sqlite", tmp_path)
    with pytest.raises(UnsafeSQLError, match="line break"):
        _query(clients, "SELECT COUNT(*) AS n FROM orders" + CR + "WHERE amount > 100")


# ------------------------------------- Postgres: lexer core, read-only transaction

def test_postgres_reads_the_same_text_with_its_own_lexer(postgres, tmp_path):
    clients, _ = _clients_for("postgres", tmp_path, postgres=postgres)
    df = _query(clients, "SELECT COUNT(*) AS n FROM orders" + CR + "WHERE amount > 100")
    assert int(df["n"].iloc[0]) == 2


def test_postgres_itself_refuses_a_write_sent_past_every_check(postgres, tmp_path):
    clients, _ = _clients_for("postgres", tmp_path, postgres=postgres)
    with pytest.raises(Exception, match="read-only transaction"):
        _raw_client(clients).execute_query("DELETE FROM orders")
    assert _count(clients) == 3


# ---------------------------------- SQL Server: no database backstop, rules refuse

HIDDEN_WRITES = [
    # sqlglot: a name, a dot, a field. SQL Server: money 1. and SELECT INTO.
    ("SELECT x = $1.into hidden_t FROM orders", "SELECT CASE WHEN OBJECT_ID('hidden_t') IS NULL THEN 0 ELSE 1 END"),
    # sqlglot and SQL Server end the comment at the carriage return: the core
    # sees the DELETE too.
    ("SELECT 1 AS a -- note" + CR + "DELETE FROM orders WHERE id = 3", "SELECT 3 - COUNT(*) FROM orders"),
]


@pytest.mark.parametrize("hidden,changed", HIDDEN_WRITES)
def test_sql_server_refuses_a_hidden_write_that_the_server_would_run(mssql, tmp_path, hidden, changed):
    import pymssql

    clients, _ = _clients_for("mssql", tmp_path, mssql=mssql)
    with pytest.raises(UnsafeSQLError):
        _query(clients, hidden)
    assert _count(clients) == 3

    # The same text sent straight to the server writes: the refusal is what
    # stops it.
    con = pymssql.connect(**mssql, database="loop", autocommit=True)
    try:
        cur = con.cursor()
        cur.execute(changed)
        assert cur.fetchone()[0] == 0
        # SQL Server runs the write; the rest of the batch may then fail.
        with contextlib.suppress(pymssql.Error):
            cur.execute(hidden)
        cur.execute(changed)
        assert cur.fetchone()[0] == 1
    finally:
        cur.execute("IF OBJECT_ID('hidden_t') IS NOT NULL DROP TABLE hidden_t")
        cur.execute("IF NOT EXISTS (SELECT 1 FROM orders WHERE id = 3) INSERT INTO orders VALUES (3, 250)")
        con.close()


def test_sql_server_still_refuses_a_money_literal_until_its_database_refuses_writes(mssql, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    clients, _ = _clients_for("mssql", tmp_path, mssql=mssql)
    with pytest.raises(UnsafeSQLError, match="currency sign"):
        _query(clients, "SELECT COUNT(*) AS n FROM orders WHERE amount > $100")
    assert not [r for r in caplog.records if r.getMessage().startswith(LOG_LINE)]
    assert int(_query(clients, "SELECT COUNT(*) AS n FROM orders WHERE amount > 100")["n"].iloc[0]) == 2

