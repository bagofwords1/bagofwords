"""Run against dedicated, pre-seeded databases using two authenticated reader identities."""

import json
import os

import pytest

from app.data_sources.fabric_company_rls import CompanyPolicy, protect_query
from app.data_sources.fast.rls import Identity


@pytest.mark.parametrize("kind", ["postgresql", "mssql", "oracledb"])
def test_native_reader_projection_and_row_scope(kind):
    config = os.getenv(f"BOW_ACCESS_{kind.upper()}")
    if not config:
        pytest.skip(f"Requires dedicated {kind} sales fixture")
    from app.schemas.data_source_registry import resolve_client_class

    credentials = json.loads(config)
    table = os.environ[f"BOW_ACCESS_{kind.upper()}_TABLE"]
    column = str.upper if kind == "oracledb" else str.lower
    company, amount = column("company"), column("amount")
    rule = dict(
        table=table,
        company_column=company,
        row_attribute="custom.companies",
        columns={company: None, amount: {"source": "roles", "values": ["finance"]}},
    )
    policy = CompanyPolicy.model_validate(dict(tables=[rule]))
    for employee, companies, roles, expected in [
        ("one@example.com", ["101"], set(), [("101",)]),
        ("two@example.com", ["202"], {"finance"}, [("202", 90)]),
        ("three@example.com", [], set(), []),
    ]:
        client = resolve_client_class("MSSQL" if kind == "mssql" else kind)(**credentials)
        client.validate_company_policy(policy)
        identity = Identity(
            user_id=employee, email=employee, role_names=roles, custom_attributes={"companies": companies}
        )
        client.bind_company_reader(policy, employee, identity)
        frame = client.execute_query(f"SELECT * FROM {table}")
        assert list(frame.itertuples(index=False, name=None)) == expected
        if not roles:
            with pytest.raises(ValueError):
                client.execute_query(f"SELECT {amount} FROM {table}")


@pytest.mark.parametrize("kind", ["postgresql", "mssql", "oracledb"])
def test_committed_entitlement_revocation(kind):
    config = os.getenv(f"BOW_ACCESS_{kind.upper()}")
    if not config or os.getenv("BOW_ACCESS_MUTABLE_FIXTURE") != "1":
        pytest.skip("Requires a disposable, writable entitlement fixture")
    from sqlalchemy import text
    from app.schemas.data_source_registry import resolve_client_class

    client_type = resolve_client_class("MSSQL" if kind == "mssql" else kind)
    cfg = json.loads(config)
    table = os.environ[f"BOW_ACCESS_{kind.upper()}_TABLE"]
    column = str.upper if kind == "oracledb" else str.lower
    grants = table.split(".")[0] + "." + column("bow_test_grants")
    company, amount = column("company"), column("amount")
    policy = CompanyPolicy.model_validate(
        dict(
            grants_table=grants,
            employee_column=column("employee"),
            company_column=company,
            source_column=column("source_name"),
            tables=[
                dict(
                    table=table,
                    company_column=company,
                    source="sales",
                    columns={company: None, amount: ["two@example.com"]},
                )
            ],
        )
    )
    operator = client_type(**cfg)
    one, two = (client_type(**cfg) for _ in range(2))
    for client, viewer in ((one, "one@example.com"), (two, "two@example.com")):
        client.validate_company_policy(policy)
        client.bind_company_reader(policy, viewer)
    query = f"SELECT * FROM {table}"
    assert one.execute_query(query).values.tolist() == [["101"]]
    assert two.execute_query(query).values.tolist() == [["202", 90]]
    with operator.connect() as conn:
        conn.execute(text(f"DELETE FROM {grants} WHERE employee=:viewer"), {"viewer": "one@example.com"})
        conn.commit()
    try:
        assert one.execute_query(query).empty
        assert not one.has_company_grant(policy.tables[0])
        assert two.has_company_grant(policy.tables[0])
        assert two.execute_query(query).values.tolist() == [["202", 90]]
    finally:
        with operator.connect() as conn:
            conn.execute(text(f"INSERT INTO {grants} VALUES (:viewer, '101', 'sales')"), {"viewer": "one@example.com"})
            conn.commit()


@pytest.mark.parametrize("column_type", ["uniqueidentifier", "varchar(36)"])
def test_native_guid_grant_principal_matches_only_its_owner(column_type):
    """A GUID has native identity semantics, while a text principal remains case-sensitive."""
    from uuid import uuid4
    from sqlalchemy import text
    from app.schemas.data_source_registry import resolve_client_class

    config = os.getenv("BOW_ACCESS_MSSQL")
    if not config or os.getenv("BOW_ACCESS_MUTABLE_FIXTURE") != "1":
        pytest.skip("Requires disposable SQL Server")
    client = resolve_client_class("MSSQL")(**json.loads(config))
    table = os.environ["BOW_ACCESS_MSSQL_TABLE"]
    grants = f"{table.split('.')[0]}.access_{uuid4().hex}"
    guid = "abcd2345-0078-406b-b313-a7614a4e86eb"
    with client.connect() as conn:
        conn.execute(text(f"CREATE TABLE {grants} (principal {column_type}, company varchar(20))"))
        conn.execute(text(f"INSERT INTO {grants} VALUES (:principal, '101')"), {"principal": guid.upper()})
        conn.commit()
    try:
        policy = CompanyPolicy.model_validate(dict(
            grants_table=grants, employee_column="principal", company_column="company",
            grant_principal="custom.keys", tables=[dict(table=table, company_column="company")],
        ))
        for values, match in (([guid], column_type == "uniqueidentifier"), ([guid.upper()], True),
                              ([str(uuid4()), guid], column_type == "uniqueidentifier"), ([str(uuid4())], False)):
            reader = resolve_client_class("MSSQL")(**json.loads(config))
            identity = Identity(user_id="test", custom_attributes={"keys": values})
            reader.bind_company_reader(policy, "reader", identity)
            assert reader.has_company_grant(policy.tables[0]) is match
            query = f"SELECT company FROM {table}"
            assert reader.execute_query(query).values.tolist() == ([["101"]] if match else [])
            # Exercise the Fabric compiler's UTF-8 collation on the same T-SQL engine.
            statement, params = protect_query(query, policy, "reader", identity=identity, dialect="fabric")
            with client.connect() as conn:
                assert conn.exec_driver_sql(statement, params).scalars().all() == (["101"] if match else [])
    finally:
        with client.connect() as conn:
            conn.execute(text(f"DROP TABLE {grants}"))
            conn.commit()


TSQL_ANALYTICS = [
    "SELECT COUNT(*) n FROM {t} WHERE private_note = N'הערה' OR private_note LIKE N'%note%'",
    "SELECT CAST(amount AS decimal(18, 2)) a, CAST(private_note AS nvarchar(50)) n, CAST(company AS varchar(max)) c "
    "FROM {t} ORDER BY amount",
    "SELECT CONVERT(int, company) c, CONVERT(varchar(10), GETDATE(), 120) d, TRY_CONVERT(int, private_note) p, "
    "TRY_CAST(private_note AS int) q FROM {t} ORDER BY TRY_CONVERT(int, company), amount",
    "SELECT ISNULL(private_note, N'-') n, COALESCE(private_note, company) c FROM {t} ORDER BY amount",
    "SELECT COUNT(*) n FROM {t} WHERE GETDATE() >= DATEFROMPARTS(2025, 1, 1)",
    "SELECT EOMONTH(DATEFROMPARTS(2025, 2, 1)) m, SUM(amount) s FROM {t}",
    "SELECT company, STRING_AGG(CAST(amount AS varchar(20)), ',') WITHIN GROUP (ORDER BY amount) a FROM {t} "
    "GROUP BY company",
    "SELECT DATEDIFF(day, DATEFROMPARTS(2025, 1, 1), DATEFROMPARTS(2025, 3, 1)) + amount d, "
    "DATENAME(month, DATEFROMPARTS(2025, 3, 1)) m FROM {t} ORDER BY amount",
    "SELECT CHARINDEX('0', company) i, STUFF(company, 1, 1, 'x') s, CONCAT_WS('-', company, amount) k, "
    "REPLICATE('0', 3) z, POWER(amount, 2) p, SIGN(amount) g, ISNUMERIC(company) n, PATINDEX('%1%', company) x "
    "FROM {t} ORDER BY amount",
    "SELECT TOP 5 amount [סכום], COUNT(*) OVER () total FROM {t} ORDER BY amount DESC",
]


@pytest.mark.parametrize("template", TSQL_ANALYTICS)
def test_tsql_analytics_answers_over_the_readers_rows(template):
    """Ordinary T-SQL (N'...', sized casts, CONVERT, ISNULL, date and string
    functions) runs on SQL Server and answers over the reader's company only."""
    config = os.getenv("BOW_ACCESS_MSSQL")
    if not config:
        pytest.skip("Requires dedicated mssql sales fixture")
    from app.schemas.data_source_registry import resolve_client_class

    table = os.environ["BOW_ACCESS_MSSQL_TABLE"]
    policy = CompanyPolicy.model_validate({"tables": [
        {"table": table, "company_column": "company", "row_attribute": "custom.companies"}]})
    reader = resolve_client_class("MSSQL")(**json.loads(config))
    identity = Identity(user_id="one@example.com", email="one@example.com", custom_attributes={"companies": ["101"]})
    reader.bind_company_reader(policy, "one@example.com", identity)
    operator = resolve_client_class("MSSQL")(**json.loads(config))
    mine = operator.execute_query(template.format(t=f"(SELECT * FROM {table} WHERE company = '101') s"))
    assert not mine.empty

    def rows(frame):  # NaN never equals itself
        return frame.astype(object).where(frame.notna(), None).values.tolist()

    assert rows(reader.execute_query(template.format(t=table))) == rows(mine)
