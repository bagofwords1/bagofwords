"""Stored procedures / functions discovered through `get_schemas()` against
real Postgres, SQL Server and MySQL containers.

Routines ride the normal schema catalog as entries marked
``metadata_json["type"] == "routine"`` (see app.data_sources.routines). The
catalog SQL is per engine and is the part a unit test cannot cover, so it runs
here against the real thing. Like test_fk_reflection, these need Docker, not
credentials, and skip cleanly without a daemon.

What the assertions defend:

* tables come through unchanged — routine discovery is additive
* every routine appears exactly once, marked, with its kind and signature
* the source text is captured (the agent reads business logic from it)
* names that collide never merge: overloads (Postgres), a procedure and a
  function sharing a name (MySQL), a function named like a table (Postgres)
* identifiers that need quoting resolve (SQL Server, a space in the name)
* an account that cannot see a routine's source gets the routine flagged,
  not dropped and not shown as empty
* the connection's schema filter and extension-owned functions are honored
"""

from __future__ import annotations

import pytest
import sqlalchemy

from app.ai.prompt_formatters import Table
from app.data_sources.routines import is_routine, routine_kind, routine_meta

pytestmark = pytest.mark.integration


def _docker_available() -> bool:
    try:
        import docker  # noqa: F401

        client = docker.from_env()
        client.ping()
        return True
    except Exception:
        return False


requires_docker = pytest.mark.skipif(
    not _docker_available(), reason="Docker daemon not reachable"
)


def _seed(url: str, statements: list[str]) -> None:
    engine = sqlalchemy.create_engine(url)
    try:
        with engine.connect() as conn:
            for stmt in statements:
                conn.execute(sqlalchemy.text(stmt))
            conn.commit()
    finally:
        engine.dispose()


def _routines(entries: list[Table]) -> dict[str, Table]:
    return {t.name: t for t in entries if is_routine(t)}


def _tables(entries: list[Table]) -> set[str]:
    return {t.name for t in entries if not is_routine(t)}


def _assert_catalog_is_consistent(client, entries: list[Table]) -> None:
    names = [t.name for t in entries]
    assert len(names) == len(set(names)), "a schema entry name repeats; the catalog is keyed by name"
    # Additive: exactly the tables get_tables() reports, routines on top.
    assert _tables(entries) == {t.name for t in client.get_tables()}


POSTGRES_SEED = [
    "CREATE SCHEMA sales",
    "CREATE SCHEMA hidden",
    "CREATE EXTENSION IF NOT EXISTS pgcrypto SCHEMA sales",
    "CREATE TABLE sales.orders (id int PRIMARY KEY, status text, amount numeric(10,2))",
    # Overloads: one name, two signatures.
    "CREATE FUNCTION sales.fiscal_quarter(d date) RETURNS text LANGUAGE sql IMMUTABLE "
    "AS $$ SELECT 'Q' || extract(quarter FROM d - interval '1 month') $$",
    "CREATE FUNCTION sales.fiscal_quarter(ts timestamp) RETURNS text LANGUAGE sql IMMUTABLE "
    "AS $$ SELECT sales.fiscal_quarter(ts::date) $$",
    # Named like a table.
    "CREATE FUNCTION sales.orders(p_status text) RETURNS SETOF sales.orders LANGUAGE sql STABLE "
    "AS $$ SELECT * FROM sales.orders WHERE status = p_status $$",
    "CREATE PROCEDURE sales.close_month(p_month date) LANGUAGE plpgsql "
    "AS $$ BEGIN PERFORM 1 FROM sales.orders WHERE status = 'complete'; END $$",
    "COMMENT ON PROCEDURE sales.close_month(date) IS 'Month-end close'",
    # Outside the connection's schema filter.
    "CREATE FUNCTION hidden.secret() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$",
]


@pytest.fixture(scope="module")
def postgres_client():
    from testcontainers.postgres import PostgresContainer

    from app.data_sources.clients.postgresql_client import PostgresqlClient

    with PostgresContainer("postgres:15") as container:
        _seed(container.get_connection_url(), POSTGRES_SEED)
        yield PostgresqlClient(
            host=container.get_container_host_ip(),
            port=container.get_exposed_port(5432),
            database=container.dbname,
            user=container.username,
            password=container.password,
            schema="sales",
            index_routines=True,
        )


@requires_docker
class TestPostgresRoutines:
    def test_routines_are_indexed_next_to_unchanged_tables(self, postgres_client):
        entries = postgres_client.get_schemas()
        _assert_catalog_is_consistent(postgres_client, entries)
        routines = _routines(entries)
        assert "sales.close_month" in routines
        assert routine_kind(routines["sales.close_month"]) == "procedure"
        assert routines["sales.close_month"].description == "Month-end close"
        assert [c.name for c in routines["sales.close_month"].columns] == ["p_month"]
        assert all((c.metadata or {}).get("role") == "parameter"
                   for c in routines["sales.close_month"].columns)
        assert "status = 'complete'" in routine_meta(routines["sales.close_month"])["definition"]

    def test_overloads_collapse_into_one_entry_with_every_signature(self, postgres_client):
        fq = _routines(postgres_client.get_schemas())["sales.fiscal_quarter"]
        sigs = routine_meta(fq)["signatures"]
        assert len(sigs) == 2
        assert any("date" in s for s in sigs) and any("timestamp" in s for s in sigs)
        assert routine_kind(fq) == "function"

    def test_a_function_named_like_a_table_never_merges_with_it(self, postgres_client):
        entries = postgres_client.get_schemas()
        table = next(t for t in entries if t.name == "sales.orders")
        assert not is_routine(table)
        renamed = [r for name, r in _routines(entries).items() if name.startswith("sales.orders")]
        assert len(renamed) == 1 and renamed[0].name != "sales.orders"
        # The signature keeps the engine's own name, so the agent can call it.
        assert "sales.orders(" in routine_meta(renamed[0])["signatures"][0]

    def test_schema_filter_and_extension_functions_are_excluded(self, postgres_client):
        routines = _routines(postgres_client.get_schemas())
        assert not any(name.startswith("hidden.") for name in routines)
        # pgcrypto installs dozens of functions into `sales`; none is business logic.
        assert not any("digest" in name or "crypt" in name for name in routines)


MSSQL_SEED = [
    "CREATE TABLE dbo.orders (id INT PRIMARY KEY, status NVARCHAR(20), amount DECIMAL(10,2))",
    "CREATE FUNCTION dbo.net_amount(@amount DECIMAL(10,2), @discount DECIMAL(10,2)) "
    "RETURNS DECIMAL(10,2) AS BEGIN RETURN @amount - @discount END",
    "CREATE PROCEDURE dbo.[load daily sales] @day DATE, @rows INT OUTPUT AS "
    "BEGIN SELECT @rows = COUNT(*) FROM dbo.orders WHERE status = 'complete' END",
    "EXEC sp_addextendedproperty 'MS_Description', 'Nightly load', 'SCHEMA', 'dbo', "
    "'PROCEDURE', 'load daily sales'",
    "IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = 'limited') "
    "CREATE LOGIN limited WITH PASSWORD = 'Limited!Pass123', CHECK_POLICY = OFF",
    "CREATE USER limited FOR LOGIN limited",
    "ALTER ROLE db_datareader ADD MEMBER limited",
    # Can see (and run) the function, but not read its source.
    "GRANT EXECUTE ON dbo.net_amount TO limited",
]


@pytest.fixture(scope="module")
def mssql_container():
    from testcontainers.mssql import SqlServerContainer

    with SqlServerContainer() as container:
        url = container.get_connection_url().replace("mssql+pymssql://", "mssql+pyodbc://", 1)
        if "driver=" not in url:
            url += "?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes"
        _seed(url, MSSQL_SEED)
        yield container


def _mssql_client(container, user=None, password=None):
    from app.data_sources.clients.mssql_client import MSSQLClient

    return MSSQLClient(
        host=container.get_container_host_ip(),
        port=container.get_exposed_port(container.port),
        database=container.dbname,
        user=user or container.username,
        password=password or container.password,
        encrypt=False,
        index_routines=True,
    )


@requires_docker
class TestMssqlRoutines:
    def test_routines_are_indexed_next_to_unchanged_tables(self, mssql_container):
        client = _mssql_client(mssql_container)
        entries = client.get_schemas()
        _assert_catalog_is_consistent(client, entries)
        fn = _routines(entries)["dbo.net_amount"]
        assert routine_kind(fn) == "function"
        assert routine_meta(fn)["returns"] == "decimal(10,2)"
        assert [c.name for c in fn.columns] == ["@amount", "@discount"]
        assert "@amount - @discount" in routine_meta(fn)["definition"]

    def test_names_that_need_quoting_resolve(self, mssql_container):
        proc = _routines(_mssql_client(mssql_container).get_schemas())["dbo.load daily sales"]
        assert routine_kind(proc) == "procedure"
        assert proc.description == "Nightly load"
        meta = routine_meta(proc)
        assert meta["definition_available"] is True
        assert "status = 'complete'" in meta["definition"]
        modes = {c.name: (c.metadata or {}).get("mode") for c in proc.columns}
        assert modes == {"@day": "IN", "@rows": "OUT"}

    def test_unreadable_source_is_flagged_not_dropped(self, mssql_container):
        client = _mssql_client(mssql_container, "limited", "Limited!Pass123")
        routines = _routines(client.get_schemas())
        fn = routines["dbo.net_amount"]
        assert routine_meta(fn)["definition_available"] is False
        assert "definition" not in routine_meta(fn)
        # The procedure was never granted: invisible to this login, not listed.
        assert "dbo.load daily sales" not in routines


MYSQL_SEED = [
    "CREATE TABLE orders (id INT PRIMARY KEY, status VARCHAR(20), amount DECIMAL(10,2))",
    # A procedure and a function may share a name in MySQL.
    "CREATE PROCEDURE net(IN p_status VARCHAR(20)) "
    "BEGIN SELECT SUM(amount) FROM orders WHERE status = p_status; END",
    "CREATE FUNCTION net(p_amount DECIMAL(10,2)) RETURNS DECIMAL(10,2) DETERMINISTIC "
    "RETURN p_amount * 0.9",
]


@pytest.fixture(scope="module")
def mysql_client():
    from testcontainers.mysql import MySqlContainer

    from app.data_sources.clients.mysql_client import MysqlClient

    # Binary logging is on by default; without this a non-SUPER user cannot
    # create a function at all.
    with MySqlContainer("mysql:8").with_command("--log-bin-trust-function-creators=1") as container:
        url = container.get_connection_url().replace("mysql://", "mysql+pymysql://", 1)
        _seed(url, MYSQL_SEED)
        yield MysqlClient(
            host=container.get_container_host_ip(),
            port=container.get_exposed_port(3306),
            database=container.dbname,
            user=container.username,
            password=container.password,
            index_routines=True,
        )


@requires_docker
class TestMysqlRoutines:
    def test_same_named_procedure_and_function_stay_distinct_variants(self, mysql_client):
        entries = mysql_client.get_schemas()
        _assert_catalog_is_consistent(mysql_client, entries)
        net = _routines(entries)["net"]
        sigs = routine_meta(net)["signatures"]
        assert len(sigs) == 2
        proc_sig = next(s for s in sigs if s.startswith("procedure"))
        func_sig = next(s for s in sigs if s.startswith("function"))
        # Parameters are not cross-merged between the two variants.
        assert "p_status" in proc_sig and "p_amount" not in proc_sig
        assert "p_amount" in func_sig and "p_status" not in func_sig
        definition = routine_meta(net)["definition"]
        assert "status = p_status" in definition and "p_amount * 0.9" in definition


# Oracle: run as SYSTEM. SALES owns the objects; LIMITED only holds EXECUTE,
# which shows a package's spec but not its body. PL/SQL is sent verbatim
# (exec_driver_sql), never through text(): `:=` and bind-looking tokens must
# reach the server untouched.
ORACLE_SEED = [
    "CREATE USER sales IDENTIFIED BY \"Sales_Pass1\" QUOTA UNLIMITED ON users",
    "GRANT CREATE SESSION, CREATE TABLE, CREATE PROCEDURE TO sales",
    "CREATE USER limited IDENTIFIED BY \"Limited_Pass1\"",
    "GRANT CREATE SESSION TO limited",
    "CREATE USER hidden IDENTIFIED BY \"Hidden_Pass1\"",
    "CREATE TABLE sales.orders (id NUMBER PRIMARY KEY, status VARCHAR2(20), amount NUMBER(10,2))",
    """CREATE OR REPLACE PROCEDURE sales.close_month(
           p_month IN DATE, p_rows OUT NUMBER, p_log IN OUT VARCHAR2) AS
       BEGIN
         SELECT COUNT(*) INTO p_rows FROM sales.orders WHERE status = 'COMPLETE';
         p_log := p_log || ' closed';
       END;""",
    """CREATE OR REPLACE FUNCTION sales.net_amount(p_amount NUMBER) RETURN NUMBER AS
       BEGIN
         RETURN p_amount * 0.83;
       END;""",
    """CREATE OR REPLACE PACKAGE sales.billing AS
         TYPE t_total IS RECORD (amount NUMBER, n NUMBER);
         PROCEDURE invoice(p_order_id NUMBER);
         PROCEDURE invoice(p_customer VARCHAR2);
         PROCEDURE refresh_all;
         FUNCTION total(p_year NUMBER) RETURN NUMBER;
       END billing;""",
    """CREATE OR REPLACE PACKAGE BODY sales.billing AS
         PROCEDURE invoice(p_order_id NUMBER) IS BEGIN NULL; END;  -- VAT 17%
         PROCEDURE invoice(p_customer VARCHAR2) IS BEGIN NULL; END;
         PROCEDURE refresh_all IS BEGIN NULL; END;
         FUNCTION total(p_year NUMBER) RETURN NUMBER IS BEGIN RETURN p_year; END;
       END billing;""",
    # Wrapped (obfuscated) source: unreadable to every account.
    """BEGIN
         DBMS_DDL.CREATE_WRAPPED('CREATE OR REPLACE PROCEDURE sales.opaque AS BEGIN NULL; END;');
       END;""",
    "CREATE OR REPLACE PROCEDURE hidden.secret AS BEGIN NULL; END;",
    # Readable although "wrapped" is in its name, a parameter and a trailing comment.
    "CREATE OR REPLACE PROCEDURE sales.wrapped_orders(wrapped NUMBER) AS -- wrapped\n"
    "BEGIN NULL; END;",
    # Declares a constant only: no body, nothing to call.
    "CREATE OR REPLACE PACKAGE sales.consts AS c_vat CONSTANT NUMBER := 0.17; END consts;",
    # Eleven overloads: OVERLOAD is VARCHAR2 ('1'..'11') and must sort numerically.
    "CREATE OR REPLACE PACKAGE sales.many AS\n"
    + "".join(f"  FUNCTION fn(p_{n} NUMBER) RETURN NUMBER;\n" for n in range(1, 12))
    + "END many;",
    # A read account: it sees the tables (no tables means no routines; see
    # with_routines) and may run two routines, without owning any.
    "GRANT SELECT ON sales.orders TO limited",
    "GRANT EXECUTE ON sales.billing TO limited",
    "GRANT EXECUTE ON sales.net_amount TO limited",
]


@pytest.fixture(scope="module")
def oracle_container():
    from testcontainers.oracle import OracleDbContainer

    with OracleDbContainer() as container:
        engine = sqlalchemy.create_engine(container.get_connection_url())
        try:
            with engine.connect() as conn:
                for stmt in ORACLE_SEED:
                    conn.exec_driver_sql(stmt)
                conn.commit()
        finally:
            engine.dispose()
        yield container


def _oracle_client(container, user="sales", password="Sales_Pass1", schema=None):
    from app.data_sources.clients.oracledb_client import OracledbClient

    return OracledbClient(
        host=container.get_container_host_ip(),
        port=container.get_exposed_port(container.port),
        service_name=container.dbname or "FREEPDB1",
        user=user,
        password=password,
        schema=schema,
        index_routines=True,
    )


@requires_docker
class TestOracleRoutines:
    def test_standalone_routines_are_indexed_next_to_unchanged_tables(self, oracle_container):
        client = _oracle_client(oracle_container)
        entries = client.get_schemas()
        _assert_catalog_is_consistent(client, entries)
        routines = _routines(entries)
        proc = routines["SALES.CLOSE_MONTH"]
        assert routine_kind(proc) == "procedure"
        modes = {c.name: (c.metadata or {}).get("mode") for c in proc.columns}
        assert modes == {"P_MONTH": "IN", "P_ROWS": "OUT", "P_LOG": "IN OUT"}
        assert "status = 'COMPLETE'" in routine_meta(proc)["definition"]
        assert routine_meta(proc)["definition"].startswith("CREATE OR REPLACE PROCEDURE")
        fn = routines["SALES.NET_AMOUNT"]
        assert routine_kind(fn) == "function"
        assert routine_meta(fn)["returns"] == "NUMBER"
        assert [c.name for c in fn.columns] == ["P_AMOUNT"]

    def test_package_is_one_entry_with_every_subprogram(self, oracle_container):
        pkg = _routines(_oracle_client(oracle_container).get_schemas())["SALES.BILLING"]
        meta = routine_meta(pkg)
        sigs = meta["signatures"]
        assert sum(s.startswith("procedure SALES.BILLING.INVOICE(") for s in sigs) == 2
        assert "procedure SALES.BILLING.REFRESH_ALL()" in sigs
        assert any(s.startswith("function SALES.BILLING.TOTAL(P_YEAR NUMBER) returns NUMBER") for s in sigs)
        definition = meta["definition"]
        # Spec first, then body.
        assert definition.startswith("CREATE OR REPLACE PACKAGE ")
        assert 0 < definition.index("CREATE OR REPLACE PACKAGE BODY")
        assert definition.count("VAT 17%") == 1

    def test_wrapped_source_is_flagged_not_shown(self, oracle_container):
        opaque = routine_meta(_routines(_oracle_client(oracle_container).get_schemas())["SALES.OPAQUE"])
        assert opaque["definition_available"] is False
        assert opaque["unavailable_reason"] == "wrapped"
        assert "definition" not in opaque

    def test_declarations_only_package_and_numeric_overload_order(self, oracle_container):
        routines = _routines(_oracle_client(oracle_container).get_schemas())
        consts = routines["SALES.CONSTS"]
        assert routine_kind(consts) == "package"
        assert routine_meta(consts)["signatures"] == []
        # Owned by the login and has no body: no note about one.
        assert "body" not in routine_meta(consts)["definition"].lower()
        sigs = routine_meta(routines["SALES.MANY"])["signatures"]
        assert sigs == [f"function SALES.MANY.FN(P_{n} NUMBER) returns NUMBER" for n in range(1, 12)]
        assert "unavailable_reason" not in routine_meta(routines["SALES.WRAPPED_ORDERS"])

    def test_execute_grantee_sees_spec_not_body(self, oracle_container):
        client = _oracle_client(oracle_container, "limited", "Limited_Pass1", schema="sales")
        routines = _routines(client.get_schemas())
        pkg = routine_meta(routines["SALES.BILLING"])
        assert "PROCEDURE refresh_all" in pkg["definition"]
        assert "VAT 17%" not in pkg["definition"]
        # Oracle does not list the body to this account, so it reads as "if any".
        assert "not visible to this account" in pkg["definition"] or "not readable" in pkg["definition"]
        assert "RETURN p_amount * 0.83" in routine_meta(routines["SALES.NET_AMOUNT"])["definition"]
        # Never granted: invisible to this account, not listed.
        assert "SALES.CLOSE_MONTH" not in routines

    def test_schema_filter_scopes_routines(self, oracle_container):
        client = _oracle_client(oracle_container, "system", oracle_container.oracle_password, schema="sales")
        routines = _routines(client.get_schemas())
        assert "SALES.CLOSE_MONTH" in routines
        assert not any(name.startswith("HIDDEN.") for name in routines)
