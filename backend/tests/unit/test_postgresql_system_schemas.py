"""System catalog schemas are crawled only when a connection opts in."""
import asyncio

import pytest

from app.data_sources.clients.postgresql_client import PostgresqlClient
from app.schemas.data_sources.configs import PostgreSQLConfig
from tests.unit import _sql_catalog_fake as fake

SYSTEM = ("pg_catalog", "information_schema")
CATALOG = {
    "public": {"orders": [("id", "integer")]},
    "sales": {"invoices": [("id", "integer")]},
    "pg_catalog": {"pg_class": [("oid", "oid")]},
    "information_schema": {"tables": [("table_name", "name")]},
}


@pytest.fixture(params=["schema", "catalog"])
def discovery_mode(request, monkeypatch):
    """Both the per-schema read (default) and the whole-catalog read."""
    monkeypatch.setenv("BOW_SQL_DISCOVERY_MODE", request.param)
    monkeypatch.setenv("BOW_SQL_DISCOVERY_BACKOFF_S", "0")
    return request.param


def _crawled_schemas(monkeypatch, client):
    catalog = fake.FakeCatalog(CATALOG)
    monkeypatch.setattr(client, "connect", catalog.connect)
    return {t.name.split(".", 1)[0] for t in asyncio.run(client.aget_schemas())}


def test_system_schemas_are_hidden_by_default(monkeypatch, discovery_mode):
    client = PostgresqlClient("localhost", 5432, "demo", "demo")
    crawled = _crawled_schemas(monkeypatch, client)
    assert crawled, "the crawl must return the user schemas"
    assert not crawled & set(SYSTEM)


@pytest.mark.parametrize("schema", [None, "pg_catalog", "public, pg_catalog"])
def test_opt_in_stops_filtering_system_schemas(monkeypatch, discovery_mode, schema):
    client = PostgresqlClient(
        "localhost", 5432, "demo", "demo", schema=schema, include_system_schemas=True
    )
    crawled = _crawled_schemas(monkeypatch, client)
    if schema:
        # Narrowing to explicit schemas still works alongside the opt-in.
        assert crawled == {s.strip() for s in schema.split(",")}
    else:
        assert crawled == set(CATALOG)


def test_config_exposes_opt_in_off_by_default():
    cfg = PostgreSQLConfig(host="h", database="d")
    assert cfg.include_system_schemas is False
    assert PostgreSQLConfig(host="h", database="d", include_system_schemas=True).include_system_schemas is True
    # The schema-driven connection form renders it as a toggle.
    field = PostgreSQLConfig.model_json_schema()["properties"]["include_system_schemas"]
    assert field["type"] == "boolean" and field["ui:type"] == "boolean"


def test_client_accepts_config_fields_as_kwargs():
    cfg = PostgreSQLConfig(host="h", database="d", include_system_schemas=True)
    client = PostgresqlClient(user="u", **cfg.model_dump())
    assert client.include_system_schemas is True
