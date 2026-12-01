import sqlite3

import pytest

from app.data_sources.clients.sqlite_client import SqliteClient
from app.data_sources.fabric_company_rls import CompanyPolicy
from app.data_sources.fast.rls import Identity


def test_sqlite_readers_follow_live_grants_and_column_rules(tmp_path):
    path = tmp_path / "sales.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE sales(company TEXT COLLATE NOCASE, amount INTEGER);
            CREATE TABLE grants(employee TEXT COLLATE NOCASE, company TEXT COLLATE NOCASE);
            INSERT INTO sales VALUES ('aa', 10), ('AA', 20), (x'6161', 30);
            INSERT INTO grants VALUES ('one', 'aa'), ('two','AA');
        """)
    policy = CompanyPolicy.model_validate(dict(grants_table="grants", employee_column="employee",
        company_column="company", tables=[dict(table="sales", company_column="company",
        columns={"company": None, "amount": ["two"]})]))
    one, two = (SqliteClient(str(path)) for _ in range(2))
    one.validate_company_policy(policy)
    for reader, email in ((one, "one"), (two, "two")):
        reader.bind_company_reader(policy, email, Identity(user_id=email))
    assert one.execute_query("SELECT * FROM sales").values.tolist() == [["aa"]]
    assert two.execute_query("SELECT * FROM main.SALES").values.tolist() == [["AA", 20]]
    for sql in ('SELECT "amount" FROM sales', "SELECT * FROM grants"):
        with pytest.raises(ValueError):
            one.execute_query(sql)
    assert not one.sqlite_uri
    with pytest.raises(ValueError), one.connect():
        pass
    with pytest.raises(ValueError), one.extraction_connect():
        pass
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM grants WHERE employee='two'")
    assert two.execute_query("SELECT * FROM sales").empty
    assert not two.has_company_grant(policy.tables[0])
    assert one.has_company_grant(policy.tables[0])
    with sqlite3.connect(path) as db:
        db.executescript("ALTER TABLE sales RENAME TO old_sales; CREATE VIEW sales AS SELECT * FROM old_sales")
    with pytest.raises(ValueError):
        one.execute_query("SELECT * FROM sales")


def test_sqlite_requires_physical_tables_and_comparable_keys(tmp_path):
    path = tmp_path / "schema.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE sales(company INTEGER, amount INTEGER);
            CREATE TABLE floating(company REAL);
            CREATE VIEW summary AS SELECT company FROM sales;
            CREATE TABLE derived(company INTEGER, total INTEGER GENERATED ALWAYS AS (company+1));
        """)
    client = SqliteClient(str(path))
    for name in ("floating", "summary", "derived", "sqlite_schema"):
        policy = CompanyPolicy.model_validate({"tables": [
            {"table": name, "company_column": "company", "row_attribute": "custom.companies"}
        ]})
        with pytest.raises(ValueError):
            client.validate_company_policy(policy)


def test_catalog_reader_lists_tables_and_refuses_every_data_path(tmp_path):
    """The no-viewer reader used for tests and shared refreshes: catalog only."""
    path = tmp_path / "catalog.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("CREATE TABLE sales(company TEXT, amount INTEGER); INSERT INTO sales VALUES ('aa', 10);")
    policy = CompanyPolicy.model_validate({"tables": [
        {"table": "sales", "company_column": "company", "row_attribute": "custom.companies"}]})
    reader = SqliteClient(str(path))
    reader.bind_catalog_reader()
    assert reader.test_connection()["success"] is True
    assert [t.name for t in reader.get_schemas()] == ["sales"]
    with pytest.raises(ValueError):
        reader.execute_query("SELECT * FROM sales")
    with pytest.raises(ValueError):
        reader.execute_company_query("SELECT * FROM sales", policy, "one", Identity(user_id="one"))
    with pytest.raises(ValueError):
        reader.has_company_grant(policy.tables[0])
    with pytest.raises(ValueError), reader.extraction_connect():
        pass
    # A catalog reader never becomes a member reader, and vice versa.
    with pytest.raises(ValueError):
        reader.bind_company_reader(policy, "one", Identity(user_id="one"))
    member = SqliteClient(str(path))
    member.bind_company_reader(policy, "one", Identity(user_id="one"))
    with pytest.raises(ValueError):
        member.bind_catalog_reader()
