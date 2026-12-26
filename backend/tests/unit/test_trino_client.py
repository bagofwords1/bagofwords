"""Unit tests for TrinoClient (Trino, Starburst Galaxy, Starburst Enterprise).

Covers the connection contract that the live Starburst cluster exposed as
broken or missing (see docs/feedback-loops/starburst-connector.md):

- TLS reaches the driver explicitly (not inferred from the port), with
  certificate verification / CA bundle control
- credentials never travel over plain HTTP
- role, timezone, source and token auth
- discovery across the primary + additional catalogs, with comments, view
  flags and the naming convention the agent is told to use
- cheap table count for the connection test
- the cancellation hook the timeout path relies on

The driver boundary (`engine_pool.get_engine`) is faked; nothing here talks
to a cluster.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import re
import threading

import pytest

from app.data_sources.clients import trino_client as mod
from app.data_sources.clients.progress import IndexingCancelled, NOT_FOUND_REASON
from app.data_sources.clients.trino_client import TrinoClient
from trino import exceptions as trino_exc


# ---------- fake driver plumbing ---------- #


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return list(self._rows)

    def scalar(self):
        return self._rows[0][0] if self._rows else None


class _FakeCursor:
    def __init__(self, rows, description):
        self._rows, self.description = rows, description
        self.cancelled = False
        self.closed = False
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append(sql)

    def fetchall(self):
        return list(self._rows)

    def cancel(self):
        self.cancelled = True

    def close(self):
        self.closed = True


class _FakeRaw:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


class _FakeSAConn:
    """Just enough of a SQLAlchemy Connection: execute(text, params) routed
    to a responder keyed on a substring of the SQL, plus `info`, and the
    `.connection.dbapi_connection` path to the raw driver."""

    def __init__(self, responder, cursor=None):
        self._responder = responder
        self.info = {}
        self.executed = []
        self.closed = False
        self.connection = type("Fairy", (), {"dbapi_connection": _FakeRaw(cursor)})()

    def execute(self, stmt, params=None):
        sql = str(getattr(stmt, "text", stmt))
        self.executed.append((" ".join(sql.split()), dict(params or {})))
        return _Result(self._responder(" ".join(sql.split()), dict(params or {})))

    def close(self):
        self.closed = True


def _client(**overrides) -> TrinoClient:
    base = dict(host="coord.example.com", port=443, catalog="tpch", schema="sf1",
                user="svc@acct.galaxy.starburst.io", password="pw", protocol="https")
    base.update(overrides)
    return TrinoClient(**base)


# ---------- URI + connect args ---------- #


class TestConnectionShape:


    def test_token_auth_requires_https(self):
        with pytest.raises(ValueError):
            _client(protocol="http", access_token="tok")

    def test_catalog_is_required(self):
        with pytest.raises(ValueError):
            _client(catalog="")


    def test_role_timezone_and_source(self):
        args = _client(role="analyst", timezone="Europe/Berlin")._connect_args()
        assert args["roles"] == {"system": "analyst"}
        assert args["timezone"] == "Europe/Berlin"
        assert args["source"] == mod.QUERY_SOURCE
        assert "roles" not in _client()._connect_args()


# ---------- execute_query + cancellation ---------- #


class TestExecuteQuery:


    def test_cancellation_uses_the_parked_cursor(self):
        from app.data_sources.query_cancellation import _cancel

        cur = _FakeCursor([], [])
        conn = _FakeSAConn(lambda s, p: [], cursor=cur)
        conn.engine = type("E", (), {"dialect": type("D", (), {"name": "trino"})()})()
        conn.info["bow_trino_cursor"] = cur
        assert "cancelled" in _cancel(conn)
        assert cur.cancelled
        conn.info.clear()
        assert _cancel(conn).startswith("unsupported")


    def test_extraction_parks_its_cursor_so_a_stop_reaches_the_cluster(self, monkeypatch):
        """The custom-table extractor runs SQL through SQLAlchemy, not
        execute_query; its cursor must be parked all the same, or a Stop
        leaves the query running on the coordinator."""
        import sqlalchemy

        engine = sqlalchemy.create_engine("sqlite://")
        seen = []

        @contextmanager
        def fake_connect(self):
            with engine.connect() as conn:
                yield conn

        monkeypatch.setattr(TrinoClient, "connect", fake_connect)
        with _client().extraction_connect() as conn:
            assert "bow_trino_cursor" not in conn.info
            conn.exec_driver_sql("SELECT 1").fetchall()
            seen.append(conn.info.get("bow_trino_cursor"))
            info = conn.info
        assert seen[0] is not None
        assert "bow_trino_cursor" not in info


# ---------- discovery ---------- #
#
# Discovery reads one schema per statement, on driver cursors, several at a
# time. `_Cluster` is the coordinator these tests talk to: it answers the
# catalog statements from a small model and can be told to fail some of them.


class _Cluster:
    """catalog -> {(schema, table): {"type", "comment", "columns": [(name, type, comment)]}}"""

    def __init__(self, catalogs, fail=None, column_comments=True, empty_schemas=()):
        self.catalogs = catalogs
        self.fail = fail                      # fail(kind, catalog, schema) may raise
        self.column_comments = column_comments
        self.empty_schemas = set(empty_schemas)
        self.statements = []                  # (kind, catalog, schema), in arrival order
        self.connect_args = []
        self.cursors = []
        self._lock = threading.Lock()

    # -- what a statement is about --
    @staticmethod
    def _parse(sql):
        flat = " ".join(sql.split())
        literal = r"'((?:[^']|'')*)'"
        if "information_schema.schemata" in flat:
            return "schemas", re.search(r'FROM "((?:[^"]|"")*)"\.', flat).group(1).replace('""', '"'), None
        if "system.metadata.table_comments" in flat:
            catalog = re.search(rf"catalog_name = {literal}", flat).group(1)
            schema = re.search(rf"schema_name = {literal}", flat).group(1)
            return "comments", catalog.replace("''", "'"), schema.replace("''", "'")
        catalog = re.search(r'FROM "((?:[^"]|"")*)"\.information_schema', flat).group(1).replace('""', '"')
        schema = re.search(rf"table_schema = {literal}", flat)
        assert schema, f"catalog statement without a schema filter: {flat}"
        kind = "columns" if "information_schema.columns" in flat else "tables"
        return kind, catalog, schema.group(1).replace("''", "'")

    def answer(self, sql):
        kind, catalog, schema = self._parse(sql)
        with self._lock:
            self.statements.append((kind, catalog, schema))
        if self.fail is not None:
            self.fail(kind, catalog, schema)
        tables = self.catalogs.get(catalog)
        if tables is None:
            raise _user_error("CATALOG_NOT_FOUND", f"Catalog '{catalog}' does not exist")
        if kind == "schemas":
            return [["information_schema"]] + [[s] for s in sorted({s for s, _t in tables} | self.empty_schemas)]
        mine = {t: v for (s, t), v in tables.items() if s == schema}
        if kind == "tables":
            return [[schema, t, v["type"]] for t, v in mine.items()]
        if kind == "comments":
            return [[schema, t, v["comment"]] for t, v in mine.items() if v.get("comment")]
        with_comment = re.search(r"data_type\s*,\s*comment", sql)
        if with_comment and not self.column_comments:
            raise _user_error("COLUMN_NOT_FOUND", "Column 'comment' cannot be resolved")
        rows = []
        for t, v in mine.items():
            for name, dtype, comment in v["columns"]:
                rows.append([schema, t, name, dtype, comment] if with_comment else [schema, t, name, dtype])
        return rows

    def read(self, kind=None):
        """Schemas a statement of `kind` was sent for."""
        return [f"{c}.{s}" for k, c, s in self.statements if (kind is None or k == kind) and s]

    # -- the driver side --
    def engine(self):
        cluster = self

        class _Cursor:
            query_id = "20260101_000000_00001_abcde"

            def __init__(self):
                self.cancelled = False
                self._rows = []
                cluster.cursors.append(self)

            def execute(self, sql, params=None):
                self._rows = cluster.answer(sql)

            def fetchall(self):
                return list(self._rows)

            def cancel(self):
                self.cancelled = True

            def close(self):
                pass

        class _Conn:
            def __init__(self):
                self.info = {}
                self.connection = type("Fairy", (), {"dbapi_connection": type("Raw", (), {"cursor": lambda _s: _Cursor()})()})()

            def execute(self, stmt, params=None):
                # count_tables: one bound statement per catalog.
                sql = " ".join(str(getattr(stmt, "text", stmt)).split())
                catalog = re.search(r'FROM "((?:[^"]|"")*)"\.information_schema\.tables', sql).group(1)
                wanted = {v for k, v in (params or {}).items() if k.startswith("s")}
                assert "information_schema.columns" not in sql
                return _Result([[sum(1 for (s, _t) in cluster.catalogs[catalog] if not wanted or s in wanted)]])

            def invalidate(self):
                pass

            def close(self):
                pass

        class _Engine:
            def connect(self):
                return _Conn()

        return _Engine()

    def install(self, monkeypatch):
        def fake_get_engine(uri, connect_args=None, **kw):
            self.connect_args.append((dict(connect_args or {}), kw))
            return self.engine()

        monkeypatch.setattr(mod, "get_engine", fake_get_engine)
        monkeypatch.setattr(mod, "_RETRY_BACKOFF_SECONDS", 0)
        return self


def _user_error(name, message):
    return trino_exc.TrinoUserError(
        {"errorName": name, "message": message, "errorType": "USER_ERROR", "errorCode": 1}, query_id="q-user")


def _source_error(message="Failed connecting to Hive metastore"):
    return trino_exc.TrinoExternalError(
        {"errorName": "HIVE_METASTORE_ERROR", "message": message, "errorType": "EXTERNAL", "errorCode": 2},
        query_id="q-source")


class _Sink:
    """The durable-progress sink the indexing run hands a client."""

    def __init__(self, staged=None):
        self._staged = dict(staged or {})
        self.put_keys = []
        self.flushes = 0

    def staged(self, key, version=None):
        return self._staged.get(key)

    def put(self, key, payload, version=None):
        self.put_keys.append(key)
        self._staged[key] = payload

    def flush(self):
        self.flushes += 1


def _table(columns=(("id", "bigint", None),), type_="BASE TABLE", comment=None):
    return {"type": type_, "comment": comment, "columns": list(columns)}


CATALOGS = {
    "tpch": {
        ("sf1", "orders"): {"type": "BASE TABLE", "comment": "All orders",
                            "columns": [("orderkey", "bigint", None), ("status", "varchar(1)", "O/F/P")]},
        ("sf1", "v_open"): {"type": "VIEW", "comment": None, "columns": [("orderkey", "bigint", None)]},
        ("sf10", "orders"): {"type": "BASE TABLE", "comment": None, "columns": [("orderkey", "bigint", None)]},
    },
    "hive": {
        ("sales", "fact"): {"type": "BASE TABLE", "comment": None, "columns": [("amount", "decimal(10,2)", None)]},
    },
}


def _lake(schemas=8, tables=3):
    """A catalog with `schemas` schemas of `tables` tables each."""
    return {"lake": {(f"s{i}", f"t{j}"): _table(comment=f"s{i}.t{j} facts")
                     for i in range(schemas) for j in range(tables)}}


class TestDiscovery:


    def test_a_configured_schema_that_does_not_exist_is_reported(self, monkeypatch):
        _Cluster(CATALOGS).install(monkeypatch)
        client = _client(schema="sf1, typo")
        assert {t.name for t in client.get_tables()} == {"sf1.orders", "sf1.v_open"}
        assert client.index_stats()["unreadable_datasets"] == [{"name": "typo", "reason": NOT_FOUND_REASON}]
        # Nothing was indexed for it before either: there is nothing to keep.
        assert client.unindexed_table_prefixes() == []


    def test_a_server_without_column_comments_is_still_indexed(self, monkeypatch):
        """Older Presto has no `comment` column: the columns are read without
        it, once the first schema has shown that, and table comments stay."""
        cluster = _Cluster(_lake(schemas=4), column_comments=False).install(monkeypatch)
        client = _client(catalog="lake", schema=None)
        tables = client.get_tables()
        assert len(tables) == 12 and all(len(t.columns) == 1 for t in tables)
        assert all(t.description for t in tables)
        assert client.unindexed_table_prefixes() == []

    def test_count_tables_matches_discovery_and_reads_no_columns(self, monkeypatch):
        _Cluster(CATALOGS).install(monkeypatch)
        c = _client(schema=None, additional_catalogs="hive")
        assert c.count_tables() == len(c.get_tables()) == 4
        assert _client(schema="sf1").count_tables() == 2


    def test_description_tells_the_agent_the_naming_convention(self):
        d = _client(additional_catalogs="hive").description
        assert "schema.table" in d and "catalog.schema.table" in d
        assert "tpch" in d and "hive" in d
        assert "double quotes" in d


class TestDiscoveryDurability:
    """What happens when part of the cluster cannot be read."""


    def test_a_schema_that_keeps_failing_is_skipped_and_the_rest_is_indexed(self, monkeypatch):
        def broken(kind, catalog, schema):
            if schema == "s5" and kind == "columns":
                raise _source_error("Failed connecting to Hive metastore: thrift:9083")

        cluster = _Cluster(_lake(), fail=broken).install(monkeypatch)
        notes = []
        client = _client(catalog="lake", schema=None)
        tables = client.get_tables(event_sink=lambda level, message: notes.append((level, message)))

        assert len(tables) == 21 and not any(t.name.startswith("s5.") for t in tables)
        # The refresh keeps what an earlier run indexed for the schema...
        assert client.unindexed_table_prefixes() == ["s5"]
        # ...and the run says which schema, and why.
        (entry,) = client.index_stats()["unreadable_datasets"]
        assert entry["name"] == "lake.s5" and "metastore" in entry["reason"]
        assert entry["attempts"] == 1 + mod._DISCOVERY_RETRIES
        assert cluster.read("columns").count("lake.s5") == entry["attempts"]
        skipped = [m for level, m in notes if level == "warning" and "Skipped lake.s5" in m]
        assert skipped and "metastore" in skipped[0]


    def test_when_nothing_can_be_read_the_run_fails_with_the_real_reason(self, monkeypatch):
        def down(kind, catalog, schema):
            if kind != "schemas":
                raise _source_error("Failed connecting to Hive metastore: thrift:9083")

        _Cluster(_lake(schemas=2), fail=down).install(monkeypatch)
        with pytest.raises(RuntimeError) as err:
            _client(catalog="lake", schema=None).get_tables()
        assert "metastore" in str(err.value) and "lake.s0" in str(err.value)

    def test_a_cluster_that_refuses_the_sign_in_fails_fast(self, monkeypatch):
        """One problem with the connection, not hundreds of unreadable
        schemas: stop after a few instead of trying every schema three times."""
        def refused(kind, catalog, schema):
            if kind != "schemas":
                raise trino_exc.HttpError("error 401")

        cluster = _Cluster(_lake(schemas=60), fail=refused).install(monkeypatch)
        with pytest.raises(RuntimeError) as err:
            _client(catalog="lake", schema=None).get_tables()
        assert "401" in str(err.value)
        assert len(set(cluster.read("columns"))) < 60

    def test_the_schema_listing_failing_fails_the_run_for_the_primary_catalog(self, monkeypatch):
        def no_listing(kind, catalog, schema):
            if kind == "schemas":
                raise _source_error("metastore unavailable")

        _Cluster(CATALOGS, fail=no_listing).install(monkeypatch)
        with pytest.raises(RuntimeError) as err:
            _client(schema=None).get_tables()
        assert "metastore unavailable" in str(err.value)

    def test_an_extra_catalog_that_cannot_be_listed_is_skipped_whole(self, monkeypatch):
        def no_hive(kind, catalog, schema):
            if catalog == "hive":
                raise _source_error("metastore unavailable")

        _Cluster(CATALOGS, fail=no_hive).install(monkeypatch)
        client = _client(schema=None, additional_catalogs="hive")
        assert {t.name for t in client.get_tables()} == {"sf1.orders", "sf1.v_open", "sf10.orders"}
        assert client.unindexed_table_prefixes() == ["hive"]
        assert client.index_stats()["unreadable_datasets"][0]["name"] == "hive"

    def test_named_schemas_are_read_even_when_the_listing_fails(self, monkeypatch):
        def no_listing(kind, catalog, schema):
            if kind == "schemas":
                raise _user_error("PERMISSION_DENIED", "Access Denied: Cannot show schemas")

        _Cluster(CATALOGS, fail=no_listing).install(monkeypatch)
        assert {t.name for t in _client(schema="sf1").get_tables()} == {"sf1.orders", "sf1.v_open"}


class TestDiscoveryComments:
    def test_comments_failing_never_costs_the_schema_and_earlier_comments_are_kept(self, monkeypatch):
        def no_comments(kind, catalog, schema):
            if kind == "comments" and schema == "s1":
                raise trino_exc.HttpError("error 502")

        _Cluster(_lake(schemas=3, tables=2), fail=no_comments).install(monkeypatch)
        notes = []
        client = _client(catalog="lake", schema=None)
        prior = {"s1.t0": {"catalog": "lake", "schema": "s1", "description": "written last week"}}
        tables = {t.name: t for t in client.get_tables(
            prior_catalog=prior, event_sink=lambda level, message: notes.append(message))}

        assert len(tables) == 6 and client.unindexed_table_prefixes() == []
        # The comment an earlier run stored survives; a table that never had one stays without.
        assert tables["s1.t0"].description == "written last week"
        assert tables["s1.t0"].metadata_json["description"] == "written last week"
        assert tables["s1.t1"].description is None
        # Schemas whose comments were read are not touched by the carry-over.
        assert tables["s0.t0"].description == "s0.t0 facts"
        assert any("comments" in m.lower() and "lake.s1" in m for m in notes)

    def test_a_cluster_without_table_comments_is_asked_once(self, monkeypatch):
        def unsupported(kind, catalog, schema):
            if kind == "comments":
                raise _user_error("TABLE_NOT_FOUND", "Table 'system.metadata.table_comments' does not exist")

        monkeypatch.setattr(mod, "_DISCOVERY_WORKERS", 1)
        cluster = _Cluster(_lake(schemas=5), fail=unsupported).install(monkeypatch)
        client = _client(catalog="lake", schema=None)
        tables = client.get_tables()
        assert len(tables) == 15 and all(t.description is None for t in tables)
        assert len(cluster.read("comments")) == 1
        assert client.index_stats() == {}


class TestDiscoveryResume:
    def test_schemas_an_interrupted_run_read_are_not_read_again(self, monkeypatch):
        first = _Cluster(_lake(schemas=4)).install(monkeypatch)
        sink = _Sink()
        client = _client(catalog="lake", schema=None)
        expected = sorted(t.name for t in client.get_tables(unit_sink=sink))
        assert len(sink.put_keys) == 4 and sink.flushes >= 4
        # What is staged survives a process restart: it must be plain JSON.
        staged = json.loads(json.dumps({k: sink.staged(k) for k in sink.put_keys}))

        # The next attempt has two of the four; the cluster is asked for the rest only.
        kept = {k: v for k, v in staged.items() if k.endswith((".s0", ".s2"))}
        second = _Cluster(_lake(schemas=4)).install(monkeypatch)
        resumed = _Sink(kept)
        tables = _client(catalog="lake", schema=None).get_tables(unit_sink=resumed)
        assert sorted(t.name for t in tables) == expected
        assert set(second.read("columns")) == {"lake.s1", "lake.s3"}
        assert len(resumed.put_keys) == 2
        assert set(first.read("columns")) == {f"lake.s{i}" for i in range(4)}


class TestDiscoveryRun:

    def test_a_stop_request_ends_the_read_and_cancels_what_is_running(self, monkeypatch):
        release = threading.Event()
        entered = threading.Event()

        def slow(kind, catalog, schema):
            if kind == "columns":
                entered.set()
                release.wait(10)

        monkeypatch.setattr(mod, "_WAIT_TICK_SECONDS", 0.01)
        cluster = _Cluster(_lake(schemas=4), fail=slow).install(monkeypatch)

        def cancel_once_reading(phase, item, done, total):
            if phase == "schemas" and entered.is_set():
                raise IndexingCancelled()

        try:
            with pytest.raises(IndexingCancelled):
                _client(catalog="lake", schema=None).get_schemas(progress_callback=cancel_once_reading)
            # The statements still running were cancelled on the cluster.
            assert any(c.cancelled for c in cluster.cursors)
        finally:
            release.set()


    def test_a_cluster_that_refuses_the_time_limit_is_read_without_it(self, monkeypatch):
        cluster = _Cluster(CATALOGS)

        def refuse_limit(kind, catalog, schema):
            if "session_properties" in cluster.connect_args[-1][0]:
                raise _user_error(
                    "PERMISSION_DENIED", "Access Denied: Cannot set system session property query_max_execution_time")

        cluster.fail = refuse_limit
        cluster.install(monkeypatch)
        client = _client(schema=None)
        assert len(client.get_tables()) == 3
        assert client.unindexed_table_prefixes() == []


# ---------- registry ---------- #


class TestRegistry:

    def test_presto_entry_is_the_same_client_family(self):
        from app.data_sources.clients.presto_client import PrestoClient

        p = PrestoClient(host="h", port=8080, catalog="c", schema="s", user="u", password="pw")
        assert isinstance(p, TrinoClient)
        assert p.presto_uri == p.trino_uri
        assert "pw" not in p.presto_uri  # plain HTTP default: no credentials on the wire
