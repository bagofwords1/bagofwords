"""Connecting a share of Windows event logs gives the agent an `events` SQL relation."""

import asyncio
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
from app.dependencies import async_session_maker
from app.models.data_source import DataSource
from app.models.organization import Organization
from app.models.user import User
from app.services.data_source_service import DataSourceService
from tests.e2e.test_network_dir_incremental_e2e import _poll_until_terminal

pytest.importorskip("evtx")
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "evtx"


def test_event_logs_on_a_share_reach_agent_sql(
    create_user,
    login_user,
    whoami,
    create_connection,
    create_domain_from_connection,
    test_client,
    tmp_path,
):
    shutil.copy(FIXTURES / "system-sample.evtx", tmp_path / "System.evtx")
    shutil.copy(FIXTURES / "classic.evtx", tmp_path / "Application.evtx")
    (tmp_path / "LocaleMetaData").mkdir()
    shutil.copy(FIXTURES / "LocaleMetaData" / "classic_1033.MTA", tmp_path / "LocaleMetaData" / "Application_1033.MTA")
    (tmp_path / "ticket.txt").write_text("web app froze")
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    conn = create_connection(
        name="Server logs",
        type="network_dir",
        config={"root_path": str(tmp_path), "index_mode": "fulltext"},
        credentials={},
        user_token=token,
        org_id=org_id,
    )
    assert _poll_until_terminal(test_client, conn["id"], headers)["status"] == "completed"
    agent = create_domain_from_connection(name="Logs", connection_id=conn["id"], user_token=token, org_id=org_id)
    result = test_client.get(f"/api/data_sources/{agent['id']}/full_schema?page=1", headers=headers)
    assert result.status_code == 200, result.text
    assert {t["name"] for t in result.json()["tables"]} == {"indexed_files", "events"}

    async def query_agent():
        async with async_session_maker() as db:
            source = (
                await db.execute(
                    select(DataSource).options(selectinload(DataSource.connections)).where(DataSource.id == agent["id"])
                )
            ).scalar_one()
            caller = (await db.execute(select(User).where(User.email == user["email"]))).scalar_one()
            org = await db.get(Organization, org_id)
            context = await SchemaContextBuilder(db, [source], org, report=None, user=caller).build(with_stats=False)
            schemas = {t.name: t for t in context.data_sources[0].tables}
            assert {"time_created", "event_id", "provider", "message", "event_data"} <= {
                c.name for c in schemas["events"].columns
            }
            client = (await DataSourceService().construct_clients(db, source, caller))[source.name]
            coverage = client.execute_query("SELECT file_id, status FROM indexed_files")
            assert dict(coverage.itertuples(index=False, name=None)) == {
                "System.evtx": "ready",
                "Application.evtx": "ready",
            }
            counts = client.execute_query("SELECT log_file, count(*) AS n, count(message) AS m FROM events GROUP BY 1")
            assert {r.log_file: (r.n, r.m) for r in counts.itertuples()} == {
                "System.evtx": (80, 0),
                "Application.evtx": (4, 3),
            }

    asyncio.run(query_agent())
