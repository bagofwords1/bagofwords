"""Access rules on SQL connections: ordinary analytics SQL works on the reader's
rows, anything that could reach outside them is refused with a readable reason,
and email principals match case-insensitively.

Runs the rewritten statements on an in-memory SQLite database and compares each
answer with the same query over the rows the reader is granted.
"""
import sqlite3

import pytest

from app.data_sources.fabric_company_rls import CompanyPolicy, PolicyRefusal, explain_no_access, protect_query
from app.data_sources.fast.rls import Identity

READER = "rep@example.com"


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE sales(order_id INTEGER, company INTEGER, customer_id INTEGER, region TEXT, channel TEXT,
                           order_date TEXT, amount REAL, margin REAL, discount REAL);
        CREATE TABLE customers(customer_id INTEGER, company INTEGER, name TEXT);
        CREATE TABLE companies(company INTEGER, region TEXT);
        CREATE TABLE grants(employee TEXT, company INTEGER);
        CREATE TABLE timesheets(email TEXT, hours REAL);
    """)
    rows = []
    for i in range(1, 401):
        company = 100 + i % 5
        rows.append((i, company, i % 37, ["EMEA", "APAC"][i % 2], ["web", " partner ", "direct"][i % 3],
                     f"2025-{(i % 12) + 1:02d}-{(i % 27) + 1:02d}", round(i * 7.31 % 900 + 20, 2),
                     round(i * 1.7 % 90, 2), None if i % 4 else 0.05))
    conn.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.executemany("INSERT INTO customers VALUES (?,?,?)", [(i, 100 + i % 5, f"Customer {i}") for i in range(37)])
    conn.executemany("INSERT INTO companies VALUES (?,?)", [(100 + i, ["EMEA", "APAC"][i % 2]) for i in range(5)])
    # The grant table stores the address as the person typed it.
    conn.executemany("INSERT INTO grants VALUES (?,?)", [("Rep@Example.com", 101), ("rep@example.com", 103)])
    conn.executemany("INSERT INTO timesheets VALUES (?,?)", [("Rep@Example.com", 2.5), ("other@example.com", 9.0)])
    yield conn
    conn.close()


def policy(**margin):
    cols = None
    if margin:
        cols = {c: None for c in ("order_id", "company", "customer_id", "region", "channel", "order_date", "amount",
                                   "discount")}
        cols.update(margin)
    return CompanyPolicy.model_validate({
        "grants_table": "grants", "employee_column": "employee", "company_column": "company",
        "tables": [{"table": "sales", "company_column": "company", "columns": cols},
                   {"table": "customers", "company_column": "company"},
                   {"table": "companies"},
                   {"table": "timesheets", "company_column": "email", "row_attribute": "user.email"}],
    })


def run(db, sql, pol=None, reader=READER):
    # The live path binds the verified email to both the employee and the identity.
    statement, params = protect_query(sql, pol or policy(), reader, identity=Identity(email=reader.lower()),
                                      dialect="sqlite")
    return db.execute(statement, params).fetchall()


MINE = "(SELECT * FROM sales WHERE company IN (101, 103))"
ANALYTICS = [
    "SELECT substr(order_date, 1, 7) m, count(*) n, round(sum(amount), 2) s FROM {s} GROUP BY m ORDER BY m",
    "SELECT strftime('%Y', order_date) y, count(*) n FROM {s} GROUP BY y",
    "SELECT CASE WHEN amount > 500 THEN 'big' ELSE 'small' END k, count(*) n FROM {s} GROUP BY k ORDER BY k",
    "SELECT count(*) n FROM {s} WHERE channel LIKE '%web%'",
    "SELECT CAST(coalesce(sum(discount), 0) * 100 AS INTEGER) n FROM {s}",
    "SELECT round(sum(amount) / nullif(count(*), 0), 2) avg_order FROM {s}",
    "SELECT upper(trim(channel)) c, count(*) n FROM {s} GROUP BY 1 ORDER BY 1",
    "SELECT order_id, amount * 2 - 1 AS x, -amount AS neg FROM {s} ORDER BY order_id LIMIT 3",
    "SELECT order_id, rank() OVER (ORDER BY amount DESC, order_id) r FROM {s} ORDER BY r LIMIT 5",
    "SELECT m, sum(t) OVER (ORDER BY m) running FROM (SELECT substr(order_date, 1, 7) m, sum(amount) t "
    "FROM {s} GROUP BY m) ORDER BY m",
    "SELECT region, count(*) n FROM {s} WHERE order_date < date('2025-07-01') GROUP BY region ORDER BY region",
    "SELECT abs(min(amount) - max(amount)) d, length(max(region)) l FROM {s}",
]


@pytest.mark.parametrize("template", ANALYTICS)
def test_ordinary_analytics_sql_answers_over_the_readers_rows(db, template):
    assert run(db, template.format(s="sales")) == db.execute(template.format(s=MINE)).fetchall()


def test_joins_with_using_and_all_rows_tables(db):
    mine_customers = "(SELECT * FROM customers WHERE company IN (101, 103))"
    sql = "SELECT count(*) FROM sales JOIN customers USING (customer_id, company)"
    assert run(db, sql) == db.execute(sql.replace("sales", MINE, 1).replace("customers", mine_customers)).fetchall()
    sql = "SELECT c.region, count(*) FROM sales s JOIN companies c ON c.company = s.company GROUP BY 1 ORDER BY 1"
    assert run(db, sql) == db.execute(sql.replace("sales s", MINE + " s")).fetchall()


@pytest.mark.parametrize("sql, named", [
    ("SELECT readfile('/etc/passwd')", "READFILE()"),
    ("SELECT load_extension('x') FROM sales", "LOAD_EXTENSION()"),
    ("SELECT * FROM json_each('[1]')", "JSON_EACH()"),
    ("SELECT count(*) FROM sales, pragma_table_info('grants')", "PRAGMA_TABLE_INFO()"),
    ("SELECT CAST(amount AS BLOB) FROM sales", "Casting to"),
    ("SELECT sqlite_version() FROM sales", "SQLITE_VERSION()"),
])
def test_anything_that_could_reach_outside_the_readers_rows_is_refused_by_name(db, sql, named):
    with pytest.raises(PolicyRefusal, match=named.replace("(", r"\(").replace(")", r"\)")):
        protect_query(sql, policy(), READER, dialect="sqlite")


@pytest.mark.parametrize("sql", [
    "SELECT * FROM grants", "SELECT * FROM sales JOIN grants ON grants.company = sales.company",
    "SELECT * FROM no_such_table", "SELECT * FROM main.sqlite_master",
])
def test_tables_without_a_rule_and_missing_tables_get_the_same_refusal(sql):
    with pytest.raises(PolicyRefusal, match="isn't available to you"):
        protect_query(sql, policy(), READER, dialect="sqlite")


def test_hidden_columns_are_refused_wherever_they_appear(db):
    scoped = policy(margin={"source": "groups", "values": ["Finance"]})
    for sql in ("SELECT margin FROM sales", "SELECT sum(margin) FROM sales", "SELECT round(margin * 2, 1) FROM sales",
                "SELECT order_id FROM sales ORDER BY margin", "SELECT count(*) FROM sales WHERE margin > 1",
                "SELECT rank() OVER (ORDER BY margin) FROM sales", "SELECT margin AS margin FROM sales"):
        with pytest.raises(PolicyRefusal, match="Column margin in sales isn't available to you"):
            protect_query(sql, scoped, READER, dialect="sqlite")
    # An output alias with the hidden column's name is not the column.
    assert run(db, "SELECT amount AS margin FROM sales ORDER BY margin LIMIT 1", scoped)


def test_email_principals_match_whatever_the_case(db):
    granted = db.execute("SELECT count(*) FROM sales WHERE company IN (101, 103)").fetchone()
    for reader in ("rep@example.com", "REP@example.com", "Rep@Example.Com"):
        assert run(db, "SELECT count(*) FROM sales", reader=reader) == [granted]
        assert run(db, "SELECT sum(hours) FROM timesheets", reader=reader) == [(2.5,)]
    # Company keys stay exact: a grant for 101 never matches company '101 '.
    assert run(db, "SELECT count(*) FROM sales WHERE company = 102") == [(0,)]


def test_no_access_is_explained_instead_of_an_empty_result(db):
    pol = CompanyPolicy.model_validate({
        "grants_table": "grants", "employee_column": "employee", "company_column": "company",
        "tables": [{"table": "sales", "company_column": "company"},
                   {"table": "customers", "company_column": "region", "row_attribute": "custom.region"}]})
    with pytest.raises(PolicyRefusal, match="grant table has no entries for you"):
        explain_no_access("SELECT count(*) FROM sales", pol, Identity(email="new@example.com"), "sqlite",
                          lambda rule: False)
    with pytest.raises(PolicyRefusal, match="your region isn't set"):
        explain_no_access("SELECT * FROM customers", pol, Identity(email=READER), "sqlite", lambda rule: True)
    # A reader who has access but filtered everything away gets no refusal.
    explain_no_access("SELECT count(*) FROM sales WHERE company = 1", pol, Identity(email=READER), "sqlite",
                      lambda rule: True)


def test_offset_is_refused_by_name():
    # SQLite plans OFFSET over the filtered subquery as a grant-table scan per row.
    with pytest.raises(PolicyRefusal, match="OFFSET"):
        protect_query("SELECT order_id FROM sales LIMIT 2 OFFSET 5", policy(), READER, dialect="sqlite")


def test_parse_errors_and_other_statements_are_explained():
    with pytest.raises(PolicyRefusal, match="couldn't be read"):
        protect_query("SELEC amount FROM sales", policy(), READER, dialect="sqlite")
    with pytest.raises(PolicyRefusal, match="single SELECT"):
        protect_query("DELETE FROM sales", policy(), READER, dialect="sqlite")


@pytest.mark.parametrize("source, explained", [
    ("agent", True), ("entity_code_preview", True), ("query_preview", True),
    ("dashboard_viewer_run", False), ("entity_run", False), ("viewer_refresh", False), (None, False),
])
def test_only_interactive_runs_explain_missing_access(source, explained):
    # Dashboards, saved-query runs and exports keep their empty result for a reader
    # without access; the agent and previews are told why.
    from app.data_sources.fabric_company_rls import explains_no_access
    from app.data_sources.query_tag import query_tag_defaults
    if source is None:
        assert explains_no_access() is False
        return
    with query_tag_defaults(source=source):
        assert explains_no_access() is explained
