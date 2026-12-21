"""Execute the generated query on two disjoint companies with live grant changes."""
import sqlite3

import pytest

from app.data_sources.fabric_company_rls import CompanyPolicy, protect_query


@pytest.fixture
def policy():
    return CompanyPolicy.model_validate({
        "grants_table": "demo.access_map",
        "employee_column": "employee", "company_column": "company",
        "source_column": "source",
        "tables": [
            {"table": "demo.sales", "company_column": "company", "source": "sales"},
            {"table": "demo.costs", "company_column": "company", "source": "costs"},
        ],
    })


def test_fresh_grants_on_every_read(policy):
    with sqlite3.connect(":memory:") as db:
        db.create_function("CONCAT", 2, lambda a, b: str(a if a is not None else "") + b)
        db.create_collation("Latin1_General_100_BIN2_UTF8", lambda a, b: (a > b) - (a < b))
        db.executescript("""
            ATTACH ':memory:' AS demo;
            CREATE TABLE demo.sales(company INTEGER, amount INTEGER);
            CREATE TABLE demo.costs(company INTEGER, amount INTEGER);
            CREATE TABLE demo.access_map(employee TEXT, company INTEGER, source TEXT);
            INSERT INTO demo.sales VALUES (101,10),(202,90);
            INSERT INTO demo.costs SELECT * FROM demo.sales;
            INSERT INTO demo.access_map VALUES ('one',101,'sales'),('one',101,'sales'),
                ('two',202,'sales'),('one',202,'costs'),('one ',202,'sales'),('one',202,'sales ');
        """)
        def read(sql, viewer):
            statement, params = protect_query(sql, policy, viewer)
            return db.execute(statement, params).fetchall()

        assert read("SELECT company FROM demo.sales", "one") == [(101,)]
        assert read("SELECT company FROM demo.sales", "two") == [(202,)]
        assert read("SELECT company FROM demo.sales WHERE company=202", "one") == []
        assert read("SELECT SUM(amount) FROM demo.sales", "one") == [(10,)]
        assert read("SELECT a.company,b.company FROM demo.sales a LEFT JOIN demo.costs b ON a.company=b.company", "one") == [(101,None)]
        assert read("WITH s AS (SELECT company FROM demo.sales) SELECT * FROM s UNION ALL SELECT company FROM demo.costs", "one") == [(101,), (202,)]
        db.execute("DELETE FROM demo.access_map WHERE employee='one'")
        assert read("SELECT company FROM demo.sales", "one") == []
        assert read("SELECT company FROM demo.sales", "two") == [(202,)]


@pytest.mark.parametrize("sql, viewer", [
    ("SELECT * FROM demo.access_map", "one"), ("SELECT * FROM sales", "one"),
    ("SELECT * FROM another.demo.sales", "one"), ("SELECT * FROM demo.sales", None),
    ("SELECT * FROM demo.sales; SELECT * FROM demo.costs", "one"),
    ("SELECT * INTO demo.copy FROM demo.sales", "one"),
    ("SELECT unknown_function(company) FROM demo.sales", "one"),
])
def test_unclassified_input_is_denied(policy, sql, viewer):
    with pytest.raises(ValueError):
        protect_query(sql, policy, viewer)


def test_shared_report_rebuilds_only_a_live_projection():
    from types import SimpleNamespace
    from app.data_sources.fabric_company_rls import shared_query_code

    clients = {"finance": SimpleNamespace(company_filtered=True)}
    def saved(sql):
        return f"def generate_df(ds_clients, excel_files):\n    return ds_clients['finance'].execute_query({sql!r})"
    assert "execute_query" in shared_query_code(saved("SELECT amount FROM demo.sales"), clients)
    for code in (saved("SELECT 'an old value' FROM demo.sales"),
                 saved("SELECT company AS private_caption FROM demo.sales"),
                 "def generate_df(ds_clients, excel_files):\n    return 'old snapshot'"):
        with pytest.raises(ValueError):
            shared_query_code(code, clients)


def test_binding_order_and_literals_survive_cte_rendering(policy):
    sql = "WITH a AS (SELECT * FROM demo.costs) SELECT '@bow_employee' AS tag FROM demo.sales UNION ALL SELECT '@bow_source_0' FROM a"
    statement, bindings = protect_query(sql, policy, "reader")
    assert bindings == ("reader", "costs", "reader", "sales")
    assert "'@bow_employee'" in statement and "'@bow_source_0'" in statement


def test_grant_table_mappings_must_be_unambiguous(policy):
    duplicate_source = policy.model_dump(mode="json")
    duplicate_source["tables"][1]["source"] = duplicate_source["tables"][0]["source"]
    with pytest.raises(ValueError, match="own source value"):
        CompanyPolicy.model_validate(duplicate_source)

    duplicate_column = policy.model_dump(mode="json")
    duplicate_column["source_column"] = duplicate_column["employee_column"].upper()
    with pytest.raises(ValueError, match="distinct grant columns"):
        CompanyPolicy.model_validate(duplicate_column)


def test_protected_projection_scopes_star_predicates_and_new_columns(policy):
    data = policy.model_dump()
    data["tables"][0]["columns"] = {"company": None, "amount": ["finance@example.com"]}
    scoped = CompanyPolicy.model_validate(data)
    with sqlite3.connect(":memory:") as db:
        db.create_function("CONCAT", 2, lambda a, b: str(a if a is not None else "") + b)
        db.create_collation("Latin1_General_100_BIN2_UTF8", lambda a, b: (a > b) - (a < b))
        db.executescript("""
            ATTACH ':memory:' AS demo;
            CREATE TABLE demo.sales(company INTEGER, amount INTEGER, added_later TEXT);
            CREATE TABLE demo.access_map(employee TEXT, company INTEGER, source TEXT);
            INSERT INTO demo.sales VALUES (1,10,'private');
            INSERT INTO demo.access_map VALUES ('member@example.com',1,'sales'),
                                              ('finance@example.com',1,'sales');
        """)
        for viewer, expected in (("member@example.com", (1,)), ("finance@example.com", (1,10))):
            statement, params = protect_query("SELECT * FROM demo.sales", scoped, viewer)
            assert db.execute(statement, params).fetchone() == expected
        # A hidden column is refused before anything runs, by name, and the same
        # wording covers a column that doesn't exist.
        from app.data_sources.fabric_company_rls import PolicyRefusal
        for sql in ("SELECT company FROM demo.sales WHERE amount > 0", "SELECT sum(s.amount) FROM demo.sales s",
                    "SELECT company FROM demo.sales ORDER BY amount", "SELECT no_such_column FROM demo.sales"):
            with pytest.raises(PolicyRefusal, match="isn't available to you"):
                protect_query(sql, scoped, "member@example.com")
        # The finance reader may use it anywhere.
        statement, params = protect_query("SELECT sum(amount) FROM demo.sales WHERE amount > 0", scoped, "finance@example.com")
        assert db.execute(statement, params).fetchone() == (10,)


@pytest.mark.parametrize("teams, expected", [(["east", "west"], [7, 9]), (["west"], [9]), ([], [])])
def test_project_grants_follow_reader_teams(teams, expected):
    from app.data_sources.fast.rls import Identity
    policy = CompanyPolicy.model_validate(dict(
        grants_table="demo.permissions", grant_principal="custom.teams",
        employee_column="team_id", company_column="project_id",
        tables=[{"table": "demo.work", "company_column": "project_id"}],
    ))
    identity = Identity(user_id="viewer", email="viewer@example.com", custom_attributes={"teams": teams})
    sql, bindings = protect_query("SELECT project_id FROM demo.work ORDER BY project_id", policy, identity.email, identity=identity)
    with sqlite3.connect(":memory:") as db:
        db.create_function("CONCAT", 2, lambda a,b: str(a)+str(b))
        db.create_collation("Latin1_General_100_BIN2_UTF8", lambda a,b: (a>b)-(a<b))
        db.executescript("""
            ATTACH ':memory:' AS demo;
            CREATE TABLE demo.work(project_id INTEGER);
            INSERT INTO demo.work VALUES (7), (9), (10);
            CREATE TABLE demo.permissions(team_id TEXT, project_id INTEGER);
            INSERT INTO demo.permissions VALUES ('east',7), ('west',9), ('viewer@example.com',10);
        """)
        assert [row[0] for row in db.execute(sql, bindings)] == expected


@pytest.mark.parametrize("dialect", ["fabric", "tsql", "postgres", "oracle"])
def test_grant_probe_and_read_bind_the_same_principals(policy, dialect):
    from app.data_sources.fast.rls import Identity
    fields = policy.model_dump()
    if dialect == "oracle":
        for key in ("grants_table", "employee_column", "company_column", "source_column"):
            fields[key] = fields[key].upper()
        for rule in fields["tables"]:
            rule["table"] = rule["table"].upper()
            rule["company_column"] = rule["company_column"].upper()
    configured = CompanyPolicy.model_validate({**fields, "grant_principal": "roles"})
    identity = Identity(user_id="viewer", role_names={"planning", "delivery"})
    for probe in (False, True):
        statement, bindings = protect_query("SELECT * FROM demo.sales", configured, "person@example.com",
                                           identity=identity, dialect=dialect, grant_probe=probe)
        values = list(bindings.values()) if isinstance(bindings, dict) else list(bindings)
        assert sorted(values) == ["delivery", "planning", "sales"]
        assert all(value not in statement for value in ("delivery", "planning", "person@example.com"))


def test_lookup_rejects_incomplete_resource_type_configuration(policy):
    data = policy.model_dump()
    data["source_column"] = None
    with pytest.raises(ValueError, match="configured together"):
        CompanyPolicy.model_validate(data)
    data = policy.model_dump()
    data["tables"][0]["source"] = None
    with pytest.raises(ValueError, match="configured together"):
        CompanyPolicy.model_validate(data)


def test_wide_preview_selects_only_visible_sample_columns(policy):
    from app.data_sources.fabric_company_rls import preview_projection
    names = ["salary", *(f"field_{i}" for i in range(998)), "company"]
    rule = policy.tables[0].model_copy(update={"columns": {name: None for name in names if name != "salary"}})
    configured = policy.model_copy(update={"tables": (rule,)})
    unrestricted = rule.model_copy(update={"columns": None})
    assert preview_projection(names, unrestricted, "reader", None, "salary") == (1000, ("company", "salary"))
    count, columns = preview_projection(names, rule, "reader", None, None)
    assert count == 999
    assert columns == ("company", "field_0", "field_1", "field_2")
    for checked, expected in [("salary", columns), ("field_997", ("company", "field_997"))]:
        _, chosen = preview_projection(names, rule, "reader", None, checked)
        assert chosen == expected
        sql, _ = protect_query("SELECT * FROM demo.sales", configured, "reader", preview_columns=chosen)
        assert "field_500" not in sql and "salary" not in sql
    with pytest.raises(ValueError):
        protect_query("SELECT * FROM demo.sales", configured, "reader", preview_columns=("salary",))
    hidden_key = rule.model_copy(update={"columns": {"field_997": None}})
    assert preview_projection(names, hidden_key, "reader", None, None) == (1, ("field_997",))
    assert preview_projection(names, rule.model_copy(update={"columns": {}}), "reader", None, None) == (0, ())


@pytest.mark.parametrize("dialect", ["tsql", "fabric"])
def test_guid_attributes_only_fold_case_for_native_guid_keys(dialect):
    from app.data_sources.fast.rls import Identity
    guid = "3822651a-ea84-4f50-8df6-d0c6f59f20c2"
    policy = CompanyPolicy.model_validate({"tables": [
        {"table": "demo.sales", "company_column": "company", "row_attribute": "custom.keys"}
    ]})
    identity = Identity(user_id="viewer", custom_attributes={"keys": [guid]})
    sql, params = protect_query("SELECT * FROM demo.sales", policy, "viewer", dialect=dialect, identity=identity)
    assert "INFORMATION_SCHEMA" in sql and "uniqueidentifier" in sql
    assert guid in params and guid.upper() in params
    assert ("BIN2_UTF8" in sql) == (dialect == "fabric")


def test_changing_a_guid_key_to_text_immediately_restores_case_sensitive_matching():
    from app.data_sources.fast.rls import Identity

    guid = "3822651a-ea84-4f50-8df6-d0c6f59f20c2"
    policy = CompanyPolicy.model_validate({"tables": [
        {"table": "demo.sales", "company_column": "company", "row_attribute": "custom.keys"}
    ]})
    identity = Identity(user_id="viewer", custom_attributes={"keys": [guid]})
    sql, params = protect_query("SELECT * FROM demo.sales", policy, "viewer", identity=identity)
    with sqlite3.connect(":memory:") as db:
        db.create_function("CONCAT", 2, lambda value, suffix: str(value) + suffix)
        db.create_collation("Latin1_General_100_BIN2_UTF8", lambda a, b: (a > b) - (a < b))
        db.executescript("""
            ATTACH ':memory:' AS demo;
            ATTACH ':memory:' AS INFORMATION_SCHEMA;
            CREATE TABLE demo.sales(company TEXT);
            CREATE TABLE INFORMATION_SCHEMA.COLUMNS(TABLE_SCHEMA, TABLE_NAME, COLUMN_NAME, DATA_TYPE);
            INSERT INTO INFORMATION_SCHEMA.COLUMNS VALUES ('demo','sales','company','uniqueidentifier');
        """)
        db.execute("INSERT INTO demo.sales VALUES (?)", (guid.upper(),))
        assert db.execute(sql, params).fetchall() == [(guid.upper(),)]
        db.execute("UPDATE INFORMATION_SCHEMA.COLUMNS SET DATA_TYPE='varchar'")
        assert db.execute(sql, params).fetchall() == []


def test_saved_entity_replays_authored_sql_and_requires_original_connection():
    from types import SimpleNamespace
    from app.data_sources.fabric_company_rls import saved_read
    sql = 'SELECT company_id, amount FROM warehouse.sales'
    code = f"def generate_df(ds_clients, excel_files):\n    df = ds_clients['Sales'].execute_query({sql!r})\n    return df"
    client = SimpleNamespace(company_filtered=True, policy_dialect='tsql', _bow_connection_id='conn1')
    assert saved_read(code, {'Sales': client}, connection_id='conn1') == (client, sql)
    for other in ('conn2', ''):
        with pytest.raises(ValueError):
            saved_read(code, {'Sales': client}, connection_id=other)
    with pytest.raises(ValueError):
        saved_read(code.replace('return df', 'return df.head(1)'), {'Sales': client}, connection_id='conn1')


def test_saved_aggregate_keeps_authored_sql_and_only_structural_labels():
    from types import SimpleNamespace
    from app.data_sources.fabric_company_rls import saved_read
    client = SimpleNamespace(company_filtered=True, policy_dialect="fabric")
    sql = "SELECT company, SUM(amount) AS sum_amount FROM demo.sales GROUP BY company"
    def saved(text):
        return f"def generate_df(ds_clients, excel_files):\n    return ds_clients['sales'].execute_query({text!r})"
    assert saved_read(saved(sql), {"sales": client}) == (client, sql)
    with pytest.raises(ValueError):
        saved_read(saved(sql.replace("AS sum_amount", "AS private_caption")), {"sales": client})


@pytest.mark.parametrize("dialect", ["fabric", "tsql", "postgres", "oracle"])
def test_reader_filter_values_are_native_binds_separate_from_grants(dialect):
    from app.data_sources.fast.rls import Identity
    table = "DEMO.SALES" if dialect == "oracle" else "demo.sales"
    key = "COMPANY" if dialect == "oracle" else "company"
    policy = CompanyPolicy.model_validate({"tables": [
        {"table": table, "company_column": key, "row_attribute": "roles"}
    ]})
    value = "requested-region"
    identity = Identity(user_id="member", role_names={"authorized-company"})
    sql = f"SELECT * FROM {table} WHERE {key} = :choice"
    stmt, binds = protect_query(sql, policy, "member", dialect=dialect, identity=identity, query_values={"choice": value})
    assert value not in stmt and "authorized-company" not in stmt
    assert set(binds.values() if isinstance(binds, dict) else binds) == {value, "authorized-company"}
    with pytest.raises(ValueError):
        protect_query(sql, policy, "member", dialect=dialect, identity=identity)


def test_table_allowed_without_row_filter_returns_every_row_and_keeps_column_limits(policy):
    """An "all rows" rule makes a table readable while the policy stays closed to unlisted tables."""
    open_rule = {"table": "demo.products", "columns": {"name": None, "price": ["finance@example.com"]}}
    mixed = CompanyPolicy.model_validate({**policy.model_dump(), "tables": [*policy.model_dump()["tables"], open_rule]})
    unfiltered_only = CompanyPolicy.model_validate({"tables": [open_rule]})
    with sqlite3.connect(":memory:") as db:
        db.create_function("CONCAT", 2, lambda a, b: str(a if a is not None else "") + b)
        db.create_collation("Latin1_General_100_BIN2_UTF8", lambda a, b: (a > b) - (a < b))
        db.executescript("""
            ATTACH ':memory:' AS demo;
            CREATE TABLE demo.products(name TEXT, price INTEGER, cost INTEGER);
            CREATE TABLE demo.sales(company INTEGER, amount INTEGER);
            CREATE TABLE demo.access_map(employee TEXT, company INTEGER, source TEXT);
            INSERT INTO demo.products VALUES ('a',1,9),('b',2,8),('c',3,7);
            INSERT INTO demo.sales VALUES (101,10),(202,90);
            INSERT INTO demo.access_map VALUES ('reader@example.com',101,'sales');
        """)
        for configured in (mixed, unfiltered_only):
            for viewer in ("reader@example.com", "finance@example.com", "nobody@example.com"):
                statement, params = protect_query("SELECT * FROM demo.products", configured, viewer)
                rows = db.execute(statement, params).fetchall()
                assert len(rows) == 3
                assert len(rows[0]) == (2 if viewer == "finance@example.com" else 1)
                assert "cost" not in statement
        # Filtered tables in the same policy still filter.
        statement, params = protect_query("SELECT company FROM demo.sales", mixed, "reader@example.com")
        assert db.execute(statement, params).fetchall() == [(101,)]
    # Tables with no rule at all stay outside the policy.
    with pytest.raises(ValueError):
        protect_query("SELECT * FROM demo.sales", unfiltered_only, "reader@example.com")


@pytest.mark.parametrize("rule", [
    {"table": "demo.products", "row_attribute": "custom.regions"},
    {"table": "demo.products", "source": "products"},
])
def test_row_sources_require_a_filter_column(rule):
    with pytest.raises(ValueError):
        CompanyPolicy.model_validate({"tables": [rule]})


def _param_db():
    db = sqlite3.connect(":memory:")
    db.create_function("CONCAT", 2, lambda a, b: str(a if a is not None else "") + b)
    db.create_collation("Latin1_General_100_BIN2_UTF8", lambda a, b: (a > b) - (a < b))
    db.executescript("""
        ATTACH ':memory:' AS demo;
        CREATE TABLE demo.sales(company INTEGER, carrier TEXT, amount INTEGER);
        CREATE TABLE demo.access_map(employee TEXT, company INTEGER, source TEXT);
        INSERT INTO demo.sales VALUES (101,'111',1),(101,'222',2),(101,'333',4),(202,'111',8);
        INSERT INTO demo.access_map VALUES ('one',101,'sales');
    """)
    return db


@pytest.mark.parametrize("sql, value, expected", [
    # Optional single value: None means all.
    ("WHERE (:c IS NULL OR carrier = :c)", None, 7),
    ("WHERE (:c IS NULL OR carrier = :c)", "111", 1),
    ("WHERE :c IS NOT NULL AND carrier = :c", "222", 2),
    # List value, bare and optional.
    ("WHERE carrier IN :c", ["111", "333"], 5),
    ("WHERE carrier IN :c", "222", 2),
    ("WHERE carrier IN :c", [], 0),
    ("WHERE (:c IS NULL OR carrier IN :c)", None, 7),
    ("WHERE (:c IS NULL OR carrier IN :c)", ["222"], 2),
    ("WHERE (:c IS NULL OR carrier IN :c)", [], 7),
    ("WHERE carrier IN (:c, '333')", "111", 5),
])
def test_in_and_is_null_parameters_still_filter_by_grant(policy, sql, value, expected):
    with _param_db() as db:
        statement, binds = protect_query(f"SELECT SUM(amount) FROM demo.sales {sql}", policy, "one",
                                         query_values={"c": value})
        assert "111" not in statement and "222" not in statement
        total = db.execute(statement, binds).fetchone()[0] or 0
        # Company 202's row (carrier 111, amount 8) never shows up.
        assert total == expected


@pytest.mark.parametrize("sql", [
    "SELECT SUM(amount) FROM demo.sales WHERE :c IN (carrier)",            # param on the left of IN
    "SELECT :c IS NULL FROM demo.sales",                                   # outside WHERE
    "SELECT SUM(amount) FROM demo.sales GROUP BY carrier HAVING carrier IN :c",
    "SELECT SUM(amount) FROM demo.sales WHERE carrier = :c",               # list where a scalar goes
])
def test_parameter_positions_stay_bounded(policy, sql):
    with pytest.raises(ValueError):
        protect_query(sql, policy, "one", query_values={"c": ["x"]})


@pytest.mark.parametrize("sql, values, fragment", [
    ("SELECT SUM(amount) FROM demo.sales WHERE :c IN (carrier)", {"c": "1"}, "Parameter :c can't be used there"),
    ("SELECT SUM(amount) FROM demo.sales WHERE amount + :c > 1", {"c": 1}, "Parameter :c can't be used there"),
    ("SELECT :c FROM demo.sales", {"c": "1"}, "column IN :c, or :c IS NULL"),
    ("SELECT SUM(amount) FROM demo.sales GROUP BY carrier HAVING carrier IN :c", {"c": ["1"]}, "Use it only in WHERE"),
])
def test_misplaced_parameter_refusal_names_the_parameter(policy, sql, values, fragment):
    from app.data_sources.fabric_company_rls import PolicyRefusal
    with pytest.raises(PolicyRefusal) as refused:
        protect_query(sql, policy, "one", query_values=values)
    message = str(refused.value)
    assert fragment in message
    assert "PLACEHOLDER" not in message and "FIELD" not in message
