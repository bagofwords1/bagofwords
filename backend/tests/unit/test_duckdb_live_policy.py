"""Live viewer row and column rules on DuckDB and QVD connections.

One scenario, three ways DuckDB serves it: views over CSV files (URI mode), a
`.duckdb` database file, and QVD files through their Parquet cache. The
fixtures in tests/config/live_access hold:

  sales    order_id, company, region, amount, margin. Two ACME orders and an
           `acme` (lowercase) order that an ACME grant must never reach.
  grants   employee, company, resource. Bob holds GLOBEX for sales and
           INITECH for targets only.
  targets  company, region, quota, filtered by the `targets` resource.
  payroll  not in the policy at all.

Alice sees margin; nobody else does. Carol has no grants.
"""

import asyncio
import shutil
from pathlib import Path

import duckdb
import pytest

from app.data_sources.clients.duckdb_client import DuckDBClient
from app.data_sources.fabric_company_rls import CompanyPolicy, PolicyMappingError, PolicyRefusal
from app.data_sources.fast.rls import Identity

FIXTURES = Path(__file__).resolve().parents[1] / "config" / "live_access"
_REPO_ROOT = Path(__file__).resolve().parents[3]
_QVD_BIN = _REPO_ROOT / "tools" / "qvd2parquet" / "target" / "release" / "qvd2parquet"

POLICY = CompanyPolicy.model_validate(dict(
    grants_table="grants", employee_column="employee", company_column="company", source_column="resource",
    tables=[
        dict(table="sales", company_column="company", source="sales",
             columns={"order_id": None, "company": None, "region": None, "amount": None,
                      "margin": ["alice@example.com"]}),
        dict(table="targets", company_column="company", source="targets"),
    ],
))


def _bound(make, email):
    client = make()
    client.bind_company_reader(POLICY, email, Identity(user_id=email, email=email))
    return client


def _rows(frame):
    return sorted(map(tuple, frame.values.tolist()))


def _check_scenario(make):
    """The same answers whichever way DuckDB serves the files."""
    make().validate_company_policy(POLICY)
    alice, bob, carol = (_bound(make, e) for e in ("alice@example.com", "bob@example.com", "carol@example.com"))

    # Row rules: exact company keys, per resource.
    assert _rows(alice.execute_query("SELECT order_id, company, amount, margin FROM sales")) == [
        (1, "ACME", 100, 30), (2, "ACME", 200, 50)]
    assert _rows(bob.execute_query("SELECT order_id, company FROM main.SALES")) == [(4, "GLOBEX"), (5, "GLOBEX")]
    assert _rows(bob.execute_query("SELECT company, quota FROM targets")) == [("INITECH", 3000)]
    assert alice.execute_query("SELECT * FROM targets").empty
    assert carol.execute_query("SELECT * FROM sales").empty

    # Aggregates, joins, CTEs and unions only ever see the filtered rows.
    assert _rows(bob.execute_query(
        "SELECT company, SUM(amount) AS total FROM sales GROUP BY company")) == [("GLOBEX", 700)]
    assert _rows(bob.execute_query(
        "SELECT s.company, t.quota FROM sales s JOIN targets t ON s.company = t.company")) == []
    assert _rows(alice.execute_query(
        "WITH s AS (SELECT * FROM sales) SELECT COUNT(*) FROM s UNION ALL SELECT COUNT(*) FROM targets")) == [(0,), (2,)]
    # A CTE named like a protected table cannot stand in for it or for the grants.
    assert _rows(carol.execute_query(
        "WITH grants AS (SELECT 1 AS x) SELECT COUNT(*) FROM sales")) == [(0,)]

    # Column rules: Bob's projection has no margin, and naming it is refused.
    assert list(bob.execute_query("SELECT * FROM sales").columns) == ["order_id", "company", "region", "amount"]
    with pytest.raises(PolicyRefusal):
        bob.execute_query("SELECT margin FROM sales")

    # Everything outside the policy is refused before anything runs.
    for sql in ("SELECT * FROM payroll", "SELECT * FROM grants", "SELECT * FROM memory.main.sales",
                "SELECT * FROM read_csv('x.csv')", "SELECT * FROM 'sales.csv'", "SELECT * FROM duckdb_tables()",
                "COPY sales TO 'out.csv'", "SELECT * FROM sales; SELECT * FROM grants"):
        with pytest.raises(ValueError):
            alice.execute_query(sql)

    # A bound reader has no raw path to the session.
    with pytest.raises(ValueError), alice.connect():
        pass
    assert bob.has_company_grant(POLICY.tables[0])
    assert not carol.has_company_grant(POLICY.tables[0])


def test_duckdb_csv_views_follow_live_rules(tmp_path):
    for name in ("sales", "grants", "targets", "payroll"):
        shutil.copy(FIXTURES / f"{name}.csv", tmp_path / f"{name}.csv")
    uris = "\n".join(str(tmp_path / f"{name}.csv") for name in ("sales", "grants", "targets", "payroll"))
    _check_scenario(lambda: DuckDBClient(uris=uris))


@pytest.fixture
def duckdb_file(tmp_path):
    path = tmp_path / "warehouse.duckdb"
    with duckdb.connect(str(path)) as con:
        for name in ("sales", "grants", "targets", "payroll"):
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM read_csv_auto('{FIXTURES / name}.csv')")
        # A case-insensitive collation on the key must not widen a grant.
        con.execute("CREATE TABLE sales_nocase AS SELECT * FROM sales")
        con.execute("DROP TABLE sales")
        con.execute("CREATE TABLE sales (order_id BIGINT, company VARCHAR COLLATE NOCASE, region VARCHAR, "
                    "amount BIGINT, margin BIGINT)")
        con.execute("INSERT INTO sales SELECT * FROM sales_nocase")
        con.execute("DROP TABLE sales_nocase")
        con.execute("CREATE VIEW sales_view AS SELECT * FROM sales")
        con.execute("CREATE TABLE floats AS SELECT 1.5::DOUBLE AS company, 1 AS amount")
    return path


def test_duckdb_file_follows_live_rules(duckdb_file):
    _check_scenario(lambda: DuckDBClient(uris=str(duckdb_file)))


def test_duckdb_file_requires_base_tables_and_comparable_keys(duckdb_file):
    client = DuckDBClient(uris=str(duckdb_file))
    for table in ("sales_view", "floats", "missing"):
        policy = CompanyPolicy.model_validate({"tables": [
            {"table": table, "company_column": "company", "row_attribute": "custom.companies"}]})
        with pytest.raises(PolicyMappingError):
            client.validate_company_policy(policy)
    # A grant key of another type than the row key.
    mixed = CompanyPolicy.model_validate(dict(grants_table="grants", employee_column="employee",
                                              company_column="company", tables=[
        dict(table="sales", company_column="amount")]))
    with pytest.raises(PolicyMappingError):
        client.validate_company_policy(mixed)


def test_duckdb_file_shape_change_withholds_reads(tmp_path, duckdb_file):
    bob = _bound(lambda: DuckDBClient(uris=str(duckdb_file)), "bob@example.com")
    assert len(bob.execute_query("SELECT * FROM sales")) == 2
    with duckdb.connect(str(duckdb_file)) as con:
        con.execute("ALTER TABLE sales ALTER company TYPE DOUBLE USING 0")
    with pytest.raises(ValueError):
        bob.execute_query("SELECT * FROM sales")


def test_duckdb_grant_removed_between_reads(tmp_path):
    for name in ("sales", "grants", "targets"):
        shutil.copy(FIXTURES / f"{name}.csv", tmp_path / f"{name}.csv")
    uris = "\n".join(str(tmp_path / f"{n}.csv") for n in ("sales", "grants", "targets"))
    bob = _bound(lambda: DuckDBClient(uris=uris), "bob@example.com")
    assert len(bob.execute_query("SELECT * FROM sales")) == 2
    lines = (tmp_path / "grants.csv").read_text().splitlines()
    (tmp_path / "grants.csv").write_text("\n".join(l for l in lines if "GLOBEX" not in l) + "\n")
    assert bob.execute_query("SELECT * FROM sales").empty


@pytest.mark.skipif(not _QVD_BIN.is_file(), reason="qvd2parquet binary not built (cargo build --release in tools/qvd2parquet)")
def test_qvd_files_follow_live_rules(tmp_path, monkeypatch):
    import app.data_sources.clients.qvd_client as qvd_client

    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", str(_QVD_BIN))
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", tmp_path / "qvd_cache")
    pattern = str(FIXTURES / "*.qvd")
    asyncio.run(qvd_client.QVDClient(pattern).awarm_all())
    _check_scenario(lambda: qvd_client.QVDClient(pattern))


@pytest.mark.skipif(not _QVD_BIN.is_file(), reason="qvd2parquet binary not built (cargo build --release in tools/qvd2parquet)")
def test_qvd_rule_on_unwarmed_file_is_refused(tmp_path, monkeypatch):
    import app.data_sources.clients.qvd_client as qvd_client

    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", str(_QVD_BIN))
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", tmp_path / "qvd_cache")
    # No warm-up: no file has a Parquet cache, so no table is served yet.
    with pytest.raises(PolicyMappingError):
        qvd_client.QVDClient(str(FIXTURES / "*.qvd")).validate_company_policy(POLICY)


def test_duckdb_catalog_reader_refuses_every_data_path(duckdb_file):
    """The no-viewer reader used for tests and shared refreshes: catalog only,
    as on SQLite (test_sqlite_live_policy)."""
    reader = DuckDBClient(uris=str(duckdb_file))
    reader.bind_catalog_reader()
    assert reader.test_connection()["success"] is True
    assert "sales" in {t.name for t in reader.get_schemas()}
    with pytest.raises(ValueError):
        reader.execute_query("SELECT * FROM sales")
    with pytest.raises(ValueError):
        reader.execute_company_query("SELECT * FROM sales", POLICY, "bob@example.com",
                                     Identity(user_id="bob@example.com", email="bob@example.com"))
    with pytest.raises(ValueError):
        reader.has_company_grant(POLICY.tables[0])
    with pytest.raises(ValueError):
        reader.bind_company_reader(POLICY, "bob@example.com", Identity(user_id="bob@example.com"))
