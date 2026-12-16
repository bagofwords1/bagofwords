"""E2E: the background tool routes (status / stop / "Run in background").

docs/design/background-tool-execution.md §4.5, §4.6, §4.8. The rows are seeded
the way the agent writes them; the routes, permissions, services and DB run for
real. The detach itself (the runner noticing the stamps) is covered in
tests/unit/test_background_tools.py and in the live loop
(docs/feedback-loops/2026-12-14-background-tools.md).

Access contract:
  * status: exactly who may read the report's conversation
    (GET /api/reports/{id}/completions); 404 for a row of another report or org.
  * stop / background: create_reports, and the caller started the run or owns
    the report; 404 otherwise (ids don't leak), mirroring the completion stop.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import uuid

import pytest

from app.dependencies import async_session_maker
from app.models.agent_execution import AgentExecution
from app.models.completion import Completion
from app.models.tool_execution import ToolExecution
from tests.e2e.org_isolation._cast import two_orgs  # noqa: F401  (fixture)


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _url(report_id, te_id, action):
    return f"/api/reports/{report_id}/tool_executions/{te_id}/{action}"


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


async def _seed_run(report_id, org_id, user_id, *, trigger_source=None):
    async with async_session_maker() as db:
        head = Completion(report_id=report_id, user_id=user_id, role="user", status="success",
                          prompt={"content": "count orders"}, completion={}, turn_index=0,
                          trigger_source=trigger_source)
        db.add(head)
        await db.flush()
        system = Completion(report_id=report_id, user_id=user_id, role="system", status="in_progress",
                            prompt={}, completion={}, parent_id=str(head.id), turn_index=0,
                            trigger_source=trigger_source)
        db.add(system)
        await db.flush()
        ae = AgentExecution(completion_id=str(system.id), organization_id=org_id, user_id=user_id,
                            report_id=report_id, status="in_progress")
        db.add(ae)
        await db.commit()
        return str(ae.id)


async def _seed_row(ae_id, **values):
    async with async_session_maker() as db:
        fields = dict(tool_name="create_data", arguments_json={"title": "Orders"},
                      status="in_progress", started_at=_now() - dt.timedelta(seconds=75),
                      backgroundable=True)
        fields.update(values)
        te = ToolExecution(agent_execution_id=ae_id, **fields)
        db.add(te)
        await db.commit()
        return str(te.id)


async def _get_row(te_id):
    async with async_session_maker() as db:
        return await db.get(ToolExecution, te_id)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def world(test_client, two_orgs, whoami, create_report):
    """Org A: an admin with a report and a run, and a plain member. Org B:
    an unrelated admin."""
    org_id, owner_token = two_orgs["a_org"], two_orgs["a_token"]
    report = create_report(title="Orders by region", user_token=owner_token, org_id=org_id, data_sources=[])
    ae_id = _run(_seed_run(report["id"], org_id, two_orgs["a_id"]))

    class W:
        pass

    w = W()
    w.client, w.org_id, w.report_id, w.ae_id = test_client, org_id, report["id"], ae_id
    w.owner_token, w.owner_id = owner_token, two_orgs["a_id"]
    w.owner = _h(owner_token, org_id)
    w.member = _h(two_orgs["a_member_token"], org_id)
    w.member_id = two_orgs["a_member_id"]
    w.other_org = _h(two_orgs["b_token"], two_orgs["b_org"])
    return w


@pytest.mark.e2e
def test_status_reports_progress_and_elapsed_without_the_result(world):
    te_id = _run(_seed_row(world.ae_id, status="background", background_at=_now(),
                           background_reason="wait_elapsed", wake_on_finish=True,
                           progress_json={"done": 12400, "total": 40000, "unit": "rows"},
                           result_json={"data": {"rows": [[1]]}}))
    r = world.client.get(_url(world.report_id, te_id, "status"), headers=world.owner)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "background"
    assert body["backgroundable"] is True
    assert body["progress"] == {"done": 12400, "total": 40000, "unit": "rows"}
    assert body["elapsed_ms"] >= 75_000
    assert body["background_reason"] == "wait_elapsed"
    assert "result_json" not in body and "data" not in body


@pytest.mark.e2e
def test_owner_moves_a_running_step_to_the_background(world):
    te_id = _run(_seed_row(world.ae_id))
    r = world.client.post(_url(world.report_id, te_id, "background"), headers=world.owner)
    assert r.status_code == 200, r.text
    assert r.json()["background_requested"] is True
    assert _run(_get_row(te_id)).background_requested_at is not None
    # Idempotent: a second click is accepted and changes nothing.
    first = _run(_get_row(te_id)).background_requested_at
    r = world.client.post(_url(world.report_id, te_id, "background"), headers=world.owner)
    assert r.status_code == 200
    assert _run(_get_row(te_id)).background_requested_at == first


@pytest.mark.e2e
def test_owner_stops_a_background_step(world):
    te_id = _run(_seed_row(world.ae_id, status="background", background_at=_now(), wake_on_finish=True))
    r = world.client.post(_url(world.report_id, te_id, "stop"), headers=world.owner)
    assert r.status_code == 200, r.text
    assert r.json()["stop_requested"] is True
    assert _run(_get_row(te_id)).stop_requested_at is not None


@pytest.mark.e2e
@pytest.mark.parametrize("values,action", [
    ({"backgroundable": False}, "background"),            # not a backgroundable tool
    ({"status": "background"}, "background"),             # already in the background
    ({"status": "success", "completed_at": _now()}, "background"),
    ({"status": "success", "completed_at": _now()}, "stop"),  # nothing left to stop
    ({"backgroundable": False}, "stop"),
])
def test_actions_that_do_not_apply_are_409(world, values, action):
    te_id = _run(_seed_row(world.ae_id, **values))
    r = world.client.post(_url(world.report_id, te_id, action), headers=world.owner)
    assert r.status_code == 409, r.text
    row = _run(_get_row(te_id))
    assert row.background_requested_at is None and row.stop_requested_at is None


@pytest.mark.e2e
@pytest.mark.parametrize("trigger_source", ["scheduled", "tool_job", "wait"])
def test_unattended_runs_cannot_be_moved_by_a_button(world, trigger_source):
    ae_id = _run(_seed_run(world.report_id, world.org_id, world.owner_id,
                           trigger_source=trigger_source))
    te_id = _run(_seed_row(ae_id))
    r = world.client.post(_url(world.report_id, te_id, "background"), headers=world.owner)
    assert r.status_code == 409, r.text
    assert _run(_get_row(te_id)).background_requested_at is None


@pytest.mark.e2e
def test_member_without_report_access_sees_nothing_and_changes_nothing(world):
    te_id = _run(_seed_row(world.ae_id))
    r = world.client.get(_url(world.report_id, te_id, "status"), headers=world.member)
    assert r.status_code in (403, 404), r.text
    for action in ("background", "stop"):
        r = world.client.post(_url(world.report_id, te_id, action), headers=world.member)
        assert r.status_code in (403, 404), (action, r.text)
    row = _run(_get_row(te_id))
    assert row.background_requested_at is None and row.stop_requested_at is None


@pytest.mark.e2e
@pytest.mark.parametrize("share", [False, True])
def test_status_access_follows_conversation_access(world, set_visibility, share):
    """Whoever may read the report's conversation may read its runs' status;
    stop and "Run in background" stay with the run's owner either way."""
    if share:
        set_visibility(world.report_id, "conversation", "shared", user_token=world.owner_token,
                       org_id=world.org_id, shared_user_ids=[world.member_id])
    te_id = _run(_seed_row(world.ae_id))
    conv = world.client.get(f"/api/reports/{world.report_id}/completions", headers=world.member)
    r = world.client.get(_url(world.report_id, te_id, "status"), headers=world.member)
    assert (r.status_code == 200) == (conv.status_code == 200), (r.status_code, conv.status_code)
    for action in ("background", "stop"):
        r = world.client.post(_url(world.report_id, te_id, action), headers=world.member)
        assert r.status_code in (403, 404), (action, r.text)
    row = _run(_get_row(te_id))
    assert row.background_requested_at is None and row.stop_requested_at is None


@pytest.mark.e2e
def test_row_of_another_report_is_404(world, create_report):
    other = create_report(title="Other", user_token=world.owner_token,
                          org_id=world.org_id, data_sources=[])
    te_id = _run(_seed_row(world.ae_id))
    for method, action in (("get", "status"), ("post", "background"), ("post", "stop")):
        r = getattr(world.client, method)(_url(other["id"], te_id, action), headers=world.owner)
        assert r.status_code == 404, (action, r.text)


@pytest.mark.e2e
def test_another_org_cannot_reach_the_row(world):
    te_id = _run(_seed_row(world.ae_id))
    # Their own org header, org A's report and row ids.
    for method, action in (("get", "status"), ("post", "background"), ("post", "stop")):
        r = getattr(world.client, method)(_url(world.report_id, te_id, action), headers=world.other_org)
        assert r.status_code in (403, 404), (action, r.text)
    row = _run(_get_row(te_id))
    assert row.background_requested_at is None and row.stop_requested_at is None
