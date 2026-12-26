"""Unit tests for SparkConnectClient.

Covers:
- sc:// remote URL construction (no-auth / token / ssl combinations)
- comma-separated database parsing
- execute_query -> toPandas() routing
- get_tables() mapping from the Spark catalog API
- test_connection() success/failure
- connect() prefers create() and always stops the session

pyspark is mocked, so these run without a real Spark cluster or the pyspark
dependency installed.
"""
from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import pandas as pd
import pytest

from app.data_sources.clients.spark_connect_client import (
    SparkConnectClient,
    SparkQueryGuardError,
    _clean_str,
)


# Representative EXPLAIN COST fragments (shapes emitted by Spark 3.5).
PLAN_UNFILTERED = (
    "== Optimized Logical Plan ==\n"
    "Aggregate ..., Statistics(sizeInBytes=12.0 GiB)\n"
    "+- Relation default.sales[id#1,amount#2,dt#3] parquet\n"
    "== Physical Plan ==\n"
    "FileScan parquet default.sales[id#1,amount#2,dt#3] "
    "Batched: true, PartitionFilters: [], PushedFilters: [], ..."
)
PLAN_BIG = "Relation x, Statistics(sizeInBytes=3.0 TiB, rowCount=9.0E9)"


# ---------- fake pyspark plumbing ---------- #


def _column(name, dtype="string", description=None, is_partition=False):
    c = MagicMock()
    c.name = name
    c.dataType = dtype
    c.description = description
    c.isPartition = is_partition  # set explicitly; MagicMock would auto-make it truthy
    return c


def _named(name, description=None):
    o = MagicMock()
    o.name = name
    o.description = description
    return o


def _make_fake_spark(tables=None, columns=None, databases=("default",)):
    """Build a fake SparkSession whose builder.remote(...).create() returns it."""
    spark = MagicMock()

    # SQL execution
    sql_result = MagicMock()
    sql_result.toPandas.return_value = pd.DataFrame({"x": [1]})
    sql_result.collect.return_value = [MagicMock()]
    spark.sql.return_value = sql_result

    # Catalog
    spark.catalog.listDatabases.return_value = [_named(d) for d in databases]
    spark.catalog.listTables.return_value = [_named(t) for t in (tables or [])]
    spark.catalog.listColumns.return_value = list(columns or [])
    spark.catalog.currentDatabase.return_value = databases[0]

    return spark, sql_result


def _install_fake_pyspark(monkeypatch, spark):
    """Inject a fake `pyspark.sql` module whose SparkSession.builder yields `spark`."""
    builder = MagicMock()
    builder.remote.return_value = builder
    builder.create.return_value = spark
    builder.getOrCreate.return_value = spark

    SparkSession = MagicMock()
    SparkSession.builder = builder

    pyspark = types.ModuleType("pyspark")
    pyspark_sql = types.ModuleType("pyspark.sql")
    pyspark_sql.SparkSession = SparkSession
    pyspark.sql = pyspark_sql
    monkeypatch.setitem(sys.modules, "pyspark", pyspark)
    monkeypatch.setitem(sys.modules, "pyspark.sql", pyspark_sql)
    return builder, SparkSession


# ---------- URL construction ---------- #


class TestRemoteUrl:


    def test_ssl_and_token(self):
        c = SparkConnectClient(host="h", token="a/b c", use_ssl=True)
        # ssl first, token url-encoded
        assert c.remote_url == "sc://h:15002/;use_ssl=true;token=a%2Fb%20c"


class TestDatabaseParsing:
    def test_comma_separated_dedup_and_order(self):
        c = SparkConnectClient(host="h", database=" a , b ,a, c ")
        assert c._databases == ["a", "b", "c"]

    def test_empty(self):
        c = SparkConnectClient(host="h")
        assert c._databases == []


# ---------- query / schema / connection ---------- #


class TestQueryAndSchema:
    def test_execute_query_returns_dataframe(self, monkeypatch):
        spark, sql_result = _make_fake_spark()
        _install_fake_pyspark(monkeypatch, spark)
        c = SparkConnectClient(host="h")
        df = c.execute_query("SELECT 1 AS x")
        spark.sql.assert_called_once_with("SELECT 1 AS x")
        sql_result.toPandas.assert_called_once()
        assert isinstance(df, pd.DataFrame) and list(df["x"]) == [1]
        spark.stop.assert_called_once()  # session always stopped

    def test_connect_prefers_create(self, monkeypatch):
        spark, _ = _make_fake_spark()
        builder, _ = _install_fake_pyspark(monkeypatch, spark)
        c = SparkConnectClient(host="h", catalog="main")
        with c.connect() as s:
            assert s is spark
        builder.remote.assert_called_once_with("sc://h:15002/")
        builder.create.assert_called_once()
        builder.getOrCreate.assert_not_called()
        spark.catalog.setCurrentCatalog.assert_called_once_with("main")


    def test_get_tables_profiles_partitions(self, monkeypatch):
        cols = [_column("amount", "double"), _column("dt", "string", is_partition=True)]
        spark, _ = _make_fake_spark(tables=["sales"], columns=cols, databases=("default",))
        part_rows = [("dt=2026-06-01",), ("dt=2026-06-03",), ("dt=2026-06-02",)]
        show_df = MagicMock()
        show_df.limit.return_value.collect.return_value = part_rows
        spark.sql.side_effect = lambda q: (
            show_df if str(q).upper().startswith("SHOW PARTITIONS") else MagicMock()
        )
        _install_fake_pyspark(monkeypatch, spark)
        c = SparkConnectClient(host="h", database="default", profile_partitions=True)
        dt = {col.name: col for col in c.get_tables()[0].columns}["dt"]
        pv = dt.metadata["partition_values"]
        assert pv["min"] == "2026-06-01" and pv["max"] == "2026-06-03"
        assert pv["count"] == 3
        assert pv["sample"] == ["2026-06-01", "2026-06-02", "2026-06-03"]
        assert "partition values" in (dt.description or "")


    def test_test_connection_success(self, monkeypatch):
        spark, _ = _make_fake_spark()
        _install_fake_pyspark(monkeypatch, spark)
        c = SparkConnectClient(host="h")
        res = c.test_connection()
        assert res["success"] is True

    def test_test_connection_failure(self, monkeypatch):
        spark, _ = _make_fake_spark()
        spark.sql.side_effect = RuntimeError("boom")
        _install_fake_pyspark(monkeypatch, spark)
        c = SparkConnectClient(host="h")
        res = c.test_connection()
        assert res["success"] is False and "boom" in res["message"]

    def test_get_schema_not_implemented(self):
        c = SparkConnectClient(host="h")
        with pytest.raises(NotImplementedError):
            c.get_schema("t")


# ---------- EXPLAIN gate: pure parsers ---------- #


class TestCleanStr:
    def test_clean_str_variants(self):
        assert _clean_str(None) is None
        assert _clean_str(float("nan")) is None
        assert _clean_str("nan") is None
        assert _clean_str("") is None
        assert _clean_str("   ") is None
        assert _clean_str("  hello ") == "hello"


class TestFormatterPartitionTag:
    def test_partition_tag_rendered(self):
        from app.ai.prompt_formatters import Table, TableColumn, TableFormatter
        t = Table(
            name="sales",
            columns=[
                TableColumn(name="id", dtype="int"),
                TableColumn(name="dt", dtype="string",
                            metadata={"is_partition": True, "partition_index": 0}),
            ],
            pks=[], fks=[],
        )
        out = TableFormatter([t]).table_str
        assert "dt string [partition]" in out
        # non-partition column is not tagged
        id_line = next(ln for ln in out.splitlines() if ln.strip().startswith("id "))
        assert "[partition]" not in id_line


# ---------- EXPLAIN gate: end-to-end via execute_query ---------- #


def _install_plan_aware_spark(monkeypatch, plan_text):
    """Fake spark whose sql('EXPLAIN COST ...') returns plan_text, else data."""
    spark = MagicMock()

    def _sql(q):
        res = MagicMock()
        if q.strip().upper().startswith("EXPLAIN"):
            res.collect.return_value = [(plan_text,)]
        else:
            res.toPandas.return_value = pd.DataFrame({"x": [1]})
            res.collect.return_value = [MagicMock()]
        return res

    spark.sql.side_effect = _sql
    _install_fake_pyspark(monkeypatch, spark)
    return spark


class TestExplainGate:
    def test_partition_filter_required_rejects(self, monkeypatch):
        _install_plan_aware_spark(monkeypatch, PLAN_UNFILTERED)
        c = SparkConnectClient(host="h", require_partition_filter=True)
        with pytest.raises(SparkQueryGuardError, match="partition"):
            c.execute_query("SELECT * FROM sales")


    def test_max_scan_bytes_rejects_over_limit(self, monkeypatch):
        _install_plan_aware_spark(monkeypatch, PLAN_BIG)
        c = SparkConnectClient(host="h", max_scan_bytes=1024 ** 3)  # 1 GiB cap
        with pytest.raises(SparkQueryGuardError, match="scan size"):
            c.execute_query("SELECT * FROM x")


    def test_explain_error_fails_open(self, monkeypatch):
        spark = MagicMock()

        def _sql(q):
            if q.strip().upper().startswith("EXPLAIN"):
                raise RuntimeError("cannot explain")
            res = MagicMock()
            res.toPandas.return_value = pd.DataFrame({"x": [1]})
            return res

        spark.sql.side_effect = _sql
        _install_fake_pyspark(monkeypatch, spark)
        c = SparkConnectClient(host="h", require_partition_filter=True)
        # explain blew up -> query still runs
        assert list(c.execute_query("SELECT * FROM sales")["x"]) == [1]
