"""Broadcasts by WhatsApp (docs/design/broadcasts-plan.md, v3).

WhatsApp lets a business send free text only within 24 hours of the person's
last message to it. The contract:

- someone who wrote to the bot in the last 24 hours gets their message on
  WhatsApp as soon as the run is approved;
- anyone else's message waits, and goes out the moment they next write to the
  bot, before their own message is answered; that conversation then carries
  the broadcast message for the agent;
- after 7 days without a message it goes by the broadcast's next external
  channel (email), or is marked not sent when there is none;
- a newer run of the same broadcast replaces a message still waiting, so the
  person gets the latest, not a backlog;
- the org switch turns the channel off.

Boundaries mocked: Meta's Graph API (the send call and the credential probe),
the agent run an inbound message would start, SMTP, and the clock for the
7-day fallback. Everything between (webhook, identity, broadcast service,
DB) runs for real.
"""
import asyncio
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.dependencies import async_session_maker
from tests.e2e.rbac.test_broadcasts import _create, _h, _quota_rows, _seed_step, cast, launched  # noqa: F401 (fixtures)
from tests.e2e.test_whatsapp_agent_scope import (  # noqa: F401 (fixtures)
    _connect_number, _inbound_event, _post_inbound, _seed_verified_mapping, mock_whatsapp_probe,
)


@pytest.fixture
def boundaries(monkeypatch):
    """Record what leaves the app: WhatsApp sends (to, text), emails (to,
    body) and the agent runs inbound messages start (report ids)."""
    from app.routes import whatsapp_webhook
    from app.services.notification_service import NotificationService
    from app.services.platform_adapters.whatsapp_adapter import WhatsAppAdapter

    rec = SimpleNamespace(whatsapp=[], email=[], agent=[], order=[])

    async def _post(self, payload):
        if payload.get("type") == "text":
            rec.whatsapp.append((payload.get("to"), payload["text"]["body"]))
            rec.order.append(("whatsapp", payload.get("to")))
        return True

    async def _email(self, recipients, subject, body, **kw):
        rec.email.append((recipients[0], body))
        return SimpleNamespace(status="sent", error=None)

    async def _agent(**kwargs):
        rec.agent.append(kwargs.get("report_id"))
        rec.order.append(("agent", kwargs.get("report_id")))
        return None

    monkeypatch.setattr(WhatsAppAdapter, "_post_message", _post)
    monkeypatch.setattr(NotificationService, "send_custom_email", _email)
    monkeypatch.setattr(whatsapp_webhook.platform_manager.completion_service, "create_completion", _agent)
    return rec


@pytest.fixture
def wa(cast, test_client, mock_whatsapp_probe, boundaries):  # noqa: F811
    """The cast, a connected WhatsApp number, and both reps linked to it."""
    c = cast()
    token, org = c["admin"]["token"], c["org"]
    platform_id = _connect_number(test_client, token, org)
    pnid = test_client.get("/api/settings/integrations", headers=_h(token, org)).json()
    pnid = next(p for p in pnid if p["id"] == platform_id)["platform_config"]["phone_number_id"]
    for rep in ("rep1", "rep2"):
        c[rep]["wa"] = "9725" + uuid.uuid4().hex[:8]
        _seed_verified_mapping(org, platform_id, c[rep]["wa"], c[rep]["user_id"])
    c["pnid"] = pnid

    def write(rep, text="hi"):
        r = _post_inbound(test_client, _inbound_event(pnid, c[rep]["wa"], text))
        assert r.status_code == 200, r.text
    c["write"] = write
    return c


def _broadcast(test_client, c, channels, quotas=(120_000, 80_000)):
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c, quotas)))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email", channels=channels)
    assert r.status_code == 200, r.text
    return r.json()


def _approve(test_client, c, created, launched):  # noqa: F811
    r = test_client.post(f"/api/broadcasts/runs/{created['run']['id']}/approve", json={},
                         headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    launched()
    return _run(test_client, c, created["run"]["id"])


def _run(test_client, c, run_id):
    r = test_client.get(f"/api/broadcasts/runs/{run_id}", headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    return r.json()["run"]


def _deliveries(test_client, c, run_id, flt="all"):
    r = test_client.get(f"/api/broadcasts/runs/{run_id}/deliveries?filter={flt}", headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    return {d["email"]: d for d in r.json()["items"]}


def _to(boundaries, c, rep):
    return [text for to, text in boundaries.whatsapp if to == c[rep]["wa"]]


def _tick_at(monkeypatch, when):
    from app.services import broadcast_service as mod
    monkeypatch.setattr(mod, "_now", lambda: when)
    asyncio.run(mod.broadcast_service.tick())


@pytest.mark.e2e
def test_whatsapp_reaches_at_once_only_those_who_wrote_within_a_day_and_the_rest_wait(wa, test_client, launched, boundaries):  # noqa: F811
    c = wa
    c["write"]("rep1")
    boundaries.whatsapp.clear()
    created = _broadcast(test_client, c, ["whatsapp", "email"])
    run = _approve(test_client, c, created, launched)

    assert run["sent"] == 1 and run["queued"] == 1 and run["failed"] == 0
    wa_line = run["channel_counts"]["whatsapp"]
    assert (wa_line["sent"], wa_line["queued"]) == (1, 1) and wa_line["until"]
    assert "email" not in run["channel_counts"]
    assert run["status"] == "sent"
    mine = _to(boundaries, c, "rep1")
    assert len(mine) == 1 and "120000" in mine[0].replace(",", "") and "80000" not in mine[0].replace(",", "")
    assert _to(boundaries, c, "rep2") == []
    # Waiting is not a reason to email them yet.
    assert boundaries.email == []
    waiting = _deliveries(test_client, c, run["id"], "queued")
    assert set(waiting) == {c["rep2"]["email"]}
    assert waiting[c["rep2"]["email"]]["status"] == "queued"


@pytest.mark.e2e
def test_a_waiting_message_goes_out_when_they_write_before_their_question_is_answered(wa, test_client, launched, boundaries):  # noqa: F811
    c = wa
    created = _broadcast(test_client, c, ["in_app", "whatsapp"])
    run = _approve(test_client, c, created, launched)
    # In-app reached both members at once; both WhatsApp copies wait.
    assert run["queued"] == 2 and run["sent"] == 2
    assert run["channel_counts"]["in_app"]["sent"] == 2
    assert (run["channel_counts"]["whatsapp"]["sent"], run["channel_counts"]["whatsapp"]["queued"]) == (0, 2)
    assert boundaries.whatsapp == []

    c["write"]("rep2", "how did I do?")
    mine = _to(boundaries, c, "rep2")
    assert len(mine) == 1 and "80000" in mine[0].replace(",", "") and "120000" not in mine[0].replace(",", "")
    assert _to(boundaries, c, "rep1") == []
    # Sent before the agent answered their message.
    assert boundaries.order.index(("whatsapp", c["rep2"]["wa"])) < boundaries.order.index(("agent", boundaries.agent[0]))
    after = _run(test_client, c, run["id"])
    assert after["queued"] == 1
    assert (after["channel_counts"]["whatsapp"]["sent"], after["channel_counts"]["whatsapp"]["queued"]) == (1, 1)

    # That WhatsApp conversation carries the message for the agent.
    did = _deliveries(test_client, c, run["id"])[c["rep2"]["email"]]["id"]
    d = test_client.get(f"/api/broadcasts/deliveries/{did}", headers=_h(c["rep2"]["token"], c["org"])).json()
    assert boundaries.agent[0] in d["previous_report_ids"]

    # Writing again sends nothing twice.
    c["write"]("rep2", "thanks")
    assert len(_to(boundaries, c, "rep2")) == 1


@pytest.mark.e2e
def test_after_seven_days_without_a_message_it_goes_by_the_next_channel(wa, test_client, launched, boundaries, monkeypatch):  # noqa: F811
    c = wa
    with_email = _broadcast(test_client, c, ["whatsapp", "email"])
    run_a = _approve(test_client, c, with_email, launched)
    assert run_a["queued"] == 2

    # Not yet: six days on, both still wait.
    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=6))
    assert boundaries.email == [] and _run(test_client, c, run_a["id"])["queued"] == 2

    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=8))
    assert {to for to, _ in boundaries.email} == {c["rep1"]["email"], c["rep2"]["email"]}
    final = _run(test_client, c, run_a["id"])
    assert final["queued"] == 0 and final["sent"] == 2
    assert final["channel_counts"]["whatsapp"]["expired"] == 2 and final["channel_counts"]["email"]["sent"] == 2
    rows = _deliveries(test_client, c, run_a["id"])
    assert all(r["channel_results"]["whatsapp"]["status"] == "expired" for r in rows.values())
    assert boundaries.whatsapp == []


@pytest.mark.e2e
def test_with_whatsapp_alone_an_unanswered_wait_ends_not_sent(wa, test_client, launched, boundaries, monkeypatch):  # noqa: F811
    c = wa
    created = _broadcast(test_client, c, ["whatsapp"])
    run = _approve(test_client, c, created, launched)
    assert run["queued"] == 2 and run["sent"] == 0 and run["status"] == "sent"

    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=8))
    final = _run(test_client, c, run["id"])
    assert final["queued"] == 0 and final["sent"] == 0 and final["failed"] == 2
    assert final["status"] == "failed"
    assert boundaries.email == [] and boundaries.whatsapp == []


@pytest.mark.e2e
def test_a_newer_run_replaces_the_message_still_waiting(wa, test_client, launched, boundaries):  # noqa: F811
    c = wa
    first = _approve(test_client, c, _broadcast(test_client, c, ["whatsapp"], quotas=(111_000, 222_000)), launched)
    assert first["queued"] == 2
    # Same broadcast, next run (new numbers).
    bid = _deliveries(test_client, c, first["id"])[c["rep2"]["email"]]["run_id"]
    b_id = test_client.get(f"/api/broadcasts/runs/{bid}", headers=_h(c["admin"]["token"], c["org"])).json()["run"]["broadcast_id"]
    r = test_client.post(f"/api/broadcasts/{b_id}/sample", json={}, headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    second_id = r.json()["run"]["id"]
    second = _approve(test_client, c, {"run": {"id": second_id}}, launched)
    assert second["queued"] == 2
    assert _run(test_client, c, first["id"])["queued"] == 0

    c["write"]("rep2")
    assert len(_to(boundaries, c, "rep2")) == 1


@pytest.mark.e2e
def test_the_org_switch_turns_whatsapp_off(wa, test_client, update_organization_settings):
    c = wa
    perms = test_client.get("/api/broadcasts/permissions", headers=_h(c["admin"]["token"], c["org"])).json()
    assert perms["channels"]["whatsapp"] is True
    update_organization_settings({"broadcast_allow_whatsapp": False}, user_token=c["admin"]["token"], org_id=c["org"])
    perms = test_client.get("/api/broadcasts/permissions", headers=_h(c["admin"]["token"], c["org"])).json()
    assert perms["channels"]["whatsapp"] is False
    step_id = asyncio.run(_seed_step(c["report"]["id"], c["admin"]["user_id"], c["org"], _quota_rows(c)))
    r = _create(test_client, c, c["admin"]["token"], recipients_step_id=step_id, key_column="email", channels=["whatsapp"])
    assert r.status_code == 400


@pytest.mark.e2e
def test_the_org_sets_how_many_days_a_message_waits(wa, test_client, launched, boundaries, monkeypatch, update_organization_settings):  # noqa: F811
    c = wa
    update_organization_settings({"broadcast_whatsapp_wait_days": 3}, user_token=c["admin"]["token"], org_id=c["org"])
    run = _approve(test_client, c, _broadcast(test_client, c, ["whatsapp", "email"]), launched)
    assert run["queued"] == 2

    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=2))
    assert boundaries.email == []
    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=4))
    assert {to for to, _ in boundaries.email} == {c["rep1"]["email"], c["rep2"]["email"]}
    assert _run(test_client, c, run["id"])["queued"] == 0


@pytest.mark.e2e
@pytest.mark.parametrize("days", [0, 31, "7", True])
def test_the_wait_must_be_one_to_thirty_whole_days(wa, test_client, days):
    c = wa
    r = test_client.put("/api/organization/settings", json={"config": {"broadcast_whatsapp_wait_days": {"value": days}}},
                        headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 400, r.text


# ── what the first review found ──────────────────────────────────────────

def _flush(c, rep):
    from app.services.broadcast_service import broadcast_service
    return broadcast_service.flush_whatsapp(c["org"], c[rep]["user_id"])


@pytest.mark.e2e
def test_two_messages_at_once_send_each_waiting_copy_once(wa, test_client, launched, boundaries):  # noqa: F811
    c = wa
    _approve(test_client, c, _broadcast(test_client, c, ["whatsapp"]), launched)

    async def both():
        return await asyncio.gather(_flush(c, "rep2"), _flush(c, "rep2"))
    assert sorted(asyncio.run(both())) == [0, 1]
    assert len(_to(boundaries, c, "rep2")) == 1


@pytest.mark.e2e
def test_a_copy_that_went_out_on_whatsapp_does_not_also_fall_back(wa, test_client, launched, boundaries, monkeypatch):  # noqa: F811
    c = wa
    run = _approve(test_client, c, _broadcast(test_client, c, ["whatsapp", "email"]), launched)
    c["write"]("rep2")
    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=8))
    assert [to for to, _ in boundaries.email] == [c["rep1"]["email"]]
    assert len(_to(boundaries, c, "rep2")) == 1
    assert _run(test_client, c, run["id"])["status"] == "sent"


@pytest.mark.e2e
def test_waiting_copies_stay_off_whatsapp_once_the_org_turns_it_off(wa, test_client, launched, boundaries, monkeypatch, update_organization_settings):  # noqa: F811
    c = wa
    _approve(test_client, c, _broadcast(test_client, c, ["whatsapp", "email"]), launched)
    update_organization_settings({"broadcast_allow_whatsapp": False}, user_token=c["admin"]["token"], org_id=c["org"])
    c["write"]("rep2")
    assert _to(boundaries, c, "rep2") == []
    # They still get it, by the next channel, when the wait is over.
    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=8))
    assert c["rep2"]["email"] in {to for to, _ in boundaries.email}


@pytest.mark.e2e
def test_deleting_the_broadcast_drops_its_waiting_copies(wa, test_client, launched, boundaries, monkeypatch):  # noqa: F811
    c = wa
    created = _broadcast(test_client, c, ["whatsapp", "email"])
    run = _approve(test_client, c, created, launched)
    r = test_client.delete(f"/api/broadcasts/{created['broadcast']['id']}", headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=8))
    c["write"]("rep2")
    assert boundaries.email == [] and boundaries.whatsapp == []
    assert run["queued"] == 2  # both were waiting when it was deleted
    assert _waiting_rows(run["id"]) == [] and set(_statuses(run["id"])) - {"unreachable"} == {"skipped"}


@pytest.mark.e2e
def test_a_failing_flush_still_answers_their_message(wa, test_client, launched, boundaries, monkeypatch):  # noqa: F811
    from app.services.broadcast_service import broadcast_service
    c = wa
    _approve(test_client, c, _broadcast(test_client, c, ["whatsapp"]), launched)

    async def boom(*a, **k):
        raise RuntimeError("flush failed")
    monkeypatch.setattr(broadcast_service, "flush_whatsapp", boom)
    c["write"]("rep2", "how did I do?")
    assert len(boundaries.agent) == 1


@pytest.mark.e2e
def test_a_newer_run_that_reaches_them_at_once_drops_the_older_waiting_copy(wa, test_client, launched, boundaries):  # noqa: F811
    c = wa
    created = _broadcast(test_client, c, ["whatsapp"], quotas=(111_000, 222_000))
    first = _approve(test_client, c, created, launched)
    assert first["queued"] == 2
    # rep2 opens the window with the flush stubbed out, then a newer run goes
    # to them at once: the older copy must not follow later.
    from app.services.broadcast_service import broadcast_service
    real = broadcast_service.flush_whatsapp

    async def none(*a, **k):
        return 0
    broadcast_service.flush_whatsapp = none
    try:
        c["write"]("rep2")
    finally:
        broadcast_service.flush_whatsapp = real
    r = test_client.post(f"/api/broadcasts/{created['broadcast']['id']}/sample", json={}, headers=_h(c["admin"]["token"], c["org"]))
    assert r.status_code == 200, r.text
    second = _approve(test_client, c, {"run": {"id": r.json()["run"]["id"]}}, launched)
    assert len(_to(boundaries, c, "rep2")) == 1
    assert _run(test_client, c, first["id"])["queued"] == 0
    assert second["queued"] == 1  # rep1, who hasn't written, waits for the newer one
    c["write"]("rep2")
    assert len(_to(boundaries, c, "rep2")) == 1


def _waiting_rows(run_id):
    from sqlalchemy import select
    from app.models.broadcast import BroadcastDelivery

    async def go():
        async with async_session_maker() as db:
            return (await db.execute(select(BroadcastDelivery.queued_until).where(
                BroadcastDelivery.run_id == run_id, BroadcastDelivery.queued_until.isnot(None)))).scalars().all()
    return asyncio.run(go())


def _statuses(run_id):
    from sqlalchemy import select
    from app.models.broadcast import BroadcastDelivery

    async def go():
        async with async_session_maker() as db:
            return (await db.execute(select(BroadcastDelivery.status).where(
                BroadcastDelivery.run_id == run_id))).scalars().all()
    return asyncio.run(go())


# ── what the second review found ─────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("how", ["refused", "raised"])
def test_a_send_that_fails_keeps_the_copy_waiting_for_the_fallback(wa, test_client, launched, boundaries, monkeypatch, how):  # noqa: F811
    from app.services.platform_adapters.whatsapp_adapter import WhatsAppAdapter
    c = wa
    run = _approve(test_client, c, _broadcast(test_client, c, ["whatsapp", "email"]), launched)

    async def refuse(self, payload):
        if how == "raised":
            raise RuntimeError("Meta is down")
        return False
    monkeypatch.setattr(WhatsAppAdapter, "_post_message", refuse)
    c["write"]("rep2")
    assert len(_waiting_rows(run["id"])) == 2
    assert _run(test_client, c, run["id"])["queued"] == 2

    _tick_at(monkeypatch, datetime.utcnow() + timedelta(days=8))
    assert {to for to, _ in boundaries.email} == {c["rep1"]["email"], c["rep2"]["email"]}


@pytest.mark.e2e
def test_a_fallback_that_raises_is_tried_again(wa, test_client, launched, boundaries, monkeypatch):  # noqa: F811
    from app.services.broadcast_service import broadcast_service
    c = wa
    run = _approve(test_client, c, _broadcast(test_client, c, ["whatsapp", "email"]), launched)
    real = broadcast_service.fall_back

    async def boom(*a, **k):
        raise RuntimeError("SMTP config unreadable")
    monkeypatch.setattr(broadcast_service, "fall_back", boom)
    later = datetime.utcnow() + timedelta(days=8)
    _tick_at(monkeypatch, later)
    assert len(_waiting_rows(run["id"])) == 2 and boundaries.email == []

    monkeypatch.setattr(broadcast_service, "fall_back", real)
    _tick_at(monkeypatch, later + timedelta(minutes=11))
    assert len(boundaries.email) == 2
