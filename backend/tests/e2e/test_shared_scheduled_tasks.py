"""Shared scheduled tasks: an admin publishes, each person turns it on for themselves.

The contract under test:
- only a full admin publishes, edits or deletes a shared task;
- it is off for everyone until a person turns it on, and only the people (or
  groups) it is shared with — or everyone, for 'internal' — can see it;
- a person's runs execute AS that person, in a report they own;
- a person's own time of day survives the admin editing the task;
- someone it is no longer shared with stops running it.

The agent run is stubbed (CompletionService.create_completion recorded) and
invoked directly with force=True, like test_scheduled_spawn_routing.py.
"""
import asyncio
import uuid

import pytest
from tests.fixtures.http import auth_headers as _headers


def _org_with_member(test_client, create_user, login_user, whoami):
    admin = create_user()
    admin_token = login_user(admin["email"], admin["password"])
    info = whoami(admin_token)
    org_id = info["organizations"][0]["id"]
    member_email = f"member_{uuid.uuid4().hex[:8]}@test.com"
    test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": member_email, "role": "member"},
        headers=_headers(admin_token, org_id),
    )
    create_user(email=member_email, password="test123")
    member_token = login_user(member_email, "test123")
    return {
        "org_id": org_id,
        "admin_token": admin_token, "admin_id": info["id"],
        "member_token": member_token, "member_id": whoami(member_token)["id"],
    }


def _invite(test_client, create_user, login_user, whoami, ctx):
    email = f"other_{uuid.uuid4().hex[:8]}@test.com"
    test_client.post(
        f"/api/organizations/{ctx['org_id']}/members",
        json={"organization_id": ctx["org_id"], "email": email, "role": "member"},
        headers=_headers(ctx["admin_token"], ctx["org_id"]),
    )
    create_user(email=email, password="test123")
    token = login_user(email, "test123")
    return token, whoami(token)["id"]


def _publish(test_client, ctx, **overrides):
    body = {
        "title": "Morning sales",
        "prompt": {"content": "Summarize yesterday's sales"},
        "cron_schedule": "0 8 * * 1-5",
        "visibility": "shared",
        "user_ids": [ctx["member_id"]],
    }
    body.update(overrides)
    resp = test_client.post("/api/shared-scheduled-tasks", json=body,
                            headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    return resp.json()


def _list(test_client, token, org_id):
    resp = test_client.get("/api/shared-scheduled-tasks", headers=_headers(token, org_id))
    assert resp.status_code == 200, resp.json()
    return {t["id"]: t for t in resp.json()["tasks"]}


def _enroll(test_client, token, org_id, task_id, **body):
    return test_client.put(f"/api/shared-scheduled-tasks/{task_id}/enrollment", json=body,
                           headers=_headers(token, org_id))


def _stub_agent_run(monkeypatch, calls):
    from app.models.completion import Completion
    from app.services.completion_service import CompletionService

    async def fake_create_completion(self, db, report_id, completion_data,
                                     current_user, organization, background=False, **kw):
        calls.append({"report_id": str(report_id), "user_id": str(current_user.id),
                      "content": completion_data.prompt.content})
        db.add(Completion(
            prompt={"content": completion_data.prompt.content},
            completion={"content": "done"}, model="stub", report_id=str(report_id),
            turn_index=0, role="system", status="success", user_id=str(current_user.id),
        ))
        await db.commit()
        return None

    monkeypatch.setattr(CompletionService, "create_completion", fake_create_completion)


def _run(sp_id):
    from app.services.scheduled_prompt_service import scheduled_prompt_service
    asyncio.run(scheduled_prompt_service.scheduled_run_prompt(sp_id, force=True))


def _personal_row(sp_id):
    from app.dependencies import async_session_maker
    from app.models.scheduled_prompt import ScheduledPrompt

    async def _get():
        async with async_session_maker() as db:
            return await db.get(ScheduledPrompt, sp_id)
    return asyncio.run(_get())


def _report_owner(report_id):
    from app.dependencies import async_session_maker
    from app.models.report import Report

    async def _get():
        async with async_session_maker() as db:
            return str((await db.get(Report, report_id)).user_id)
    return asyncio.run(_get())


@pytest.mark.e2e
def test_only_admin_publishes_and_edits(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    member = _headers(ctx["member_token"], ctx["org_id"])

    resp = test_client.post("/api/shared-scheduled-tasks", json={
        "title": "x", "prompt": {"content": "x"}, "cron_schedule": "0 8 * * *",
    }, headers=member)
    assert resp.status_code == 403

    task = _publish(test_client, ctx)
    assert test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"title": "mine"},
                           headers=member).status_code == 403
    assert test_client.delete(f"/api/shared-scheduled-tasks/{task['id']}",
                              headers=member).status_code == 403
    # The member still sees it, without management rights or the share list.
    seen = _list(test_client, ctx["member_token"], ctx["org_id"])[task["id"]]
    assert seen["can_manage"] is False
    assert "user_ids" not in seen


@pytest.mark.e2e
@pytest.mark.parametrize("cron", ["*/15 * * * *", "0 * * * *", "not a cron", "61 8 * * *", "0 8 31 2 *", "0 0 8 * * *"])
def test_shared_task_needs_fixed_time_of_day(test_client, create_user, login_user, whoami, cron):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    resp = test_client.post("/api/shared-scheduled-tasks", json={
        "title": "x", "prompt": {"content": "x"}, "cron_schedule": cron,
    }, headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 400
    assert _list(test_client, ctx["admin_token"], ctx["org_id"]) == {}


@pytest.mark.e2e
def test_visible_only_to_those_it_is_shared_with(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    other_token, _ = _invite(test_client, create_user, login_user, whoami, ctx)
    task = _publish(test_client, ctx)

    assert task["id"] in _list(test_client, ctx["member_token"], ctx["org_id"])
    assert task["id"] not in _list(test_client, other_token, ctx["org_id"])
    assert _enroll(test_client, other_token, ctx["org_id"], task["id"], is_active=True).status_code == 404

    # 'internal' opens it to the whole organization.
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"visibility": "internal"},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert task["id"] in _list(test_client, other_token, ctx["org_id"])


@pytest.mark.e2e
def test_off_until_turned_on_and_runs_as_the_person(
    monkeypatch, test_client, create_user, login_user, whoami,
):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)

    # Publishing turned nothing on.
    seen = _list(test_client, ctx["member_token"], ctx["org_id"])[task["id"]]
    assert seen["enrollment"] is None

    resp = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True)
    assert resp.status_code == 200, resp.json()
    enrollment = resp.json()["enrollment"]
    assert enrollment["is_active"] is True
    assert _report_owner(enrollment["report_id"]) == ctx["member_id"]

    calls = []
    _stub_agent_run(monkeypatch, calls)
    _run(enrollment["scheduled_prompt_id"])
    assert len(calls) == 1
    assert calls[0]["user_id"] == ctx["member_id"]
    assert calls[0]["content"] == "Summarize yesterday's sales"
    # Every run lands in a fresh report the person owns.
    assert calls[0]["report_id"] != enrollment["report_id"]
    assert _report_owner(calls[0]["report_id"]) == ctx["member_id"]

    # Turning it off stops scheduled fires.
    resp = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=False)
    assert resp.json()["enrollment"]["is_active"] is False
    from app.services.scheduled_prompt_service import scheduled_prompt_service
    asyncio.run(scheduled_prompt_service.scheduled_run_prompt(enrollment["scheduled_prompt_id"]))
    assert len(calls) == 1


@pytest.mark.e2e
def test_personal_time_survives_admin_edits(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    sp_id = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                    is_active=True, personal_time="07:30").json()["enrollment"]["scheduled_prompt_id"]
    assert _personal_row(sp_id).cron_schedule == "30 7 * * 1-5"

    resp = test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={
        "cron_schedule": "0 9 * * 1", "prompt": {"content": "Weekly sales"},
    }, headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    row = _personal_row(sp_id)
    assert row.cron_schedule == "30 7 * * 1"   # admin's days, the person's time
    assert row.prompt["content"] == "Weekly sales"

    # Clearing it goes back to the task's own time.
    _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], personal_time=None)
    assert _personal_row(sp_id).cron_schedule == "0 9 * * 1"

    assert _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                   personal_time="25:00").status_code == 400


@pytest.mark.e2e
def test_personal_copy_cannot_be_edited_directly(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    e = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                is_active=True).json()["enrollment"]
    resp = test_client.put(
        f"/api/reports/{e['report_id']}/scheduled-prompts/{e['scheduled_prompt_id']}",
        json={"prompt": {"content": "something else"}},
        headers=_headers(ctx["member_token"], ctx["org_id"]),
    )
    assert resp.status_code == 400
    assert _personal_row(e["scheduled_prompt_id"]).prompt["content"] == "Summarize yesterday's sales"

    # Pausing and resuming from the ordinary task list still works.
    url = f"/api/reports/{e['report_id']}/scheduled-prompts/{e['scheduled_prompt_id']}"
    h = _headers(ctx["member_token"], ctx["org_id"])
    assert test_client.put(url, json={"is_active": False}, headers=h).status_code == 200
    assert _personal_row(e["scheduled_prompt_id"]).is_active is False
    assert test_client.put(url, json={"is_active": True}, headers=h).status_code == 200

    # ...and once it is no longer shared with them, their copy is gone.
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"user_ids": []},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert test_client.put(url, json={"is_active": True}, headers=h).status_code == 404


@pytest.mark.e2e
def test_unshared_or_deleted_stops_running(monkeypatch, test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    other_token, other_id = _invite(test_client, create_user, login_user, whoami, ctx)
    task = _publish(test_client, ctx, user_ids=[ctx["member_id"], other_id])
    mine = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                   is_active=True).json()["enrollment"]["scheduled_prompt_id"]
    theirs = _enroll(test_client, other_token, ctx["org_id"], task["id"],
                     is_active=True).json()["enrollment"]["scheduled_prompt_id"]

    # Removing the other member from the share removes their copy at once.
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"user_ids": [ctx["member_id"]]},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert _personal_row(theirs).is_active is False
    assert _personal_row(theirs).deleted_at is not None
    assert _personal_row(mine).is_active is True
    assert _enroll(test_client, other_token, ctx["org_id"], task["id"], is_active=True).status_code == 404

    # A run checks again, even if something turned the copy back on.
    calls = []
    _stub_agent_run(monkeypatch, calls)
    _run(theirs)
    assert calls == []

    # Deleting the task turns every copy off.
    test_client.delete(f"/api/shared-scheduled-tasks/{task['id']}",
                       headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert _personal_row(mine).is_active is False
    assert task["id"] not in _list(test_client, ctx["member_token"], ctx["org_id"])


@pytest.mark.e2e
def test_share_with_group(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    group = test_client.post(f"/api/organizations/{ctx['org_id']}/groups", json={"name": "Sales"},
                             headers=_headers(ctx["admin_token"], ctx["org_id"]))
    if group.status_code == 402:
        pytest.skip("Enterprise license required for groups")
    assert group.status_code == 200, group.json()
    group_id = group.json()["id"]
    test_client.post(f"/api/organizations/{ctx['org_id']}/groups/{group_id}/members",
                     json={"user_id": ctx["member_id"]},
                     headers=_headers(ctx["admin_token"], ctx["org_id"]))

    task = _publish(test_client, ctx, user_ids=[], group_ids=[group_id])
    assert task["id"] in _list(test_client, ctx["member_token"], ctx["org_id"])
    assert _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                   is_active=True).status_code == 200


def _list_view(test_client, token, org_id, view):
    resp = test_client.get("/api/shared-scheduled-tasks", params={"view": view},
                           headers=_headers(token, org_id))
    assert resp.status_code == 200, resp.json()
    return {t["id"]: t for t in resp.json()["tasks"]}


@pytest.mark.e2e
def test_mine_versus_shared_with_me(test_client, create_user, login_user, whoami):
    """Like dashboards: the publisher finds the task among their own, the
    people it is shared with under 'shared with me' with its publisher named."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)

    admin_mine = _list_view(test_client, ctx["admin_token"], ctx["org_id"], "mine")
    assert task["id"] in admin_mine
    assert admin_mine[task["id"]]["enrolled_count"] == 0
    assert task["id"] not in _list_view(test_client, ctx["admin_token"], ctx["org_id"], "shared_with_me")

    member_shared = _list_view(test_client, ctx["member_token"], ctx["org_id"], "shared_with_me")
    assert task["id"] in member_shared
    assert member_shared[task["id"]]["shared_by"]
    assert task["id"] not in _list_view(test_client, ctx["member_token"], ctx["org_id"], "mine")

    # Shared with everyone: still the publisher's own, not "shared with" them.
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"visibility": "internal"},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert task["id"] not in _list_view(test_client, ctx["admin_token"], ctx["org_id"], "shared_with_me")


@pytest.mark.e2e
def test_publisher_can_turn_it_on_without_sharing_with_themselves(
    monkeypatch, test_client, create_user, login_user, whoami,
):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)  # shared with the member only
    resp = _enroll(test_client, ctx["admin_token"], ctx["org_id"], task["id"], is_active=True)
    assert resp.status_code == 200, resp.json()
    sp_id = resp.json()["enrollment"]["scheduled_prompt_id"]

    calls = []
    _stub_agent_run(monkeypatch, calls)
    _run(sp_id)
    assert [c["user_id"] for c in calls] == [ctx["admin_id"]]

    # Editing the share list does not turn the publisher's own copy off.
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"user_ids": []},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert _personal_row(sp_id).is_active is True


def _own_task(test_client, create_report, ctx, **body):
    report = create_report(title="Weekly revenue", user_token=ctx["admin_token"], org_id=ctx["org_id"])
    payload = {"prompt": {"content": "Summarize weekly revenue"}, "cron_schedule": "0 9 * * 1"}
    payload.update(body)
    resp = test_client.post(f"/api/reports/{report['id']}/scheduled-prompts", json=payload,
                            headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    return resp.json()


def _share_body(ctx, sp, **overrides):
    body = {"title": "Weekly revenue", "prompt": sp["prompt"], "cron_schedule": sp["cron_schedule"],
            "visibility": "shared", "user_ids": [ctx["member_id"]]}
    body.update(overrides)
    return body


@pytest.mark.e2e
def test_share_an_existing_task(test_client, create_user, login_user, whoami, create_report):
    """Create first, share after: the task keeps running for its owner as
    their own copy, and the member can turn it on for themselves."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    sp = _own_task(test_client, create_report, ctx)
    resp = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                            headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    task = resp.json()

    row = _personal_row(sp["id"])
    assert row.template_id == task["id"]
    assert row.is_active is True
    assert row.cron_schedule == "0 9 * * 1"
    mine = _list_view(test_client, ctx["admin_token"], ctx["org_id"], "mine")[task["id"]]
    assert mine["enrollment"]["scheduled_prompt_id"] == sp["id"]
    assert mine["enrolled_count"] == 1
    assert task["id"] in _list_view(test_client, ctx["member_token"], ctx["org_id"], "shared_with_me")

    again = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                             headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert again.status_code == 400


@pytest.mark.e2e
def test_share_refuses_a_schedule_without_a_fixed_time(test_client, create_user, login_user, whoami, create_report):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    sp = _own_task(test_client, create_report, ctx, cron_schedule="*/15 * * * *")
    resp = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}",
                            json=_share_body(ctx, sp, cron_schedule="*/15 * * * *"),
                            headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 400
    assert _personal_row(sp["id"]).template_id is None


@pytest.mark.e2e
def test_share_takes_the_edit_window_as_it_stands(test_client, create_user, login_user, whoami, create_report):
    """Sharing saves the window's edits in the same step: a one-time task
    becomes recurring on the schedule sent, and email recipients other than
    the admin are dropped (each person gets only their own results)."""
    from datetime import datetime, timedelta, timezone
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    sp = _own_task(test_client, create_report, ctx, cron_schedule=None,
                   run_once_at=(datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                   notification_subscribers=[{"type": "email", "address": "boss@example.com"}])
    resp = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}",
                            json=_share_body(ctx, sp, cron_schedule="0 7 * * 1-5", title="Renamed",
                                             prompt={"content": "edited in the window"}),
                            headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    row = _personal_row(sp["id"])
    assert row.run_once_at is None and row.cron_schedule == "0 7 * * 1-5"
    assert row.title == "Renamed" and row.prompt["content"] == "edited in the window"
    assert row.notification_subscribers == [{"type": "user", "id": ctx["admin_id"]}]


@pytest.mark.e2e
def test_only_an_admin_shares_their_own_task(test_client, create_user, login_user, whoami, create_report):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    report = create_report(title="Mine", user_token=ctx["member_token"], org_id=ctx["org_id"])
    sp = test_client.post(f"/api/reports/{report['id']}/scheduled-prompts",
                          json={"prompt": {"content": "x"}, "cron_schedule": "0 9 * * 1"},
                          headers=_headers(ctx["member_token"], ctx["org_id"])).json()
    # A member cannot share it...
    assert test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                            headers=_headers(ctx["member_token"], ctx["org_id"])).status_code == 403
    # ...and an admin cannot share someone else's.
    assert test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                            headers=_headers(ctx["admin_token"], ctx["org_id"])).status_code == 404


@pytest.mark.e2e
def test_stop_sharing_keeps_the_owners_task(test_client, create_user, login_user, whoami, create_report):
    """Switching back to 'only me': the others' copies stop, the owner's task
    goes back to an ordinary one and keeps running."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    sp = _own_task(test_client, create_report, ctx)
    task = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                            headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    member_copy = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                          is_active=True).json()["enrollment"]["scheduled_prompt_id"]

    resp = test_client.delete(f"/api/shared-scheduled-tasks/{task['id']}", params={"owner_copy": "keep"},
                              headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 204
    owner = _personal_row(sp["id"])
    assert owner.template_id is None and owner.is_active is True and owner.deleted_at is None
    assert _personal_row(member_copy).deleted_at is not None
    # It is an ordinary task again: editable as one.
    resp = test_client.put(f"/api/reports/{sp['report_id']}/scheduled-prompts/{sp['id']}",
                           json={"prompt": {"content": "edited"}}, headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200


@pytest.mark.e2e
def test_delete_removes_the_owners_copy_too(test_client, create_user, login_user, whoami, create_report):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    sp = _own_task(test_client, create_report, ctx)
    task = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                            headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    test_client.delete(f"/api/shared-scheduled-tasks/{task['id']}", headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert _personal_row(sp["id"]).deleted_at is not None


@pytest.mark.e2e
def test_owner_gets_a_copy_without_turning_it_on(test_client, create_user, login_user, whoami):
    """The publisher opens their task from their own list, so they get a copy
    (switched off) on request; someone else asking to turn it off gets none."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    resp = _enroll(test_client, ctx["admin_token"], ctx["org_id"], task["id"], is_active=False)
    assert resp.status_code == 200
    e = resp.json()["enrollment"]
    assert e is not None and e["is_active"] is False
    member = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=False).json()
    assert member["enrollment"] is None


@pytest.mark.e2e
def test_shared_again_gets_a_fresh_copy(test_client, create_user, login_user, whoami):
    """Unshared, the member's copy leaves their list; shared again, turning it
    on gives them a new one that works."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    first = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                    is_active=True).json()["enrollment"]["scheduled_prompt_id"]
    admin = _headers(ctx["admin_token"], ctx["org_id"])
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"user_ids": []}, headers=admin)
    listed = test_client.get("/api/scheduled-prompts", headers=_headers(ctx["member_token"], ctx["org_id"])).json()
    assert first not in [x["id"] for x in listed["scheduled_prompts"]]

    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"user_ids": [ctx["member_id"]]}, headers=admin)
    again = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True)
    assert again.status_code == 200
    second = again.json()["enrollment"]["scheduled_prompt_id"]
    assert second != first and _personal_row(second).is_active is True



@pytest.mark.e2e
def test_publishers_model_pick_is_not_forced_on_others(test_client, create_user, login_user, whoami):
    """The admin's own copy keeps the model they picked; someone else's copy
    runs on their own default model (they may have no grant for it)."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx, prompt={"content": "x", "model_id": "some-model", "reasoning_effort": "high"})
    mine = _enroll(test_client, ctx["admin_token"], ctx["org_id"], task["id"], is_active=True).json()
    theirs = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True).json()
    assert _personal_row(mine["enrollment"]["scheduled_prompt_id"]).prompt.get("model_id") == "some-model"
    other = _personal_row(theirs["enrollment"]["scheduled_prompt_id"]).prompt
    assert "model_id" not in other and "reasoning_effort" not in other
    assert other["content"] == "x"


@pytest.mark.e2e
def test_share_keeps_the_tasks_own_agents(test_client, create_user, login_user, whoami, create_report,
                                          create_data_source, dynamic_sqlite_db):
    """Shared without naming agents (e.g. through the API), a task keeps the
    agents it had rather than falling back to its report's."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    ds = create_data_source(name="Own agent", type="sqlite", config={"database": dynamic_sqlite_db},
                            credentials={}, user_token=ctx["admin_token"], org_id=ctx["org_id"])
    sp = _own_task(test_client, create_report, ctx, data_source_ids=[ds["id"]])
    body = _share_body(ctx, sp)
    body.pop("data_source_ids", None)
    resp = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=body,
                            headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    assert resp.json()["data_source_ids"] == [ds["id"]]
    assert _personal_row(sp["id"]).data_source_ids == [ds["id"]]


@pytest.mark.e2e
def test_one_live_copy_per_person(test_client, create_user, login_user, whoami):
    """Two copies of one shared task for one person cannot both be live."""
    from sqlalchemy.exc import IntegrityError
    from app.dependencies import async_session_maker
    from app.models.scheduled_prompt import ScheduledPrompt

    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    first = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True).json()["enrollment"]
    # Turning it on again reuses the copy.
    again = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True).json()["enrollment"]
    assert again["scheduled_prompt_id"] == first["scheduled_prompt_id"]

    async def add_duplicate():
        async with async_session_maker() as db:
            db.add(ScheduledPrompt(report_id=first["report_id"], user_id=ctx["member_id"], template_id=task["id"],
                                   prompt={"content": "x"}, cron_schedule="0 8 * * 1-5", is_active=True))
            await db.commit()
    with pytest.raises(IntegrityError):
        asyncio.run(add_duplicate())


@pytest.mark.e2e
def test_hidden_folders_skip_the_run_and_stay_on_the_copy(monkeypatch, test_client, create_user, login_user, whoami):
    """Folders the person cannot see are left out of that run only; the copy
    keeps them for when access comes back."""
    from fastapi import HTTPException
    from app.dependencies import async_session_maker
    from app.models.scheduled_prompt import ScheduledPrompt
    from app.services import folder_service

    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    sp_id = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                    is_active=True).json()["enrollment"]["scheduled_prompt_id"]

    async def set_folders():
        async with async_session_maker() as db:
            row = await db.get(ScheduledPrompt, sp_id)
            row.agent_folder_ids = ["folder-a"]
            await db.commit()
    asyncio.run(set_folders())

    async def hidden(db, org_id, user_id, folder_id):
        raise HTTPException(403, "Folder unavailable")
    monkeypatch.setattr(folder_service, "visible_branch", hidden)
    calls = []
    _stub_agent_run(monkeypatch, calls)
    _run(sp_id)
    # Every folder hidden and no agents of its own: running would mean "every
    # agent I can reach", so the run is skipped and the person is told.
    assert calls == []
    assert _personal_row(sp_id).agent_folder_ids == ["folder-a"]
    notes = test_client.get("/api/notifications", headers=_headers(ctx["member_token"], ctx["org_id"])).json()["items"]
    assert any(n["type"] == "automation_failed" for n in notes)


@pytest.mark.e2e
def test_stop_sharing_saves_edits_or_changes_nothing(test_client, create_user, login_user, whoami, create_report):
    """Back to only me in one step: edits applied and sharing stopped together;
    refused edits leave the task shared and untouched."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    sp = _own_task(test_client, create_report, ctx)
    admin = _headers(ctx["admin_token"], ctx["org_id"])
    task = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                            headers=admin).json()
    member_copy = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                          is_active=True).json()["enrollment"]["scheduled_prompt_id"]

    bad = test_client.post(f"/api/shared-scheduled-tasks/{task['id']}/stop-sharing",
                           json={"cron_schedule": "not a cron"}, headers=admin)
    assert bad.status_code == 400
    assert _personal_row(sp["id"]).template_id == task["id"]
    assert _personal_row(member_copy).deleted_at is None

    ok = test_client.post(f"/api/shared-scheduled-tasks/{task['id']}/stop-sharing",
                          json={"prompt": {"content": "mine again"}}, headers=admin)
    assert ok.status_code == 200, ok.json()
    row = _personal_row(sp["id"])
    assert row.template_id is None and row.prompt["content"] == "mine again" and row.is_active is True
    assert _personal_row(member_copy).deleted_at is not None



def _invite_admin(test_client, create_user, login_user, whoami, ctx):
    email = f"admin2_{uuid.uuid4().hex[:8]}@test.com"
    test_client.post(
        f"/api/organizations/{ctx['org_id']}/members",
        json={"organization_id": ctx["org_id"], "email": email, "role": "admin"},
        headers=_headers(ctx["admin_token"], ctx["org_id"]),
    )
    create_user(email=email, password="test123")
    token = login_user(email, "test123")
    return token, whoami(token)["id"]


@pytest.mark.e2e
def test_another_admin_cannot_take_the_task_from_its_publisher(test_client, create_user, login_user, whoami, create_report):
    """A second admin it is shared with can turn it on, but not edit it, stop
    sharing it or delete it — that would take the publisher's task away."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    other_token, other_id = _invite_admin(test_client, create_user, login_user, whoami, ctx)
    sp = _own_task(test_client, create_report, ctx)
    task = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}",
                            json=_share_body(ctx, sp, user_ids=[other_id]),
                            headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    other = _headers(other_token, ctx["org_id"])
    assert _enroll(test_client, other_token, ctx["org_id"], task["id"], is_active=True).status_code == 200

    assert test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"title": "x"}, headers=other).status_code == 403
    assert test_client.post(f"/api/shared-scheduled-tasks/{task['id']}/stop-sharing", json={}, headers=other).status_code == 403
    assert test_client.delete(f"/api/shared-scheduled-tasks/{task['id']}", params={"owner_copy": "keep"},
                              headers=other).status_code == 403
    publisher_copy = _personal_row(sp["id"])
    assert publisher_copy.deleted_at is None and publisher_copy.template_id == task["id"]
    # It is not theirs to manage, so it is "shared with me" for them.
    seen = _list_view(test_client, other_token, ctx["org_id"], "shared_with_me")
    assert seen[task["id"]]["can_manage"] is False


@pytest.mark.e2e
def test_org_wide_task_notifies_everyone(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    other_token, _ = _invite(test_client, create_user, login_user, whoami, ctx)
    _publish(test_client, ctx, visibility="internal", user_ids=[])

    def shared_notes(token):
        items = test_client.get("/api/notifications", params={"source": "share"},
                                headers=_headers(token, ctx["org_id"])).json()["items"]
        return [n for n in items if n["type"] == "share_scheduled_task"]
    assert len(shared_notes(ctx["member_token"])) == 1
    assert len(shared_notes(other_token)) == 1
    assert shared_notes(ctx["admin_token"]) == []   # not the person who shared it

    # Widening an existing task to the organization tells the people it newly reaches.
    task = _publish(test_client, ctx, title="Second", user_ids=[])
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"visibility": "internal"},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert len(shared_notes(other_token)) == 2


@pytest.mark.e2e
def test_write_responses_show_the_owners_real_state(test_client, create_user, login_user, whoami, create_report):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    sp = _own_task(test_client, create_report, ctx)
    task = test_client.post(f"/api/shared-scheduled-tasks/from-task/{sp['id']}", json=_share_body(ctx, sp),
                            headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    assert task["enrollment"]["scheduled_prompt_id"] == sp["id"]
    assert task["enrollment"]["is_active"] is True
    assert task["enrolled_count"] == 1


@pytest.mark.e2e
def test_list_can_leave_out_copies_of_shared_tasks(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    copy_id = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                      is_active=True).json()["enrollment"]["scheduled_prompt_id"]
    h = _headers(ctx["member_token"], ctx["org_id"])
    with_copies = test_client.get("/api/scheduled-prompts", headers=h).json()
    without = test_client.get("/api/scheduled-prompts", params={"include_shared_copies": False}, headers=h).json()
    assert copy_id in [x["id"] for x in with_copies["scheduled_prompts"]]
    assert copy_id not in [x["id"] for x in without["scheduled_prompts"]]
    assert without["meta"]["total"] == with_copies["meta"]["total"] - 1


@pytest.mark.e2e
def test_task_without_a_publisher_row_still_listed(test_client, create_user, login_user, whoami):
    from app.dependencies import async_session_maker
    from app.models.shared_scheduled_task import SharedScheduledTask

    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)

    async def orphan():
        async with async_session_maker() as db:
            row = await db.get(SharedScheduledTask, task["id"])
            row.created_by = None
            await db.commit()
    asyncio.run(orphan())
    assert task["id"] in _list_view(test_client, ctx["member_token"], ctx["org_id"], "shared_with_me")


@pytest.mark.e2e
def test_losing_the_copy_race_leaves_no_orphan_report(test_client, create_user, login_user, whoami):
    """Two Turn on requests at once: the one that loses takes back the host
    report it made and reuses the winner's copy."""
    from sqlalchemy import func, select
    from sqlalchemy.exc import IntegrityError
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.shared_scheduled_task import SharedScheduledTask
    from app.models.user import User
    from app.services.shared_scheduled_task_service import shared_scheduled_task_service as svc

    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    task = _publish(test_client, ctx)
    first = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True).json()["enrollment"]

    async def lose_race():
        async with async_session_maker() as db:
            live = lambda: select(func.count(Report.id)).where(Report.user_id == ctx["member_id"],  # noqa: E731
                                                               Report.deleted_at.is_(None))
            before = (await db.execute(live())).scalar()
            t = await db.get(SharedScheduledTask, task["id"])
            u = await db.get(User, ctx["member_id"])
            o = await db.get(Organization, ctx["org_id"])
            with pytest.raises(IntegrityError):
                await svc._create_enrollment(db, t, u, o)
            return before, (await db.execute(live())).scalar()
    before, after = asyncio.run(lose_race())
    assert after == before
    again = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True).json()["enrollment"]
    assert again["scheduled_prompt_id"] == first["scheduled_prompt_id"]


def _share_notes(test_client, token, org_id):
    items = test_client.get("/api/notifications", params={"source": "share"},
                            headers=_headers(token, org_id)).json()["items"]
    return [n for n in items if n["type"] == "share_scheduled_task"]


@pytest.mark.e2e
def test_widening_tells_only_the_people_it_newly_reaches(test_client, create_user, login_user, whoami):
    """Opening a task to the whole organization notifies the people it did not
    reach yet, not those it was already shared with."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    other_token, _ = _invite(test_client, create_user, login_user, whoami, ctx)
    task = _publish(test_client, ctx)   # shared with the member only
    assert len(_share_notes(test_client, ctx["member_token"], ctx["org_id"])) == 1
    assert _share_notes(test_client, other_token, ctx["org_id"]) == []

    resp = test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"visibility": "internal"},
                           headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    assert len(_share_notes(test_client, ctx["member_token"], ctx["org_id"])) == 1
    assert len(_share_notes(test_client, other_token, ctx["org_id"])) == 1


def _membership_id(test_client, ctx, user_id):
    members = test_client.get(f"/api/organizations/{ctx['org_id']}/members",
                              headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    return next(m["id"] for m in members if str(m.get("user_id")) == str(user_id))


@pytest.mark.e2e
def test_publisher_who_is_no_longer_an_admin_hands_the_task_to_the_admins(
        monkeypatch, test_client, create_user, login_user, whoami):
    """Sharing is an admin's act: once its publisher loses the admin role the
    task is managed by the organization's admins (it never ends up managed by
    nobody), while the publisher keeps running their own copy."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    pub_token, pub_id = _invite_admin(test_client, create_user, login_user, whoami, ctx)
    pub = _headers(pub_token, ctx["org_id"])
    admin = _headers(ctx["admin_token"], ctx["org_id"])
    resp = test_client.post("/api/shared-scheduled-tasks", headers=pub, json={
        "title": "Weekly churn", "prompt": {"content": "Summarize churn"},
        "cron_schedule": "0 9 * * 1", "visibility": "shared", "user_ids": [ctx["member_id"]],
    })
    assert resp.status_code == 200, resp.json()
    task = resp.json()
    pub_copy = _enroll(test_client, pub_token, ctx["org_id"], task["id"],
                       is_active=True).json()["enrollment"]["scheduled_prompt_id"]
    # While the publisher is an admin the task is theirs alone.
    assert test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"title": "x"},
                           headers=admin).status_code == 403

    demoted = test_client.put(f"/api/organizations/{ctx['org_id']}/members/{_membership_id(test_client, ctx, pub_id)}",
                              json={"role": "member"}, headers=admin)
    assert demoted.status_code == 200, demoted.json()

    # The admins manage it now: listed as theirs, and they can edit and delete it.
    assert _list_view(test_client, ctx["admin_token"], ctx["org_id"], "mine")[task["id"]]["can_manage"] is True
    assert test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"title": "Weekly churn v2"},
                           headers=admin).status_code == 200
    # The former publisher no longer manages it, still sees it, and keeps running it.
    assert test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"title": "y"},
                           headers=pub).status_code == 403
    seen = _list_view(test_client, pub_token, ctx["org_id"], "shared_with_me")[task["id"]]
    assert seen["can_manage"] is False and seen["enrollment"]["is_active"] is True
    calls = []
    _stub_agent_run(monkeypatch, calls)
    _run(pub_copy)
    assert [c["user_id"] for c in calls] == [pub_id]
    assert _personal_row(pub_copy).deleted_at is None

    assert test_client.delete(f"/api/shared-scheduled-tasks/{task['id']}", headers=admin).status_code == 204
    assert _personal_row(pub_copy).deleted_at is not None


@pytest.mark.e2e
def test_agents_out_of_reach_skip_the_run_and_stay_on_the_copy(
        monkeypatch, test_client, create_user, login_user, whoami, create_data_source, dynamic_sqlite_db):
    """A shared task's agents the person cannot use are left out of their run;
    with none left the run is skipped and they are told, rather than running
    on no agents. The copy keeps the agents for when access comes back."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    # Not public: the admin can use it, the member cannot.
    ds = create_data_source(name="Finance", type="sqlite", config={"database": dynamic_sqlite_db},
                            credentials={}, user_token=ctx["admin_token"], org_id=ctx["org_id"])
    task = _publish(test_client, ctx, data_source_ids=[ds["id"]])
    member_copy = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                          is_active=True).json()["enrollment"]["scheduled_prompt_id"]
    admin_copy = _enroll(test_client, ctx["admin_token"], ctx["org_id"], task["id"],
                         is_active=True).json()["enrollment"]["scheduled_prompt_id"]
    calls = []
    _stub_agent_run(monkeypatch, calls)

    _run(member_copy)
    assert calls == []
    assert _personal_row(member_copy).data_source_ids == [ds["id"]]
    notes = test_client.get("/api/notifications",
                            headers=_headers(ctx["member_token"], ctx["org_id"])).json()["items"]
    assert any(n["type"] == "automation_failed" for n in notes)

    # Someone who can use the agent runs on it.
    _run(admin_copy)
    assert [c["user_id"] for c in calls] == [ctx["admin_id"]]


@pytest.mark.e2e
def test_updated_badge_until_the_person_looks(test_client, create_user, login_user, whoami):
    """An edit to what runs (title, prompt, schedule, agents) shows "updated"
    to the people who have it, until they look; the publisher never sees it,
    and changing only who it is shared with is not an update."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    other_token, other_id = _invite(test_client, create_user, login_user, whoami, ctx)
    admin = _headers(ctx["admin_token"], ctx["org_id"])
    task = _publish(test_client, ctx)
    _enroll(test_client, ctx["admin_token"], ctx["org_id"], task["id"], is_active=True)
    _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], is_active=True)

    def member_view():
        return _list_view(test_client, ctx["member_token"], ctx["org_id"], "shared_with_me")[task["id"]]
    assert member_view()["enrollment"]["updated"] is False

    # Only the audience changes: not an update.
    assert test_client.put(f"/api/shared-scheduled-tasks/{task['id']}",
                           json={"user_ids": [ctx["member_id"], other_id]}, headers=admin).status_code == 200
    assert member_view()["enrollment"]["updated"] is False

    assert test_client.put(f"/api/shared-scheduled-tasks/{task['id']}",
                           json={"prompt": {"content": "Summarize last week's sales"}, "cron_schedule": "30 7 * * 1-5"},
                           headers=admin).status_code == 200
    seen = member_view()
    assert seen["enrollment"]["updated"] is True
    assert set(seen["revised_fields"]) == {"prompt", "schedule"}
    assert _list_view(test_client, ctx["admin_token"], ctx["org_id"], "mine")[task["id"]]["enrollment"]["updated"] is False

    resp = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"], seen=True)
    assert resp.status_code == 200 and resp.json()["enrollment"]["updated"] is False
    assert member_view()["enrollment"]["is_active"] is True   # looking changes nothing else

    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"title": "Morning sales v2"}, headers=admin)
    assert member_view()["enrollment"]["updated"] is True


@pytest.mark.e2e
def test_duplicate_as_mine_is_an_ordinary_task_of_my_own(
        monkeypatch, test_client, create_user, login_user, whoami, create_data_source, dynamic_sqlite_db):
    """Duplicating gives the person an ordinary, editable task of their own:
    off until they turn it on, at their own time, with only the agents they
    can use, and untouched by later changes to the shared task."""
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    member = _headers(ctx["member_token"], ctx["org_id"])
    admin = _headers(ctx["admin_token"], ctx["org_id"])
    private = create_data_source(name="Finance", type="sqlite", config={"database": dynamic_sqlite_db},
                                 credentials={}, user_token=ctx["admin_token"], org_id=ctx["org_id"])
    task = _publish(test_client, ctx, data_source_ids=[private["id"]],
                    prompt={"content": "Summarize churn", "model_id": "publisher-model"})
    shared_copy = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                          is_active=True, personal_time="06:45").json()["enrollment"]["scheduled_prompt_id"]

    resp = test_client.post(f"/api/shared-scheduled-tasks/{task['id']}/duplicate",
                            json={"title": "My churn"}, headers=member)
    assert resp.status_code == 200, resp.json()
    mine = resp.json()
    assert mine["id"] != shared_copy and mine["template_id"] is None
    assert mine["is_active"] is False
    assert mine["cron_schedule"] == "45 6 * * 1-5"
    assert not mine["data_source_ids"]            # the private agent is not theirs to use
    assert "model_id" not in mine["prompt"] and mine["prompt"]["content"] == "Summarize churn"
    assert _report_owner(mine["report_id"]) == ctx["member_id"]
    # By default the shared one is turned off, so the two never both run.
    assert _personal_row(shared_copy).is_active is False

    # Theirs to edit, through the ordinary path.
    edit = test_client.put(f"/api/reports/{mine['report_id']}/scheduled-prompts/{mine['id']}",
                           json={"prompt": {"content": "Summarize churn by region"}, "is_active": True}, headers=member)
    assert edit.status_code == 200, edit.json()

    # Later changes to the shared task, even deleting it, leave it alone.
    test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"prompt": {"content": "changed"}}, headers=admin)
    assert test_client.delete(f"/api/shared-scheduled-tasks/{task['id']}", headers=admin).status_code == 204
    row = _personal_row(mine["id"])
    assert row.deleted_at is None and row.is_active is True
    assert row.prompt["content"] == "Summarize churn by region"


@pytest.mark.e2e
def test_duplicate_can_keep_the_shared_one_and_needs_access(test_client, create_user, login_user, whoami):
    ctx = _org_with_member(test_client, create_user, login_user, whoami)
    outsider_token, _ = _invite(test_client, create_user, login_user, whoami, ctx)
    task = _publish(test_client, ctx)
    shared_copy = _enroll(test_client, ctx["member_token"], ctx["org_id"], task["id"],
                          is_active=True).json()["enrollment"]["scheduled_prompt_id"]
    resp = test_client.post(f"/api/shared-scheduled-tasks/{task['id']}/duplicate", json={"stop_shared": False},
                            headers=_headers(ctx["member_token"], ctx["org_id"]))
    assert resp.status_code == 200, resp.json()
    assert resp.json()["title"] == task["title"]
    assert _personal_row(shared_copy).is_active is True
    # Not shared with them: as good as not there.
    assert test_client.post(f"/api/shared-scheduled-tasks/{task['id']}/duplicate", json={},
                            headers=_headers(outsider_token, ctx["org_id"])).status_code == 404
