"""Broadcasts (docs/design/broadcasts-plan.md): one message to many people,
each optionally with their own numbers.

Covers the contract through the HTTP routes:
- the org switch and the three permissions (create / send / manage), both roles;
- a personal broadcast: each row maps to its member, gets its own numbers,
  the code checks run, unreachable rows are reported, nobody gets anyone
  else's message;
- a same-message broadcast to a group;
- approval: version bumps clear it, a creator can't send, a second approver
  is required above the threshold;
- collaborators: view vs edit, transfer only to an editor;
- the receiver: reads their own message, can't read another's, and can open
  a conversation about it (the report carries the delivery).

Messages here are template-only, so no LLM is involved. Sending runs as a
background task in production (``launch``); test requests cancel the tasks
they spawn, so ``launch`` is replaced by a recorder at that boundary and the
run is executed explicitly — the code that runs is the production
``execute``.
"""
import asyncio
import uuid

import pytest

from app.dependencies import async_session_maker
from app.models.query import Query
from app.models.step import Step
from app.models.widget import Widget
from tests.fixtures.http import auth_headers as _h


async def _seed_step(report_id: str, user_id: str, org_id: str, rows: list, title: str = "Recipients") -> str:
    """A finished create_data step with ``rows``. Steps come from the agent's
    tools and have no public create API, so the row is written directly (as in
    tests/e2e/test_report_refresh_on_view.py)."""
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        widget = Widget(title=f"W {suffix}", slug=f"w-{suffix}", report_id=report_id)
        db.add(widget)
        await db.flush()
        query = Query(title=title, report_id=report_id, widget_id=widget.id, organization_id=org_id, user_id=user_id)
        db.add(query)
        await db.flush()
        cols = [{"field": k, "headerName": k} for k in rows[0].keys()]
        step = Step(title=title, slug=f"s-{suffix}", status="success", widget_id=widget.id, query_id=query.id,
                    code="def generate_df(ds_clients, excel_files):\n    raise RuntimeError('not rerun')\n",
                    data={"rows": rows, "columns": cols})
        db.add(step)
        await db.flush()
        query.default_step_id = step.id
        await db.commit()
        return str(step.id)


@pytest.fixture
def launched(monkeypatch):
    """Record runs the service would send in the background; run them on demand."""
    from app.services.broadcast_service import broadcast_service
    started = []
    monkeypatch.setattr(broadcast_service, "launch", lambda run_id: started.append(str(run_id)))

    def _drain():
        while started:
            asyncio.run(broadcast_service.execute(started.pop(0)))
    _drain.started = started
    return _drain


@pytest.fixture
def cast(bootstrap_admin, invite_user_to_org, update_organization_settings, create_report, test_client):
    """Admin (owner of the report), two reps and a member with no broadcast rights."""
    def _cast(settings=None):
        admin = bootstrap_admin("bcast")
        org = admin["org_id"]
        cfg = {"enable_broadcasts": True, "broadcast_second_approver_above": 0}
        cfg.update(settings or {})
        update_organization_settings(cfg, user_token=admin["token"], org_id=org)
        rep1 = invite_user_to_org(org_id=org, admin_token=admin["token"])
        rep2 = invite_user_to_org(org_id=org, admin_token=admin["token"])
        plain = invite_user_to_org(org_id=org, admin_token=admin["token"])
        report = create_report(title="Quota", user_token=admin["token"], org_id=org, data_sources=[])
        return {"admin": admin, "org": org, "rep1": rep1, "rep2": rep2, "plain": plain, "report": report}
    return _cast


def _quota_rows(c, quotas=(120_000, 80_000)):
    return [
        {"email": c["rep1"]["email"], "rep_name": "Dana Levi", "quota": quotas[0], "closed_won": int(quotas[0] * 0.9)},
        {"email": c["rep2"]["email"], "rep_name": "Omar Haddad", "quota": quotas[1], "closed_won": int(quotas[1] * 1.1)},
        {"email": f"outsider_{uuid.uuid4().hex[:6]}@elsewhere.test", "rep_name": "Out Sider", "quota": 1, "closed_won": 1},
    ]


def _create(test_client, c, token, **kw):
    body = {
        "report_id": c["report"]["id"], "title": "Quota update", "channels": ["in_app"],
        "message": {"subject": "Your quota, {{first_name}}",
                    "template": "Hi {{first_name}}, you closed {{closed_won}} of {{quota}}."},
        "sample": True,
    }
    body.update(kw)
    return test_client.post("/api/broadcasts", json=body, headers=_h(token, c["org"]))


def _inbox(test_client, user, org):
    r = test_client.get("/api/notifications", headers=_h(user["token"], org))
    assert r.status_code == 200, r.text
    body = r.json()
    items = body.get("items", body) if isinstance(body, dict) else body
    return [n for n in items if n.get("source") == "broadcast"]


def _personal(test_client, c, quotas=(120_000, 80_000)):
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c, quotas)))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email")
    assert r.status_code == 200, r.text
    return r.json()


# ── the org switch and permissions ───────────────────────────────────────

@pytest.mark.e2e
def test_broadcasts_are_on_for_a_new_organization(bootstrap_admin, test_client):
    admin = bootstrap_admin("bcast_default")
    perms = test_client.get("/api/broadcasts/permissions", headers=_h(admin["token"], admin["org_id"])).json()
    assert perms["enabled"] is True


@pytest.mark.e2e
def test_broadcasts_are_refused_while_the_org_switch_is_off(cast, test_client):
    c = cast({"enable_broadcasts": False})
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email")
    assert r.status_code == 403
    assert r.json()["error_code"] == "broadcast.disabled"
    perms = test_client.get("/api/broadcasts/permissions", headers=_h(c["admin"]["token"], c["org"])).json()
    assert perms["enabled"] is False


@pytest.mark.e2e
def test_a_member_without_broadcast_permissions_cannot_create_or_read_one(cast, test_client, create_report):
    c = cast()
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]
    plain = c["plain"]
    perms = test_client.get("/api/broadcasts/permissions", headers=_h(plain["token"], c["org"])).json()
    assert perms["enabled"] is True and perms["can_create"] is False and perms["can_send"] is False
    # Their own report, still no create permission.
    own = create_report(title="Mine", user_token=plain["token"], org_id=c["org"], data_sources=[])
    step_id = asyncio.run(_seed_step(own["id"], plain["user_id"], c["org"], _quota_rows(c)))
    r = test_client.post("/api/broadcasts", json={
        "report_id": own["id"], "title": "x", "recipients_step_id": step_id, "key_column": "email",
        "channels": ["in_app"], "message": {"template": "hi"}}, headers=_h(plain["token"], c["org"]))
    assert r.status_code == 403
    # Someone else's broadcast is not visible, listed or approvable.
    assert test_client.get(f"/api/broadcasts/{bid}", headers=_h(plain["token"], c["org"])).status_code in (403, 404)
    listed = test_client.get("/api/broadcasts", headers=_h(plain["token"], c["org"])).json()["items"]
    assert bid not in {b["id"] for b in listed}
    run_id = created["run"]["id"]
    assert test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={},
                            headers=_h(plain["token"], c["org"])).status_code in (403, 404)


@pytest.mark.e2e
def test_creating_a_broadcast_needs_the_report(cast, test_client, enterprise_license, create_role, assign_role):
    """create_broadcasts alone does not let a member bind someone else's report."""
    c = cast()
    role = create_role(name=f"Creator {uuid.uuid4().hex[:5]}", permissions=["create_broadcasts"],
                       user_token=c["admin"]["token"], org_id=c["org"])
    assert role.status_code == 200, role.text
    assign_role(role_id=role.json()["id"], principal_type="user", principal_id=c["plain"]["user_id"],
                user_token=c["admin"]["token"], org_id=c["org"])
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    r = _create(test_client, c, c["plain"]["token"], recipients_step_id=step_id, key_column="email")
    assert r.status_code in (403, 404)


# ── a personal broadcast end to end ──────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("quotas", [(120_000, 80_000), (5_500, 940_000)])
def test_each_recipient_gets_only_their_own_numbers(cast, test_client, launched, quotas):
    c = cast()
    created = _personal(test_client, c, quotas)
    run = created["run"]
    assert run["status"] == "sampled"
    assert run["to_send"] == 2 and run["unreachable"] == 1
    assert {n["status"] for n in created["not_sent"]} == {"unreachable"}

    by_email = {s["email"]: s for s in created["samples"]}
    for rep, quota in ((c["rep1"], quotas[0]), (c["rep2"], quotas[1])):
        s = by_email[rep["email"]]
        assert str(quota) in s["body"].replace(",", "")
        assert all(ch["ok"] for ch in s["checks"]), s["checks"]
    # Names come from the rep_name column, not the email.
    assert by_email[c["rep1"]["email"]]["subject"].endswith("Dana")
    # What the approver sees on the card: who it goes to and that the samples passed.
    review = created["review"]
    assert {p["name"] for p in review["recipients_preview"]} == {"Dana Levi", "Omar Haddad"}
    assert review["samples_passed"] == review["samples_total"] == 2
    assert review["approvals_required"] == 1 and review["data_at"]

    r = test_client.post(f"/api/broadcasts/runs/{run['id']}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    assert launched.started, "approval did not start the send"
    launched()

    final = test_client.get(f"/api/broadcasts/runs/{run['id']}", headers=_h(c["admin"]["token"], c["org"])).json()["run"]
    assert final["status"] == "sent" and final["sent"] == 2 and final["failed"] == 0

    deliveries = {}
    for rep, quota, other in ((c["rep1"], quotas[0], quotas[1]), (c["rep2"], quotas[1], quotas[0])):
        notes = _inbox(test_client, rep, c["org"])
        assert len(notes) == 1, notes
        link = notes[0]["link"]
        assert link.startswith("/broadcasts/deliveries/") and link.endswith("/open")
        did = link.split("/")[3]
        d = test_client.get(f"/api/broadcasts/deliveries/{did}", headers=_h(rep["token"], c["org"]))
        assert d.status_code == 200
        body = d.json()
        assert body["is_recipient"] is True and body["status"] == "sent"
        assert str(quota) in body["body"].replace(",", "")
        assert str(other) not in body["body"].replace(",", "")
        deliveries[rep["email"]] = did
    # Nobody can open someone else's message, and members with no message get nothing.
    r = test_client.get(f"/api/broadcasts/deliveries/{deliveries[c['rep1']['email']]}", headers=_h(c["rep2"]["token"], c["org"]))
    assert r.status_code in (403, 404)
    assert _inbox(test_client, c["plain"], c["org"]) == []


@pytest.mark.e2e
def test_a_send_false_row_is_skipped_with_its_reason(cast, test_client):
    c = cast()
    rows = _quota_rows(c)
    for r in rows:
        r["send"] = r["email"] != c["rep2"]["email"]
        r["reason"] = "on leave" if not r["send"] else ""
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], rows))
    body = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email").json()
    assert body["run"]["to_send"] == 1 and body["run"]["skipped"] == 1
    skipped = [n for n in body["not_sent"] if n["status"] == "skipped"]
    assert skipped and skipped[0]["skip_reason"] == "on leave"


@pytest.mark.e2e
def test_a_duplicate_key_is_refused(cast, test_client):
    c = cast()
    rows = _quota_rows(c)
    rows.append(dict(rows[0]))
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], rows))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email")
    assert r.status_code == 400 and r.json()["error_code"] == "broadcast.invalid"


@pytest.mark.e2e
def test_an_edit_is_ready_as_written_and_an_emptied_message_fails_and_blocks_approval(cast, test_client):
    """No flags: an edit quoting any number is ready to send; only a message
    that can't go out (here: empty) fails, and a failed message blocks approval."""
    c = cast()
    h = _h(c["admin"]["token"], c["org"])
    created = _personal(test_client, c, (120_000, 80_000))
    s = next(x for x in created["samples"] if x["email"] == c["rep1"]["email"])
    r = test_client.patch(f"/api/broadcasts/deliveries/{s['id']}", json={
        "body": "Dana, you are at 90% — 12,000 to go in the next 30 days."}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["edited"] is True and r.json()["status"] == "drafted"

    r = test_client.patch(f"/api/broadcasts/deliveries/{s['id']}", json={"body": "   "}, headers=h)
    assert r.json()["status"] == "failed" and r.json()["error"] == "The message is empty"
    r = test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=h)
    assert r.status_code == 400 and "could not be written" in r.json()["detail"]


@pytest.mark.e2e
def test_a_negative_number_keeps_its_minus_on_the_left_in_hebrew(cast, test_client):
    """Personal, same-for-everyone and hand-edited messages all carry the
    direction marks, so every channel shows -36 and not 36-."""
    marked = "\u200e-36\u200f"
    c = cast()
    h = _h(c["admin"]["token"], c["org"])
    rows = [{**r, "gap": -36} for r in _quota_rows(c)]
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], rows))
    personal = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                       message={"subject": "פער: {{gap}}", "template": "שלום, פער: {{gap}}"}).json()
    same = _create(test_client, c, c["admin"]["token"], audience_user_ids=[c["rep1"]["user_id"]],
                   message={"subject": "עדכון", "template": "שלום, פער: -36"}).json()
    for made in (personal, same):
        written = [s for s in made["samples"] if s["body"]]
        assert written and all(marked in s["body"] for s in written)
    assert marked in personal["samples"][0]["subject"]

    r = test_client.patch(f"/api/broadcasts/deliveries/{personal['samples'][0]['id']}",
                          json={"body": "פער חדש: -36"}, headers=h)
    assert r.status_code == 200, r.text
    assert marked in r.json()["body"]


@pytest.mark.e2e
def test_a_run_with_no_one_to_send_to_cannot_be_approved(cast, test_client):
    c = cast()
    h = _h(c["admin"]["token"], c["org"])
    rows = [{"email": f"nobody_{i}_{uuid.uuid4().hex[:6]}@elsewhere.test", "rep_name": f"N {i}", "quota": 1}
            for i in range(2)]
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], rows))
    created = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email").json()
    detail = test_client.get(f"/api/broadcasts/{created['broadcast']['id']}", headers=h).json()
    assert detail["review"]["blocked"] == "No one in it can be reached."
    r = test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=h)
    assert r.status_code == 400 and r.json()["detail"].startswith("No one to send to.")


async def _set_step_rows(step_id: str, rows: list):
    async with async_session_maker() as db:
        step = await db.get(Step, step_id)
        cols = [{"field": k, "headerName": k} for k in (rows[0].keys() if rows else ["email"])]
        step.data = {"rows": rows, "columns": cols}
        await db.commit()


@pytest.mark.e2e
def test_a_scheduled_run_auto_sends_only_when_it_looks_like_the_last_send(cast, test_client, launched, monkeypatch):
    from app.services.broadcast_service import broadcast_service
    # The seeded step has no code to rerun: read its stored rows instead.
    real_gather = broadcast_service.gather
    monkeypatch.setattr(broadcast_service, "gather", lambda db, b, fresh=False: real_gather(db, b, fresh=False))
    c = cast({"broadcast_allow_auto_send": True})
    h = _h(c["admin"]["token"], c["org"])
    rows = _quota_rows(c)
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], rows))
    created = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email").json()
    bid = created["broadcast"]["id"]
    assert test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=h).status_code == 200
    launched()
    assert test_client.patch(f"/api/broadcasts/{bid}", json={"auto_send": True}, headers=h).status_code == 200

    def fire():
        rid = asyncio.run(broadcast_service.fire_scheduled(bid))
        return test_client.get(f"/api/broadcasts/runs/{rid}", headers=h).json()["run"]

    # Same data: sends on its own.
    run = fire()
    assert run["warnings"] == [] and launched.started == [run["id"]], run
    launched()

    # A column went missing: waits for a person, and the notice says why.
    asyncio.run(_set_step_rows(step_id, [{k: v for k, v in r.items() if k != "closed_won"} for r in rows]))
    run = fire()
    assert run["status"] == "waiting_approval" and not launched.started
    assert [w["code"] for w in run["warnings"]] == ["columns_changed"]
    notes = test_client.get("/api/notifications", headers=h).json()
    items = notes.get("items", notes) if isinstance(notes, dict) else notes
    assert any("needs a look before it sends" in (n.get("title") or "") for n in items), items

    # No rows at all: not sent, and the owner is told.
    asyncio.run(_set_step_rows(step_id, []))
    run = fire()
    assert run["status"] == "failed" and run["error"].startswith("No one to send to.") and not launched.started


@pytest.mark.e2e
def test_the_panel_is_told_whether_the_org_allows_sending_without_approval(cast, test_client, update_organization_settings):
    c = cast()
    h = _h(c["admin"]["token"], c["org"])
    assert test_client.get("/api/broadcasts/permissions", headers=h).json()["auto_send_allowed"] is False
    update_organization_settings({"broadcast_allow_auto_send": True}, user_token=c["admin"]["token"], org_id=c["org"])
    assert test_client.get("/api/broadcasts/permissions", headers=h).json()["auto_send_allowed"] is True


@pytest.mark.e2e
def test_only_someone_who_can_approve_turns_on_sending_without_approval(cast, test_client, launched):
    c = cast({"broadcast_allow_auto_send": True})
    admin_h, editor_h = _h(c["admin"]["token"], c["org"]), _h(c["rep1"]["token"], c["org"])
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]
    assert test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=admin_h).status_code == 200
    assert test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": c["rep1"]["user_id"], "role": "edit"},
                            headers=admin_h).status_code == 200

    # An editor without the send permission can't turn it on.
    assert test_client.patch(f"/api/broadcasts/{bid}", json={"auto_send": True}, headers=editor_h).status_code == 403
    assert test_client.get(f"/api/broadcasts/{bid}", headers=admin_h).json()["broadcast"]["auto_send"] is False

    # Someone who can approve does, and the approval already given stands.
    b = test_client.patch(f"/api/broadcasts/{bid}", json={"auto_send": True}, headers=admin_h).json()["broadcast"]
    assert b["auto_send"] is True and b["approved_version"] == b["version"]

    # Any editor may turn it off.
    r = test_client.patch(f"/api/broadcasts/{bid}", json={"auto_send": False}, headers=editor_h)
    assert r.status_code == 200 and r.json()["broadcast"]["auto_send"] is False


# ── approval rules ───────────────────────────────────────────────────────

@pytest.mark.e2e
def test_changing_the_broadcast_invalidates_the_samples(cast, test_client):
    c = cast()
    created = _personal(test_client, c)
    bid, run_id = created["broadcast"]["id"], created["run"]["id"]
    v0 = created["broadcast"]["version"]
    r = test_client.patch(f"/api/broadcasts/{bid}", json={"message": {"subject": "New", "template": "Hello {{first_name}}"}},
                          headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200 and r.json()["broadcast"]["version"] > v0
    r = test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 400 and r.json()["error_code"] == "broadcast.run_state"


@pytest.mark.e2e
def test_a_creator_can_prepare_but_only_a_sender_can_approve(cast, test_client, enterprise_license, create_role,
                                                               assign_role, launched):
    c = cast()
    admin = c["admin"]
    creator = c["rep1"]  # rep1 prepares; recipients are rep2 only
    roles = {}
    for name, perms in (("creator", ["create_broadcasts"]), ("sender", ["send_broadcasts"])):
        r = create_role(name=f"B {name} {uuid.uuid4().hex[:5]}", permissions=perms, user_token=admin["token"], org_id=c["org"])
        assert r.status_code == 200, r.text
        roles[name] = r.json()["id"]
    assign_role(role_id=roles["creator"], principal_type="user", principal_id=creator["user_id"], user_token=admin["token"], org_id=c["org"])
    assign_role(role_id=roles["sender"], principal_type="user", principal_id=c["plain"]["user_id"], user_token=admin["token"], org_id=c["org"])
    report = test_client.post("/api/reports", json={"title": "Creator's", "files": [], "data_sources": []},
                              headers=_h(creator["token"], c["org"])).json()
    rows = [r for r in _quota_rows(c) if r["email"] == c["rep2"]["email"]]
    step_id = asyncio.run(_seed_step(report["id"], creator["user_id"], c["org"], rows))
    r = test_client.post("/api/broadcasts", json={
        "report_id": report["id"], "title": "Mine", "recipients_step_id": step_id, "key_column": "email",
        "channels": ["in_app"], "message": {"subject": "Hi", "template": "Quota {{quota}}"}, "sample": True},
        headers=_h(creator["token"], c["org"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["broadcast"]["can_approve"] is False
    run_id = body["run"]["id"]
    r = test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=_h(creator["token"], c["org"]))
    assert r.status_code == 403
    assert not launched.started
    # Shared with a sender as an editor, the sender can approve it.
    bid = body["broadcast"]["id"]
    r = test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": c["plain"]["user_id"], "role": "edit"},
                         headers=_h(creator["token"], c["org"]))
    assert r.status_code == 200, r.text
    r = test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=_h(c["plain"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    assert launched.started


@pytest.mark.e2e
def test_above_the_threshold_a_second_person_must_approve(cast, test_client, launched):
    c = cast({"broadcast_second_approver_above": 1})
    created = _personal(test_client, c)  # 2 recipients > 1
    run_id = created["run"]["id"]
    # The card says so before anyone approves.
    assert created["review"]["approvals_required"] == 2 and created["review"]["approvals"] == 0
    r = test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200 and r.json()["run"]["status"] == "waiting_approval"
    review = test_client.get(f"/api/broadcasts/runs/{run_id}", headers=_h(c["admin"]["token"], c["org"])).json()["review"]
    assert review["approvals"] == 1
    assert not launched.started
    # The same person approving again does not count twice.
    r = test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    assert not launched.started and (r.status_code != 200 or r.json()["run"]["status"] == "waiting_approval")


# ── same message to a group ──────────────────────────────────────────────

@pytest.mark.e2e
def test_a_group_audience_gets_the_same_message_once_each(cast, test_client, enterprise_license, create_group,
                                                          add_user_to_group, launched):
    c = cast()
    g = create_group(name=f"Sales {uuid.uuid4().hex[:5]}", user_token=c["admin"]["token"], org_id=c["org"])
    gid = (g.json() if hasattr(g, "json") else g)["id"]
    for rep in (c["rep1"], c["rep2"]):
        add_user_to_group(group_id=gid, user_id=rep["user_id"], user_token=c["admin"]["token"], org_id=c["org"])
    r = _create(test_client, c, c["admin"]["token"], audience_group_ids=[gid], audience_user_ids=[c["rep1"]["user_id"]],
                message={"subject": "Kickoff", "template": "Hi {{first_name}}, kickoff is Monday."})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["broadcast"]["mode"] == "same"
    assert body["run"]["to_send"] == 2, "a person in the group and named directly is sent once"
    test_client.post(f"/api/broadcasts/runs/{body['run']['id']}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    launched()
    for rep in (c["rep1"], c["rep2"]):
        notes = _inbox(test_client, rep, c["org"])
        assert len(notes) == 1 and "Kickoff" in notes[0]["title"]
    assert _inbox(test_client, c["plain"], c["org"]) == []


# ── collaborators ────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_a_viewer_can_read_but_not_change_and_ownership_goes_only_to_an_editor(cast, test_client):
    c = cast()
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]
    admin_h = _h(c["admin"]["token"], c["org"])
    viewer = c["plain"]
    r = test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": viewer["user_id"], "role": "view"}, headers=admin_h)
    assert r.status_code == 200
    vh = _h(viewer["token"], c["org"])
    assert test_client.get(f"/api/broadcasts/{bid}", headers=vh).json()["broadcast"]["role"] == "view"
    assert test_client.patch(f"/api/broadcasts/{bid}", json={"title": "x"}, headers=vh).status_code == 403
    # Not an editor yet: no transfer.
    r = test_client.post(f"/api/broadcasts/{bid}/transfer", json={"user_id": viewer["user_id"]}, headers=admin_h)
    assert r.status_code == 400
    share_id = next(s["id"] for s in test_client.get(f"/api/broadcasts/{bid}", headers=admin_h).json()["broadcast"]["shares"])
    test_client.delete(f"/api/broadcasts/{bid}/shares/{share_id}", headers=admin_h)
    test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": viewer["user_id"], "role": "edit"}, headers=admin_h)
    r = test_client.post(f"/api/broadcasts/{bid}/transfer", json={"user_id": viewer["user_id"]}, headers=admin_h)
    assert r.status_code == 200, r.text
    after = r.json()["broadcast"]
    assert after["owner"]["id"] == viewer["user_id"]
    assert test_client.get(f"/api/broadcasts/{bid}", headers=vh).json()["broadcast"]["role"] == "owner"


# ── the receiver follows up ──────────────────────────────────────────────

@pytest.mark.e2e
def test_a_recipient_can_open_a_conversation_about_their_message(cast, test_client, launched):
    c = cast()
    created = _personal(test_client, c)
    test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    launched()
    rep1, rep2 = c["rep1"], c["rep2"]
    did = _inbox(test_client, rep1, c["org"])[0]["link"].split("/")[3]

    # Someone else can't attach rep1's message to their own conversation.
    r = test_client.post("/api/reports", json={"title": "x", "files": [], "data_sources": [], "broadcast_delivery_id": did},
                         headers=_h(rep2["token"], c["org"]))
    assert r.status_code in (403, 404)

    r = test_client.post("/api/reports", json={"title": "untitled report", "files": [], "data_sources": [],
                                               "broadcast_delivery_id": did}, headers=_h(rep1["token"], c["org"]))
    assert r.status_code == 200, r.text
    report_id = r.json()["id"]
    d = test_client.get(f"/api/broadcasts/deliveries/{did}", headers=_h(rep1["token"], c["org"])).json()
    assert report_id in d["previous_report_ids"]

    # The conversation shows the message on its first prompt, to its recipient only.
    mine = test_client.get(f"/api/reports/{report_id}", headers=_h(rep1["token"], c["org"])).json()
    assert mine["broadcast_message"]["id"] == did and mine["broadcast_message"]["subject"]
    other = test_client.get(f"/api/reports/{report_id}", headers=_h(c["admin"]["token"], c["org"]))
    assert other.status_code != 200 or other.json().get("broadcast_message") is None


async def _agent_broadcasts(report_id: str, org_id: str):
    """The <broadcasts> section the agent's context gets for this conversation."""
    from app.ai.context.context_hub import ContextHub
    from app.models.organization import Organization
    from app.models.report import Report

    async with async_session_maker() as db:
        hub = ContextHub(db=db, organization=await db.get(Organization, org_id),
                         report=await db.get(Report, report_id), data_sources=[], user=None)
        await hub.refresh_warm()
        return hub.get_view().warm.broadcasts


@pytest.mark.e2e
def test_the_agent_sees_the_conversations_broadcast_and_its_last_run(cast, test_client, launched):
    c = cast()
    created = _personal(test_client, c)
    seen = asyncio.run(_agent_broadcasts(c["report"]["id"], c["org"]))
    assert seen is not None, "the broadcasts section is missing once the broadcast has a run"
    item = next(i for i in seen.items if i.id == created["broadcast"]["id"])
    assert item.last_run and "0/2 sent" in item.last_run

    test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    launched()
    item = next(i for i in asyncio.run(_agent_broadcasts(c["report"]["id"], c["org"])).items
                if i.id == created["broadcast"]["id"])
    assert "2/2 sent" in item.last_run and item.id in seen.render()


# ── row-level security: data queried as each recipient ───────────────────

RLS_CODE = """
def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    table = {table!r}
    me = str(params.get("viewer") or "").lower()
    rows = [r for r in table if r["email"].lower() == me]
    if not rows and {leaky!r}:
        rows = table  # a source that does not filter for people it doesn't know
    return pd.DataFrame(rows, columns=["email", "quota", "closed_won"])
"""


async def _seed_identity_step(report_id, user_id, org_id, table, leaky=False) -> str:
    """A step whose code returns only the rows of the identity-bound viewer
    (params["viewer"] is resolved server-side from the session, never input)."""
    suffix = uuid.uuid4().hex[:8]
    async with async_session_maker() as db:
        widget = Widget(title=f"W {suffix}", slug=f"w-{suffix}", report_id=report_id)
        db.add(widget)
        await db.flush()
        query = Query(title="My quota", report_id=report_id, widget_id=widget.id, organization_id=org_id,
                      user_id=user_id, parameters=[{"name": "viewer", "type": "string", "source": "identity",
                                                    "identity_binding": "viewer.email"}])
        db.add(query)
        await db.flush()
        step = Step(title="My quota", slug=f"s-{suffix}", status="success", widget_id=widget.id, query_id=query.id,
                    code=RLS_CODE.format(table=table, leaky=leaky), data={"rows": [], "columns": []})
        db.add(step)
        await db.flush()
        query.default_step_id = step.id
        await db.commit()
        return str(step.id)


@pytest.mark.e2e
@pytest.mark.parametrize("leaky", [False, True])
def test_running_as_each_recipient_gives_each_only_the_rows_their_identity_returns(cast, test_client, launched, leaky):
    c = cast()
    table = [
        {"email": c["rep1"]["email"], "quota": 120_000, "closed_won": 131_000},
        {"email": c["rep2"]["email"], "quota": 64_000, "closed_won": 51_500},
        {"email": c["admin"]["email"], "quota": 1, "closed_won": 1},
    ]
    step_id = asyncio.run(_seed_identity_step(c["report"]["id"], c["admin"]["user_id"], c["org"], table, leaky))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                audience_user_ids=[c["rep1"]["user_id"], c["rep2"]["user_id"], c["plain"]["user_id"]],
                message={"subject": "Your quota", "template": "Closed {{closed_won}} of {{quota}}."})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["broadcast"]["run_as_recipient"] is True, "identity params turn on running as each recipient"
    by_email = {s["email"]: s for s in body["samples"]}
    assert "131,000 of 120,000" in by_email[c["rep1"]["email"]]["body"]
    assert "51,500 of 64,000" in by_email[c["rep2"]["email"]]["body"]
    # A member whose identity returns no rows gets nothing, not someone else's row.
    plain = next((s for s in body["samples"] if s["email"] == c["plain"]["email"]), None)
    assert plain is None or plain["status"] == "skipped"
    assert body["run"]["to_send"] >= 2

    test_client.post(f"/api/broadcasts/runs/{body['run']['id']}/approve", json={}, headers=_h(c["admin"]["token"], c["org"]))
    launched()
    for rep, mine, theirs in ((c["rep1"], "131,000", "51,500"), (c["rep2"], "51,500", "131,000")):
        did = _inbox(test_client, rep, c["org"])[0]["link"].split("/")[3]
        text = test_client.get(f"/api/broadcasts/deliveries/{did}", headers=_h(rep["token"], c["org"])).json()["body"]
        assert mine in text and theirs not in text
    assert _inbox(test_client, c["plain"], c["org"]) == []


# ── a model that writes nothing ──────────────────────────────────────────

@pytest.mark.e2e
def test_samples_the_model_could_not_write_are_shown_as_failed_and_block_approval(cast, test_client, monkeypatch):
    """The model's reply had no message: the samples fail with the reason,
    never count as passed, and approval is refused until new samples exist."""
    from app.services.broadcast_service import broadcast_service

    from types import SimpleNamespace

    async def _no_model(*a, **k):
        return SimpleNamespace(id="m-test", name="Test model", model_id="test-model", provider=None)

    async def _no_message(*a, **k):
        return None, "The model replied without a message"

    monkeypatch.setattr(broadcast_service, "_model", _no_model)
    monkeypatch.setattr(broadcast_service, "_llm_write", _no_message)
    c = cast()
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                message={"subject": "Your quota", "ai_prompt": "Tell each rep how far they are from quota."})
    assert r.status_code == 200, r.text
    created = r.json()
    assert created["samples"], created
    for s in created["samples"]:
        assert s["status"] == "failed"
        assert s["error"] == "The model replied without a message"
    review = created["review"]
    assert review["samples_passed"] == 0
    assert review["samples_failed"] == len(created["samples"])
    assert review["failure"] == "The model replied without a message"
    assert review["model"]["name"] == "Test model"

    r = test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={},
                         headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 400, r.text
    assert "could not be written" in r.text.lower()


@pytest.mark.e2e
@pytest.mark.parametrize("message, table_added", [
    ({"ai_prompt": "Sum up their deals."}, False),
    ({"ai_prompt": "Sum up their deals.", "template": "Hi {{first_name}}\n{{ai}}"}, False),
    ({"ai_prompt": "Sum up their deals.", "template": "Hi {{first_name}}"}, True),
    ({"template": "Hi {{first_name}}"}, True),
])
def test_inline_rows_are_added_as_a_table_only_when_the_model_did_not_write_the_message(
        cast, test_client, monkeypatch, message, table_added):
    """The model is given each person's rows and writes them up; adding the
    raw table under its text would repeat them."""
    from types import SimpleNamespace

    from app.services.broadcast_service import broadcast_service
    prompts = []

    async def _model(*a, **k):
        return SimpleNamespace(id="m-test", name="Test model", model_id="test-model", provider=None)

    async def _write(model, prompt, broadcast_id):
        prompts.append(prompt)
        return {"subject": "Deals", "body": "Two deals are open.", "short_body": ""}, None

    monkeypatch.setattr(broadcast_service, "_model", _model)
    monkeypatch.setattr(broadcast_service, "_llm_write", _write)
    c = cast()
    people = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    deals = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], [
        {"email": c[rep]["email"], "deal": f"{rep}-{n}"} for rep in ("rep1", "rep2") for n in (1, 2)], title="Deals"))

    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=people, key_column="email",
                message={"subject": "Deals", **message},
                details=[{"step_id": deals, "key_column": "email", "mode": "inline"}])

    assert r.status_code == 200, r.text
    bodies = {s["email"]: s["body"] for s in r.json()["samples"]}
    assert set(bodies) == {c["rep1"]["email"], c["rep2"]["email"]}
    for rep in ("rep1", "rep2"):
        body = bodies[c[rep]["email"]]
        assert ("email | deal" in body) is table_added, body
        assert all((f"{rep}-{n}" in body) is table_added for n in (1, 2))
        if "ai_prompt" in message:
            assert any(f"{rep}-1" in p and f"{rep}-2" in p for p in prompts)


@pytest.mark.e2e
def test_the_writing_model_can_be_picked_and_must_be_enabled_in_the_org(cast, test_client):
    c = cast()
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]
    r = test_client.patch(f"/api/broadcasts/{bid}", json={"llm_model_id": "not-a-model"},
                          headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 400, r.text
    r = test_client.patch(f"/api/broadcasts/{bid}", json={"llm_model_id": None},
                          headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    assert r.json()["broadcast"]["llm_model_id"] is None


@pytest.mark.e2e
def test_trying_a_failed_sample_again_clears_the_failure(cast, test_client, monkeypatch):
    from types import SimpleNamespace
    from app.services.broadcast_service import broadcast_service
    replies = {"ok": False}

    async def _model(*a, **k):
        return SimpleNamespace(id="m-test", name="Test model", model_id="test-model", provider=None)

    async def _write(*a, **k):
        if replies["ok"]:
            return {"subject": "Your quota", "body": "You are close to quota.", "short_body": ""}, None
        return None, "The model returned an empty reply"

    monkeypatch.setattr(broadcast_service, "_model", _model)
    monkeypatch.setattr(broadcast_service, "_llm_write", _write)
    c = cast()
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    created = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                      message={"subject": "Your quota", "ai_prompt": "Say how close they are."}).json()
    sample = created["samples"][0]
    assert sample["status"] == "failed"
    replies["ok"] = True
    r = test_client.post(f"/api/broadcasts/deliveries/{sample['id']}/regenerate", json={},
                         headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "drafted" and r.json()["error"] is None


@pytest.mark.e2e
def test_a_waiting_card_can_approve_samples_remade_in_the_panel(cast, test_client, launched):
    """The agent's session loaded the broadcast before the panel remade the
    samples; approving the new run from that session must not see the old
    version and refuse."""
    from sqlalchemy import select
    from app.models.broadcast import Broadcast, BroadcastRun
    from app.models.user import User
    from app.services.broadcast_service import broadcast_service as svc
    c = cast()
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]

    async def _go():
        async with async_session_maker() as agent_db:
            b = await agent_db.get(Broadcast, bid)
            assert b.version == 1
            # The panel, in its own requests: a change, then new samples.
            r = test_client.patch(f"/api/broadcasts/{bid}", json={"title": "Quota update (v2)"},
                                  headers=_h(c["admin"]["token"], c["org"]))
            assert r.status_code == 200, r.text
            r = test_client.post(f"/api/broadcasts/{bid}/sample", json={}, headers=_h(c["admin"]["token"], c["org"]))
            assert r.status_code == 200, r.text
            new_run = await agent_db.get(BroadcastRun, r.json()["run"]["id"])
            user = (await agent_db.execute(select(User).where(User.id == c["admin"]["user_id"]))).scalars().first()
            done = await svc.approve(agent_db, new_run, user)
            assert done.status in ("writing", "approved"), done.status
    asyncio.run(_go())


# ── the recipient list: every message, a page at a time ──────────────────

@pytest.mark.e2e
def test_the_review_list_pages_filters_and_writes_messages_not_yet_written(cast, test_client, invite_user_to_org,
                                                                            monkeypatch):
    from app.services.broadcast_service import broadcast_service
    launched_writes = []
    monkeypatch.setattr(broadcast_service, "launch_prewrite", lambda rid: launched_writes.append(rid))
    c = cast()
    extra = [invite_user_to_org(org_id=c["org"], admin_token=c["admin"]["token"]) for _ in range(4)]
    rows = _quota_rows(c) + [
        {"email": u["email"], "rep_name": f"Rep {i}", "quota": 1000 * (i + 1), "closed_won": 900 * (i + 1)}
        for i, u in enumerate(extra)]
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], rows))
    created = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email").json()
    run_id = created["run"]["id"]
    h = _h(c["admin"]["token"], c["org"])

    page = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries?filter=all&limit=2", headers=h).json()
    assert page["total"] == 6 and len(page["items"]) == 2
    assert page["counts"]["all"] == 6 and page["counts"]["not_sent"] == 1
    assert page["counts"]["pending"] == 2, page["counts"]   # 4 samples written, 2 not yet
    assert page["estimate"] is None                           # a template costs nothing to write
    assert page["items"][0]["preview"]

    pending = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries?filter=pending", headers=h).json()
    assert pending["total"] == 2, pending
    assert all(i["preview"] == "" for i in pending["items"]), pending["items"]
    one = pending["items"][0]
    r = test_client.post(f"/api/broadcasts/deliveries/{one['id']}/write", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "drafted" and r.json()["body"]
    # Writing again returns it as it is.
    assert test_client.post(f"/api/broadcasts/deliveries/{one['id']}/write", headers=h).json()["body"] == r.json()["body"]

    found = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries?q={extra[2]['email'][:12]}", headers=h).json()
    assert [i["email"] for i in found["items"]] == [extra[2]["email"]]
    assert test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries?filter=nope", headers=h).status_code == 400

    r = test_client.post(f"/api/broadcasts/runs/{run_id}/write_all", headers=h)
    assert r.status_code == 200, r.text
    assert launched_writes == [run_id]
    asyncio.run(broadcast_service._prewrite(run_id))
    counts = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries?limit=1", headers=h).json()["counts"]
    assert counts["pending"] == 0 and counts["ready"] == 6

    # A recipient can't page through other people's messages.
    rep = c["rep1"]
    r = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries", headers=_h(rep["token"], c["org"]))
    assert r.status_code in (403, 404)
    # Nor read or write one through the preview routes, even one already written.
    for path in (f"/api/broadcasts/deliveries/{one['id']}/write",):
        assert test_client.post(path, headers=_h(rep["token"], c["org"])).status_code in (403, 404)
    assert test_client.get(f"/api/broadcasts/deliveries/{one['id']}/preview",
                           headers=_h(rep["token"], c["org"])).status_code in (403, 404)


@pytest.mark.e2e
def test_a_reviewer_can_leave_one_person_out_and_put_them_back(cast, test_client, launched):
    c = cast()
    b = _personal(test_client, c)
    h = _h(c["admin"]["token"], c["org"])
    run_id = b["run"]["id"]
    rows = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries", headers=h).json()["items"]
    rep2_row = next(r for r in rows if r["email"] == c["rep2"]["email"])

    # A recipient can't take someone out.
    r = test_client.post(f"/api/broadcasts/deliveries/{rep2_row['id']}/leave_out", headers=_h(c["rep1"]["token"], c["org"]))
    assert r.status_code in (403, 404)

    r = test_client.post(f"/api/broadcasts/deliveries/{rep2_row['id']}/leave_out", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "left_out" and "Left out by" in r.json()["skip_reason"]
    page = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries?filter=left_out", headers=h).json()
    assert [i["id"] for i in page["items"]] == [rep2_row["id"]]
    assert page["counts"]["left_out"] == 1 and page["counts"]["all"] == 1
    assert test_client.get(f"/api/broadcasts/runs/{run_id}", headers=h).json()["run"]["to_send"] == 1

    # Put back: the written message returns as it was.
    r = test_client.post(f"/api/broadcasts/deliveries/{rep2_row['id']}/put_back", headers=h)
    assert r.json()["status"] == "drafted" and r.json()["body"]
    assert test_client.get(f"/api/broadcasts/runs/{run_id}", headers=h).json()["run"]["to_send"] == 2

    # New samples keep them out; approval sends to everyone else.
    test_client.post(f"/api/broadcasts/deliveries/{rep2_row['id']}/leave_out", headers=h)
    new = test_client.post(f"/api/broadcasts/{b['broadcast']['id']}/sample", json={}, headers=h).json()["run"]
    assert new["id"] != run_id and new["to_send"] == 1
    r = test_client.post(f"/api/broadcasts/runs/{new['id']}/approve", json={}, headers=h)
    assert r.status_code == 200, r.text
    launched()
    assert len(_inbox(test_client, c["rep1"], c["org"])) == 1
    assert _inbox(test_client, c["rep2"], c["org"]) == []
    # A sent run can't be changed.
    sent_row = test_client.get(f"/api/broadcasts/runs/{new['id']}/deliveries?filter=sent", headers=h).json()["items"][0]
    assert test_client.post(f"/api/broadcasts/deliveries/{sent_row['id']}/leave_out", headers=h).status_code == 400


# ── the agent tool's step references ─────────────────────────────────────

@pytest.mark.e2e
def test_the_tool_finds_the_recipients_table_without_an_exact_step_id(cast):
    """The model need not copy the step UUID: omitted, a query id or a
    prefix all land on the table; a made-up id lists the tables."""
    from app.ai.tools.implementations._broadcast_steps import (
        StepRefError, load_report_tables, resolve_all, resolve_ref)
    c = cast()
    other = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"],
                                   [{"region": "north", "total": 1}], title="Regions"))
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))

    async def _tables():
        async with async_session_maker() as db:
            return await load_report_tables(db, c["report"]["id"])
    tables = asyncio.run(_tables())

    assert {t.step_id for t in tables} == {step_id, other}
    rec = next(t for t in tables if t.step_id == step_id)
    assert rec.row_count == 3 and "email" in rec.columns
    assert resolve_ref(rec.query_id, tables) == step_id
    assert resolve_ref(step_id[:8], tables) == step_id
    got, *_ = resolve_all(tables, recipients_step_id=None, key_column="email", personal=True,
                          detail_step_ids=[], shared_step_ids=[])
    assert got == step_id
    with pytest.raises(StepRefError) as e:
        resolve_all(tables, recipients_step_id=str(uuid.uuid4()), key_column="email", personal=True,
                    detail_step_ids=[], shared_step_ids=[])
    assert step_id in str(e.value) and "Regions" in str(e.value)


@pytest.mark.e2e
def test_send_me_a_test_reports_each_channel_instead_of_failing(cast, test_client, monkeypatch):
    """A provider error on one channel used to fail the whole test as a bare
    500 ("Something went wrong"). Now each channel reports its own outcome."""
    from app.services.broadcast_service import broadcast_service

    async def boom(*a, **kw):
        raise RuntimeError("SMTP refused")
    monkeypatch.setattr(broadcast_service, "_send_email", boom)

    async def smtp_on(*a, **kw):
        return True
    monkeypatch.setattr(broadcast_service, "email_available", smtp_on)

    c = cast()
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                channels=["in_app", "email", "whatsapp"])
    assert r.status_code == 200, r.text
    b_id = r.json()["broadcast"]["id"]
    r = test_client.post(f"/api/broadcasts/{b_id}/test", json={"delivery_id": None},
                         headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["results"]["in_app"] == "sent"
    assert body["results"]["email"] == "failed" and "SMTP refused" in body["errors"]["email"]
    assert body["results"]["whatsapp"] == "not_linked"


@pytest.mark.e2e
def test_email_reaches_nobody_without_smtp_and_says_so(cast, test_client, monkeypatch):
    """Customer: Email was ticked, the card listed it and the test said "sent",
    but the organization had no SMTP server, so nothing went out. Without a
    transport, email is not a channel that reaches anyone, the reason says
    why, the test reports it and the panel is told."""
    from app.services.broadcast_service import broadcast_service

    async def smtp_off(*a, **kw):
        return False
    monkeypatch.setattr(broadcast_service, "email_available", smtp_off)

    c = cast()
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                channels=["email"])
    assert r.status_code == 200, r.text
    created = r.json()
    assert created["run"]["to_send"] == 0
    reasons = {n["skip_reason"] for n in created["not_sent"]}
    assert any("no SMTP server is configured" in x for x in reasons), reasons

    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email",
                channels=["in_app", "email"])
    b_id = r.json()["broadcast"]["id"]
    assert r.json()["run"]["to_send"] == 2        # members still get it in-app
    r = test_client.post(f"/api/broadcasts/{b_id}/test", json={"delivery_id": None},
                         headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    assert r.json()["results"] == {"in_app": "sent", "email": "no_smtp"}

    r = test_client.get("/api/broadcasts/permissions", headers=_h(c["admin"]["token"], c["org"]))
    assert r.json()["email_configured"] is False


@pytest.mark.e2e
def test_whatsapp_test_with_two_linked_numbers_uses_the_latest_one(cast, test_client, monkeypatch):
    """Customer: "Send me a test" with WhatsApp failed as a bare 500. A user
    linked twice (two phones) made get_mapping_by_app_user raise
    MultipleResultsFound. Now the latest verified mapping wins, and the
    message goes from the number that mapping belongs to."""
    from datetime import datetime, timedelta
    from app.models.external_user_mapping import ExternalUserMapping
    from app.services.broadcast_service import broadcast_service
    from app.services.external_platform_service import ExternalPlatformService

    async def _probe_ok(self, access_token, phone_number_id):
        return {"success": True, "info": {"display_phone_number": "+15550000000", "verified_name": "Acme"}}
    monkeypatch.setattr(ExternalPlatformService, "_test_whatsapp_token", _probe_ok)

    sent = []

    async def _fake_send(platform, mapping, d, *, subject=None, body=None):
        sent.append((str(platform.id), mapping.external_user_id))
        return True
    monkeypatch.setattr(broadcast_service, "_send_whatsapp", _fake_send)

    c = cast()
    admin = c["admin"]

    def _connect():
        body = {"access_token": "tok", "phone_number_id": "PNID_" + uuid.uuid4().hex[:8],
                "waba_id": "waba-1", "app_secret": "secret", "verify_token": "verify"}
        r = test_client.post("/api/settings/integrations/whatsapp", json=body, headers=_h(admin["token"], c["org"]))
        assert r.status_code == 200, r.text
        return r.json()["id"]
    old_number, new_number = _connect(), _connect()

    async def _link():
        now = datetime.utcnow()
        async with async_session_maker() as db:
            db.add(ExternalUserMapping(organization_id=c["org"], platform_id=old_number, platform_type="whatsapp",
                                       external_user_id="972500000001", app_user_id=admin["user_id"],
                                       is_verified=True, last_inbound_at=now - timedelta(days=3)))
            db.add(ExternalUserMapping(organization_id=c["org"], platform_id=new_number, platform_type="whatsapp",
                                       external_user_id="972500000002", app_user_id=admin["user_id"],
                                       is_verified=True, last_inbound_at=now - timedelta(minutes=5)))
            db.add(ExternalUserMapping(organization_id=c["org"], platform_id=new_number, platform_type="whatsapp",
                                       external_user_id="972500000003", app_user_id=admin["user_id"],
                                       is_verified=False, last_inbound_at=now))
            await db.commit()
    asyncio.run(_link())

    step_id = asyncio.run(_seed_step(c["report"]["id"], admin["user_id"], c["org"], _quota_rows(c)))
    r = _create(test_client, c, admin["token"], recipients_step_id=step_id, key_column="email",
                channels=["in_app", "whatsapp"])
    assert r.status_code == 200, r.text
    b_id = r.json()["broadcast"]["id"]

    r = test_client.post(f"/api/broadcasts/{b_id}/test", json={"delivery_id": None},
                         headers=_h(admin["token"], c["org"]))
    assert r.status_code == 200, r.text
    assert r.json()["results"]["whatsapp"] == "sent", r.json()
    assert sent == [(new_number, "972500000002")]


@pytest.mark.e2e
def test_the_next_send_is_on_the_right_weekday_in_the_org_timezone(cast, test_client):
    """A Monday-08:00 schedule fires on Monday at 08:00 in the org's timezone,
    and the panel is told which zone that is. (The preview used crontab
    weekday numbering that starts at Monday, and the server's own zone.)"""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    c = cast({"timezone": "Asia/Jerusalem"})
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]
    r = test_client.put(f"/api/broadcasts/{bid}/schedule", json={"cron": "0 8 * * 1", "mode": "saved"},
                        headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    sc = r.json()["broadcast"]["schedule"]
    assert sc["timezone"] == "Asia/Jerusalem"
    nxt = datetime.fromisoformat(sc["next_run_at"]).astimezone(ZoneInfo("Asia/Jerusalem"))
    assert (nxt.weekday(), nxt.hour, nxt.minute) == (0, 8, 0)

    r = test_client.put(f"/api/broadcasts/{bid}/schedule", json={"cron": "0 6 10 * *", "mode": "saved"},
                        headers=_h(c["admin"]["token"], c["org"]))
    nxt = datetime.fromisoformat(r.json()["broadcast"]["schedule"]["next_run_at"]).astimezone(ZoneInfo("Asia/Jerusalem"))
    assert (nxt.day, nxt.hour) == (10, 6)

    # A schedule that cannot run is refused and the current one stays.
    for cron in ("not a cron", "61 8 * * *", "0 8 31 2 *"):
        r = test_client.put(f"/api/broadcasts/{bid}/schedule", json={"cron": cron, "mode": "saved"},
                            headers=_h(c["admin"]["token"], c["org"]))
        assert r.status_code == 400, (cron, r.text)
    r = test_client.get(f"/api/broadcasts/{bid}", headers=_h(c["admin"]["token"], c["org"]))
    assert r.json()["broadcast"]["schedule"]["cron"] == "0 6 10 * *"


@pytest.mark.e2e
def test_the_details_say_whether_the_conversation_opens_for_this_person(cast, test_client):
    """A collaborator on a broadcast is not a reader of its conversation (the
    report page is owner-only). The details say so, and agree with the report
    page: closed while the report is private, open once it is shared internally."""
    from app.models.report import Report
    c = cast()
    bid = _personal(test_client, c)["broadcast"]["id"]
    rid = c["report"]["id"]
    r = test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": c["rep1"]["user_id"], "role": "edit"},
                         headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text

    def details(user):
        rep = test_client.get(f"/api/broadcasts/{bid}", headers=_h(user["token"], c["org"])).json()["broadcast"]["report"]
        page = test_client.get(f"/api/reports/{rid}", headers=_h(user["token"], c["org"])).status_code
        return rep, page

    rep, page = details(c["admin"])
    assert rep["id"] == rid and rep["title"] == "Quota" and rep["can_open"] is True and page == 200
    assert rep["owner"]["id"] == c["admin"]["user_id"]

    rep, page = details(c["rep1"])
    assert rep["can_open"] is False and page == 403

    async def _share_internally():
        async with async_session_maker() as db:
            report = await db.get(Report, rid)
            report.artifact_visibility = "internal"
            await db.commit()
    asyncio.run(_share_internally())
    rep, page = details(c["rep1"])
    assert rep["can_open"] is True and page == 200


@pytest.mark.e2e
def test_a_collaborator_reads_every_run_and_its_recipients_without_the_conversation(cast, test_client, launched):
    """The details window lists the runs and who each went to. A collaborator
    who can't open the conversation still reads them; someone with no role on
    the broadcast doesn't."""
    c = cast()
    created = _personal(test_client, c)
    bid, run1 = created["broadcast"]["id"], created["run"]["id"]
    admin = _h(c["admin"]["token"], c["org"])
    assert test_client.post(f"/api/broadcasts/runs/{run1}/approve", json={}, headers=admin).status_code == 200
    launched()
    run2 = test_client.post(f"/api/broadcasts/{bid}/sample", json={}, headers=admin).json()["run"]["id"]
    test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": c["rep1"]["user_id"], "role": "view"}, headers=admin)

    rep1 = _h(c["rep1"]["token"], c["org"])
    assert test_client.get(f"/api/reports/{c['report']['id']}", headers=rep1).status_code == 403
    runs = test_client.get(f"/api/broadcasts/{bid}/runs", headers=rep1).json()["items"]
    assert [r["id"] for r in runs] == [run2, run1]
    sent = test_client.get(f"/api/broadcasts/runs/{run1}/deliveries?filter=sent", headers=rep1).json()
    assert sent["total"] == 2 and {d["status"] for d in sent["items"]} == {"sent"}
    held = test_client.get(f"/api/broadcasts/runs/{run1}/deliveries?filter=not_sent", headers=rep1).json()
    assert held["total"] == 1 and held["items"][0]["skip_reason"]

    plain = _h(c["plain"]["token"], c["org"])
    assert test_client.get(f"/api/broadcasts/{bid}/runs", headers=plain).status_code in (403, 404)


# ── scheduling a broadcast from the agent ────────────────────────────────
#
# Asked to "schedule it every Thursday at 18:00", the agent had no tool that
# schedules a broadcast and made a create_scheduled_task: a separate job the
# broadcast's panel showed as "Not scheduled". The schedule now goes on the
# broadcast (schedule_broadcast, or create_broadcast's `schedule`), and
# create_scheduled_task refuses in a conversation with broadcasts unless the
# task is about something else.

def _invoke_tool(tool, tool_input, c, who="admin", model=None):
    """Run a tool as the agent does: real session, real principal."""
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    async def _go():
        async with async_session_maker() as db:
            ctx = {"db": db, "user": await db.get(User, str(c[who]["user_id"])),
                   "report": await db.get(Report, str(c["report"]["id"])),
                   "organization": await db.get(Organization, str(c["org"])), "model": model}
            return [e async for e in tool.run_stream(tool_input, ctx)]
    events = asyncio.run(_go())
    end = next(e for e in events if getattr(e, "type", "") == "tool.end")
    return end.payload["output"], end.payload["observation"]["summary"]


def _report_tasks(c):
    from sqlalchemy import select
    from app.models.scheduled_prompt import ScheduledPrompt

    async def _q():
        async with async_session_maker() as db:
            rows = (await db.execute(select(ScheduledPrompt).where(
                ScheduledPrompt.report_id == str(c["report"]["id"]), ScheduledPrompt.deleted_at.is_(None)))).scalars().all()
            return [(r.cron_schedule, r.broadcast_id) for r in rows]
    return asyncio.run(_q())


def _schedule_of(test_client, c, bid):
    return test_client.get(f"/api/broadcasts/{bid}", headers=_h(c["admin"]["token"], c["org"])).json()["broadcast"]["schedule"]


@pytest.mark.e2e
def test_the_agent_schedules_a_broadcast_on_the_broadcast_itself(cast, test_client):
    from app.ai.tools.implementations.schedule_broadcast import ScheduleBroadcastTool
    c = cast()
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]
    runs_before = len(test_client.get(f"/api/broadcasts/{bid}/runs", headers=_h(c["admin"]["token"], c["org"])).json()["items"])

    out, summary = _invoke_tool(ScheduleBroadcastTool(), {"broadcast_id": bid, "cron": "0 18 * * 4"}, c)
    assert out["success"] is True and out["cron"] == "0 18 * * 4" and out["mode"] == "saved"
    assert "create_scheduled_task" not in summary or "Do not also create a scheduled task" in summary
    sc = _schedule_of(test_client, c, bid)
    assert sc["cron"] == "0 18 * * 4" and sc["mode"] == "saved"
    # The only scheduled job on the report is the broadcast's own; nothing was
    # sampled or sent.
    assert _report_tasks(c) == [("0 18 * * 4", bid)]
    assert len(test_client.get(f"/api/broadcasts/{bid}/runs", headers=_h(c["admin"]["token"], c["org"])).json()["items"]) == runs_before

    out, _ = _invoke_tool(ScheduleBroadcastTool(), {"broadcast_id": bid, "cron": "0 8 10 * *", "mode": "agent"}, c)
    assert out["success"] and _schedule_of(test_client, c, bid)["mode"] == "agent"
    assert _report_tasks(c) == [("0 8 10 * *", bid)]

    out, summary = _invoke_tool(ScheduleBroadcastTool(), {"broadcast_id": bid, "cron": None}, c)
    assert out["success"] and "removed" in summary
    assert _schedule_of(test_client, c, bid) is None and _report_tasks(c) == []


@pytest.mark.e2e
def test_the_agent_says_whether_scheduled_runs_wait_for_approval(cast, test_client, update_organization_settings):
    from app.ai.tools.implementations.schedule_broadcast import ScheduleBroadcastTool
    waits = "nothing is sent without approval"
    c = cast({"broadcast_allow_auto_send": True})
    h = _h(c["admin"]["token"], c["org"])
    bid = _personal(test_client, c)["broadcast"]["id"]

    def schedule(mode="saved"):
        return _invoke_tool(ScheduleBroadcastTool(), {"broadcast_id": bid, "cron": "0 18 * * 4", "mode": mode}, c)[1]

    assert waits in schedule()
    assert test_client.patch(f"/api/broadcasts/{bid}", json={"auto_send": True}, headers=h).status_code == 200
    summary = schedule()
    assert waits not in summary and "sends them without approval" in summary
    # The agent redoing the analysis always ends in a run that waits.
    assert waits in schedule("agent")
    # The org switch wins over the broadcast's own setting.
    update_organization_settings({"broadcast_allow_auto_send": False}, user_token=c["admin"]["token"], org_id=c["org"])
    assert waits in schedule()


@pytest.mark.e2e
def test_schedule_broadcast_refuses_sub_hourly_and_people_who_cannot_edit(cast, test_client):
    from app.ai.tools.implementations.schedule_broadcast import ScheduleBroadcastTool
    c = cast()
    bid = _personal(test_client, c)["broadcast"]["id"]
    out, summary = _invoke_tool(ScheduleBroadcastTool(), {"broadcast_id": bid, "cron": "*/15 * * * *"}, c)
    assert out["success"] is False and "hourly" in summary
    out, summary = _invoke_tool(ScheduleBroadcastTool(), {"broadcast_id": bid, "cron": "0 18 * * 4"}, c, who="rep1")
    assert out["success"] is False
    assert _schedule_of(test_client, c, bid) is None and _report_tasks(c) == []


@pytest.mark.e2e
def test_a_scheduled_task_in_a_conversation_with_a_broadcast_points_to_schedule_broadcast(cast, test_client):
    from app.ai.tools.implementations.create_scheduled_task import CreateScheduledTaskTool
    c = cast()
    bid = _personal(test_client, c)["broadcast"]["id"]
    ask = {"title": "Weekly update", "task_prompt": "Send the weekly update to the center managers.",
           "cron_schedule": "0 18 * * 4"}
    out, summary = _invoke_tool(CreateScheduledTaskTool(), ask, c)
    assert out["success"] is False
    assert "schedule_broadcast" in summary and bid in summary and "0 18 * * 4" in summary
    assert _report_tasks(c) == []

    # Something else entirely may still be scheduled here.
    out, _ = _invoke_tool(CreateScheduledTaskTool(), {**ask, "task_prompt": "Refresh the dashboard.", "not_a_broadcast": True}, c)
    assert out["success"] is True
    assert _report_tasks(c) == [("0 18 * * 4", None)]


@pytest.mark.e2e
def test_create_broadcast_saves_the_schedule_it_is_given(cast, test_client):
    """create_broadcast with `schedule`: saved on the new broadcast, and the
    result says so."""
    from app.ai.tools.implementations.create_broadcast import CreateBroadcastTool

    c = cast()
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    out, summary = _invoke_tool(CreateBroadcastTool(), {
        "title": "Weekly update", "recipients_step_id": step_id, "key_column": "email", "channels": ["in_app"],
        "template": "Hi {{first_name}}, you closed {{closed_won}} of {{quota}}.",
        "schedule": {"cron": "0 18 * * 4"}}, c)
    assert out["status"] == "awaiting_review" and out["broadcast_id"]
    assert "scheduled (0 18 * * 4" in summary
    assert _schedule_of(test_client, c, out["broadcast_id"])["cron"] == "0 18 * * 4"
    assert _report_tasks(c) == [("0 18 * * 4", out["broadcast_id"])]

    out, summary = _invoke_tool(CreateBroadcastTool(), {
        "title": "Too often", "recipients_step_id": step_id, "key_column": "email", "channels": ["in_app"],
        "template": "Hi", "schedule": {"cron": "*/10 * * * *"}}, c)
    assert out["status"] == "invalid" and "hourly" in summary


# ── approvers hear by email too ─────────────────────────────────────────

@pytest.fixture
def mailed(monkeypatch):
    """Record approver emails instead of sending them; SMTP counts as set up."""
    from app.services.broadcast_service import broadcast_service
    sent = []
    monkeypatch.setattr(broadcast_service, "_queue_notice_email",
                        lambda org, to, subject, text: sent.append({"to": list(to), "subject": subject, "text": text}))

    async def smtp_on(*a, **kw):
        return True
    monkeypatch.setattr(broadcast_service, "email_available", smtp_on)
    return sent


def _sender_role(c, create_role, assign_role, user):
    r = create_role(name=f"B sender {uuid.uuid4().hex[:5]}", permissions=["send_broadcasts"],
                    user_token=c["admin"]["token"], org_id=c["org"])
    assert r.status_code == 200, r.text
    assign_role(role_id=r.json()["id"], principal_type="user", principal_id=user["user_id"],
                user_token=c["admin"]["token"], org_id=c["org"])


@pytest.mark.e2e
def test_a_scheduled_run_waiting_for_approval_emails_each_approver(cast, test_client, launched, mailed, monkeypatch):
    """Approvers only heard in the app's bell: someone who was not in the app
    never saw the run, and it expired after 48 hours without a word."""
    from app.services.broadcast_service import broadcast_service
    real_gather = broadcast_service.gather
    monkeypatch.setattr(broadcast_service, "gather", lambda db, b, fresh=False: real_gather(db, b, fresh=False))
    c = cast()
    h = _h(c["admin"]["token"], c["org"])
    created = _personal(test_client, c)
    bid = created["broadcast"]["id"]
    assert test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=h).status_code == 200
    launched()
    # An editor without the send permission is not an approver and gets no email.
    assert test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": c["rep1"]["user_id"], "role": "edit"},
                            headers=h).status_code == 200
    mailed.clear()

    rid = asyncio.run(broadcast_service.fire_scheduled(bid))
    run = test_client.get(f"/api/broadcasts/runs/{rid}", headers=h).json()["run"]
    assert run["status"] == "waiting_approval"
    assert [m["to"] for m in mailed] == [[c["admin"]["email"]]]
    mail = mailed[0]
    assert "Quota update" in mail["subject"] and "ready to send" in mail["subject"]
    assert f"/reports/{c['report']['id']}?broadcast={bid}" in mail["text"]
    assert "about 48 hours" in mail["text"]


@pytest.mark.e2e
def test_a_second_approver_is_asked_by_email_but_not_the_first(cast, test_client, launched, mailed,
                                                                enterprise_license, create_role, assign_role):
    c = cast({"broadcast_second_approver_above": 1})
    _sender_role(c, create_role, assign_role, c["plain"])
    created = _personal(test_client, c)
    bid, run_id = created["broadcast"]["id"], created["run"]["id"]
    h = _h(c["admin"]["token"], c["org"])
    assert test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": c["plain"]["user_id"], "role": "edit"},
                            headers=h).status_code == 200
    mailed.clear()
    r = test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=h)
    assert r.status_code == 200 and r.json()["run"]["status"] == "waiting_approval"
    assert [m["to"] for m in mailed] == [[c["plain"]["email"]]]
    assert "needs a second approver" in mailed[0]["subject"]


@pytest.mark.e2e
def test_the_owner_is_emailed_when_unapproved_runs_pause_the_broadcast(cast, test_client, mailed):
    from datetime import datetime, timedelta
    from app.models.broadcast import Broadcast, BroadcastRun
    from app.services.broadcast_service import broadcast_service, MAX_CONSECUTIVE_EXPIRED
    c = cast()
    created = _personal(test_client, c)
    bid, run_id = created["broadcast"]["id"], created["run"]["id"]

    async def overdue():
        async with async_session_maker() as db:
            (await db.get(Broadcast, bid)).consecutive_expired = MAX_CONSECUTIVE_EXPIRED - 1
            run = await db.get(BroadcastRun, run_id)
            run.status, run.expires_at = "waiting_approval", datetime.utcnow() - timedelta(minutes=1)
            await db.commit()
    asyncio.run(overdue())
    mailed.clear()
    asyncio.run(broadcast_service.tick())
    assert [m["to"] for m in mailed] == [[c["admin"]["email"]]]
    assert "was paused" in mailed[0]["subject"] and f"broadcast={bid}" in mailed[0]["text"]


@pytest.mark.e2e
def test_no_approver_email_without_outgoing_email(cast, test_client, monkeypatch, enterprise_license,
                                                 create_role, assign_role):
    from app.services.broadcast_service import broadcast_service
    sent = []
    monkeypatch.setattr(broadcast_service, "_queue_notice_email", lambda *a: sent.append(a))

    async def smtp_off(*a, **kw):
        return False
    monkeypatch.setattr(broadcast_service, "email_available", smtp_off)
    c = cast({"broadcast_second_approver_above": 1})
    _sender_role(c, create_role, assign_role, c["plain"])
    created = _personal(test_client, c)
    h = _h(c["admin"]["token"], c["org"])
    assert test_client.post(f"/api/broadcasts/{created['broadcast']['id']}/shares",
                            json={"user_id": c["plain"]["user_id"], "role": "edit"}, headers=h).status_code == 200
    r = test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={}, headers=h)
    assert r.status_code == 200 and r.json()["run"]["status"] == "waiting_approval"
    assert sent == []


@pytest.mark.e2e
def test_approver_emails_go_one_per_person_through_the_orgs_email(cast, monkeypatch):
    """Approvers don't see each other's address; the org's own outgoing email is used."""
    from types import SimpleNamespace
    from app.services.broadcast_service import broadcast_service
    from app.services.notification_service import NotificationService
    calls = []

    async def fake_send(self, **kw):
        calls.append(kw)
        return SimpleNamespace(status="sent")
    monkeypatch.setattr(NotificationService, "send_custom_email", fake_send)
    c = cast()
    asyncio.run(broadcast_service._send_notice_email(c["org"], ["a@example.test", "b@example.test"], "S", "T"))
    assert [k["recipients"] for k in calls] == [["a@example.test"], ["b@example.test"]]
    assert all(k["organization_id"] == c["org"] and k["purpose"] == "system" and k["body"] == "T" for k in calls)


@pytest.mark.e2e
def test_a_broadcast_can_turn_off_its_approver_emails_without_losing_its_approval(
        cast, test_client, launched, mailed, enterprise_license, create_role, assign_role):
    c = cast({"broadcast_second_approver_above": 1})
    _sender_role(c, create_role, assign_role, c["plain"])
    created = _personal(test_client, c)
    bid, run_id = created["broadcast"]["id"], created["run"]["id"]
    h = _h(c["admin"]["token"], c["org"])
    assert created["broadcast"]["email_approvers"] is True
    assert test_client.post(f"/api/broadcasts/{bid}/shares", json={"user_id": c["plain"]["user_id"], "role": "edit"},
                            headers=h).status_code == 200
    v = test_client.get(f"/api/broadcasts/{bid}", headers=h).json()["broadcast"]["version"]
    r = test_client.patch(f"/api/broadcasts/{bid}", json={"email_approvers": False}, headers=h)
    assert r.status_code == 200 and r.json()["broadcast"]["email_approvers"] is False
    assert r.json()["broadcast"]["version"] == v, "a notice setting is not a change to what is sent"
    mailed.clear()
    r = test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=h)
    assert r.status_code == 200 and r.json()["run"]["status"] == "waiting_approval"
    assert mailed == []
    notes = test_client.get("/api/notifications", headers=_h(c["plain"]["token"], c["org"])).json()
    items = notes.get("items", notes) if isinstance(notes, dict) else notes
    assert any("second approver" in (n.get("title") or "") for n in items), "the bell still goes"


# ── revising through the agent tool ──────────────────────────────────────

@pytest.fixture
def revise():
    """Call create_broadcast through the real tool runner, which validates the
    model's arguments and fills in schema defaults before the tool sees them."""
    from app.ai.runner.tool_runner import ToolRunner
    from app.ai.tools.implementations.create_broadcast import CreateBroadcastTool
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    def _call(c, **arguments):
        async def _go():
            async def emit(_ev):
                return None
            async with async_session_maker() as db:
                ctx = {"db": db, "user": await db.get(User, str(c["admin"]["user_id"])),
                       "report": await db.get(Report, str(c["report"]["id"])),
                       "organization": await db.get(Organization, str(c["org"])), "model": None}
                return await ToolRunner().run(CreateBroadcastTool(), arguments, ctx, emit)
        result = asyncio.run(_go())
        return result["output"], result["observation"]["summary"]
    return _call


def _read(test_client, c, broadcast_id):
    r = test_client.get(f"/api/broadcasts/{broadcast_id}", headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    return r.json()["broadcast"]


def _personal_draft(c, revise, **kw):
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    args = {"title": "Quota", "recipients_step_id": step_id, "key_column": "email", "channels": ["whatsapp", "in_app"],
            "details": [{"step_id": step_id, "key_column": "email", "mode": "inline", "limit": 3}],
            "subject": "Your quota", "template": "Hi {{first_name}}, {{closed_won}} of {{quota}}."}
    args.update(kw)
    out, _ = revise(c, **args)
    return out["broadcast_id"], step_id


KEPT = ("recipients_step_id", "key_column", "channels", "details", "audience_user_ids", "run_as_recipient")


@pytest.mark.e2e
@pytest.mark.parametrize("change", [
    {"template": "Good morning {{first_name}}!"},
    {"subject": "A new subject"},
    {"template": "Good morning {{first_name}}!", "recipients_step_id": None, "channels": None, "details": None},
])
def test_revising_the_wording_keeps_who_gets_it_and_how(cast, test_client, revise, change):
    c = cast()
    bid, _ = _personal_draft(c, revise)
    before = _read(test_client, c, bid)

    out, summary = revise(c, title="Quota", broadcast_id=bid, **change)

    after = _read(test_client, c, bid)
    assert out["to_send"] == 2, summary
    assert {k: after[k] for k in KEPT} == {k: before[k] for k in KEPT}
    for part in ("subject", "template"):
        assert after["message"][part] == (change.get(part) or before["message"][part])


@pytest.mark.e2e
def test_revising_one_setting_keeps_the_message_and_an_empty_value_removes(cast, test_client, revise):
    c = cast()
    bid, step_id = _personal_draft(c, revise)
    before = _read(test_client, c, bid)

    revise(c, title="Quota", broadcast_id=bid, channels=["in_app"], details=[])

    after = _read(test_client, c, bid)
    assert after["channels"] == ["in_app"] and not after["details"]
    assert after["message"] == before["message"] and after["recipients_step_id"] == step_id


@pytest.mark.e2e
def test_revising_can_switch_between_a_table_and_an_audience(cast, test_client, revise):
    c = cast()
    bid, step_id = _personal_draft(c, revise)

    out, summary = revise(c, title="Quota", broadcast_id=bid, audience_emails=[c["plain"]["email"]], template="Hello")
    b = _read(test_client, c, bid)
    assert out["to_send"] == 1, summary
    assert not b["recipients_step_id"] and b["audience_user_ids"] == [str(c["plain"]["user_id"])]

    out, summary = revise(c, title="Quota", broadcast_id=bid, recipients_step_id=step_id, key_column="email")
    b = _read(test_client, c, bid)
    assert out["to_send"] == 2, summary
    assert b["recipients_step_id"] == step_id and not b["audience_user_ids"]


@pytest.mark.e2e
def test_a_broadcast_without_recipients_says_so_and_can_be_repaired(cast, test_client, revise):
    c = cast()
    bid, step_id = _personal_draft(c, revise)
    r = test_client.patch(f"/api/broadcasts/{bid}", json={"recipients_step_id": None, "key_column": None},
                          headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text

    out, summary = revise(c, title="Quota", broadcast_id=bid, template="Good morning {{first_name}}!")
    assert out["success"] is False and "no recipients" in summary and "saved" in summary
    assert _read(test_client, c, bid)["message"]["template"] == "Good morning {{first_name}}!"

    out, summary = revise(c, title="Quota", broadcast_id=bid, key_column="email")
    assert out["to_send"] == 2, summary
    assert _read(test_client, c, bid)["recipients_step_id"] == step_id


@pytest.mark.e2e
@pytest.mark.parametrize("change, named", [
    ({"template": "Hi {{first_name}}\n{{rows}}"}, "{{rows}}"),
    ({"template": "Hi {{first_name}}", "ai_prompt": "List their deals."}, "{{ai}}"),
    ({"audience_emails": ["plain"]}, "{{quota}}"),
], ids=["unknown field", "no place for the AI text", "fields without a table"])
def test_a_revision_that_would_come_out_broken_is_refused_and_changes_nothing(cast, test_client, revise, change, named):
    c = cast()
    bid, _ = _personal_draft(c, revise)
    before = _read(test_client, c, bid)
    if "audience_emails" in change:
        change = {"audience_emails": [c["plain"]["email"]]}

    out, summary = revise(c, title="Renamed", broadcast_id=bid, **change)

    assert out["success"] is False and out["status"] == "invalid" and named in summary
    after = _read(test_client, c, bid)
    assert {k: after[k] for k in (*KEPT, "title", "message")} == {k: before[k] for k in (*KEPT, "title", "message")}


@pytest.mark.e2e
def test_a_message_already_broken_does_not_hold_up_other_changes(cast, test_client, revise):
    c = cast()
    bid, _ = _personal_draft(c, revise)
    r = test_client.patch(f"/api/broadcasts/{bid}", json={"message": {"subject": "S", "template": "Hi {{missing}}"}},
                          headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text

    out, summary = revise(c, title="Renamed", broadcast_id=bid, channels=["in_app"])

    assert out["to_send"] == 2, summary
    assert _read(test_client, c, bid)["title"] == "Renamed"


@pytest.mark.e2e
def test_a_new_broadcast_with_an_unknown_field_is_not_created(cast, revise):
    c = cast()
    out, summary = _draft(c, revise, template="Hi {{first_name}}\n{{rows}}")
    assert out["success"] is False and not out["broadcast_id"]
    assert "{{rows}}" in summary and "closed_won" in summary


# ── the review card: the call returns, the samples stay open ──────────────

def _draft(c, revise, **kw):
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    return revise(c, **{"title": "Quota", "recipients_step_id": step_id, "key_column": "email", "channels": ["in_app"],
                        "template": "Hi {{first_name}}, {{closed_won}} of {{quota}}.", **kw})


def _approve(test_client, c, run_id, who="admin"):
    return test_client.post(f"/api/broadcasts/runs/{run_id}/approve", json={}, headers=_h(c[who]["token"], c["org"]))


@pytest.mark.e2e
def test_create_broadcast_returns_without_waiting_for_approval(cast, test_client, revise):
    """The call ends when the samples are ready; approving later, with no
    agent run waiting, sends them."""
    c = cast()
    out, summary = _draft(c, revise)
    assert out["success"] is True and out["status"] == "awaiting_review"
    assert out["samples"] and out["to_send"] > 0
    assert "Nothing was sent" in summary and out["broadcast_id"] in summary

    r = _approve(test_client, c, out["run_id"])
    assert r.status_code == 200, r.text
    assert r.json()["run"]["status"] in ("writing", "sending", "sent")


@pytest.mark.e2e
@pytest.mark.parametrize("change", [{"template": "Hello {{first_name}}: {{closed_won}}."}, {}], ids=["reworded", "same"])
def test_an_older_card_cannot_approve_after_a_revision(cast, test_client, revise, change):
    c = cast()
    old, _ = _draft(c, revise)
    new, _ = revise(c, title="Quota", broadcast_id=old["broadcast_id"], **change)
    assert new["status"] == "awaiting_review" and new["run_id"] != old["run_id"]
    assert _approve(test_client, c, old["run_id"]).status_code == 400
    assert _approve(test_client, c, new["run_id"]).status_code == 200


@pytest.mark.e2e
def test_an_open_card_does_not_let_others_approve(cast, test_client, revise):
    c = cast()
    out, _ = _draft(c, revise)
    assert _approve(test_client, c, out["run_id"], who="plain").status_code in (403, 404)


@pytest.mark.e2e
@pytest.mark.parametrize("token", ["\U0001F600", "\u00e9", "abc", ""])
def test_a_mangled_unsubscribe_link_gets_the_invalid_link_page(test_client, token):
    r = test_client.get(f"/api/broadcasts/unsubscribe/{uuid.uuid4()}", params={"t": token})
    assert r.status_code == 400
    assert r.headers["content-type"].startswith("text/html")
