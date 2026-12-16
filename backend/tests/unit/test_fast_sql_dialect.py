"""Row bounding and cost estimation, per dialect.

The custom-query extractor was written against Postgres and its two
non-portable pieces silently misbehave elsewhere:

  * `SELECT * FROM (…) AS t LIMIT n` — Oracle rejects both the `AS` and the
    `LIMIT`; SQL Server rejects the `LIMIT`. A preview that "auto-limits to 100
    rows" therefore did not run at all on the two databases this whole feature
    exists for. Wrapping turned out to be unsafe even where it parses (MySQL
    discards a derived table's ORDER BY), so `preview` now bounds the fetch
    instead and `bounded_sql` survives only for clients that cannot stream.
  * `EXPLAIN` — the pre-flight refusal downgrades to `supported=False` on any
    error, so a wrong dialect does not raise. It just stops refusing huge
    queries, and nobody finds out until an extraction runs for half an hour and
    trips a hard cap.

Both failure modes are quiet, which is exactly why they get asserted per
dialect here rather than "it didn't crash".
"""

import json
from contextlib import contextmanager

import pytest

from app.data_sources.fast import sql_dialect


class FakeClient:
    def __init__(self, **attrs):
        for k, v in attrs.items():
            setattr(self, k, v)


# --------------------------------------------------------------------------
# Dialect detection
# --------------------------------------------------------------------------

@pytest.mark.parametrize("attr,expected", [
    ("pg_uri", "postgresql"),
    ("mysql_uri", "mysql"),
    ("mariadb_uri", "mysql"),      # same dialect, different client
    ("sql_server_uri", "mssql"),
    ("oracle_uri", "oracle"),
])
def test_dialect_comes_from_the_uri_attribute(attr, expected):
    assert sql_dialect.dialect_of(FakeClient(**{attr: "x://y"})) == expected


def test_a_client_with_no_uri_has_no_dialect():
    assert sql_dialect.dialect_of(FakeClient()) == ""


# --------------------------------------------------------------------------
# Row bounding — the fallback for clients that cannot stream
# --------------------------------------------------------------------------

@pytest.mark.parametrize("dialect,expected", [
    ("postgresql", "SELECT * FROM (SELECT 1) bow_sub LIMIT 100"),
    ("mysql", "SELECT * FROM (SELECT 1) bow_sub LIMIT 100"),
    ("oracle", "SELECT * FROM (SELECT 1) bow_sub WHERE ROWNUM <= 100"),
    ("mssql", "SELECT TOP 100 * FROM (SELECT 1) bow_sub"),
])
def test_each_dialect_gets_syntax_it_accepts(dialect, expected):
    bounded, ok = sql_dialect.bounded_sql("SELECT 1", 100, dialect)
    assert bounded == expected
    assert ok is True


def test_no_dialect_emits_AS_before_the_alias():
    """Oracle is the only dialect that rejects `AS` on a derived table, and
    every other dialect accepts its absence — so it is never emitted."""
    for dialect in ("postgresql", "mysql", "oracle", "mssql"):
        bounded, _ = sql_dialect.bounded_sql("SELECT 1", 10, dialect)
        assert " AS bow_sub" not in bounded


def test_an_unknown_dialect_says_so_instead_of_pretending():
    """The caller must know the bound was not applied so it can enforce one at
    fetch time; silently returning Postgres syntax would run unbounded SQL."""
    bounded, ok = sql_dialect.bounded_sql("SELECT 1", 100, "")
    assert ok is False
    assert "LIMIT" not in bounded.upper()


def test_the_admin_sql_is_never_rewritten_only_wrapped():
    """A query that already carries its own LIMIT/ORDER BY keeps its meaning."""
    sql = "SELECT a FROM t ORDER BY a DESC LIMIT 5"
    bounded, _ = sql_dialect.bounded_sql(sql, 100, "postgresql")
    assert f"({sql})" in bounded


def test_a_trailing_semicolon_does_not_break_the_wrapper():
    bounded, _ = sql_dialect.bounded_sql("SELECT 1 ;  ", 10, "postgresql")
    assert bounded == "SELECT * FROM (SELECT 1) bow_sub LIMIT 10"


# --------------------------------------------------------------------------
# Cost estimation — one explainer per dialect
# --------------------------------------------------------------------------

class FakeResult:
    def __init__(self, scalar=None, mappings=None, first=None):
        self._scalar = scalar
        self._mappings = mappings or []
        self._first = first

    def scalar(self):
        return self._scalar

    def mappings(self):
        return self

    def all(self):
        return self._mappings

    def first(self):
        return self._first


class FakeConn:
    """Records what was sent and replies from a scripted list."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []
        # (statement, execution options) for every driver-level call.
        self.driver_calls = []

    def _next(self):
        return self.replies.pop(0) if self.replies else FakeResult()

    def execute(self, stmt, params=None):
        self.sent.append((str(stmt), params))
        return self._next()

    def exec_driver_sql(self, stmt, parameters=None, execution_options=None):
        self.sent.append((str(stmt), None))
        self.driver_calls.append((str(stmt), dict(execution_options or {})))
        return self._next()

    def commit(self):
        pass


# A query whose text a parameter pass would change (`:name`, `%`).
MARKED_QUERY = "SELECT ':x' AS a, '%' AS b FROM orders"


@pytest.mark.parametrize("explain,replies", [
    (sql_dialect.explain_postgresql, [FakeResult(scalar=[{"Plan": {"Plan Rows": 1, "Plan Width": 1}}])]),
    (sql_dialect.explain_mysql, [FakeResult(mappings=[{"rows": 1}])]),
    (sql_dialect.explain_mssql, [FakeResult(), FakeResult(scalar=None), FakeResult()]),
    (sql_dialect.explain_oracle, [FakeResult(), FakeResult(first=None), FakeResult()]),
    (sql_dialect.explain_snowflake, [FakeResult(scalar="{}")]),
    (sql_dialect.explain_trino, [FakeResult(scalar="{}")]),
])
def test_every_explain_helper_sends_the_query_text_without_parameter_processing(explain, replies):
    conn = FakeConn(replies)
    explain(conn, MARKED_QUERY)
    carrying = [options for statement, options in conn.driver_calls if MARKED_QUERY in statement]
    assert carrying, "the query text reaches the driver"
    assert all(options.get("no_parameters") is True for options in carrying)


def test_postgresql_reads_rows_and_width_from_the_json_plan():
    conn = FakeConn([FakeResult(scalar=[{"Plan": {"Plan Rows": 12345, "Plan Width": 48}}])])
    est = sql_dialect.explain_postgresql(conn, "SELECT * FROM t")
    assert (est.rows, est.width_bytes) == (12345, 48)
    # Postgres reports RESULT size, so the byte total is derived and scan cost
    # is left unknown — the two are different questions.
    assert est.total_bytes == 12345 * 48
    assert est.scan_bytes is None
    assert "FORMAT JSON" in conn.sent[0][0]


def test_mysql_takes_the_largest_per_table_row_estimate():
    conn = FakeConn([FakeResult(mappings=[{"rows": 100}, {"rows": 90000}, {"rows": 12}])])
    est = sql_dialect.explain_mysql(conn, "SELECT * FROM a JOIN b")
    assert est.rows == 90000
    # MySQL reports no width; the estimate says so rather than implying precision.
    assert est.width_bytes == sql_dialect.ASSUMED_ROW_WIDTH_BYTES
    assert "estimated" in est.note


MSSQL_PLAN = """<?xml version="1.0"?>
<ShowPlanXML xmlns="http://schemas.microsoft.com/sqlserver/2004/07/showplan">
  <BatchSequence><Batch><Statements>
    <StmtSimple StatementEstRows="8400000" StatementText="SELECT ...">
      <QueryPlan>
        <RelOp NodeId="0" PhysicalOp="Clustered Index Scan" EstimateRows="8400000" AvgRowSize="137"/>
      </QueryPlan>
    </StmtSimple>
  </Statements></Batch></BatchSequence>
</ShowPlanXML>"""


def test_sql_server_parses_showplan_xml():
    conn = FakeConn([FakeResult(), FakeResult(scalar=MSSQL_PLAN), FakeResult()])
    est = sql_dialect.explain_mssql(conn, "SELECT * FROM orders")
    assert (est.rows, est.width_bytes) == (8400000, 137)


@pytest.mark.parametrize("max_columns", [1, 2, 5])
def test_sql_server_width_guessed_for_max_columns_does_not_refuse_the_table(max_columns):
    """The optimizer prices every (MAX) column at a flat ~4 KB. Half a million
    rows with two short notes columns must not read as 4 GB."""
    from app.data_sources.fast import extractor
    width = 60 + max_columns * sql_dialect.MSSQL_LOB_ASSUMED_BYTES
    plan = MSSQL_PLAN.replace('AvgRowSize="137"', f'AvgRowSize="{width}"').replace("8400000", "560000")
    est = sql_dialect.explain_mssql(FakeConn([FakeResult(), FakeResult(scalar=plan), FakeResult()]),
                                    "SELECT * FROM orders")
    assert est.rows == 560000 and est.total_bytes is None and "MAX" in est.note
    extractor.check_budget(est)        # the row estimate still guards; the made-up size does not
    with pytest.raises(extractor.ExtractionRefused):
        extractor.check_budget(est, max_rows=1000)


def test_sql_server_always_turns_showplan_back_off():
    """SHOWPLAN_XML makes the session return plans instead of results. Leaving
    it on would break every subsequent query on that pooled connection."""
    conn = FakeConn([FakeResult(), FakeResult(scalar=MSSQL_PLAN), FakeResult()])
    sql_dialect.explain_mssql(conn, "SELECT 1")
    statements = [s for s, _ in conn.sent]
    assert statements[0] == "SET SHOWPLAN_XML ON"
    assert statements[-1] == "SET SHOWPLAN_XML OFF"


def test_sql_server_turns_showplan_off_even_when_the_query_fails():
    class Failing(FakeConn):
        def exec_driver_sql(self, stmt, parameters=None, execution_options=None):
            self.sent.append((str(stmt), None))
            if stmt.startswith("SELECT"):
                raise RuntimeError("invalid object name")
            return FakeResult()

    conn = Failing([])
    with pytest.raises(RuntimeError):
        sql_dialect.explain_mssql(conn, "SELECT * FROM nope")
    assert conn.sent[-1][0] == "SET SHOWPLAN_XML OFF"


def test_oracle_reads_cardinality_and_bytes_from_plan_table():
    conn = FakeConn([FakeResult(), FakeResult(first=(4200, 4200 * 250)), FakeResult()])
    est = sql_dialect.explain_oracle(conn, "SELECT * FROM orders")
    # Oracle reports total BYTES; width is the derived quantity, not the raw one.
    assert est.rows == 4200
    assert est.width_bytes == 250


def test_oracle_cleans_up_its_plan_table_rows():
    conn = FakeConn([FakeResult(), FakeResult(first=(1, 100)), FakeResult()])
    sql_dialect.explain_oracle(conn, "SELECT 1 FROM dual")
    statements = [s for s, _ in conn.sent]
    assert statements[0].startswith("EXPLAIN PLAN SET STATEMENT_ID = 'bow_")
    assert "DELETE FROM PLAN_TABLE" in statements[-1]


def test_oracle_uses_a_unique_statement_id_per_call():
    """Two concurrent estimates on one schema must not read each other's plan."""
    ids = set()
    for _ in range(5):
        conn = FakeConn([FakeResult(), FakeResult(first=(1, 100)), FakeResult()])
        sql_dialect.explain_oracle(conn, "SELECT 1 FROM dual")
        ids.add(conn.sent[0][0])
    assert len(ids) == 5


def test_oracle_statement_id_cannot_be_injected():
    """It is interpolated into SQL (bind variables are not allowed in EXPLAIN
    PLAN's SET STATEMENT_ID), so it has to be structurally safe."""
    conn = FakeConn([FakeResult(), FakeResult(first=(1, 100)), FakeResult()])
    sql_dialect.explain_oracle(conn, "SELECT 1 FROM dual")
    statement = conn.sent[0][0]
    sid = statement.split("'")[1]
    assert sid.replace("_", "").isalnum()


def test_oracle_survives_a_plan_table_with_no_row():
    conn = FakeConn([FakeResult(), FakeResult(first=None), FakeResult()])
    est = sql_dialect.explain_oracle(conn, "SELECT 1 FROM dual")
    assert est.rows is None
    assert "PLAN_TABLE" in est.note


# --------------------------------------------------------------------------
# Trino / Starburst — EXPLAIN (TYPE IO, FORMAT JSON)
# --------------------------------------------------------------------------

def _io_plan(output=None, inputs=()):
    """The shape `EXPLAIN (TYPE IO, FORMAT JSON)` returns, NaN as Trino writes it."""
    plan = {"inputTableColumnInfos": [
        {"table": {"catalog": "hive", "schemaTable": {"schema": "web", "table": f"t{i}"}},
         "estimate": {"outputRowCount": "NaN" if size == "NaN" else 1.0,
                      "outputSizeInBytes": size, "cpuCost": "NaN",
                      "maxMemory": 0.0, "networkCost": 0.0}}
        for i, size in enumerate(inputs)
    ]}
    if output is not None:
        rows, size = output
        plan["estimate"] = {"outputRowCount": rows, "outputSizeInBytes": size,
                            "cpuCost": "NaN", "maxMemory": "NaN", "networkCost": "NaN"}
    return json.dumps(plan)


def test_trino_asks_for_the_io_plan_as_json():
    conn = FakeConn([FakeResult(scalar=_io_plan((10.0, 1000.0), [5000.0]))])
    sql_dialect.explain_trino(conn, "SELECT * FROM orders;")
    assert conn.sent[0][0] == "EXPLAIN (TYPE IO, FORMAT JSON) SELECT * FROM orders"


def test_trino_reads_result_size_and_scan_cost_apart():
    """A rollup over a big table: few rows out, many bytes read. The bytes
    read are the cost, never the result size."""
    conn = FakeConn([FakeResult(scalar=_io_plan((12.0, 480.0), [3e9, 1e9]))])
    est = sql_dialect.explain_trino(conn, "SELECT region, sum(x) FROM a JOIN b USING (k) GROUP BY 1")
    assert est.rows == 12
    assert est.width_bytes == 40
    assert est.total_bytes == 480
    assert est.scan_bytes == 4_000_000_000
    assert est.note == ""


def test_trino_without_statistics_reports_nothing_rather_than_zero():
    """A Hive table nobody ANALYZEd: every estimate is NaN. That is "unknown",
    and must not be read as a free, empty query."""
    conn = FakeConn([FakeResult(scalar=_io_plan(("NaN", "NaN"), ["NaN"]))])
    est = sql_dialect.explain_trino(conn, "SELECT * FROM hive.web.clicks")
    assert est.rows is None and est.total_bytes is None and est.scan_bytes is None
    assert "statistics" in est.note


def test_trino_one_table_without_statistics_leaves_the_scan_unknown():
    conn = FakeConn([FakeResult(scalar=_io_plan((5.0, 50.0), [1e6, "NaN"]))])
    est = sql_dialect.explain_trino(conn, "SELECT 1")
    assert est.rows == 5
    assert est.scan_bytes is None


def test_trino_reads_a_bare_nan_too():
    raw = '{"estimate": {"outputRowCount": NaN, "outputSizeInBytes": NaN}, "inputTableColumnInfos": []}'
    est = sql_dialect.explain_trino(FakeConn([FakeResult(scalar=raw)]), "SELECT 1")
    assert est.rows is None


def test_a_trino_plan_with_no_estimate_is_unsupported_not_an_error():
    from app.data_sources.fast.sources import SqlAlchemySource

    class Client:
        @contextmanager
        def connect(self):
            yield FakeConn([FakeResult(scalar=_io_plan(("NaN", "NaN"), ["NaN"]))])

    est = SqlAlchemySource(Client(), "trino").estimate("SELECT * FROM hive.web.clicks")
    assert est.supported is False
    assert "statistics" in est.note


def test_starburst_and_trino_are_cacheable_like_snowflake_and_sql_server():
    from app.data_sources.clients.trino_client import TrinoClient
    from app.data_sources.fast.sources import SqlAlchemySource, source_for
    from app.schemas.data_source_registry import resolve_client_class
    from app.services.custom_query_service import ACCELERABLE_TYPES, is_accelerable_type

    for conn_type in ("starburst", "trino"):
        assert conn_type in ACCELERABLE_TYPES
        assert is_accelerable_type(conn_type)
        assert resolve_client_class(conn_type) is TrinoClient
    source = source_for(TrinoClient.__new__(TrinoClient))
    assert isinstance(source, SqlAlchemySource) and source.dialect == "trino"
    assert sql_dialect.bounded_sql("SELECT 1", 5, "trino") == ("SELECT * FROM (SELECT 1) bow_sub LIMIT 5", True)


# --------------------------------------------------------------------------
# How the extractor consumes them
# --------------------------------------------------------------------------

def test_every_accelerable_type_has_an_explainer():
    """A connector offered for acceleration with no estimator loses its
    pre-flight refusal silently — the whole point of the split."""
    from app.services.custom_query_service import ACCELERABLE_TYPES

    # Connection type -> the dialect its client speaks.
    type_to_dialect = {
        "postgresql": "postgresql",
        "mysql": "mysql",
        "mariadb": "mysql",
        "mssql": "mssql",
        "oracledb": "oracle",
        "sqlite": "sqlite",
        "snowflake": "snowflake",
        "ms_fabric": "mssql",     # Fabric speaks T-SQL
        "trino": "trino",
        "starburst": "trino",     # Starburst is Trino: one client, one dialect
    }
    # BigQuery, Sybase, PostHog, Power BI and ClickHouse do not go through the SQL dialect table at
    # all — each has a native extraction source instead. Assert that explicitly
    # rather than letting them fall through the map lookup.
    from app.data_sources.fast.bigquery_source import BigQuerySource
    from app.data_sources.fast.clickhouse_source import ClickHouseSource
    from app.data_sources.fast.posthog_source import PostHogSource
    from app.data_sources.fast.powerbi_source import PowerBISource
    from app.data_sources.fast.sybase_source import SybaseSource
    native = {"bigquery": BigQuerySource, "sybase": SybaseSource,
              "posthog": PostHogSource, "powerbi": PowerBISource,
              "clickhouse": ClickHouseSource}
    for conn_type, source in native.items():
        assert conn_type in ACCELERABLE_TYPES
        assert hasattr(source, "estimate")
    for conn_type in ACCELERABLE_TYPES:
        if conn_type in native:
            continue
        dialect = type_to_dialect[conn_type]
        assert dialect in sql_dialect.EXPLAINERS, conn_type
        bounded, ok = sql_dialect.bounded_sql("SELECT 1", 100, dialect)
        assert ok, conn_type


def test_an_unsupported_dialect_reports_why_rather_than_going_quiet():
    from app.data_sources.fast import extractor

    est = extractor.estimate(FakeClient(), "SELECT 1")
    assert est.supported is False
    assert "cannot be materialized" in est.note


def test_a_failed_explain_names_the_dialect_it_tried():
    from app.data_sources.fast import extractor

    class Client:
        pg_uri = "postgresql://u:p@h/d"

        def connect(self):
            raise RuntimeError("permission denied for SHOWPLAN")

    est = extractor.estimate(Client(), "SELECT 1")
    assert est.supported is False
    assert "postgresql EXPLAIN failed" in est.note


# --------------------------------------------------------------------------
# preview() bounds the fetch, not the SQL
# --------------------------------------------------------------------------

class RecordingConn:
    """Captures the SQL actually sent and hands back `rows` in batches."""

    def __init__(self, rows, colnames=("a",)):
        self.rows = rows
        self.colnames = colnames
        self.sent = []
        self.closed = False
        self.invalidated = False
        self.options = {}

    def execution_options(self, **kw):
        self.options.update(kw)
        return self

    def execute(self, stmt):
        self.sent.append(str(stmt))
        return self

    def exec_driver_sql(self, stmt, parameters=None, execution_options=None):
        self.sent.append(stmt)
        self.options.update(execution_options or {})
        return self

    def keys(self):
        return list(self.colnames)

    def fetchmany(self, n):
        out, self.rows = self.rows[:n], self.rows[n:]
        return out

    def close(self):
        self.closed = True

    def invalidate(self):
        self.invalidated = True


class StreamingClient:
    """Minimal client with a dialect and a connect() contextmanager."""

    def __init__(self, conn, uri_attr="pg_uri"):
        self._conn = conn
        setattr(self, uri_attr, "x://y")

    def connect(self):
        from contextlib import contextmanager

        @contextmanager
        def cm():
            yield self._conn

        return cm()


def test_preview_sends_the_admin_sql_unmodified():
    """MySQL discards a derived table's ORDER BY and SQL Server rejects it, so
    a preview of `… ORDER BY amount DESC` showed the *cheapest* rows. The only
    rewrite-proof answer is not to rewrite."""
    from app.data_sources.fast import extractor

    sql = "SELECT order_id, amount FROM orders ORDER BY amount DESC"
    conn = RecordingConn([(1, 9), (2, 8), (3, 7)])
    extractor.preview(StreamingClient(conn), sql, limit=3)
    assert conn.sent == [sql]


def test_preview_strips_only_a_trailing_semicolon():
    from app.data_sources.fast import extractor

    conn = RecordingConn([(1,)])
    extractor.preview(StreamingClient(conn), "SELECT 1 ;", limit=5)
    assert conn.sent == ["SELECT 1"]


def test_preview_streams_rather_than_buffering():
    from app.data_sources.fast import extractor

    conn = RecordingConn([(i,) for i in range(500)])
    extractor.preview(StreamingClient(conn), "SELECT * FROM huge", limit=10)
    assert conn.options.get("stream_results") is True


def test_preview_abandons_the_query_when_more_rows_remain(monkeypatch):
    """Otherwise closing an unbuffered MySQL cursor drains the rest of the
    result set down the wire — the whole scan we were trying to avoid."""
    from app.data_sources.fast import extractor
    from app.data_sources import query_cancellation

    cancelled = []
    monkeypatch.setattr(query_cancellation, "cancel_thread",
                        lambda c, t: cancelled.append(t) or "cancelled (postgresql cancel)")

    conn = RecordingConn([(i,) for i in range(500)])
    _, rows = extractor.preview(StreamingClient(conn), "SELECT * FROM huge", limit=10)
    assert len(rows) == 10
    assert cancelled, "a partially-read query was left running"
    assert conn.invalidated, "a connection with an unread result went back to the pool"


def test_preview_does_not_cancel_a_query_it_read_to_the_end(monkeypatch):
    """A small result is complete; cancelling would burn a pooled connection
    for nothing."""
    from app.data_sources.fast import extractor
    from app.data_sources import query_cancellation

    def boom(*a, **k):
        raise AssertionError("cancelled a fully-read query")

    monkeypatch.setattr(query_cancellation, "cancel_thread", boom)

    conn = RecordingConn([(1,), (2,)])
    _, rows = extractor.preview(StreamingClient(conn), "SELECT 1", limit=100)
    assert len(rows) == 2
    assert conn.invalidated is False


# --------------------------------------------------------------------------
# Postgres: the checked text, under the read-only floor
# --------------------------------------------------------------------------

BS = chr(92)
# A comment and an E-string; the guard sends neither as written.
PG_DEFINITION = "SELECT a /* why */ FROM t WHERE b = E'it" + BS + "'s'"
PG_CHECKED = "SELECT a   FROM t WHERE b = 'it''s'"


def _pg_session(conn):
    """What psycopg2 reports for a session that reads standard strings."""
    from types import SimpleNamespace

    status = {"standard_conforming_strings": "on", "server_version": "15.4"}
    conn.connection = SimpleNamespace(dbapi_connection=SimpleNamespace(
        get_parameter_status=status.get, server_version=150004))
    conn.info = {}
    conn.invalidated = getattr(conn, "invalidated", False)
    return conn


def _recording_postgres(conn):
    """The real Postgres client type over a recording connection."""
    from contextlib import contextmanager

    from app.data_sources.clients.postgresql_client import PostgresqlClient

    class RecordingPostgres(PostgresqlClient):
        pg_uri = "postgresql://u:p@h/d"

        def __init__(self):
            self.read_only = []

        def connect(self, *, read_only=False):
            self.read_only.append(read_only)

            @contextmanager
            def cm():
                yield conn

            return cm()

    return RecordingPostgres()


def test_a_postgres_preview_sends_the_checked_text_on_a_read_only_connection():
    from app.data_sources.fast import extractor

    conn = _pg_session(RecordingConn([("x",)]))
    client = _recording_postgres(conn)
    extractor.preview(client, PG_DEFINITION, limit=5)
    assert conn.sent == [PG_CHECKED]
    assert conn.options.get("no_parameters") is True
    assert client.read_only == [True]


def test_a_postgres_estimate_explains_the_checked_text_on_a_read_only_connection():
    from app.data_sources.fast import extractor

    conn = _pg_session(FakeConn([FakeResult(scalar=[{"Plan": {"Plan Rows": 7, "Plan Width": 8}}])]))
    client = _recording_postgres(conn)
    est = extractor.estimate(client, PG_DEFINITION)
    assert est.rows == 7
    assert [sql for sql, _ in conn.sent] == ["EXPLAIN (FORMAT JSON) " + PG_CHECKED]
    assert client.read_only == [True]


def test_preview_falls_back_to_sql_bounding_only_without_a_dialect():
    """Non-streaming clients have no fetch to bound, so there the SQL wrap is
    the only tool — with the caveats it carries."""
    from app.data_sources.fast import extractor
    import pandas as pd

    sent = {}

    class NoDialect:
        def execute_query(self, sql):
            sent["sql"] = sql
            return pd.DataFrame({"a": [1, 2, 3]})

    extractor.preview(NoDialect(), "SELECT a FROM t", limit=2)
    # No dialect means no expressible bound; it is passed through, and the
    # DataFrame is truncated after the fact.
    assert sent["sql"] == "SELECT a FROM t"


# --------------------------------------------------------------------------
# SQLite
# --------------------------------------------------------------------------

def test_sqlite_is_detected_from_its_uri():
    from app.data_sources.clients.sqlite_client import SqliteClient

    assert sql_dialect.dialect_of(SqliteClient(database="/tmp/x.db")) == "sqlite"


def test_an_in_memory_sqlite_is_not_accelerable():
    """A second handle to ':memory:' opens a *different*, empty database, so
    extraction would silently materialize nothing."""
    from app.data_sources.clients.sqlite_client import SqliteClient

    assert SqliteClient(database=":memory:").sqlite_uri == ""
    assert sql_dialect.dialect_of(SqliteClient(database=":memory:")) == ""


def test_sqlite_bounds_rows_with_limit():
    bounded, ok = sql_dialect.bounded_sql("SELECT 1", 100, "sqlite")
    assert bounded == "SELECT * FROM (SELECT 1) bow_sub LIMIT 100"
    assert ok is True


def test_sqlite_reports_that_it_has_no_row_estimate():
    """SQLite's EXPLAIN QUERY PLAN describes *how* a query runs, never how many
    rows. Saying so beats a bare failure — and it is materially fine, because a
    SQLite database is a local file, not the shared server the pre-flight
    refusal exists to protect."""
    est = sql_dialect.explain_sqlite(None, "SELECT 1")
    assert est.rows is None and est.width_bytes is None
    assert "no row estimate" in est.note


def test_sqlite_estimate_degrades_without_raising():
    from app.data_sources.clients.sqlite_client import SqliteClient
    from app.data_sources.fast import extractor

    est = extractor.estimate(SqliteClient(database="/tmp/does-not-matter.db"), "SELECT 1")
    assert est.supported is False
    assert "no row estimate" in est.note


def test_sqlite_is_an_accelerable_type():
    from app.services.custom_query_service import ACCELERABLE_TYPES, VERIFIED_TYPES

    assert "sqlite" in ACCELERABLE_TYPES
    assert "sqlite" in VERIFIED_TYPES


def test_sql_server_is_accelerable_under_its_registry_casing():
    """The registry stores SQL Server as "MSSQL" — its one uppercase key —
    so a literal membership test against the lowercase ACCELERABLE_TYPES
    silently hid acceleration from every SQL Server connection. The gate goes
    through is_accelerable_type, which normalizes case; assert against the
    registry key itself so a future rename is caught too."""
    from app.schemas.data_source_registry import REGISTRY
    from app.services.custom_query_service import is_accelerable_type

    (sql_server_type,) = [t for t, e in REGISTRY.items()
                          if e.title == "Microsoft SQL Server"]
    assert is_accelerable_type(sql_server_type)


def test_every_connector_that_can_run_a_query_can_be_cached_and_only_those():
    """Caching is not a list of blessed types: a connector that answers
    `execute_query` can be cached through it. One that has no query to run —
    files, mail, tools — cannot, and neither can a type that does not exist,
    nor one whose statements the query checks neither check nor exempt."""
    from app.ai.code_execution.client_profiles import classify_type
    from app.data_sources.clients.base import Capability
    from app.schemas.data_source_registry import REGISTRY, resolve_client_class
    from app.services.custom_query_service import is_accelerable_type, supports_incremental

    for conn_type in REGISTRY:
        cls = resolve_client_class(conn_type)
        queryable = (Capability.QUERY in (getattr(cls, "capabilities", None) or ())
                     and classify_type(cls) != "unknown")
        assert is_accelerable_type(conn_type) is queryable, conn_type
        assert supports_incremental(conn_type) is queryable, conn_type
    for conn_type in ("mongodb", "salesforce", "powerbi", "posthog", "aria_operations", "MSSQL"):
        assert is_accelerable_type(conn_type), conn_type
    for conn_type in ("s3", "gmail_mail", "mcp", "no_such_connector", "", None):
        assert not is_accelerable_type(conn_type), conn_type


def test_accelerable_types_are_all_lowercase():
    """is_accelerable_type lowercases its input, so an uppercase entry in the
    set itself would be unreachable."""
    from app.services.custom_query_service import ACCELERABLE_TYPES

    assert all(t == t.lower() for t in ACCELERABLE_TYPES)


@pytest.mark.parametrize("query_fails", [False, True])
def test_sql_server_never_pools_a_session_left_in_showplan_mode(query_fails):
    """If SHOWPLAN_XML OFF itself fails, the session would go back to the pool
    returning plans instead of rows; it must be invalidated instead."""
    class StuckInShowplan(FakeConn):
        invalidated = False

        def exec_driver_sql(self, stmt):
            self.sent.append((str(stmt), None))
            if stmt == "SET SHOWPLAN_XML OFF":
                raise RuntimeError("connection reset by peer")
            if query_fails and stmt.startswith("SELECT"):
                raise RuntimeError("invalid object name")
            return FakeResult(scalar=MSSQL_PLAN) if stmt.startswith("SELECT") else FakeResult()

        def invalidate(self):
            self.invalidated = True

    conn = StuckInShowplan([])
    with pytest.raises(RuntimeError):
        sql_dialect.explain_mssql(conn, "SELECT * FROM orders")
    assert conn.invalidated


def test_sql_server_keeps_a_session_that_left_showplan_mode():
    class Tracking(FakeConn):
        invalidated = False

        def invalidate(self):
            self.invalidated = True

    conn = Tracking([FakeResult(), FakeResult(scalar=MSSQL_PLAN), FakeResult()])
    sql_dialect.explain_mssql(conn, "SELECT * FROM orders")
    assert not conn.invalidated
