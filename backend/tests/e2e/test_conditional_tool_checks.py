"""Conditional tools join the tool list only once there is something to act on.

edit_artifact needs an artifact (not a doc), edit_doc a doc, edit_note a note,
read_query a query result (create_data's visualization), describe_entity a
saved query on the conversation's agents. Checked against the real database
(AgentV2._unmet_conditions); a tool is never hidden because a check failed.
"""
import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.ai.agent_v2 import AgentV2
from app.dependencies import async_session_maker
from app.models.note import Note
from app.models.query import Query
from app.models.report import Report
from app.models.visualization import Visualization
from app.models.widget import Widget
from tests.fixtures.artifact import seed_artifact

ALL = {"edit_artifact", "edit_doc", "edit_note", "read_query", "describe_entity"}


class _Agent:
    _unmet_conditions = AgentV2._unmet_conditions
    _run_agent_ids = AgentV2._run_agent_ids

    def __init__(self, db, report):
        self.db = db
        self.report = report
        self.organization = SimpleNamespace(id=report.organization_id)
        self.head_completion = None
        self.data_sources = []


@pytest.fixture
def report_row(test_client, create_user, login_user, whoami, create_report):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org = whoami(token)["organizations"][0]["id"]
    return create_report(user_token=token, org_id=org)["id"]


def _unmet(report_id, seed=None):
    async def run():
        async with async_session_maker() as db:
            report = await db.get(Report, report_id)
            if seed is not None:
                await seed(db, report)
                await db.commit()
            return await _Agent(db, report)._unmet_conditions(ALL)
    return asyncio.run(run())


async def _page(db, report):
    await seed_artifact(db, report_id=report.id, user_id=report.user_id,
                        organization_id=report.organization_id, mode="page")


async def _doc(db, report):
    await seed_artifact(db, report_id=report.id, user_id=report.user_id,
                        organization_id=report.organization_id, mode="doc", title="Memo")


async def _note(db, report):
    # Notes are written by the agent's create_note tool; there is no API.
    db.add(Note(report_id=report.id, organization_id=report.organization_id,
                user_id=report.user_id, title="n", content="remember this"))


async def _query(db, report):
    # Queries and visualizations come from create_data; there is no CRUD API.
    suffix = uuid.uuid4().hex[:8]
    widget = Widget(title=f"W {suffix}", slug=f"w-{suffix}", report_id=report.id)
    db.add(widget)
    await db.flush()
    query = Query(title=f"Q {suffix}", report_id=report.id, widget_id=widget.id,
                  organization_id=report.organization_id, user_id=report.user_id, parameters=[])
    db.add(query)
    await db.flush()
    db.add(Visualization(title=f"Q {suffix}", status="success", report_id=report.id,
                         query_id=query.id, view={"type": "table"}))


@pytest.mark.e2e
def test_an_empty_conversation_has_nothing_for_any_conditional_tool(report_row):
    assert _unmet(report_row) == ALL


@pytest.mark.e2e
@pytest.mark.parametrize("seed,now_met", [
    (_page, {"edit_artifact"}),
    (_doc, {"edit_doc"}),
    (_note, {"edit_note"}),
    (_query, {"read_query"}),
])
def test_each_tool_is_offered_once_its_object_exists(report_row, seed, now_met):
    """And only that one: a doc does not make edit_artifact useful, nor a page edit_doc."""
    assert _unmet(report_row, seed) == ALL - now_met


@pytest.mark.e2e
def test_another_conversations_objects_do_not_count(report_row, create_report, test_client):
    other = asyncio.run(_other_report(report_row))
    _unmet(other, _page)
    _unmet(other, _query)
    assert _unmet(report_row) == ALL


async def _other_report(report_id):
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        other = Report(title="other", slug=f"o-{uuid.uuid4().hex[:8]}", status="draft",
                       organization_id=report.organization_id, user_id=report.user_id)
        db.add(other)
        await db.commit()
        return str(other.id)


@pytest.mark.e2e
def test_a_failed_check_hides_nothing(report_row):
    async def run():
        async with async_session_maker() as db:
            report = await db.get(Report, report_row)
            agent = _Agent(db, report)

            class _Broken:
                async def execute(self, *a, **k):
                    raise RuntimeError("db down")

                async def scalar(self, *a, **k):
                    raise RuntimeError("db down")

            agent.db = _Broken()
            return await agent._unmet_conditions(ALL)
    assert asyncio.run(run()) == set()
