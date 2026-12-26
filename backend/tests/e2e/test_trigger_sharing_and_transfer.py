"""Shared triggers and handing automations to a new owner.

Contract:
- An admin shares their trigger; each person it reaches turns it on for
  themselves and then gets a run of their own per accepted event, AS them
  (their agents, their default model). They never see its URL, secret or
  captured events.
- Only an admin shares; only people it reaches can turn it on; unsharing
  switches them off.
- A transfer changes nothing until the new owner accepts. On accept, what
  they cannot use is dropped, the URL stays unless a new secret was asked for,
  and earlier runs stay with whoever they ran as.

The agent run is stubbed (tests/e2e/test_triggers.py::_stub_agent_run); the
delivery pipeline (webhook_service.process_delivery) runs for real.
"""
import uuid

import pytest

from tests.e2e.test_trigger_provider_signing_key import _send
from tests.e2e.test_triggers import _deliver, _stub_agent_run
from tests.fixtures.http import auth_headers as _headers


def _org(test_client, create_user, login_user, whoami):
    admin = create_user()
    admin_token = login_user(admin["email"], admin["password"])
    info = whoami(admin_token)
    ctx = {"org_id": info["organizations"][0]["id"], "admin_token": admin_token, "admin_id": info["id"]}
    ctx["member_token"], ctx["member_id"] = _invite(test_client, create_user, login_user, whoami, ctx)
    return ctx


def _invite(test_client, create_user, login_user, whoami, ctx, role="member"):
    email = f"p_{uuid.uuid4().hex[:8]}@test.com"
    r = test_client.post(f"/api/organizations/{ctx['org_id']}/members",
                         json={"organization_id": ctx["org_id"], "email": email, "role": role},
                         headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert r.status_code == 200, r.json()
    create_user(email=email, password="test123")
    token = login_user(email, "test123")
    return token, whoami(token)["id"]


def _trigger(test_client, token, org_id, **overrides):
    body = {"name": "Checkout alerts", "source": "generic", "auth_mode": "token",
            "classify_enabled": False, "task_template": "Investigate the alert.", "data_source_ids": []}
    body.update(overrides)
    r = test_client.post("/api/triggers", json=body, headers=_headers(token, org_id))
    assert r.status_code == 200, r.json()
    return r.json()


def _share(test_client, ctx, trig_id, token=None, **body):
    body = {"visibility": "shared", "user_ids": [ctx["member_id"]], **body}
    return test_client.put(f"/api/triggers/{trig_id}/sharing", json=body,
                           headers=_headers(token or ctx["admin_token"], ctx["org_id"]))


def _shared_list(test_client, token, org_id):
    r = test_client.get("/api/shared-triggers", headers=_headers(token, org_id))
    assert r.status_code == 200, r.json()
    return {t["id"]: t for t in r.json()["triggers"]}


def _turn_on(test_client, token, org_id, trig_id, **body):
    return test_client.put(f"/api/shared-triggers/{trig_id}/enrollment",
                           json={"is_active": True, **body}, headers=_headers(token, org_id))


def _transfer(test_client, token, org_id, trig_id, to_user_id, kind="trigger", **extra):
    return test_client.post("/api/automation-transfers",
                            json={"automation_type": kind, "automation_id": trig_id,
                                  "to_user_id": to_user_id, **extra},
                            headers=_headers(token, org_id))


def _decide(test_client, token, org_id, transfer_id, action):
    return test_client.post(f"/api/automation-transfers/{transfer_id}/{action}",
                            headers=_headers(token, org_id))


def _report_owner(report_id):
    import asyncio

    from app.models.report import Report
    from app.settings.database import create_async_session_factory

    async def go():
        async with create_async_session_factory()() as db:
            return str((await db.get(Report, report_id)).user_id)
    return asyncio.run(go())


def _notes(test_client, token, org_id):
    return test_client.get("/api/notifications", headers=_headers(token, org_id)).json()["items"]


# ── sharing ──────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_each_person_who_turned_it_on_gets_a_run_as_themselves(
        monkeypatch, test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"])
    assert _share(test_client, ctx, trig["id"]).status_code == 200
    calls = []
    _stub_agent_run(monkeypatch, calls)

    # Shared but not turned on: only the owner runs.
    _deliver(trig["id"], {"type": "alert", "title": "first"}, "d-1")
    assert [c["user_id"] for c in calls] == [ctx["admin_id"]]

    assert _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"]).status_code == 200
    calls.clear()
    _deliver(trig["id"], {"type": "alert", "title": "second"}, "d-2")
    assert sorted(c["user_id"] for c in calls) == sorted([ctx["admin_id"], ctx["member_id"]])
    mine = next(c for c in calls if c["user_id"] == ctx["member_id"])
    assert mine["webhook_id"] == trig["id"]
    assert mine["model_id"] is None  # their own default model, not the owner's pick
    assert "Investigate the alert." in mine["content"]
    assert _report_owner(mine["report_id"]) == ctx["member_id"]

    # Each sees only their own runs.
    owner_runs = test_client.get(f"/api/triggers/{trig['id']}/runs",
                                 headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    member_runs = test_client.get(f"/api/shared-triggers/{trig['id']}/runs",
                                  headers=_headers(ctx["member_token"], ctx["org_id"])).json()
    assert owner_runs["total"] == 2 and member_runs["total"] == 1
    assert member_runs["runs"][0]["report_id"] == mine["report_id"]
    assert _shared_list(test_client, ctx["member_token"], ctx["org_id"])[trig["id"]]["run_count"] == 1


@pytest.mark.e2e
def test_people_it_is_shared_with_never_see_how_it_is_reached(
        test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"])
    _share(test_client, ctx, trig["id"])
    seen = _shared_list(test_client, ctx["member_token"], ctx["org_id"])[trig["id"]]
    for secret_field in ("token", "delivery_url", "secret", "last_event", "auth_mode", "auth_header_name"):
        assert secret_field not in seen
    assert trig["token"] not in str(seen)
    assert seen["task_template"] == "Investigate the alert."
    assert seen["enrollment"] is None
    # The owner's own endpoints stay theirs alone.
    for path in (f"/api/triggers/{trig['id']}", f"/api/triggers/{trig['id']}/runs",
                 f"/api/triggers/{trig['id']}/sharing"):
        assert test_client.get(path, headers=_headers(ctx["member_token"], ctx["org_id"])).status_code == 404


@pytest.mark.e2e
def test_only_admins_share_and_only_people_reached_turn_it_on(
        monkeypatch, test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    other_token, other_id = _invite(test_client, create_user, login_user, whoami, ctx)

    own = _trigger(test_client, ctx["member_token"], ctx["org_id"])
    r = _share(test_client, ctx, own["id"], token=ctx["member_token"], user_ids=[other_id])
    assert r.status_code == 403

    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"])
    # Private: nobody else may turn it on.
    assert _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"]).status_code == 404
    _share(test_client, ctx, trig["id"])
    assert _turn_on(test_client, other_token, ctx["org_id"], trig["id"]).status_code == 404
    assert trig["id"] not in _shared_list(test_client, other_token, ctx["org_id"])
    assert _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"]).status_code == 200

    # Unsharing switches them off; sharing again does not switch them back on.
    _share(test_client, ctx, trig["id"], visibility="private", user_ids=[])
    _share(test_client, ctx, trig["id"])
    assert _shared_list(test_client, ctx["member_token"], ctx["org_id"])[trig["id"]]["enrollment"]["is_active"] is False
    calls = []
    _stub_agent_run(monkeypatch, calls)
    _deliver(trig["id"], {"type": "alert", "title": "x"}, "d-u")
    assert [c["user_id"] for c in calls] == [ctx["admin_id"]]

    # The whole organization: everyone may turn it on.
    _share(test_client, ctx, trig["id"], visibility="internal", user_ids=[])
    assert _turn_on(test_client, other_token, ctx["org_id"], trig["id"]).status_code == 200


@pytest.mark.e2e
def test_updated_badge_until_the_person_looks(test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"])
    _share(test_client, ctx, trig["id"])
    _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"])

    def view():
        return _shared_list(test_client, ctx["member_token"], ctx["org_id"])[trig["id"]]
    assert view()["enrollment"]["updated"] is False

    # Pausing it or changing who it is shared with is not a change to what runs.
    test_client.put(f"/api/triggers/{trig['id']}", json={"is_active": False},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    _share(test_client, ctx, trig["id"], visibility="internal", user_ids=[])
    assert view()["enrollment"]["updated"] is False
    assert view()["owner_active"] is False

    test_client.put(f"/api/triggers/{trig['id']}", json={"task_template": "Investigate and page on-call."},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    v = view()
    assert v["enrollment"]["updated"] is True and v["revised_fields"] == ["task_template"]
    _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"], seen=True)
    assert view()["enrollment"]["updated"] is False


@pytest.mark.e2e
def test_fanout_is_capped_and_one_failure_is_that_persons_alone(
        monkeypatch, test_client, create_user, login_user, whoami):
    from app.services import trigger_sharing_service as sharing
    from app.services.completion_service import CompletionService

    ctx = _org(test_client, create_user, login_user, whoami)
    second_token, second_id = _invite(test_client, create_user, login_user, whoami, ctx)
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"])
    _share(test_client, ctx, trig["id"], user_ids=[ctx["member_id"], second_id])
    _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"])
    _turn_on(test_client, second_token, ctx["org_id"], trig["id"])

    calls = []
    _stub_agent_run(monkeypatch, calls)
    recorder = CompletionService.create_completion

    async def first_member_breaks(self, db, report_id, completion_data, current_user, organization, **kw):
        if str(current_user.id) == ctx["member_id"]:
            raise RuntimeError("provider down")
        return await recorder(self, db, report_id, completion_data, current_user, organization, **kw)
    monkeypatch.setattr(CompletionService, "create_completion", first_member_breaks)

    _deliver(trig["id"], {"type": "alert", "title": "x"}, "d-f")
    assert sorted(c["user_id"] for c in calls) == sorted([ctx["admin_id"], second_id])
    assert any(n["type"] == "automation_failed" for n in _notes(test_client, ctx["member_token"], ctx["org_id"]))
    assert not any(n["type"] == "automation_failed"
                   for n in _notes(test_client, ctx["admin_token"], ctx["org_id"]))

    # Over the cap: the oldest enrollments run, the owner sees how many did not.
    async def cap_one(db, organization_id):
        return 1
    monkeypatch.setattr(sharing, "fanout_cap", cap_one)
    monkeypatch.setattr(CompletionService, "create_completion", recorder)
    calls.clear()
    _deliver(trig["id"], {"type": "alert", "title": "y"}, "d-cap")
    assert sorted(c["user_id"] for c in calls) == sorted([ctx["admin_id"], ctx["member_id"]])
    detail = test_client.get(f"/api/triggers/{trig['id']}",
                             headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    assert detail["last_event"]["shared_runs"] == 1 and detail["last_event"]["shared_left_out"] == 1


@pytest.mark.e2e
def test_agents_out_of_reach_skip_their_run_and_tell_them(
        monkeypatch, test_client, create_user, login_user, whoami, create_data_source, dynamic_sqlite_db):
    ctx = _org(test_client, create_user, login_user, whoami)
    # Not public: the admin can use it, the member cannot.
    ds = create_data_source(name="Finance", type="sqlite", config={"database": dynamic_sqlite_db},
                            credentials={}, user_token=ctx["admin_token"], org_id=ctx["org_id"])
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"], data_source_ids=[ds["id"]])
    _share(test_client, ctx, trig["id"])
    assert _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"]).status_code == 403

    # On while it used no agents; then the owner adds one the member can't use.
    test_client.put(f"/api/triggers/{trig['id']}", json={"data_source_ids": []},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"]).status_code == 200
    test_client.put(f"/api/triggers/{trig['id']}", json={"data_source_ids": [ds["id"]]},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    calls = []
    _stub_agent_run(monkeypatch, calls)
    _deliver(trig["id"], {"type": "alert", "title": "x"}, "d-a")
    assert [c["user_id"] for c in calls] == [ctx["admin_id"]]
    assert any(n["type"] == "automation_failed" for n in _notes(test_client, ctx["member_token"], ctx["org_id"]))


# ── transfer ─────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_transfer_waits_for_acceptance_then_runs_as_the_new_owner(
        monkeypatch, test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"])
    calls = []
    _stub_agent_run(monkeypatch, calls)
    _deliver(trig["id"], {"type": "alert", "title": "before"}, "d-0")
    old_report = calls[0]["report_id"]

    t = _transfer(test_client, ctx["admin_token"], ctx["org_id"], trig["id"], ctx["member_id"])
    assert t.status_code == 200, t.json()
    t = t.json()
    assert any(n["type"] == "automation_transfer" for n in _notes(test_client, ctx["member_token"], ctx["org_id"]))
    incoming = test_client.get("/api/automation-transfers?direction=incoming",
                               headers=_headers(ctx["member_token"], ctx["org_id"])).json()["transfers"]
    assert [x["id"] for x in incoming] == [t["id"]]

    # Nothing changed hands yet.
    assert test_client.get(f"/api/triggers/{trig['id']}",
                           headers=_headers(ctx["member_token"], ctx["org_id"])).status_code == 404
    calls.clear()
    _deliver(trig["id"], {"type": "alert", "title": "pending"}, "d-1")
    assert [c["user_id"] for c in calls] == [ctx["admin_id"]]
    # Only the person asked can accept.
    assert _decide(test_client, ctx["admin_token"], ctx["org_id"], t["id"], "accept").status_code == 404

    done = _decide(test_client, ctx["member_token"], ctx["org_id"], t["id"], "accept")
    assert done.status_code == 200, done.json()
    assert done.json()["status"] == "accepted" and done.json()["secret"] is None
    mine = test_client.get(f"/api/triggers/{trig['id']}",
                           headers=_headers(ctx["member_token"], ctx["org_id"])).json()
    assert mine["token"] == trig["token"] and mine["user_id"] == ctx["member_id"]
    assert test_client.get(f"/api/triggers/{trig['id']}",
                           headers=_headers(ctx["admin_token"], ctx["org_id"])).status_code == 404
    assert any(n["type"] == "automation_transfer_accepted"
               for n in _notes(test_client, ctx["admin_token"], ctx["org_id"]))

    calls.clear()
    _deliver(trig["id"], {"type": "alert", "title": "after"}, "d-2")
    assert [c["user_id"] for c in calls] == [ctx["member_id"]]
    # Earlier runs stay with whoever they ran as.
    assert _report_owner(old_report) == ctx["admin_id"]
    assert mine["run_count"] == 0
    # Accepting twice is refused.
    assert _decide(test_client, ctx["member_token"], ctx["org_id"], t["id"], "accept").status_code == 409


@pytest.mark.e2e
def test_accept_drops_what_the_new_owner_cannot_use_and_can_issue_a_new_url(
        test_client, create_user, login_user, whoami, create_data_source, dynamic_sqlite_db):
    ctx = _org(test_client, create_user, login_user, whoami)
    ds = create_data_source(name="Finance", type="sqlite", config={"database": dynamic_sqlite_db},
                            credentials={}, user_token=ctx["admin_token"], org_id=ctx["org_id"])
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"], data_source_ids=[ds["id"]],
                    auth_mode="url_token")
    t = _transfer(test_client, ctx["admin_token"], ctx["org_id"], trig["id"], ctx["member_id"],
                  rotate_secret=True).json()
    done = _decide(test_client, ctx["member_token"], ctx["org_id"], t["id"], "accept").json()
    assert done["dropped"] == {"agents": ["Finance"]}
    assert done["secret"]
    mine = test_client.get(f"/api/triggers/{trig['id']}",
                           headers=_headers(ctx["member_token"], ctx["org_id"])).json()
    assert mine["data_sources"] == []
    assert mine["token"] != trig["token"]
    assert test_client.post(f"/webhooks/{trig['token']}", json={"a": 1}).status_code == 404


@pytest.mark.e2e
def test_new_owner_is_told_to_paste_a_new_key_when_the_provider_issues_it(
    test_client, create_user, login_user, whoami,
):
    ctx = _org(test_client, create_user, login_user, whoami)
    org = ctx["org_id"]
    old_key, new_key = f"lin_wh_{uuid.uuid4().hex}", f"lin_wh_{uuid.uuid4().hex}"
    trig = _trigger(test_client, ctx["admin_token"], org, source="linear", auth_mode="hmac", secret=old_key)
    req = _transfer(test_client, ctx["admin_token"], org, trig["id"], ctx["member_id"], rotate_secret=True).json()

    r = _decide(test_client, ctx["member_token"], org, req["id"], "accept")
    assert r.status_code == 200, r.json()
    assert r.json()["dropped"]["signing_key"] is True
    assert not r.json().get("secret")

    url, headers = f"/api/triggers/{trig['id']}", _headers(ctx["member_token"], org)
    mine = test_client.get(url, headers=headers).json()
    assert (mine["is_active"], mine["needs_signing_key"]) == (False, True)
    assert _send(test_client, trig, old_key).status_code == 401
    assert test_client.put(url, json={"is_active": True, "secret": new_key}, headers=headers).status_code == 200
    assert _send(test_client, trig, new_key).status_code == 200


@pytest.mark.e2e
def test_an_admin_recovers_a_trigger_whose_owner_left(
        monkeypatch, test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    other_token, other_id = _invite(test_client, create_user, login_user, whoami, ctx)
    trig = _trigger(test_client, ctx["member_token"], ctx["org_id"])
    # Neither the owner nor an admin: no.
    assert _transfer(test_client, other_token, ctx["org_id"], trig["id"], other_id).status_code == 404

    members = test_client.get(f"/api/organizations/{ctx['org_id']}/members",
                              headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    membership = next(m["id"] for m in members if str(m.get("user_id")) == ctx["member_id"])
    assert test_client.delete(f"/api/organizations/{ctx['org_id']}/members/{membership}",
                              headers=_headers(ctx["admin_token"], ctx["org_id"])).status_code == 204
    calls = []
    _stub_agent_run(monkeypatch, calls)
    _deliver(trig["id"], {"type": "alert", "title": "orphaned"}, "d-0")
    assert calls == []

    t = _transfer(test_client, ctx["admin_token"], ctx["org_id"], trig["id"], ctx["admin_id"]).json()
    assert _decide(test_client, ctx["admin_token"], ctx["org_id"], t["id"], "accept").status_code == 200
    # Leaving switched it off (user_lifecycle); taking it over does not switch
    # it back on by itself: the new owner decides.
    mine = test_client.get(f"/api/triggers/{trig['id']}", headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    assert mine["is_active"] is False
    test_client.put(f"/api/triggers/{trig['id']}", json={"is_active": True},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    _deliver(trig["id"], {"type": "alert", "title": "recovered"}, "d-1")
    assert [c["user_id"] for c in calls] == [ctx["admin_id"]]


@pytest.mark.e2e
def test_shared_things_only_go_to_an_admin_and_requests_can_be_declined_or_withdrawn(
        test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    admin2_token, admin2_id = _invite(test_client, create_user, login_user, whoami, ctx, role="admin")
    trig = _trigger(test_client, ctx["admin_token"], ctx["org_id"])
    _share(test_client, ctx, trig["id"])
    assert _transfer(test_client, ctx["admin_token"], ctx["org_id"], trig["id"], ctx["member_id"]).status_code == 400

    t = _transfer(test_client, ctx["admin_token"], ctx["org_id"], trig["id"], admin2_id).json()
    assert _decide(test_client, admin2_token, ctx["org_id"], t["id"], "decline").json()["status"] == "declined"
    assert test_client.get(f"/api/triggers/{trig['id']}",
                           headers=_headers(ctx["admin_token"], ctx["org_id"])).status_code == 200
    assert any(n["type"] == "automation_transfer_declined"
               for n in _notes(test_client, ctx["admin_token"], ctx["org_id"]))

    t = _transfer(test_client, ctx["admin_token"], ctx["org_id"], trig["id"], admin2_id).json()
    assert _decide(test_client, ctx["admin_token"], ctx["org_id"], t["id"], "cancel").json()["status"] == "cancelled"
    assert _decide(test_client, admin2_token, ctx["org_id"], t["id"], "accept").status_code == 409

    # The person it is shared with who turned it on, then takes it over, runs once.
    _turn_on(test_client, ctx["member_token"], ctx["org_id"], trig["id"])
    _invite_role = test_client.get(f"/api/organizations/{ctx['org_id']}/members",
                                   headers=_headers(ctx["admin_token"], ctx["org_id"])).json()
    membership = next(m["id"] for m in _invite_role if str(m.get("user_id")) == ctx["member_id"])
    test_client.put(f"/api/organizations/{ctx['org_id']}/members/{membership}", json={"role": "admin"},
                    headers=_headers(ctx["admin_token"], ctx["org_id"]))
    t = _transfer(test_client, ctx["admin_token"], ctx["org_id"], trig["id"], ctx["member_id"]).json()
    assert _decide(test_client, ctx["member_token"], ctx["org_id"], t["id"], "accept").status_code == 200
    assert trig["id"] not in _shared_list(test_client, ctx["member_token"], ctx["org_id"])


@pytest.mark.e2e
def test_a_shared_scheduled_task_changes_hands_on_accept(test_client, create_user, login_user, whoami):
    ctx = _org(test_client, create_user, login_user, whoami)
    admin2_token, admin2_id = _invite(test_client, create_user, login_user, whoami, ctx, role="admin")
    task = test_client.post("/api/shared-scheduled-tasks", json={
        "title": "Morning sales", "prompt": {"content": "Summarize sales"}, "cron_schedule": "0 8 * * 1-5",
        "visibility": "shared", "user_ids": [ctx["member_id"]],
    }, headers=_headers(ctx["admin_token"], ctx["org_id"])).json()

    assert _transfer(test_client, ctx["admin_token"], ctx["org_id"], task["id"], ctx["member_id"],
                     kind="scheduled_task").status_code == 400
    t = _transfer(test_client, ctx["admin_token"], ctx["org_id"], task["id"], admin2_id,
                  kind="scheduled_task").json()

    def edit(token):
        return test_client.put(f"/api/shared-scheduled-tasks/{task['id']}", json={"title": "Sales"},
                               headers=_headers(token, ctx["org_id"])).status_code
    assert edit(admin2_token) == 403  # not theirs until they accept
    assert _decide(test_client, admin2_token, ctx["org_id"], t["id"], "accept").status_code == 200
    assert edit(admin2_token) == 200
    assert edit(ctx["admin_token"]) == 403
