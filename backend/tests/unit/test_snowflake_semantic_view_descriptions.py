"""What a semantic view's owner wrote about it reaches the agent.

`DESC SEMANTIC VIEW` returns, beside the structural rows, the owner's own
descriptive metadata. Contract, end to end (discovery -> stored catalog row ->
schema prompt):

  * the view-level COMMENT is the table's description
  * a dimension/fact/metric COMMENT is that column's description
  * SYNONYMS on a column are listed with the column
  * the `verified_queries` in an EXTENSION row (e.g. CA) are shown as
    question -> SQL pairs on the view

The catalog refresh stores columns and `metadata_json` only, so each value is
checked after that round trip, not just on the discovered object.

Snowflake is faked at the driver boundary (tests/fixtures/fake_snowflake_catalog.py).
"""

import json

import pytest

from app.ai.context.sections.tables_schema_section import (
    _column_xml,
    _render_semantic_model_xml,
)
from app.ai.prompt_formatters import TableFormatter
from app.data_sources.clients.snowflake_client import SnowflakeClient
from app.models.connection_table import ConnectionTable
from app.schemas.datasource_table_schema import normalize_indexed_columns
from tests.fixtures.fake_snowflake_catalog import FakeSnowflakeAccount

VERIFIED = [
    {"name": "units_by_ward", "question": "How many units were dispensed per ward?",
     "sql": "SELECT ward, AGG(units_dispensed) FROM SV_PHARMACY GROUP BY ward",
     "verified_by": "owner", "verified_at": 1760000000},
    {"name": "top_products", "question": "Which products are dispensed most?",
     "sql": "SELECT product_name, AGG(units_dispensed) FROM SV_PHARMACY GROUP BY 1 ORDER BY 2 DESC"},
    {"name": "no_sql_entry", "question": "An entry without SQL is not a usable example"},
]

DESC_ROWS = [
    (None, None, None, "COMMENT", "Dispensing activity by ward and product"),
    ("TABLE", "DISPENSE", None, "BASE_TABLE_NAME", "FACT_DISPENSE"),
    ("DIMENSION", "PRODUCT_NAME", "DISPENSE", "DATA_TYPE", "VARCHAR"),
    ("DIMENSION", "PRODUCT_NAME", "DISPENSE", "COMMENT", "Generic product name"),
    ("DIMENSION", "PRODUCT_NAME", "DISPENSE", "SYNONYMS", '["drug","medication"]'),
    ("DIMENSION", "WARD", "DISPENSE", "DATA_TYPE", "VARCHAR"),
    ("METRIC", "UNITS_DISPENSED", "DISPENSE", "DATA_TYPE", "NUMBER"),
    ("METRIC", "UNITS_DISPENSED", "DISPENSE", "COMMENT", "Total units handed out"),
    ("METRIC", "UNITS_DISPENSED", "DISPENSE", "SYNONYMS", '["quantity","volume","doses"]'),
    ("EXTENSION", "CA", None, "VALUE", json.dumps({"tables": [], "verified_queries": VERIFIED})),
]


@pytest.fixture
def stored_view(monkeypatch):
    """The semantic view as the agent's schema context gets it: discovered,
    then stored the way the catalog refresh stores it, then read back."""
    FakeSnowflakeAccount(
        {"CLINIC": {"SEMANTIC": {}}},
        semantic_views={"CLINIC": {"SEMANTIC": {"SV_PHARMACY": DESC_ROWS}}},
    ).install(monkeypatch)
    client = SnowflakeClient("acct", "WH", "CLINIC", user="svc", password="pw")
    [view] = [t for t in client.get_schemas() if t.name == "SEMANTIC.SV_PHARMACY"]
    row = ConnectionTable(
        name=view.name,
        columns=normalize_indexed_columns(view.columns),
        pks=normalize_indexed_columns(view.pks or []),
        fks=[],
        metadata_json=view.metadata_json,
    )
    return row.to_prompt_table()


def _col(table, name):
    return next(c for c in table.columns if c.name == name)


def test_view_comment_survives_storage(stored_view):
    assert stored_view.description == "Dispensing activity by ward and product"


def test_column_comments_reach_the_prompt(stored_view):
    assert 'description="Generic product name"' in _column_xml(_col(stored_view, "PRODUCT_NAME"))
    assert 'description="Total units handed out"' in _column_xml(_col(stored_view, "UNITS_DISPENSED"))


def test_synonyms_reach_the_xml_prompt(stored_view):
    out = _column_xml(_col(stored_view, "UNITS_DISPENSED"))
    assert 'synonyms="quantity, volume, doses"' in out
    # A column without synonyms carries no empty attribute.
    assert "synonyms=" not in _column_xml(_col(stored_view, "WARD"))


def test_synonyms_reach_the_text_prompt(stored_view):
    out = TableFormatter([stored_view]).table_str
    assert "drug, medication" in out


def test_verified_queries_reach_the_prompt(stored_view):
    out = _render_semantic_model_xml(stored_view)

    assert out.count("<verified_query") == 2  # the entry without SQL is dropped
    assert 'question="How many units were dispensed per ward?"' in out
    assert "AGG(units_dispensed) FROM SV_PHARMACY GROUP BY ward" in out


def test_view_without_descriptive_rows_still_indexes(monkeypatch):
    """Structural rows alone: no description, no synonyms, no verified queries."""
    structural = [r for r in DESC_ROWS if r[3] not in ("COMMENT", "SYNONYMS") and r[0] != "EXTENSION"]
    FakeSnowflakeAccount(
        {"CLINIC": {"SEMANTIC": {}}},
        semantic_views={"CLINIC": {"SEMANTIC": {"SV_PHARMACY": structural}}},
    ).install(monkeypatch)
    client = SnowflakeClient("acct", "WH", "CLINIC", user="svc", password="pw")
    [view] = [t for t in client.get_schemas() if t.name == "SEMANTIC.SV_PHARMACY"]

    assert {c.name for c in view.columns} == {"PRODUCT_NAME", "WARD", "UNITS_DISPENSED"}
    assert "description" not in view.metadata_json
    assert "verified_queries" not in view.metadata_json.get("semantic_model", {})
    assert all("synonyms" not in (c.metadata or {}) for c in view.columns)


@pytest.mark.parametrize("raw", ["not json", "[]", json.dumps({"verified_queries": "nope"}), ""])
def test_malformed_extension_is_ignored(raw):
    assert SnowflakeClient._verified_queries(raw) == []


def test_failed_describe_does_not_inherit_previous_view(monkeypatch):
    """A view whose DESC fails is indexed bare, never with another view's model."""
    account = FakeSnowflakeAccount(
        {"CLINIC": {"SEMANTIC": {}}},
        semantic_views={"CLINIC": {"SEMANTIC": {"SV_A": DESC_ROWS, "SV_B": DESC_ROWS}}},
    )
    original = account.answer  # SV_B stays listed, but its DESC fails

    def answer(sql, params):
        if "SV_B" in sql and sql.lstrip().upper().startswith("DESC"):
            raise RuntimeError("not authorized")
        return original(sql, params)

    account.answer = answer
    account.install(monkeypatch)
    client = SnowflakeClient("acct", "WH", "CLINIC", user="svc", password="pw")
    by_name = {t.name: t for t in client.get_schemas()}

    assert by_name["SEMANTIC.SV_A"].metadata_json.get("semantic_model")
    assert not by_name["SEMANTIC.SV_B"].metadata_json.get("semantic_model")
    assert not by_name["SEMANTIC.SV_B"].description
