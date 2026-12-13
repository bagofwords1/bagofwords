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

import pandas as pd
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


class _FakeEngine:
    def __init__(self, conn):
        self._conn = conn

    def connect(self):
        return self._conn


def _install_engine(monkeypatch, conn, capture):
    def fake_get_engine(uri, connect_args=None, **kw):
        capture.append((uri, dict(connect_args or {})))
        return _FakeEngine(conn)

    monkeypatch.setattr(mod, "get_engine", fake_get_engine)


def _client(**overrides) -> TrinoClient:
    base = dict(host="coord.example.com", port=443, catalog="tpch", schema="sf1",
                user="svc@acct.galaxy.starburst.io", password="pw", protocol="https")
    base.update(overrides)
    return TrinoClient(**base)


# ---------- URI + connect args ---------- #


class TestConnectionShape:
    def test_https_scheme_is_passed_to_the_driver_regardless_of_port(self, monkeypatch):
        """The driver only infers TLS from port 443; an Enterprise coordinator
        on 8443 must still get https explicitly."""
        c = _client(port=8443)
        assert c._connect_args()["http_scheme"] == "https"
        assert c.trino_uri.startswith("trino://")
        assert ":8443/" in c.trino_uri

    def test_password_never_travels_over_plain_http(self):
        c = _client(protocol="http", port=8080)
        assert "pw" not in c.trino_uri
        assert c.trino_uri.startswith("trino://svc%40acct.galaxy.starburst.io@")
        assert c._connect_args()["http_scheme"] == "http"

    def test_password_is_in_the_identity_over_https(self):
        c = _client()
        assert "svc%40acct.galaxy.starburst.io:pw@" in c.trino_uri

    def test_token_auth_rides_as_access_token(self):
        c = _client(user="", password=None, access_token="eyJ.abc.def")
        assert "access_token=eyJ.abc.def" in c.trino_uri
        assert c.trino_uri.startswith("trino://coord.example.com:443/")

    def test_token_auth_requires_https(self):
        with pytest.raises(ValueError):
            _client(protocol="http", access_token="tok")

    def test_catalog_is_required(self):
        with pytest.raises(ValueError):
            _client(catalog="")

    def test_verify_off_and_ca_bundle(self, tmp_path, monkeypatch):
        monkeypatch.setattr(mod.tempfile, "gettempdir", lambda: str(tmp_path))
        assert "verify" not in _client()._connect_args()
        assert _client(verify_ssl=False)._connect_args()["verify"] is False
        pem = "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----"
        a = _client(ca_certificate=pem)._connect_args()["verify"]
        b = _client(ca_certificate=pem)._connect_args()["verify"]
        assert a == b and a.startswith(str(tmp_path))
        assert open(a).read().strip() == pem

    def test_role_timezone_and_source(self):
        args = _client(role="analyst", timezone="Europe/Berlin")._connect_args()
        assert args["roles"] == {"system": "analyst"}
        assert args["timezone"] == "Europe/Berlin"
        assert args["source"] == mod.QUERY_SOURCE
        assert "roles" not in _client()._connect_args()

    def test_identity_and_role_both_separate_pooled_engines(self, monkeypatch):
        """Pool keys are (uri, connect_args): two users, or one user under two
        roles, must never share an engine."""
        from app.data_sources.engine_pool import _key
        a, b = _client(user="alice"), _client(user="bob")
        assert _key(a.trino_uri, a._connect_args(), None) != _key(b.trino_uri, b._connect_args(), None)
        r1, r2 = _client(role="r1"), _client(role="r2")
        assert r1.trino_uri == r2.trino_uri
        assert _key(r1.trino_uri, r1._connect_args(), None) != _key(r2.trino_uri, r2._connect_args(), None)

    def test_connect_passes_uri_and_args_to_the_pool(self, monkeypatch):
        capture = []
        _install_engine(monkeypatch, _FakeSAConn(lambda sql, p: [[1]]), capture)
        c = _client(role="analyst")
        assert c.test_connection()["success"] is True
        (uri, args), = capture
        # The pool gets the URL object (no field is re-parsed from a string);
        # its rendered form is the pool identity.
        assert uri.render_as_string(hide_password=False) == c.trino_uri
        assert args == c._connect_args()

    def test_schema_list_parsing(self):
        c = _client(schema=" sf1, sf10 ,sf1 ")
        assert c._schemas == ["sf1", "sf10"]
        assert c.trino_uri.endswith("/tpch/sf1")
        assert _client(schema=None).trino_uri.endswith("/tpch")

    def test_additional_catalogs_exclude_the_primary(self):
        c = _client(additional_catalogs="tpcds, tpch, hive")
        assert c.catalogs == ["tpch", "tpcds", "hive"]


# ---------- execute_query + cancellation ---------- #


class TestExecuteQuery:
    def test_rows_become_a_dataframe_and_the_cursor_is_parked_for_cancel(self, monkeypatch):
        cur = _FakeCursor([[1, "a"], [2, "b"]], [("n", None), ("s", None)])
        parked = []
        conn = _FakeSAConn(lambda sql, p: [], cursor=cur)
        orig_execute = cur.execute

        def execute(sql, params=None):
            parked.append(conn.info.get("bow_trino_cursor"))
            orig_execute(sql, params)

        cur.execute = execute
        _install_engine(monkeypatch, conn, [])
        df = _client().execute_query("SELECT 1 AS n, 'a' AS s")
        assert isinstance(df, pd.DataFrame)
        assert list(df.columns) == ["n", "s"] and len(df) == 2
        assert parked == [cur], "cursor must be reachable from the connection while the query runs"
        assert "bow_trino_cursor" not in conn.info, "and released afterwards"
        assert cur.closed

    def test_sql_is_sent_verbatim_without_bind_parsing(self, monkeypatch):
        cur = _FakeCursor([], [])
        conn = _FakeSAConn(lambda sql, p: [], cursor=cur)
        _install_engine(monkeypatch, conn, [])
        sql = "SELECT * FROM t WHERE ts > timestamp '2024-01-01 12:30:00' AND x::varchar = 'a:b'"
        _client().execute_query(sql)
        assert cur.executed == [sql]

    def test_driver_errors_surface_as_runtime_error(self, monkeypatch):
        cur = _FakeCursor([], [])
        cur.execute = lambda *a, **k: (_ for _ in ()).throw(Exception("TABLE_NOT_FOUND"))
        _install_engine(monkeypatch, _FakeSAConn(lambda s, p: [], cursor=cur), [])
        with pytest.raises(RuntimeError, match="TABLE_NOT_FOUND"):
            _client().execute_query("SELECT 1")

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
    def test_tables_are_named_for_the_agent_and_carry_comments_and_view_flags(self, monkeypatch):
        _Cluster(CATALOGS).install(monkeypatch)
        tables = {t.name: t for t in _client(schema=None, additional_catalogs="hive").get_tables()}
        # primary catalog -> schema.table; other catalogs -> catalog.schema.table
        assert set(tables) == {"sf1.orders", "sf1.v_open", "sf10.orders", "hive.sales.fact"}
        assert tables["sf1.orders"].description == "All orders"
        assert [c.description for c in tables["sf1.orders"].columns] == [None, "O/F/P"]
        assert tables["sf1.v_open"].metadata_json["type"] == "VIEW"
        assert tables["hive.sales.fact"].metadata_json == {"catalog": "hive", "schema": "sales", "type": "BASE TABLE"}
        assert [c.dtype for c in tables["hive.sales.fact"].columns] == ["decimal(10,2)"]

    def test_a_table_comment_is_stored_where_the_catalog_keeps_descriptions(self, monkeypatch):
        """The stored catalog row reads a table's description from its
        metadata; a comment that only rides on `Table.description` is lost."""
        _Cluster(CATALOGS).install(monkeypatch)
        tables = {t.name: t for t in _client(schema=None).get_tables()}
        assert tables["sf1.orders"].metadata_json["description"] == "All orders"
        assert "description" not in tables["sf1.v_open"].metadata_json

    def test_only_the_configured_schemas_are_read(self, monkeypatch):
        """A schema list bounds the work on the cluster, not just the result:
        no statement is sent for a schema outside it."""
        cluster = _Cluster(CATALOGS).install(monkeypatch)
        # Matched as Trino matches identifiers: case-insensitively.
        names = {t.name for t in _client(schema="SF1").get_tables()}
        assert names == {"sf1.orders", "sf1.v_open"}
        assert set(cluster.read()) == {"tpch.sf1"}

    def test_a_configured_schema_that_does_not_exist_is_reported(self, monkeypatch):
        _Cluster(CATALOGS).install(monkeypatch)
        client = _client(schema="sf1, typo")
        assert {t.name for t in client.get_tables()} == {"sf1.orders", "sf1.v_open"}
        assert client.index_stats()["unreadable_datasets"] == [{"name": "typo", "reason": NOT_FOUND_REASON}]
        # Nothing was indexed for it before either: there is nothing to keep.
        assert client.unindexed_table_prefixes() == []

    def test_system_schema_is_never_indexed(self, monkeypatch):
        cluster = _Cluster(CATALOGS).install(monkeypatch)
        tables = _client(schema=None).get_tables()
        assert not any(".information_schema" in s for s in cluster.read())
        assert not any(t.name.startswith("information_schema.") for t in tables)

    def test_names_are_sent_as_quoted_identifiers_and_escaped_literals(self, monkeypatch):
        """Catalog and schema names are data from the cluster or the form;
        neither may end a quote early."""
        odd = "it's \"odd\""
        cats = {"my-lake": {(odd, "t"): _table(), ("plain", "t"): _table()}}
        cluster = _Cluster(cats).install(monkeypatch)
        tables = _client(catalog="my-lake", schema=None).get_tables()
        assert sorted(t.name for t in tables) == [f"{odd}.t", "plain.t"]
        # The cluster parsed back exactly the names it has.
        assert set(cluster.read("columns")) == {f"my-lake.{odd}", "my-lake.plain"}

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

    def test_an_empty_schema_is_not_a_failure(self, monkeypatch):
        cluster = _Cluster(CATALOGS, empty_schemas={"staging"}).install(monkeypatch)
        client = _client(schema=None)
        assert len(client.get_tables()) == 3
        assert "tpch.staging" in cluster.read("columns")
        assert client.index_stats() == {} and client.unindexed_table_prefixes() == []

    def test_description_tells_the_agent_the_naming_convention(self):
        d = _client(additional_catalogs="hive").description
        assert "schema.table" in d and "catalog.schema.table" in d
        assert "tpch" in d and "hive" in d
        assert "double quotes" in d


class TestDiscoveryDurability:
    """What happens when part of the cluster cannot be read."""

    def test_a_failure_that_passes_is_retried_and_nothing_is_lost(self, monkeypatch):
        seen = []

        def once(kind, catalog, schema):
            if kind == "columns" and schema == "s3" and not seen:
                seen.append(1)
                raise trino_exc.HttpError("error 401")

        _Cluster(_lake(), fail=once).install(monkeypatch)
        notes = []
        client = _client(catalog="lake", schema=None)
        tables = client.get_tables(event_sink=lambda level, message: notes.append((level, message)))
        assert len(tables) == 24
        assert client.unindexed_table_prefixes() == [] and client.index_stats() == {}
        retry = [m for level, m in notes if level == "warning" and "lake.s3" in m]
        assert retry and "401" in retry[0]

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

    def test_a_skipped_schema_in_another_catalog_is_named_with_its_catalog(self, monkeypatch):
        def broken(kind, catalog, schema):
            if catalog == "hive" and schema == "sales" and kind == "columns":
                raise _source_error()

        _Cluster(CATALOGS, fail=broken).install(monkeypatch)
        client = _client(schema=None, additional_catalogs="hive")
        assert len(client.get_tables()) == 3
        # Matches how its tables are named (catalog.schema.table).
        assert client.unindexed_table_prefixes() == ["hive.sales"]
        assert client.unindexed_table_prefix_separator == "."

    def test_a_refused_statement_is_not_sent_again(self, monkeypatch):
        """Access denied will be denied again; retrying only adds load."""
        def denied(kind, catalog, schema):
            if schema == "s2" and kind == "columns":
                raise _user_error("PERMISSION_DENIED", "Access Denied: Cannot select from columns")

        cluster = _Cluster(_lake(), fail=denied).install(monkeypatch)
        client = _client(catalog="lake", schema=None)
        assert len(client.get_tables()) == 21
        assert cluster.read("columns").count("lake.s2") == 1
        (entry,) = client.index_stats()["unreadable_datasets"]
        assert entry["attempts"] == 1 and "Access Denied" in entry["reason"]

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

    def test_a_skipped_schema_is_not_staged(self, monkeypatch):
        """Staging it would make the next attempt treat it as read."""
        def broken(kind, catalog, schema):
            if schema == "s1" and kind == "columns":
                raise _source_error()

        _Cluster(_lake(schemas=3), fail=broken).install(monkeypatch)
        sink = _Sink()
        _client(catalog="lake", schema=None).get_tables(unit_sink=sink)
        assert len(sink.put_keys) == 2 and not any(k.endswith(".s1") for k in sink.put_keys)


class TestDiscoveryRun:
    def test_progress_counts_schemas_and_ends_complete(self, monkeypatch):
        _Cluster(_lake(schemas=5)).install(monkeypatch)
        reports = []
        _client(catalog="lake", schema=None).get_schemas(
            progress_callback=lambda phase, item, done, total: reports.append((phase, done, total)))
        schema_reports = [(done, total) for phase, done, total in reports if phase == "schemas"]
        assert schema_reports[-1] == (5, 5)
        assert all(total == 5 for _done, total in schema_reports)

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

    def test_catalog_reads_are_tagged_and_time_limited_apart_from_agent_queries(self, monkeypatch):
        cluster = _Cluster(CATALOGS).install(monkeypatch)
        client = _client(schema=None)
        client.get_tables()
        args, pool = cluster.connect_args[-1]
        assert args["client_tags"] == [mod.DISCOVERY_CLIENT_TAG]
        assert args["session_properties"]["query_max_execution_time"]
        # Its own pooled engine: the limit must not ride on agent queries.
        assert "discovery" in pool["key_extra"]
        assert "session_properties" not in client._connect_args()
        assert "client_tags" not in client._connect_args()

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
    def test_trino_and_starburst_share_the_client_with_different_defaults(self):
        from app.schemas.data_source_registry import get_entry, resolve_client_class

        assert resolve_client_class("trino") is TrinoClient
        assert resolve_client_class("starburst") is TrinoClient
        trino = get_entry("trino").config_schema.model_json_schema()["properties"]
        sb = get_entry("starburst").config_schema.model_json_schema()["properties"]
        assert (trino["port"]["default"], trino["protocol"]["default"]) == (8080, "http")
        assert (sb["port"]["default"], sb["protocol"]["default"]) == (443, "https")
        for props in (trino, sb):
            assert {"catalog", "schema", "additional_catalogs", "role", "verify_ssl", "ca_certificate", "timezone"} <= set(props)
        for t in ("trino", "starburst"):
            assert {"userpass", "token"} <= set(get_entry(t).credentials_auth.by_auth)
        assert get_entry("starburst").setup_guide

    def test_presto_entry_is_the_same_client_family(self):
        from app.data_sources.clients.presto_client import PrestoClient

        p = PrestoClient(host="h", port=8080, catalog="c", schema="s", user="u", password="pw")
        assert isinstance(p, TrinoClient)
        assert p.presto_uri == p.trino_uri
        assert "pw" not in p.presto_uri  # plain HTTP default: no credentials on the wire
