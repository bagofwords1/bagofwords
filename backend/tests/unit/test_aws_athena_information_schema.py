"""Athena's information_schema is indexed and queryable only when a connection opts in.

Glue does not list information_schema, so an opted-in connection adds its views
to the catalog itself; without the opt-in nothing changes in any mode, and a
unified (tenant) connection can never have it.
"""

import pytest
from pydantic import ValidationError

from app.ai.code_execution.table_scope import (
    TABLE_SCOPE_ATTR, TableScope, TableScopeViolation, enforce_table_scope,
)
from app.data_sources.clients.aws_athena_client import AwsAthenaClient
from app.schemas.data_sources.configs import AWSAthenaConfig
from tests.unit.test_aws_athena_client import TENANTS, FakeGlue, make_client, names, wrangler  # noqa: F401

VIEWS = ["information_schema.columns", "information_schema.schemata", "information_schema.tables"]
BASE = {"region": "eu-west-1"}


def _system(tables):
    return [n for n in names(tables) if n.startswith("information_schema.")]


@pytest.mark.parametrize("database", ["acme_db", "*_db, !billing_db"])
def test_views_are_not_indexed_by_default(wrangler, database):
    client = make_client(database, FakeGlue(TENANTS))
    tables = client.get_tables()
    assert tables and _system(tables) == []
    assert "information_schema" not in client.description


@pytest.mark.parametrize("database", ["acme_db", "*_db, !billing_db"])
def test_opt_in_indexes_the_views_next_to_the_glue_tables(wrangler, database):
    plain = names(make_client(database, FakeGlue(TENANTS)).get_tables())
    client = make_client(database, FakeGlue(TENANTS), include_information_schema=True)
    tables = client.get_tables()
    assert _system(tables) == VIEWS
    assert sorted(set(names(tables)) - set(VIEWS)) == plain
    columns = {t.name: [c.name for c in t.columns] for t in tables}
    assert columns["information_schema.columns"][:4] == [
        "table_catalog", "table_schema", "table_name", "column_name",
    ]
    assert "information_schema.columns" in client.description


@pytest.mark.parametrize("database", ["acme_db", "*_db, !billing_db"])
def test_count_agrees_with_the_crawl_when_opted_in(wrangler, database):
    client = make_client(database, FakeGlue(TENANTS), include_information_schema=True)
    assert client.count_tables() == len(client.get_tables())


def test_exclude_pattern_does_not_drop_the_views(wrangler):
    client = make_client(
        "acme_db", FakeGlue(TENANTS), include_information_schema=True, table_exclude_pattern="^tables$|^assets$",
    )
    assert names(client.get_tables()) == [*VIEWS, "users"]


def test_views_are_not_reported_as_an_attached_database(wrangler):
    client = make_client("*_db", FakeGlue(TENANTS), include_information_schema=True)
    client.attach_table_metadata([
        {"name": t.name, "metadata_json": t.metadata_json} for t in client.get_tables()
    ])
    assert "information_schema" not in client.description.split("You can call")[0]


SYSTEM_QUERIES = [
    "SELECT table_name FROM information_schema.tables WHERE table_schema = 'acme_db'",
    "SELECT * FROM awsdatacatalog.information_schema.columns WHERE table_schema = 'acme_db'",
    "SELECT a.id FROM acme_db.assets a JOIN information_schema.schemata s ON s.schema_name = 'acme_db'",
]


@pytest.mark.parametrize("sql", SYSTEM_QUERIES)
def test_multi_mode_refuses_information_schema_without_the_opt_in(wrangler, sql):
    client = make_client("*_db, !billing_db", FakeGlue(TENANTS))
    with pytest.raises(ValueError):
        client.execute_query(sql)
    assert wrangler.calls == []


@pytest.mark.parametrize("sql", SYSTEM_QUERIES)
def test_multi_mode_runs_information_schema_when_opted_in(wrangler, sql):
    make_client("*_db, !billing_db", FakeGlue(TENANTS), include_information_schema=True).execute_query(sql)
    assert len(wrangler.calls) == 1


@pytest.mark.parametrize("sql", [
    "SELECT * FROM billing_db.costs",
    "SELECT * FROM othercat.information_schema.tables",
    "SELECT * FROM tables",
])
def test_opt_in_does_not_open_other_databases_or_catalogs(wrangler, sql):
    client = make_client("*_db, !billing_db", FakeGlue(TENANTS), include_information_schema=True)
    with pytest.raises(ValueError):
        client.execute_query(sql)
    assert wrangler.calls == []


@pytest.mark.parametrize("database", ["acme_db", "acme_db, globex_db"])
def test_agent_scope_decides_whether_a_view_is_queryable(wrangler, database):
    """Indexing a view does not enable it: an admin still selects it per agent."""
    sql = "SELECT table_name FROM information_schema.tables WHERE table_schema = 'acme_db'"
    client = make_client(database, FakeGlue(TENANTS), include_information_schema=True)
    setattr(client, TABLE_SCOPE_ATTR, TableScope.from_names(
        active=["acme_db.assets", "assets"], inactive=["information_schema.tables"],
    ))
    with pytest.raises(TableScopeViolation):
        enforce_table_scope(client, sql)
    setattr(client, TABLE_SCOPE_ATTR, TableScope.from_names(
        active=["acme_db.assets", "assets", "information_schema.tables"], inactive=[],
    ))
    enforce_table_scope(client, sql)


def test_unified_connection_never_has_the_views(wrangler):
    client = make_client(
        "*_db, !billing_db", FakeGlue(TENANTS), unify_tables=True, include_information_schema=True,
    )
    assert client.include_information_schema is False
    assert _system(client.get_tables()) == []
    assert "information_schema" not in client.description


def test_config_is_off_by_default_and_renders_as_a_localized_toggle():
    assert AWSAthenaConfig(**BASE, database="x").include_information_schema is False
    assert AWSAthenaConfig(**BASE, database="a, b", include_information_schema=True).include_information_schema is True
    field = AWSAthenaConfig.model_json_schema()["properties"]["include_information_schema"]
    assert field["type"] == "boolean" and field["ui:type"] == "boolean"
    assert field["ui:titleKey"] == "data.athena.includeInformationSchemaTitle"
    assert field["ui:descriptionKey"] == "data.athena.includeInformationSchemaDescription"


def test_config_rejects_the_toggle_on_a_unified_connection():
    with pytest.raises(ValidationError, match="include_information_schema"):
        AWSAthenaConfig(**BASE, database="*_db", unify_tables=True, include_information_schema=True)


@pytest.mark.parametrize("stored", ["true", "on", 1])
def test_client_reads_the_stored_raw_config_value(wrangler, stored):
    """The stored config is the raw request body, not the validated model."""
    cfg = {**BASE, "database": "acme_db", "include_information_schema": stored}
    client = AwsAthenaClient(access_key="k", secret_key="s", **cfg)
    assert client.include_information_schema is True
