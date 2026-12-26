"""A default access rule covers every table that has its filter column.

The contract: `expand_policy` turns the default rule into ordinary per-table
rules from the indexed catalog, explicit rules always win, and anything the
default can't describe safely stays hidden (fail closed).
"""
import sqlite3

import pytest
from pydantic import ValidationError

from app.data_sources.clients.sqlite_client import SqliteClient
import sqlglot
from sqlglot import exp

from app.data_sources.fabric_company_rls import (
    CompanyPolicy,
    PolicyMappingError,
    PolicyRefusal,
    expand_policy,
    protect_query,
    select_all_sql,
)
from app.data_sources.fast.rls import Identity

GRANTS = {"grants_table": "grants", "employee_column": "employee", "company_column": "company"}


def policy(**default):
    rule = {"filter_columns": ["company_id"], **default}
    return CompanyPolicy(**GRANTS, default_rule=rule)


CATALOG = {
    "grants": ("employee", "company"),
    "sales": ("id", "company_id", "amount"),
    "costs": ("Company_ID", "amount"),          # case differs from the rule
    "countries": ("code", "name"),             # no filter column
    "invoices": ("customer", "total"),         # matched only through an alias
}


def test_default_rule_filters_every_table_with_the_column_and_hides_the_rest():
    expansion = expand_policy(policy(), CATALOG, fold=True, qualified=False)
    assert expansion.status == {"grants": "lookup", "sales": "default", "costs": "default",
                                "countries": "hidden", "invoices": "hidden"}
    rules = {r.table: r for r in expansion.policy.tables}
    assert set(rules) == {"sales", "costs"}
    # The rule uses the column as the catalog spells it: quoted identifiers are exact.
    assert rules["costs"].company_column == "Company_ID"
    assert all(r.uses_grant_table and r.source is None for r in rules.values())
    assert expansion.filter_column == {"sales": "company_id", "costs": "Company_ID"}


def test_tables_without_the_column_can_show_every_row_and_aliases_are_tried_in_order():
    expansion = expand_policy(policy(filter_columns=["company_id", "customer"], without_column="all_rows"),
                              CATALOG, fold=True, qualified=False)
    rules = {r.table: r for r in expansion.policy.tables}
    assert expansion.status["invoices"] == "default" and rules["invoices"].company_column == "customer"
    assert expansion.status["countries"] == "all_rows" and rules["countries"].company_column is None
    # The grant table itself is never readable, even when "all rows" is on.
    assert "grants" not in rules and expansion.status["grants"] == "lookup"


def test_explicit_rules_and_hidden_tables_override_the_default():
    base = policy(without_column="all_rows", hidden=["countries"])
    custom = CompanyPolicy(**GRANTS, default_rule=base.default_rule,
                           tables=[{"table": "sales", "company_column": "amount", "row_attribute": "custom.amounts"}])
    expansion = expand_policy(custom, CATALOG, fold=True, qualified=False)
    rules = {r.table: r for r in expansion.policy.tables}
    assert expansion.status["sales"] == "rule" and rules["sales"].row_attribute == "custom.amounts"
    assert expansion.status["countries"] == "excluded" and "countries" not in rules
    assert expansion.status["costs"] == "default"
    with pytest.raises(ValidationError):
        CompanyPolicy(**GRANTS, default_rule={"filter_columns": ["company_id"], "hidden": ["sales"]},
                      tables=[{"table": "sales"}])


def test_sqlite_matches_explicit_and_hidden_names_without_case():
    custom = CompanyPolicy(**GRANTS, default_rule={"filter_columns": ["company_id"], "hidden": ["COSTS"]},
                           tables=[{"table": "Sales"}])
    expansion = expand_policy(custom, CATALOG, fold=True, qualified=False)
    assert expansion.status["sales"] == "rule" and expansion.status["costs"] == "excluded"
    assert [r.table for r in expansion.policy.tables] == ["Sales"]


def test_grant_type_values_come_from_short_names_and_clashes_fail_closed():
    catalog = {"dbo.grants": ("employee", "company", "resource"), "dbo.sales": ("company_id",),
               "hr.sales": ("company_id",), "dbo.costs": ("company_id",), "dbo.orders": ("company_id",)}
    rule = {"filter_columns": ["company_id"]}
    explicit = [{"table": "dbo.targets", "company_column": "company_id", "source": "orders"}]
    typed = CompanyPolicy(grants_table="dbo.grants", employee_column="employee", company_column="company",
                          source_column="resource", default_rule=rule, tables=explicit)
    expansion = expand_policy(typed, catalog)
    rules = {r.table: r for r in expansion.policy.tables}
    assert rules["dbo.costs"].source == "costs"
    # Two schemas share "sales", and an explicit rule already uses "orders": a
    # shared grant value would let one table's grants open the other, so
    # neither gets a derived rule.
    assert expansion.status["dbo.sales"] == expansion.status["hr.sales"] == "conflict"
    assert expansion.status["dbo.orders"] == "conflict"
    assert {"dbo.sales", "hr.sales", "dbo.orders"}.isdisjoint(rules)


def test_names_the_compiler_cant_address_stay_hidden():
    catalog = {"grants": ("employee", "company"), "dbo.sales": ("company_id",), "bad name": ("company_id",)}
    expansion = expand_policy(policy(), catalog, qualified=True)
    assert expansion.status["dbo.sales"] == "default"
    assert expansion.status["bad name"] == "conflict"
    # SQLite has no schemas: a dotted name can't be one of its tables.
    assert expand_policy(policy(), {"main.sales": ("company_id",)}, fold=True, qualified=False).status == {
        "main.sales": "conflict"}


ODD_NAMES = ["Sales-2024", "Sales 2024", "2024_sales", "מכירות", 'odd"quote', "odd]bracket", "x]; DROP TABLE y; --"]


@pytest.mark.parametrize("table", ODD_NAMES)
def test_any_table_name_is_covered_by_the_default_rule_and_can_have_a_rule(table):
    name = f"dbo.{table}"
    catalog = {"dbo.grants": ("employee", "company"), "dbo.sales": ("company_id",), name: ("company_id",)}
    grants = {**GRANTS, "grants_table": "dbo.grants"}
    expansion = expand_policy(CompanyPolicy(**grants, default_rule={"filter_columns": ["company_id"]}), catalog)
    assert expansion.status[name] == "default"
    assert {r.table for r in expansion.policy.tables} == {"dbo.sales", name}
    hidden = CompanyPolicy(**grants, default_rule={"filter_columns": ["company_id"], "hidden": [name]})
    assert expand_policy(hidden, catalog).status[name] == "excluded"
    explicit = CompanyPolicy(**grants, tables=[{"table": name, "company_column": "company_id"}])
    assert explicit.tables[0].table == name


@pytest.mark.parametrize("table", ODD_NAMES)
def test_odd_table_names_compile_to_one_quoted_table_on_fabric(table):
    name = f"dbo.{table}"
    rules = CompanyPolicy(grants_table="dbo.grants", employee_column="employee", company_column="company",
                          tables=[{"table": name, "company_column": "company_id"}])
    # The reader quotes the name the way the warehouse does; the policy's own
    # SQL (grant probe, previews) is built from the name, never parsed from it.
    for sql in (select_all_sql(name, "fabric"), f"SELECT * FROM [dbo].[{table.replace(']', ']]')}]"):
        statement, _ = protect_query(sql, rules, "ana@example.com", identity=Identity(user_id="ana"), dialect="fabric")
        tables = [(t.db, t.name) for t in sqlglot.parse_one(statement, read="fabric").find_all(exp.Table)]
        assert sorted(tables) == sorted([("dbo", "grants"), ("dbo", table)])
    with pytest.raises(PolicyRefusal):
        protect_query("SELECT * FROM [dbo].[other-table]", rules, "ana@example.com",
                      identity=Identity(user_id="ana"), dialect="fabric")


@pytest.mark.parametrize("grant_probe", [False, True])
def test_postgres_percent_names_preserve_identifiers_and_bound_source(grant_probe):
    name = "dbo.Cost 50%"
    policy = CompanyPolicy(grants_table="dbo.Grants 100%", employee_column="employee", company_column="company",
                           source_column="resource",
                           tables=[{"table": name, "company_column": "company_id", "source": "Cost 50%"}])
    statement, values = protect_query(select_all_sql(name, "postgres"), policy, "ana@example.com",
                                      dialect="postgres", grant_probe=grant_probe)
    assert '"Grants 100%%"' in statement
    if not grant_probe:
        assert '"Cost 50%%"' in statement
    assert set(values.values()) == {"ana@example.com", "Cost 50%"}
    sql = select_all_sql(name, "postgres") + " WHERE company_id LIKE 'W%'"
    with pytest.raises(PolicyRefusal):
        protect_query(sql, policy, "ana@example.com", dialect="postgres")


def test_each_part_of_a_table_name_holds_up_to_256_characters():
    for name in ("s" * 256 + "." + "t" * 256, "t" * 256):
        assert CompanyPolicy(**GRANTS, tables=[{"table": name, "company_column": "company_id"}])
    for name in ("s" * 257 + ".t", "s." + "t" * 257):
        with pytest.raises(ValidationError):
            CompanyPolicy(**GRANTS, tables=[{"table": name, "company_column": "company_id"}])


def test_control_characters_are_not_table_names():
    for name in ("dbo.a\nb", "dbo.", "dbo.a\x00"):
        with pytest.raises(ValidationError):
            CompanyPolicy(**GRANTS, tables=[{"table": name, "company_column": "company_id"}])


def test_policy_needs_a_rule_and_a_complete_grant_table_for_the_default():
    with pytest.raises(ValidationError):
        CompanyPolicy(**GRANTS)
    with pytest.raises(ValidationError):
        CompanyPolicy(default_rule={"filter_columns": ["company_id"]})
    with pytest.raises(ValidationError):
        CompanyPolicy(**GRANTS, default_rule={"filter_columns": ["company_id", "COMPANY_ID"]})
    with pytest.raises(ValidationError):
        CompanyPolicy(**GRANTS, default_rule={"filter_columns": []})
    # Without a default rule, policies are exactly as before.
    plain = CompanyPolicy(**GRANTS, tables=[{"table": "sales", "company_column": "company_id"}])
    assert expand_policy(plain, CATALOG, fold=True).policy is plain


def test_a_new_table_with_the_column_is_protected_as_soon_as_it_is_indexed():
    expansion = expand_policy(policy(), {**CATALOG, "refunds": ("company_id", "amount")}, fold=True, qualified=False)
    assert expansion.status["refunds"] == "default"


@pytest.fixture
def warehouse(tmp_path):
    path = tmp_path / "warehouse.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE grants(employee TEXT, company INTEGER);
            CREATE TABLE sales(id INTEGER, company_id INTEGER, amount INTEGER);
            CREATE TABLE costs(company_id INTEGER, amount INTEGER);
            CREATE TABLE payroll(company_id REAL, salary INTEGER);
            CREATE TABLE countries(code TEXT);
            CREATE TABLE "Sales-2024"(company_id INTEGER, amount INTEGER);
            CREATE TABLE "מכירות"(company_id INTEGER, amount INTEGER);
            INSERT INTO "Sales-2024" VALUES (1, 11), (2, 22);
            INSERT INTO "מכירות" VALUES (1, 111), (2, 222);
            INSERT INTO grants VALUES ('ana@example.com', 1), ('ben@example.com', 2);
            INSERT INTO sales VALUES (1, 1, 10), (2, 2, 20), (3, 1, 30);
            INSERT INTO costs VALUES (1, 5), (2, 7);
            INSERT INTO payroll VALUES (1.0, 100);
            INSERT INTO countries VALUES ('IL'), ('US');
        """)
    catalog = {}
    with sqlite3.connect(path) as db:
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            catalog[name] = tuple(row[1] for row in db.execute(f"PRAGMA table_info(\"{name}\")"))
    return str(path), catalog


def test_derived_rules_filter_rows_like_explicit_ones(warehouse):
    path, catalog = warehouse
    expanded = expand_policy(policy(without_column="all_rows", hidden=["payroll"]), catalog,
                             fold=True, qualified=False).policy
    reader = SqliteClient(path)
    reader.bind_company_reader(expanded, "ana@example.com", Identity(user_id="ana"))
    assert sorted(reader.execute_query("SELECT amount FROM sales")["amount"]) == [10, 30]
    assert reader.execute_query("SELECT SUM(amount) AS s FROM costs")["s"].tolist() == [5]
    assert sorted(reader.execute_query("SELECT code FROM countries")["code"]) == ["IL", "US"]
    # Tables whose names aren't plain identifiers are filtered the same way.
    assert reader.execute_query('SELECT amount FROM "Sales-2024"')["amount"].tolist() == [11]
    assert reader.execute_query('SELECT amount FROM "מכירות"')["amount"].tolist() == [111]
    for hidden in ("SELECT * FROM payroll", "SELECT * FROM grants"):
        with pytest.raises(ValueError):
            reader.execute_query(hidden)
    # The compiled statement is the ordinary grant-table rewrite.
    statement, _ = protect_query("SELECT * FROM costs", expanded, "ana@example.com",
                                 identity=Identity(user_id="ana"), dialect="sqlite")
    assert '"main"."grants"' in statement and '"company_id"' in statement


def test_publish_validation_reports_every_table_and_keeps_checking(warehouse):
    path, catalog = warehouse
    expanded = expand_policy(policy(), catalog, fold=True, qualified=False).policy
    problems = {}
    SqliteClient(path).validate_company_policy(expanded, problems)
    # payroll's REAL key can't match the grant table's INTEGER key; the others are fine.
    assert set(problems) == {"payroll"}
    assert "payroll" in problems["payroll"]
    # Without a problems dict the first problem still raises, as before.
    with pytest.raises(PolicyMappingError):
        SqliteClient(path).validate_company_policy(expanded)
    # A broken grant table always raises: no derived rule could work without it.
    broken = expanded.model_copy(update={"employee_column": "nobody"})
    with pytest.raises(PolicyMappingError):
        SqliteClient(path).validate_company_policy(broken, {})


def test_sql_validator_reads_each_schema_once_and_reports_every_table(tmp_path, monkeypatch):
    """The SQLAlchemy validator (PostgreSQL, SQL Server, Oracle) on a reflected
    catalog: one column read per schema, a problem per protected table."""
    from contextlib import contextmanager

    from sqlalchemy import create_engine
    from sqlalchemy.engine.reflection import Inspector

    from app.data_sources.clients._protected_sql import ProtectedSql

    engine = create_engine(f"sqlite:///{tmp_path / 'sql.sqlite'}")
    with engine.begin() as db:
        for ddl in ("CREATE TABLE grants(employee TEXT, company INTEGER)",
                    "CREATE TABLE sales(company_id INTEGER, amount INTEGER)",
                    "CREATE TABLE costs(company_id TEXT, amount INTEGER)",
                    "CREATE VIEW totals AS SELECT company_id FROM sales"):
            db.exec_driver_sql(ddl)

    class Reader(ProtectedSql):
        policy_dialect = "postgres"

        @contextmanager
        def _read_session(self):
            with engine.connect() as conn:
                yield conn

    reads = []
    original = Inspector.get_multi_columns
    monkeypatch.setattr(Inspector, "get_multi_columns",
                        lambda self, *a, **kw: reads.append(kw.get("schema")) or original(self, *a, **kw))
    catalog = {"main.grants": ("employee", "company"), "main.sales": ("company_id",),
               "main.costs": ("company_id",), "main.totals": ("company_id",), "main.gone": ("company_id",)}
    rule = {"filter_columns": ["company_id"]}
    expanded = expand_policy(CompanyPolicy(grants_table="main.grants", employee_column="employee",
                                           company_column="company", default_rule=rule), catalog).policy
    problems = {}
    schemas = Reader()._validated_policy_catalog(expanded, problems)
    assert reads == ["main"]
    assert set(problems) == {"main.costs", "main.totals", "main.gone"}
    assert "main.grants" in problems["main.costs"]           # key type differs from the grant table
    assert "existing base table" in problems["main.totals"]   # a view is not a base table
    assert "main.sales" in schemas
    with pytest.raises(PolicyMappingError):
        Reader()._validated_policy_catalog(expanded)


def test_fabric_validator_reads_each_schema_once_and_reports_every_table():
    from contextlib import contextmanager

    from app.data_sources.clients.ms_fabric_client import MsFabricClient

    columns = [("dbo", "grants", "employee", "nvarchar"), ("dbo", "grants", "company", "int"),
               ("dbo", "sales", "company_id", "int"), ("dbo", "costs", "company_id", "uniqueidentifier"),
               ("dbo", "other", "x", "int")]
    queries = []

    class Cursor:
        def execute(self, sql, *params):
            queries.append(params)
            self.rows = [row for row in columns if row[0] == params[0]]

        def fetchall(self):
            return self.rows

        def close(self):
            pass

    class Conn:
        def cursor(self):
            return Cursor()

    client = MsFabricClient.__new__(MsFabricClient)
    client._session = contextmanager(lambda: (yield Conn()))
    catalog = {"dbo.grants": ("employee", "company"), "dbo.sales": ("company_id",),
               "dbo.costs": ("company_id",), "dbo.missing": ("company_id",)}
    expanded = expand_policy(CompanyPolicy(grants_table="dbo.grants", employee_column="employee",
                                           company_column="company", default_rule={"filter_columns": ["company_id"]}),
                             catalog).policy
    problems = {}
    client.validate_company_policy(expanded, problems)
    assert queries == [("dbo",)]
    assert set(problems) == {"dbo.costs", "dbo.missing"}
    with pytest.raises(ValueError):
        client.validate_company_policy(expanded)


def _fabric_client_over(columns, queries=None):
    """A Fabric client whose catalog query honors the TABLE_TYPE filter it sends.
    `columns` rows: (schema, table, column, data_type, table_type)."""
    import re
    from contextlib import contextmanager

    from app.data_sources.clients.ms_fabric_client import MsFabricClient

    class Cursor:
        def execute(self, sql, *params):
            if queries is not None:
                queries.append(sql)
            kinds = set(re.findall(r"'(BASE TABLE|VIEW)'", sql.split("TABLE_TYPE", 1)[1].split("AND", 1)[0]))
            self.rows = [row[:4] for row in columns if row[0] == params[0] and row[4] in kinds]

        def fetchall(self):
            return self.rows

        def close(self):
            pass

    class Conn:
        def cursor(self):
            return Cursor()

    client = MsFabricClient.__new__(MsFabricClient)
    client._session = contextmanager(lambda: (yield Conn()))
    return client


def test_fabric_validator_accepts_views_and_whole_number_or_text_key_types():
    """A view is protected like a table (its rows are filtered on its own output
    column), and a filter column may differ from the grant column in width or pair
    a whole number with text (both are compared by their exact text). Otherwise,
    and for uniqueidentifier, the types must match exactly, and the message names
    both types."""
    columns = [
        ("dbo", "grants", "employee", "varchar", "BASE TABLE"),
        ("dbo", "grants", "company", "int", "BASE TABLE"),
        ("dbo", "sales", "company_id", "int", "BASE TABLE"),
        ("dbo", "v_sales", "company_id", "int", "VIEW"),
        ("dbo", "wide", "company_id", "bigint", "BASE TABLE"),
        ("dbo", "narrow", "company_id", "tinyint", "VIEW"),
        ("dbo", "texty", "company_id", "varchar", "BASE TABLE"),
        ("dbo", "guid", "company_id", "uniqueidentifier", "BASE TABLE"),
        ("dbo", "money", "company_id", "decimal", "BASE TABLE"),
    ]
    queries = []
    client = _fabric_client_over(columns, queries)
    catalog = {name: (col,) for name, col in [
        ("dbo.sales", "company_id"), ("dbo.v_sales", "company_id"), ("dbo.wide", "company_id"),
        ("dbo.narrow", "company_id"), ("dbo.texty", "company_id"), ("dbo.guid", "company_id"),
        ("dbo.money", "company_id"), ("dbo.gone", "company_id")]}
    catalog["dbo.grants"] = ("employee", "company")
    expanded = expand_policy(CompanyPolicy(grants_table="dbo.grants", employee_column="employee",
                                           company_column="company", default_rule={"filter_columns": ["company_id"]}),
                             catalog).policy
    problems = {}
    schemas = client._validated_policy_catalog(expanded, problems)
    assert len(queries) == 1
    assert set(problems) == {"dbo.guid", "dbo.money", "dbo.gone"}
    assert "is uniqueidentifier" in problems["dbo.guid"] and "is int" in problems["dbo.guid"]
    assert "is decimal" in problems["dbo.money"]
    assert "Could not find the mapped table dbo.gone" in problems["dbo.gone"]
    assert {"dbo.sales", "dbo.v_sales", "dbo.wide", "dbo.narrow", "dbo.texty"} <= set(schemas)
    # Unrecorded validation (the draft preview) still fails closed on any problem.
    with pytest.raises(ValueError):
        client.validate_company_policy(expanded)


@pytest.mark.parametrize(("key_type", "granted_type", "ok"), [
    ("int", "int", True), ("int", "bigint", True), ("tinyint", "bigint", True), ("smallint", "int", True),
    ("varchar", "nvarchar", True), ("nvarchar", "nvarchar", True),
    ("uniqueidentifier", "uniqueidentifier", True),
    ("int", "varchar", True), ("nvarchar", "bigint", True), ("tinyint", "nvarchar", True),
    ("uniqueidentifier", "varchar", False), ("varchar", "uniqueidentifier", False),
    ("uniqueidentifier", "int", False),
    ("char", "varchar", False), ("decimal", "int", False), ("int", None, False), (None, "int", False),
])
def test_fabric_key_types_that_compare_by_text(key_type, granted_type, ok):
    from app.data_sources.clients.ms_fabric_client import _comparable_key_types

    assert _comparable_key_types(key_type, granted_type) is ok


def test_fabric_validator_accepts_a_view_as_the_grant_table():
    """Under the default rule a grant view stays a lookup (no reader reads it) and
    the tables it grants are checked against its column type."""
    columns = [("dbo", "grants_v", "employee", "varchar", "VIEW"), ("dbo", "grants_v", "company", "bigint", "VIEW"),
               ("dbo", "sales", "company_id", "int", "BASE TABLE")]
    expansion = expand_policy(CompanyPolicy(grants_table="dbo.grants_v", employee_column="employee",
                                            company_column="company", default_rule={"filter_columns": ["company_id"]}),
                              {"dbo.grants_v": ("employee", "company"), "dbo.sales": ("company_id",)})
    assert expansion.status["dbo.grants_v"] == "lookup"
    assert [r.table for r in expansion.policy.tables] == ["dbo.sales"]
    problems = {}
    _fabric_client_over(columns)._validated_policy_catalog(expansion.policy, problems)
    assert problems == {}


def test_duckdb_validator_reports_every_table_for_flat_connectors():
    """DuckDB and QVD connections name tables without a schema, like SQLite."""
    import duckdb

    from app.data_sources.clients._protected_duckdb import ProtectedDuckDB

    con = duckdb.connect()
    con.execute("CREATE TABLE grants(employee VARCHAR, company INTEGER)")
    con.execute("CREATE TABLE sales(company_id INTEGER, amount INTEGER)")
    con.execute("CREATE TABLE costs(company_id DOUBLE, amount INTEGER)")
    con.execute("CREATE TABLE countries(code VARCHAR)")
    relations = ["grants", "sales", "costs", "countries"]
    catalog = {"grants": ("employee", "company"), "sales": ("company_id", "amount"),
               "costs": ("company_id", "amount"), "countries": ("code",), "gone": ("company_id",)}
    expanded = expand_policy(policy(without_column="all_rows"), catalog, fold=True, qualified=False).policy
    problems = {}
    schemas = ProtectedDuckDB._policy_catalog(con, relations, expanded, problems=problems)
    assert set(problems) == {"costs", "gone"}
    assert {"sales", "countries", "grants"} <= set(schemas)
    with pytest.raises(PolicyMappingError):
        ProtectedDuckDB._policy_catalog(con, relations, expanded)


def test_fabric_grant_join_compares_only_exact_text():
    """On Fabric a whole-number filter column may meet a text grant column, so the
    grant join must not compare them natively: T-SQL would convert the grant text
    to a number and fail on the first value that isn't one. SQL Server keeps the
    native comparison, which an index can use."""
    policy = CompanyPolicy(grants_table="dbo.grants", employee_column="employee",
                           company_column="company_permission",
                           tables=[{"table": "dbo.shipments", "company_column": "logistic_company"}])
    fabric, _ = protect_query("SELECT * FROM dbo.shipments", policy, "ana@example.com", dialect="fabric")
    exists = fabric[fabric.index("EXISTS"):]
    assert "CONCAT([g].[company_permission], '|') COLLATE Latin1_General_100_BIN2_UTF8" in exists
    assert "CONCAT([r].[logistic_company], '|') COLLATE Latin1_General_100_BIN2_UTF8" in exists
    assert "[g].[company_permission] = [r]" not in exists
    sqlglot.parse_one(fabric, read="fabric")

    tsql, _ = protect_query("SELECT * FROM dbo.shipments", policy, "ana@example.com", dialect="tsql")
    assert "[g].[company_permission] = [r].[logistic_company]" in tsql
