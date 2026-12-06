"""Per-tile chart runs on the conversation's dashboard (/reports/{id}).

`POST /api/reports/{id}/runs` queues one job per chart: the owner's refresh
writes the shared rows (one step per job, as /rerun does for all of them),
a reader's run writes their own rows (step_user_results), never the shared
ones. Opening the page as the owner queues nothing (the owner sees the
shared rows). History: the owner sees everyone's jobs, a reader their own.

Jobs run inline (BOW_RUN_JOBS_INLINE): the runner's rows and guards without
its background loop.
"""
import asyncio
import uuid

import pytest
from sqlalchemy import select

from app.dependencies import async_session_maker
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.step_user_result import StepUserResult
from app.models.visualization import Visualization
from app.models.widget import Widget
from tests.fixtures.artifact import seed_artifact

STEP_CODE = """
def generate_df(ds_clients, excel_files):
    import pandas as pd
    return pd.DataFrame({"month": ["2024-01", "2024-02"], "revenue": [10, 20]})
"""


def _run(coro):
    return asyncio.run(coro)


async def _seed(report_id: str, charts: int = 2) -> dict:
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        org_id, user_id = report.organization_id, report.user_id
        viz_ids, step_ids, query_ids = [], [], []
        for i in range(charts):
            widget = Widget(title=f"W{i} {suffix}", slug=f"w{i}-{suffix}", report_id=report_id)
            db.add(widget)
            await db.flush()
            query = Query(title=f"Q{i}", report_id=report_id, widget_id=widget.id,
                          organization_id=org_id, user_id=user_id)
            db.add(query)
            await db.flush()
            step = Step(title=f"Chart {i}", slug=f"s{i}-{suffix}", status="success", widget_id=widget.id,
                        query_id=query.id, code=STEP_CODE, data=None)
            db.add(step)
            await db.flush()
            query.default_step_id = step.id
            viz = Visualization(title=f"Viz {i}", status="success", report_id=report_id, query_id=query.id,
                                view={"type": "bar_chart"})
            db.add(viz)
            await db.flush()
            viz_ids.append(str(viz.id))
            step_ids.append(str(step.id))
            query_ids.append(str(query.id))
        artifact = await seed_artifact(
            db, report_id=report_id, user_id=user_id, organization_id=org_id, mode="page", title="Dashboard",
            content={"code": "function App() {}", "visualization_ids": viz_ids})
        await db.commit()
        return {"step_ids": step_ids, "query_ids": query_ids, "artifact_id": str(getattr(artifact, "id", artifact))}


async def _step_data(step_id):
    async with async_session_maker() as db:
        return (await db.get(Step, step_id)).data


async def _user_rows(step_ids):
    async with async_session_maker() as db:
        return (await db.execute(select(StepUserResult.step_id, StepUserResult.user_id, StepUserResult.status)
                                 .where(StepUserResult.step_id.in_(step_ids)))).all()


@pytest.fixture
def inline(monkeypatch):
    monkeypatch.setenv("BOW_RUN_JOBS_INLINE", "1")


@pytest.fixture
def two_members(create_user, login_user, whoami, test_client):
    owner = create_user()
    owner_token = login_user(owner["email"], owner["password"])
    org_id = whoami(owner_token)["organizations"][0]["id"]
    viewer_email = f"viewer_{uuid.uuid4().hex[:6]}@test.com"
    test_client.post(f"/api/organizations/{org_id}/members",
                     json={"organization_id": org_id, "email": viewer_email, "role": "member"},
                     headers={"Authorization": f"Bearer {owner_token}", "X-Organization-Id": str(org_id)})
    viewer = create_user(email=viewer_email, password="test123")
    viewer_token = login_user(viewer_email, "test123")
    return {
        "org_id": org_id,
        "owner": {"Authorization": f"Bearer {owner_token}", "X-Organization-Id": str(org_id)},
        "viewer": {"Authorization": f"Bearer {viewer_token}", "X-Organization-Id": str(org_id)},
        "owner_token": owner_token,
        "viewer_email": viewer["email"],
    }


@pytest.mark.e2e
def test_the_owners_refresh_is_one_job_per_chart_and_writes_the_shared_rows(
        create_report, two_members, test_client, inline):
    m = two_members
    report = create_report(title="Jobs", user_token=m["owner_token"], org_id=m["org_id"], data_sources=[])
    seeded = _run(_seed(report["id"]))
    base = f"/api/reports/{report['id']}/runs"

    opened = test_client.post(base, json={"tab_id": "t", "trigger": "open"}, headers=m["owner"])
    assert opened.status_code == 200, opened.text
    assert opened.json()["jobs"] == [] and opened.json()["owner"] is True

    resp = test_client.post(base, json={"tab_id": "t", "trigger": "refresh"}, headers=m["owner"])
    assert resp.status_code == 200, resp.text
    jobs = resp.json()["jobs"]
    assert sorted(j["step_id"] for j in jobs) == sorted(seeded["step_ids"])
    assert {j["status"] for j in jobs} == {"succeeded"} and {j["scope"] for j in jobs} == {"report"}
    for sid in seeded["step_ids"]:
        assert [r["month"] for r in _run(_step_data(sid))["rows"]] == ["2024-01", "2024-02"]
    assert _run(_user_rows(seeded["step_ids"])) == []


@pytest.mark.e2e
def test_a_readers_run_writes_their_own_rows(create_report, two_members, set_visibility, test_client, inline):
    m = two_members
    report = create_report(title="Jobs", user_token=m["owner_token"], org_id=m["org_id"], data_sources=[])
    seeded = _run(_seed(report["id"]))
    set_visibility(report["id"], "artifact", "internal", user_token=m["owner_token"], org_id=m["org_id"])
    base = f"/api/reports/{report['id']}/runs"

    resp = test_client.post(base, json={"tab_id": "v", "trigger": "open"}, headers=m["viewer"])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["owner"] is False and {j["status"] for j in body["jobs"]} == {"succeeded"}
    assert len(body["jobs"]) == 2
    rows = _run(_user_rows(seeded["step_ids"]))
    assert {(r.step_id, r.status) for r in rows} == {(s, "success") for s in seeded["step_ids"]}
    assert all(_run(_step_data(s)) is None for s in seeded["step_ids"])  # the shared rows are untouched

    # Their results are fresh: opening again queues nothing.
    assert test_client.post(base, json={"tab_id": "v"}, headers=m["viewer"]).json()["jobs"] == []

    snap = test_client.get(f"{base}?tab_id=v", headers=m["viewer"])
    assert snap.status_code == 200 and len(snap.json()["jobs"]) == 2

    owner_history = test_client.get(f"{base}/history", headers=m["owner"]).json()
    assert owner_history["everyone"] is True and len(owner_history["items"]) == 2
    mine = test_client.get(f"{base}/history", headers=m["viewer"]).json()
    assert mine["everyone"] is False and len(mine["items"]) == 2


@pytest.mark.e2e
def test_a_private_report_refuses_others(create_report, two_members, test_client, inline):
    m = two_members
    report = create_report(title="Private", user_token=m["owner_token"], org_id=m["org_id"], data_sources=[])
    _run(_seed(report["id"], charts=1))
    base = f"/api/reports/{report['id']}/runs"
    assert test_client.post(base, json={"tab_id": "v"}, headers=m["viewer"]).status_code in (403, 404)
    assert test_client.get(f"{base}/history", headers=m["viewer"]).status_code in (403, 404)
    assert test_client.post(f"/api/reports/{uuid.uuid4()}/runs", json={}, headers=m["owner"]).status_code == 404


@pytest.mark.e2e
def test_a_readers_charts_are_queued_without_waiting_for_their_connections(
        create_report, two_members, set_visibility, test_client, monkeypatch):
    """Queueing only checks who may run: the clients are built by each job.
    A connection that hangs or fails never holds the page's queue call (the
    reader's "Loading your data") -- it fails the charts that need it."""
    from app.services.report_service import ReportService

    monkeypatch.delenv("BOW_RUN_JOBS_INLINE", raising=False)
    built = []

    async def unreachable(self, *args, **kwargs):
        built.append(True)
        raise RuntimeError("connection unreachable")

    monkeypatch.setattr(ReportService, "_viewer_run_clients", unreachable)
    m = two_members
    report = create_report(title="Jobs", user_token=m["owner_token"], org_id=m["org_id"], data_sources=[])
    _run(_seed(report["id"]))
    set_visibility(report["id"], "artifact", "internal", user_token=m["owner_token"], org_id=m["org_id"])
    resp = test_client.post(f"/api/reports/{report['id']}/runs", json={"tab_id": "v", "trigger": "open"},
                            headers=m["viewer"])
    assert resp.status_code == 200, resp.text
    assert [j["status"] for j in resp.json()["jobs"]] == ["queued", "queued"]
    assert built == []


@pytest.mark.e2e
def test_a_reader_with_no_usable_agent_is_refused_before_anything_is_queued(
        create_report, two_members, set_visibility, test_client, monkeypatch):
    """A conversation none of whose agents the reader may use is refused by
    the queue call itself (409), so the gate says why -- not queued charts
    that each fail without a word. Agents are resolved from the database
    only: still no client is built."""
    from fastapi import HTTPException

    from app.ai.tools.implementations import agent_focus_common
    from app.models.dashboard_run_job import DashboardRunJob
    from app.services.report_service import ReportService

    monkeypatch.delenv("BOW_RUN_JOBS_INLINE", raising=False)
    built = []

    async def no_usable_agent(*args, **kwargs):
        raise HTTPException(status_code=409, detail="None of this conversation's agents is available to you")

    async def unreachable(self, *args, **kwargs):
        built.append(True)
        raise RuntimeError("connection unreachable")

    monkeypatch.setattr(agent_focus_common, "resolve_run_agents", no_usable_agent)
    monkeypatch.setattr(ReportService, "_viewer_run_clients", unreachable)
    m = two_members
    report = create_report(title="Jobs", user_token=m["owner_token"], org_id=m["org_id"], data_sources=[])
    _run(_seed(report["id"]))
    set_visibility(report["id"], "artifact", "internal", user_token=m["owner_token"], org_id=m["org_id"])
    resp = test_client.post(f"/api/reports/{report['id']}/runs", json={"tab_id": "v", "trigger": "open"},
                            headers=m["viewer"])
    assert resp.status_code == 409, resp.text
    assert "agents is available" in resp.text
    assert built == []

    async def _jobs():
        async with async_session_maker() as db:
            return (await db.execute(select(DashboardRunJob.id).where(
                DashboardRunJob.scope_id == report["id"]))).all()

    assert _run(_jobs()) == []
