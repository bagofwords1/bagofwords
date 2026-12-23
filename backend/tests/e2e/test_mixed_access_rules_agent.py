"""An agent with one connection under access rules and one without, end to end.

Customer report: an agent holds one connection with access rules and one
without. Every question on the unprotected connection's tables failed: the
generated code read
`ds_clients["Ops Agent:Legacy Warehouse"]` and got a bare
`KeyError: 'Ops Agent:Legacy Warehouse'`, because a run with a protected
client handed the code only the protected clients, while the schema still
showed the unprotected connection.

Now every client of such a run stays reachable. This runs the real path: two
SQLite connections linked to one agent, schema indexed and activated, the
schema context the model reads, and the "New query" preview
(/api/entities/preview), which builds the agent's clients with
construct_clients and runs the code in the sandbox as a chat step does.
"""
import asyncio
import os
import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import selectinload

from app.models.connection import Connection
from app.models.user import User

AGENT = "Ops Agent"
PROTECTED = "Finance Prod"
PLAIN = "Legacy Warehouse"
PLAIN_KEY = f"{AGENT}:{PLAIN}"
PROTECTED_KEY = f"{AGENT}:{PROTECTED}"

READ_BOTH = (
    "import pandas as pd\n"
    "def generate_df(ds_clients, excel_files):\n"
    f"    procs = ds_clients[{PLAIN_KEY!r}].execute_query('SELECT run_id FROM job_runs')\n"
    f"    orders = ds_clients[{PROTECTED_KEY!r}].execute_query('SELECT company, amount FROM orders')\n"
    "    return pd.DataFrame({'procs': [len(procs)], 'orders': [len(orders)]})\n"
)
READ_PLAIN = (
    "def generate_df(ds_clients, excel_files):\n"
    f"    return ds_clients[{PLAIN_KEY!r}].execute_query("
    "'SELECT run_id, status FROM job_runs ORDER BY run_id')\n"
)
LIST_KEYS = (
    "import pandas as pd\n"
    "def generate_df(ds_clients, excel_files):\n"
    "    return pd.DataFrame({'key': sorted(ds_clients.keys())})\n"
)


def _app_engine():
    return create_engine(os.environ["TEST_DATABASE_URL"]
                         .replace("sqlite+aiosqlite:", "sqlite:")
                         .replace("postgresql+asyncpg:", "postgresql:"))


@pytest.fixture
def mixed_agent(test_client, create_user, login_user, whoami, create_connection, refresh_schema, tmp_path):
    password = "LocalFixture123!"
    email = "mixed.admin@example.com"
    create_user(name="mixed.admin", email=email, password=password)
    token = login_user(email, password)
    me = whoami(token)
    org = me["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}

    finance = tmp_path / "finance.db"
    with sqlite3.connect(finance) as db:
        db.executescript("""
            CREATE TABLE orders(company TEXT, amount INTEGER);
            INSERT INTO orders VALUES ('101', 1), ('202', 8);
            CREATE TABLE grants(employee TEXT, company TEXT);
        """)
        db.execute("INSERT INTO grants VALUES (?, '101')", (email,))
    legacy = tmp_path / "legacy.db"
    with sqlite3.connect(legacy) as db:
        db.executescript("""
            CREATE TABLE job_runs(run_id TEXT, status TEXT);
            INSERT INTO job_runs VALUES ('P-1', 'open'), ('P-2', 'closed');
        """)

    protected = create_connection(name=PROTECTED, type="sqlite", config={"database": str(finance)},
                                  user_token=token, org_id=org)
    plain = create_connection(name=PLAIN, type="sqlite", config={"database": str(legacy)},
                              user_token=token, org_id=org)
    resp = test_client.post("/api/data_sources", headers=headers, json={
        "name": AGENT, "connection_ids": [protected["id"], plain["id"]],
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    })
    assert resp.status_code == 200, resp.text
    agent = resp.json()
    refresh_schema(data_source_id=agent["id"], user_token=token, org_id=org)
    resp = test_client.post(f"/api/data_sources/{agent['id']}/bulk_update_tables",
                            json={"action": "activate"}, headers=headers)
    assert resp.status_code == 200, resp.text

    engine = _app_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id == me["id"]).values(is_verified=True))
    engine.dispose()

    def publish_rules():
        """Access rules on the protected connection only."""
        engine = _app_engine()
        with engine.begin() as db:
            db.execute(update(Connection).where(Connection.id == protected["id"]).values(active_company_policy={
                "reader_source": "verified_email", "grants_table": "grants", "employee_column": "employee",
                "company_column": "company", "tables": [{"table": "orders", "company_column": "company"}]}))
        engine.dispose()

    return SimpleNamespace(id=agent["id"], org=org, headers=headers, publish_rules=publish_rules)


def _preview(test_client, agent, code):
    resp = test_client.post("/api/entities/preview", headers=agent.headers,
                            json={"code": code, "data_source_ids": [agent.id]})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _schema_shown_to_the_model(agent):
    from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.organization import Organization

    async def render():
        async with async_session_maker() as db:
            ds = (await db.execute(select(DataSource).options(selectinload(DataSource.connections))
                                   .where(DataSource.id == agent.id))).scalar_one()
            org = await db.get(Organization, agent.org)
            ctx = await SchemaContextBuilder(db, [ds], org, None).build(with_stats=False)
            return ctx.render_combined(top_k_per_ds=50)

    return asyncio.run(render())


@pytest.mark.e2e
def test_without_rules_the_agent_reads_both_connections(test_client, mixed_agent):
    """Control: before any access rule, the unprotected connection answers."""
    keys = _preview(test_client, mixed_agent, LIST_KEYS)
    print("\nkeys without rules:", keys)
    assert PLAIN_KEY in str(keys["data"]) and PROTECTED_KEY in str(keys["data"]), keys

    result = _preview(test_client, mixed_agent, READ_PLAIN)
    assert not result.get("error"), result
    assert "P-1" in str(result["data"]) and "P-2" in str(result["data"]), result


@pytest.mark.e2e
def test_rules_on_one_connection_leave_the_other_reachable(test_client, mixed_agent):
    mixed_agent.publish_rules()

    # The model is shown the unprotected connection and its table...
    schema = _schema_shown_to_the_model(mixed_agent)
    assert PLAIN in schema and "job_runs" in schema

    # ...and the code receives it, next to the protected one.
    keys = _preview(test_client, mixed_agent, LIST_KEYS)
    assert PROTECTED_KEY in str(keys["data"]) and PLAIN_KEY in str(keys["data"]), keys

    result = _preview(test_client, mixed_agent, READ_PLAIN)
    assert not result.get("error"), result
    assert "P-1" in str(result["data"]) and "P-2" in str(result["data"]), result

    # One run reads both; the access rule still filters the protected rows
    # (the reader is granted company 101 only: one of the two orders).
    both = _preview(test_client, mixed_agent, READ_BOTH)
    assert not both.get("error"), both
    row = both["data"]["rows"][0]
    assert (row["procs"], row["orders"]) == (2, 1), both
