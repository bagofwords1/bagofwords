"""Refresh-on-view (POST /r/{id}/rerun) refreshes the dashboard that is open,
and stays out of the way of readers who never see the owner's rows.

Promised here:

  * Scope: the rerun covers the queries of the dashboard version open on the
    page. A conversation can hold several dashboards (or a newer version made
    after sharing); refreshing "the newest dashboard in the conversation"
    instead ran — and failed — queries the person on the page never sees, and
    filed those failures under that other dashboard.
  * Readers whose snapshot is withheld (viewer identity on a user-scoped
    source, or RLS) run their own queries. The owner-credential rerun shows
    them nothing, and it marks every reader's own results stale, so each open
    cost the owner's rerun plus a second run of the reader's own. It is
    skipped for them, as /d/{ref}/refresh already does; the owner opening the
    page still refreshes.
"""
import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.dependencies import async_session_maker
from app.models.dashboard_refresh_run import DashboardRefreshRun
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.visualization import Visualization
from app.models.widget import Widget
from tests.e2e.rbac.test_viewer_run_shared_artifacts import (
    _attach_source_with_connection,
    _headers,
    _public_step,
    _shared_report,
)
from tests.fixtures.artifact import seed_artifact

GOOD_CODE = """
def generate_df(ds_clients, excel_files):
    import pandas as pd
    return pd.DataFrame({"month": ["2024-01", "2024-02"], "revenue": [10, 20]})
"""


def _run(coro):
    return asyncio.run(coro)


async def _add_queries(db, report, n, tag):
    """`n` queries of the report, each with a default step and a chart;
    returns (viz_ids, step_ids).

    Seeded directly: queries, steps and charts come from the agent's
    completion flow, which has no public CRUD API (same approach as
    _seed_artifact_graph in test_viewer_run_shared_artifacts.py)."""
    viz_ids, step_ids = [], []
    for i in range(n):
        suffix = uuid.uuid4().hex[:8]
        widget = Widget(title=f"{tag}{i}", slug=f"{tag}{i}-{suffix}", report_id=str(report.id))
        db.add(widget)
        await db.flush()
        query = Query(title=f"{tag} {i}", report_id=str(report.id), widget_id=widget.id,
                      organization_id=report.organization_id, user_id=report.user_id)
        db.add(query)
        await db.flush()
        step = Step(title=f"{tag} {i}", slug=f"{tag}-{i}-{suffix}", status="success",
                    widget_id=widget.id, query_id=query.id, code=GOOD_CODE, data=None)
        db.add(step)
        await db.flush()
        query.default_step_id = step.id
        viz = Visualization(title=f"{tag} {i}", status="success", report_id=str(report.id),
                            query_id=query.id, view={"type": "bar_chart"})
        db.add(viz)
        await db.flush()
        viz_ids.append(str(viz.id))
        step_ids.append(str(step.id))
    return viz_ids, step_ids


async def _two_dashboards(report_id: str) -> dict:
    """The conversation's shared dashboard (two charts) and a second, newer
    dashboard made in the same conversation (one chart of its own)."""
    async with async_session_maker() as db:
        report = await db.get(Report, report_id)
        a_viz, a_steps = await _add_queries(db, report, 2, "Shared")
        b_viz, b_steps = await _add_queries(db, report, 1, "Newer")
        now = datetime.utcnow()
        common = dict(report_id=report_id, user_id=report.user_id, organization_id=report.organization_id)
        shared = await seed_artifact(db, **common, title="Shared dashboard",
                                     content={"code": "function App() {}", "visualization_ids": a_viz},
                                     created_at=now + timedelta(minutes=1))
        newer = await seed_artifact(db, **common, title="Newer dashboard",
                                    content={"code": "function App() {}", "visualization_ids": b_viz},
                                    created_at=now + timedelta(minutes=2))
        await db.commit()
        return {
            "shared_version": str(shared.id), "shared_artifact": str(shared.artifact_id), "shared_steps": a_steps,
            "newer_version": str(newer.id), "newer_artifact": str(newer.artifact_id), "newer_steps": b_steps,
        }


async def _step_data(step_ids):
    async with async_session_maker() as db:
        return {sid: (await db.get(Step, sid)).data for sid in step_ids}


async def _history_dashboards(report_id: str) -> list[str]:
    async with async_session_maker() as db:
        rows = (await db.execute(
            select(DashboardRefreshRun.artifact_id).where(
                DashboardRefreshRun.report_id == report_id, DashboardRefreshRun.trigger == "view")
        )).scalars().all()
        return [str(r) for r in rows]


def _open(test_client, report_id, user=None, artifact_id=None):
    url = f"/api/r/{report_id}/rerun" + (f"?artifact_id={artifact_id}" if artifact_id else "")
    headers = _headers(user["token"]) if user else {}
    resp = test_client.post(url, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _turn_off_refresh_on_view(artifact_id: str):
    from app.models.artifact import Artifact
    async with async_session_maker() as db:
        (await db.get(Artifact, artifact_id)).refresh_on_view = False
        await db.commit()


@pytest.mark.e2e
@pytest.mark.parametrize("named_by", ["version", "dashboard"])
@pytest.mark.parametrize("opener", ["owner", "viewer"])
def test_refresh_on_view_reruns_the_open_dashboard_not_the_newest_one(
    opener, named_by, test_client, create_report, bootstrap_admin, invite_user_to_org,
):
    _, owner, viewer, report, _ = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=0,
    )
    seeded = _run(_two_dashboards(report["id"]))

    body = _open(test_client, report["id"], {"owner": owner, "viewer": viewer}[opener],
                 artifact_id=seeded[f"shared_{'version' if named_by == 'version' else 'artifact'}"])

    assert body["skipped"] is False, body
    assert body["steps_total"] == 2, body
    assert body["steps_succeeded"] == 2, body
    data = _run(_step_data(seeded["shared_steps"] + seeded["newer_steps"]))
    assert all((data[s] or {}).get("rows") for s in seeded["shared_steps"])
    assert not (data[seeded["newer_steps"][0]] or {}).get("rows"), \
        "the newer dashboard, not open on the page, was refreshed"
    # The run is filed under the dashboard that was open.
    assert _run(_history_dashboards(report["id"])) == [seeded["shared_artifact"]]


@pytest.mark.e2e
def test_refresh_on_view_ignores_a_version_of_another_conversation(
    test_client, create_report, bootstrap_admin, invite_user_to_org,
):
    _, owner, viewer, report, _ = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=0,
    )
    seeded = _run(_two_dashboards(report["id"]))
    _, _, _, other, _ = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=0,
    )
    foreign = _run(_two_dashboards(other["id"]))

    body = _open(test_client, report["id"], viewer, artifact_id=foreign["shared_version"])

    # A guard on the new parameter: not this conversation's, so the request
    # falls back to this conversation's own dashboard and nothing of the other
    # conversation runs under this owner's credentials.
    assert body["skipped"] is False, body
    assert body["steps_total"] == 1, body
    data = _run(_step_data(foreign["shared_steps"] + foreign["newer_steps"]))
    assert not any((d or {}).get("rows") for d in data.values())


@pytest.mark.e2e
def test_refresh_on_view_never_runs_a_named_dashboard_that_does_not_refresh_when_opened(
    test_client, create_report, bootstrap_admin, invite_user_to_org,
):
    _, owner, viewer, report, _ = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=0,
    )
    seeded = _run(_two_dashboards(report["id"]))
    _run(_turn_off_refresh_on_view(seeded["shared_artifact"]))

    body = _open(test_client, report["id"], viewer, artifact_id=seeded["shared_version"])

    # The page shows it, its owner turned "refresh when opened" off: nothing
    # runs -- neither it nor another dashboard of the conversation.
    assert body["skipped"] is True, body
    data = _run(_step_data(seeded["shared_steps"] + seeded["newer_steps"]))
    assert not any((d or {}).get("rows") for d in data.values()), body


@pytest.mark.e2e
@pytest.mark.parametrize("code_reaches_it", [False, True])
def test_refresh_on_view_without_attached_sources_asks_what_each_query_reaches(
    code_reaches_it, test_client, create_report, bootstrap_admin, invite_user_to_org,
):
    """A conversation with no attached source runs on the organization's. A
    user-scoped source elsewhere in the organization withholds nothing from a
    reader of queries that never reach it, so their open still refreshes."""
    from tests.e2e.rbac.test_viewer_run_shared_artifacts import _name_source_in_step_code

    _, _, viewer, report, _ = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=2,
    )
    personal = _run(_attach_source_with_connection(report["id"], "user_required", attach=False))
    shared = _run(_attach_source_with_connection(report["id"], "system_only", attach=False))
    # Code that names no source by key counts as reaching every one; the
    # queries name the one they run on, as generated code does.
    _run(_name_source_in_step_code(report["id"], personal if code_reaches_it else shared))

    body = _open(test_client, report["id"], viewer)

    assert body["skipped"] is code_reaches_it, body


async def _step_reaches(step_id: str, data_source_id: str):
    from app.models.data_source import DataSource
    from tests.e2e.rbac.test_viewer_run_shared_artifacts import _source_key_reference

    async with async_session_maker() as db:
        name = (await db.get(DataSource, data_source_id)).name
        step = await db.get(Step, step_id)
        step.code = _source_key_reference(name) + (step.code or "")
        await db.commit()


@pytest.mark.e2e
def test_refresh_on_view_runs_when_any_chart_shows_readers_the_snapshot(
    test_client, create_report, bootstrap_admin, invite_user_to_org,
):
    """One chart on a user-scoped source (withheld), one on a shared source
    (shown): the reader sees the second one's snapshot, so their open keeps
    it fresh."""
    _, _, viewer, report, seeded = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=2,
    )
    personal = _run(_attach_source_with_connection(report["id"], "user_required", attach=False))
    shared = _run(_attach_source_with_connection(report["id"], "system_only", attach=False))
    _run(_step_reaches(seeded["step_ids"][0], personal))
    _run(_step_reaches(seeded["step_ids"][1], shared))

    body = _open(test_client, report["id"], viewer)

    assert body["skipped"] is False, body
    assert body["steps_total"] == 2, body


@pytest.mark.e2e
def test_refresh_on_view_runs_for_readers_when_the_owner_shares_their_view(
    test_client, create_report, bootstrap_admin, invite_user_to_org,
):
    """Creator mode: the owner shares their own credential's rows, so readers
    see the snapshot and their open refreshes it."""
    from tests.e2e.rbac.test_viewer_run_shared_artifacts import _set_artifact_visibility

    _, owner, viewer, report, _ = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=2,
    )
    _run(_attach_source_with_connection(report["id"], "user_required"))
    _set_artifact_visibility(test_client, report["id"], owner, "internal", run_identity="creator")

    body = _open(test_client, report["id"], viewer)

    assert body["skipped"] is False, body
    assert body["steps_succeeded"] == 2, body


@pytest.mark.e2e
def test_refresh_on_view_skipped_for_a_reader_whose_snapshot_is_withheld(
    test_client, create_report, bootstrap_admin, invite_user_to_org,
):
    admin, owner, viewer, report, seeded = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org,
        visibility="internal", n_queries=2,
    )
    _run(_attach_source_with_connection(report["id"], "user_required"))
    qid = seeded["query_ids"][0]

    # The reader runs the dashboard as themselves…
    resp = test_client.post(f"/api/r/{report['id']}/run", headers=_headers(viewer["token"]))
    assert resp.status_code == 200, resp.json()
    assert _public_step(test_client, report["id"], qid, token=viewer["token"])["viewer_result"]["status"] == "success"

    # …then the page's refresh-on-view fires: the owner's rows are never shown
    # to them, so it does not run, and their own results survive.
    body = _open(test_client, report["id"], viewer)
    assert body["skipped"] is True, body
    assert body["steps_total"] == 0
    step = _public_step(test_client, report["id"], qid, token=viewer["token"])
    assert step["viewer_result"]["status"] == "success"
    assert not step["viewer_result"].get("stale"), "refresh-on-view marked the reader's own results stale"

    # An anonymous visitor of a public link sees no owner rows either.
    resp = test_client.put(
        f"/api/reports/{report['id']}/visibility/artifact", json={"visibility": "public"},
        headers=_headers(owner["token"], admin["org_id"]),
    )
    assert resp.status_code == 200, resp.json()
    assert _open(test_client, report["id"])["skipped"] is True

    # The owner sees the snapshot: their open still refreshes it.
    body = _open(test_client, report["id"], owner)
    assert body["skipped"] is False, body
    assert body["steps_succeeded"] == 2
