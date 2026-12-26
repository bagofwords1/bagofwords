"""SQL catalog discovery reads one schema per statement and survives a limit.

The PostgreSQL and SQL Server clients used to read every column of every
table in one statement, and fall back to a second whole-catalog statement when
it failed. On a large database a limit on the source (statement_timeout, a
query timeout, SQL Server's query governor) stopped both and nothing was
indexed. These tests hold the invariants that replace that behaviour, through
the clients' public discovery entry point with only the driver faked.
"""
from __future__ import annotations

import asyncio

import pytest

from app.data_sources.clients.discovery import IncompleteDiscoveryError
from app.data_sources.clients.mssql_client import MSSQLClient
from app.data_sources.clients.postgresql_client import PostgresqlClient
from app.data_sources.clients.progress import IndexingCancelled
from app.data_sources.clients.schema_discovery import AdaptiveGate
from tests.unit import _sql_catalog_fake as fake


@pytest.fixture(autouse=True)
def _fast_retries(monkeypatch):
    # Retries run, without waiting between them.
    monkeypatch.setenv("BOW_SQL_DISCOVERY_BACKOFF_S", "0")
    monkeypatch.delenv("BOW_SQL_DISCOVERY_MODE", raising=False)


ENGINES = {
    "postgresql": {
        "make": lambda schema=None: PostgresqlClient("db.invalid", 5432, "demo", "demo", schema=schema),
        "limits": [fake.pg_statement_timeout],
        "no_comments": fake.pg_permission_denied,
    },
    "mssql": {
        "make": lambda schema=None: MSSQLClient("db.invalid", 1433, "demo", "demo", "x", schema=schema),
        "limits": [fake.mssql_cost_limit, fake.mssql_query_timeout],
        "no_comments": fake.mssql_permission_denied,
    },
}
LIMIT_CASES = [(engine, err) for engine, spec in ENGINES.items() for err in spec["limits"]]
# What identifies each driver error in a message an admin reads.
TOKENS = {
    fake.pg_statement_timeout: "statement timeout",
    fake.mssql_cost_limit: "8649",
    fake.mssql_query_timeout: "Query timeout expired",
}


def _discover(monkeypatch, engine, catalog, schema=None, **kwargs):
    client = ENGINES[engine]["make"](schema)
    monkeypatch.setattr(client, "connect", catalog.connect)
    return client, asyncio.run(client.aget_schemas(**kwargs))


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("schemas,tables", [(1, 4), (3, 2), (7, 5)])
def test_every_column_read_is_bound_to_one_schema(monkeypatch, engine, schemas, tables):
    catalog = fake.FakeCatalog(fake.catalog_of(schemas, tables))
    client, result = _discover(monkeypatch, engine, catalog)

    assert {t.name for t in result} == catalog.table_names()
    reads = catalog.column_reads()
    assert reads, "discovery must read the columns"
    # No statement grows with the whole catalog: each reads one schema.
    assert all(params.get("schema") in catalog.schemas for _, params in reads)
    assert {params["schema"] for _, params in reads} == set(catalog.schemas)
    assert client.unindexed_table_prefixes() == []


@pytest.mark.parametrize("engine,error", LIMIT_CASES)
@pytest.mark.parametrize("failing", [["s0"], ["s1", "s3"]])
def test_a_schema_stopped_by_a_limit_is_skipped_and_kept(monkeypatch, engine, error, failing):
    catalog = fake.FakeCatalog(fake.catalog_of(5, 3), fail={s: error() for s in failing})
    client, result = _discover(monkeypatch, engine, catalog)

    readable = {f"{s}.{t}" for s, tables in catalog.schemas.items() if s not in failing for t in tables}
    assert {t.name for t in result} == readable
    # The refresh keeps the tables indexed earlier for the unread schemas.
    assert client.unindexed_table_prefixes() == sorted(failing)
    assert client.unindexed_table_prefix_separator == "."
    stats = client.index_stats()
    assert {d["name"] for d in stats["unreadable_datasets"]} == set(failing)
    assert all(d["reason"] for d in stats["unreadable_datasets"])


@pytest.mark.parametrize("engine,error", LIMIT_CASES)
def test_a_limit_is_not_followed_by_the_same_read_without_comments(monkeypatch, engine, error):
    catalog = fake.FakeCatalog(fake.catalog_of(3, 2), fail={"s1": error()})
    _discover(monkeypatch, engine, catalog)

    reads_of_s1 = [sql.casefold() for sql, params in catalog.column_reads() if params.get("schema") == "s1"]
    assert reads_of_s1
    # The plain read is as expensive and would hit the same limit.
    assert all("pg_description" in sql or "extended_properties" in sql for sql in reads_of_s1)


@pytest.mark.parametrize("engine,error", LIMIT_CASES)
@pytest.mark.parametrize("schemas", [1, 4])
def test_nothing_readable_is_an_incomplete_catalog_with_the_reason(monkeypatch, engine, error, schemas):
    catalog = fake.FakeCatalog(fake.catalog_of(schemas, 2), fail={f"s{i}": error() for i in range(schemas)})
    client = ENGINES[engine]["make"]()
    monkeypatch.setattr(client, "connect", catalog.connect)

    with pytest.raises(IncompleteDiscoveryError) as raised:
        asyncio.run(client.aget_schemas())
    # The source's own error reaches the admin, without the SQL text.
    assert TOKENS[error] in str(raised.value)
    assert "SELECT" not in str(raised.value)


@pytest.mark.parametrize("engine", ENGINES)
def test_an_unreachable_server_is_an_incomplete_catalog(monkeypatch, engine):
    catalog = fake.FakeCatalog(fake.catalog_of(2, 2), list_error=ConnectionError("injected disconnection"))
    client = ENGINES[engine]["make"]()
    monkeypatch.setattr(client, "connect", catalog.connect)
    with pytest.raises(IncompleteDiscoveryError):
        asyncio.run(client.aget_schemas())


@pytest.mark.parametrize("engine", ENGINES)
def test_unreadable_comments_still_index_every_table(monkeypatch, engine):
    catalog = fake.FakeCatalog(fake.catalog_of(3, 2), comments_error=ENGINES[engine]["no_comments"]())
    client, result = _discover(monkeypatch, engine, catalog)

    assert {t.name for t in result} == catalog.table_names()
    assert client.unindexed_table_prefixes() == []
    assert all(not c.description for t in result for c in t.columns)


@pytest.mark.parametrize("engine", ENGINES)
def test_comments_are_kept_when_readable(monkeypatch, engine):
    catalog = fake.FakeCatalog(fake.catalog_of(2, 2))
    _, result = _discover(monkeypatch, engine, catalog)
    assert all(t.description for t in result)
    assert all(c.description for t in result for c in t.columns)


@pytest.mark.parametrize("engine", ENGINES)
def test_configured_schemas_are_the_only_ones_read(monkeypatch, engine):
    catalog = fake.FakeCatalog(fake.catalog_of(4, 2))
    _, result = _discover(monkeypatch, engine, catalog, schema="s1, s3")
    assert {t.name.split(".")[0] for t in result} == {"s1", "s3"}
    assert {p["schema"] for _, p in catalog.column_reads()} == {"s1", "s3"}


class _Sink:
    """`IndexingUnitSink`'s contract: staged / put / flush / invalidate."""

    def __init__(self, staged=None):
        self.units = dict(staged or {})
        self.put_keys = []

    def staged(self, key, version=None):
        return self.units.get(key)

    def put(self, key, payload, version=None):
        self.units[key] = payload
        self.put_keys.append(key)

    def flush(self):
        pass

    def invalidate(self, key):
        self.units.pop(key, None)


@pytest.mark.parametrize("engine", ENGINES)
def test_an_interrupted_run_continues_from_its_finished_schemas(monkeypatch, engine):
    first = fake.FakeCatalog(fake.catalog_of(4, 2), fail={"s2": ENGINES[engine]["limits"][0](), "s3": ENGINES[engine]["limits"][0]()})
    sink = _Sink()
    _discover(monkeypatch, engine, first, unit_sink=sink)
    assert len(sink.put_keys) == 2  # s0, s1 finished and staged

    again = fake.FakeCatalog(fake.catalog_of(4, 2))
    _, result = _discover(monkeypatch, engine, again, unit_sink=sink)
    assert {t.name for t in result} == again.table_names()
    # Only the schemas the first attempt did not finish are read again.
    assert {p["schema"] for _, p in again.column_reads()} == {"s2", "s3"}


@pytest.mark.parametrize("engine", ENGINES)
def test_a_corrupt_staged_schema_is_read_again(monkeypatch, engine):
    sink = _Sink({"schema:s0": {"tables": [{"not": "a table"}]}})
    catalog = fake.FakeCatalog(fake.catalog_of(2, 2))
    client = ENGINES[engine]["make"]()
    monkeypatch.setattr(client, "connect", catalog.connect)
    try:
        result = asyncio.run(client.aget_schemas(unit_sink=sink))
    except Exception as exc:  # pragma: no cover - the assertion below explains
        pytest.fail(f"a corrupt staged unit must not fail discovery: {exc!r}")
    assert {t.name for t in result} == catalog.table_names()


@pytest.mark.parametrize("engine", ENGINES)
def test_progress_is_reported_per_schema_and_cancellation_stops_before_reading(monkeypatch, engine):
    catalog = fake.FakeCatalog(fake.catalog_of(3, 2))
    events = []
    _, result = _discover(monkeypatch, engine, catalog, progress_callback=lambda *e: events.append(e))
    assert {t.name for t in result} == catalog.table_names()
    done = [e for e in events if e[0] == "schemas"]
    assert done and done[-1][2:] == (3, 3)

    untouched = fake.FakeCatalog(fake.catalog_of(3, 2))

    def cancel(phase, *_):
        if phase == "listing_schemas":
            raise IndexingCancelled()
    with pytest.raises(IndexingCancelled):
        _discover(monkeypatch, engine, untouched, progress_callback=cancel)
    assert untouched.column_reads() == []


@pytest.mark.parametrize("engine,error", LIMIT_CASES)
def test_whole_catalog_mode_does_not_repeat_a_read_stopped_by_a_limit(monkeypatch, engine, error):
    monkeypatch.setenv("BOW_SQL_DISCOVERY_MODE", "catalog")
    catalog = fake.FakeCatalog(fake.catalog_of(2, 2), whole_catalog_error=error())
    client = ENGINES[engine]["make"]()
    monkeypatch.setattr(client, "connect", catalog.connect)
    with pytest.raises(Exception) as raised:
        asyncio.run(client.aget_schemas())
    assert "SELECT" not in str(raised.value)
    assert len(catalog.column_reads()) == 1


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("schema", [None, "s1"])
def test_table_count_reads_no_columns(monkeypatch, engine, schema):
    catalog = fake.FakeCatalog(fake.catalog_of(3, 4))
    client = ENGINES[engine]["make"](schema)
    monkeypatch.setattr(client, "connect", catalog.connect)
    expected = 4 if schema else 12
    assert client.count_tables() == expected
    assert catalog.column_reads() == []


def test_postgres_system_schemas_only_when_opted_in(monkeypatch):
    schemas = {"public": {"t": [("c", "int")]}, "pg_catalog": {"pg_class": [("oid", "oid")]},
               "information_schema": {"tables": [("table_name", "name")]}}
    for opted_in, expected in ((False, {"public"}), (True, set(schemas))):
        catalog = fake.FakeCatalog(schemas)
        client = PostgresqlClient("db.invalid", 5432, "demo", "demo", include_system_schemas=opted_in)
        monkeypatch.setattr(client, "connect", catalog.connect)
        result = asyncio.run(client.aget_schemas())
        assert {t.name.split(".")[0] for t in result} == expected
        assert {p["schema"] for _, p in catalog.column_reads()} == expected


@pytest.mark.parametrize("start", [1, 2, 6, 7])
def test_adaptive_gate_halves_down_to_one(start):
    gate = AdaptiveGate(start)
    seen = [gate.limit]
    while gate.shrink():
        seen.append(gate.limit)
    assert seen[0] == start and seen[-1] == 1
    assert all(b == max(1, a // 2) for a, b in zip(seen, seen[1:], strict=False))
    assert gate.shrink() is False


@pytest.mark.parametrize("referenced", ["s0", "s2"])
def test_a_foreign_key_into_another_schema_keeps_the_referenced_type(monkeypatch, referenced):
    schemas = {
        "s0": {"accounts": [("id", "bigint")]},
        "s1": {"orders": [("id", "integer"), ("account_id", "bigint")]},
        "s2": {"accounts": [("id", "uuid")]},
    }
    catalog = fake.FakeCatalog(schemas, foreign_keys=[("s1", "orders", "account_id", referenced, "accounts", "id")])
    _, result = _discover(monkeypatch, "mssql", catalog)

    (orders,) = [t for t in result if t.name == "s1.orders"]
    (fk,) = orders.fks
    assert fk.references_name == f"{referenced}.accounts"
    assert fk.references_column.dtype == dict(schemas[referenced]["accounts"])["id"]


# -- what a failure means -------------------------------------------------

def _pg_connect_refused() -> Exception:
    """psycopg2's refused connect (no pgcode), re-raised as the client's
    `_policy_session` re-raises it: a bare RuntimeError."""
    try:
        try:
            raise fake.DriverError(
                'connection to server at "db.invalid" (10.0.0.1), port 5432 failed: Connection refused\n'
                "\tIs the server running on that host and accepting TCP/IP connections?"
            )
        except fake.DriverError as e:
            raise RuntimeError(f"{e}")
    except RuntimeError as wrapped:
        return wrapped


@pytest.mark.parametrize("error,kind", [
    (_pg_connect_refused, "connection"),
    (lambda: fake.DriverError("server closed the connection unexpectedly\n"
                              "\tThis probably means the server terminated abnormally"), "connection"),
    (lambda: fake.DriverError("FATAL:  too many connections for role \"demo\"", pgcode="53300"), "connection"),
    (lambda: fake.DriverError("HYT00", "[HYT00] [Microsoft][ODBC Driver 18 for SQL Server]Login timeout "
                              "expired (0) (SQLDriverConnect)"), "connection"),
    (fake.mssql_query_timeout, "time_limit"),
    (fake.pg_statement_timeout, "time_limit"),
    (lambda: fake.DriverError("relation \"x\" does not exist", pgcode="42P01"), "other"),
])
def test_failures_are_classified_by_what_the_driver_reports(error, kind):
    from app.data_sources.clients.schema_discovery import classify, describe

    exc = error()
    assert classify(exc) == kind
    if kind == "connection":
        # No advice about query limits for a server that cannot be reached.
        assert "time limit" not in describe(exc)


@pytest.mark.parametrize("engine,error", [
    ("postgresql", _pg_connect_refused),
    ("mssql", lambda: fake.DriverError("HYT00", "[HYT00] [Microsoft][ODBC Driver 18 for SQL Server]"
                                       "Login timeout expired (0) (SQLDriverConnect)")),
])
def test_a_server_lost_after_listing_ends_the_run_early(monkeypatch, engine, error):
    schemas = fake.catalog_of(60, 1)
    catalog = fake.FakeCatalog(schemas, fail={s: error() for s in schemas})
    client = ENGINES[engine]["make"]()
    monkeypatch.setattr(client, "connect", catalog.connect)
    with pytest.raises(IncompleteDiscoveryError):
        asyncio.run(client.aget_schemas())
    # Stopped early, not one read and a retry for each of 60 (120 reads). How
    # early varies: the readers go on until the run's own thread sees the failures.
    assert len(catalog.column_reads()) < len(schemas)


@pytest.mark.parametrize("engine", ENGINES)
def test_a_comment_error_in_one_schema_keeps_comments_for_the_others(monkeypatch, engine):
    monkeypatch.setenv("BOW_SQL_DISCOVERY_WORKERS", "1")
    catalog = fake.FakeCatalog(fake.catalog_of(4, 2))
    transient = fake.DriverError("could not read block 7 in file \"base/1/2\"", pgcode="XX001")
    failed_once = []
    catalog_columns = fake._FakeConnection._columns

    def flaky(self, low, params):
        enriched = "pg_description" in low or "extended_properties" in low
        if enriched and params.get("schema") == "s0" and not failed_once:
            failed_once.append(True)
            raise transient
        return catalog_columns(self, low, params)

    monkeypatch.setattr(fake._FakeConnection, "_columns", flaky)
    _, result = _discover(monkeypatch, engine, catalog)
    assert {t.name for t in result} == catalog.table_names()
    described = {t.name.split(".")[0] for t in result if t.description}
    assert described == {"s1", "s2", "s3"}
