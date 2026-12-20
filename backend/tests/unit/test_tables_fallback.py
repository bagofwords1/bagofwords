"""Eight SQL clients share one ``get_tables`` (``_tables_fallback``): the
enriched catalog query first, the basic listing when it fails, and a cancelled
indexing run is never swallowed. Each client used to carry its own copy."""
import importlib

import pytest

from app.data_sources.clients._tables_fallback import get_tables_with_fallback
from app.data_sources.clients.progress import IndexingCancelled

CLIENTS = [
    ("oracledb_client", "OracledbClient"),
    ("databricks_sql_client", "DatabricksSqlClient"),
    ("ms_fabric_client", "MsFabricClient"),
    ("aws_redshift_client", "AwsRedshiftClient"),
    ("clickhouse_client", "ClickhouseClient"),
    ("mysql_client", "MysqlClient"),
    ("sap_hana_client", "SapHanaClient"),
    ("bigquery_client", "BigqueryClient"),
]


class _Catalog:
    """Stands in for a client: only the two catalog readers exist."""

    get_tables = get_tables_with_fallback

    def __init__(self, enriched):
        self._enriched = enriched

    def _get_tables_enriched(self):
        return self._enriched()

    def _get_tables_basic(self):
        return ["basic"]


def _raise(exc):
    def reader():
        raise exc
    return reader


@pytest.mark.parametrize("module, cls", CLIENTS)
def test_the_client_uses_the_shared_get_tables(module, cls):
    client_cls = getattr(importlib.import_module(f"app.data_sources.clients.{module}"), cls)
    assert client_cls.get_tables is get_tables_with_fallback
    assert callable(client_cls._get_tables_enriched) and callable(client_cls._get_tables_basic)
    assert "get_tables" not in getattr(client_cls, "__abstractmethods__", ())


def test_the_enriched_listing_is_returned_when_it_works():
    assert _Catalog(lambda: ["enriched"]).get_tables() == ["enriched"]


@pytest.mark.parametrize("exc", [RuntimeError("catalog view missing"), PermissionError("denied"), ValueError("bad row")])
def test_any_failure_of_the_enriched_listing_falls_back_to_the_basic_one(exc):
    assert _Catalog(_raise(exc)).get_tables() == ["basic"]


def test_a_cancelled_indexing_run_is_not_turned_into_a_fallback():
    with pytest.raises(IndexingCancelled):
        _Catalog(_raise(IndexingCancelled())).get_tables()
