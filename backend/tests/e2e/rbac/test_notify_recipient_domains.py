"""Who the agent may notify outside the organization (Settings → SMTP).

By default ``notify`` reaches members and pending invites only. An admin can
approve email domains; an address on one of them then gets the email (and only
the email) although it has no account here. Everything else stays rejected.

The settings routes are exercised over HTTP for both roles. ``notify`` has no
HTTP route of its own (the agent and the MCP tool call the service), so it is
driven through ``NotifyService.notify`` against the real database, with only
the mail transport replaced.
"""
import asyncio
import uuid

import pytest

from app.dependencies import async_session_maker
from tests.fixtures.aio import run as _run
from tests.fixtures.http import auth_headers as _headers

URL = "/api/organization/notify-recipients"


class FakeMail:
    """settings.email_client stand-in: records each message, and how many
    sends were in flight at once."""

    def __init__(self):
        self.sent = []
        self.in_flight = 0
        self.max_in_flight = 0

    async def send_message(self, message):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        # Yield so sends that are allowed to overlap do.
        for _ in range(5):
            await asyncio.sleep(0)
        self.in_flight -= 1
        to = [getattr(r, "email", str(r)) for r in message.recipients]
        self.sent.append({"to": to, "subject": message.subject, "body": str(message.body)})

    def to(self, email, subject):
        return [m for m in self.sent if email in m["to"] and m["subject"] == subject]


@pytest.fixture
def mail(monkeypatch):
    from app.settings.config import settings

    fake = FakeMail()
    monkeypatch.setattr(settings, "email_client", fake)
    return fake


@pytest.fixture
def org(bootstrap_admin, invite_user_to_org, create_report):
    admin = bootstrap_admin()
    member = invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"])
    sender = invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"])
    report = create_report(
        title=f"Numbers {uuid.uuid4().hex[:6]}", user_token=sender["token"],
        org_id=admin["org_id"], data_sources=[],
    )
    return {"id": admin["org_id"], "admin": admin["token"], "member": member,
            "sender": sender, "report_id": report["id"]}


def _domain():
    return f"partner-{uuid.uuid4().hex[:8]}.example"


def _put(test_client, org, body, token=None):
    return test_client.put(URL, json=body, headers=_headers(token or org["admin"], org["id"]))


def _approve(test_client, org, *domains):
    resp = _put(test_client, org, {"enabled": True, "allowed_domains": list(domains)})
    assert resp.status_code == 200, resp.text


def _notify(org, recipients, subject=None):
    """One notify call as the org's sender. Returns (result, subject)."""
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User
    from app.services.notify_service import notify_service

    subject = subject or f"Update {uuid.uuid4().hex[:8]}"

    async def _go():
        async with async_session_maker() as db:
            return await notify_service.notify(
                db,
                sender=await db.get(User, org["sender"]["user_id"]),
                organization=await db.get(Organization, org["id"]),
                report=await db.get(Report, org["report_id"]),
                subject=subject, body="The numbers are in.",
                recipient_emails=recipients,
            )

    return _run(_go()), subject


# ── the setting ───────────────────────────────────────────────────────────────

def test_policy_is_off_by_default_and_round_trips_normalized(test_client, org):
    headers = _headers(org["admin"], org["id"])
    assert test_client.get(URL, headers=headers).json() == {"enabled": False, "allowed_domains": []}

    a, b = _domain(), _domain()
    saved = _put(test_client, org, {"enabled": True, "allowed_domains": [f"  {a.upper()} ", b, a]})
    assert saved.status_code == 200, saved.text
    assert saved.json() == {"enabled": True, "allowed_domains": [a, b]}
    assert test_client.get(URL, headers=headers).json() == saved.json()

    # Switching it off keeps the domains, so switching back on restores them.
    off = _put(test_client, org, {"enabled": False, "allowed_domains": [a, b]})
    assert off.json() == {"enabled": False, "allowed_domains": [a, b]}


@pytest.mark.parametrize("bad", ["someone@acme.com", "*.acme.com", "acme", "acme .com"])
def test_policy_refuses_anything_that_is_not_a_plain_domain(test_client, org, bad):
    resp = _put(test_client, org, {"enabled": True, "allowed_domains": [bad]})
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "organization.notify_domain_invalid"
    stored = test_client.get(URL, headers=_headers(org["admin"], org["id"])).json()
    assert stored == {"enabled": False, "allowed_domains": []}


def test_policy_cannot_be_switched_on_without_a_domain(test_client, org):
    resp = _put(test_client, org, {"enabled": True, "allowed_domains": []})
    assert resp.status_code == 400
    assert resp.json()["error_code"] == "organization.notify_domains_required"


def test_only_a_settings_admin_reads_or_changes_the_policy(test_client, org):
    member = org["member"]["token"]
    assert test_client.get(URL, headers=_headers(member, org["id"])).status_code == 403
    denied = _put(test_client, org, {"enabled": True, "allowed_domains": [_domain()]}, token=member)
    assert denied.status_code == 403
    stored = test_client.get(URL, headers=_headers(org["admin"], org["id"])).json()
    assert stored["enabled"] is False


def test_the_generic_settings_endpoint_cannot_write_the_policy(test_client, org):
    """The policy decides where data may be mailed: it goes through its own
    validated, audited endpoint, never through PUT /organization/settings."""
    resp = test_client.put(
        "/api/organization/settings",
        json={"config": {"notify_recipients": {"enabled": True, "allowed_domains": [_domain()]}}},
        headers=_headers(org["admin"], org["id"]),
    )
    assert resp.status_code == 403
    stored = test_client.get(URL, headers=_headers(org["admin"], org["id"])).json()
    assert stored == {"enabled": False, "allowed_domains": []}


# ── who notify reaches ────────────────────────────────────────────────────────

def test_outside_address_is_rejected_until_its_domain_is_approved(test_client, org, mail):
    domain = _domain()
    outsider = f"dana@{domain}"

    result, subject = _notify(org, [outsider])
    assert result["rejected"] == [outsider]
    assert not mail.to(outsider, subject)

    _approve(test_client, org, domain)
    result, subject = _notify(org, [outsider])
    assert result["rejected"] == []
    assert len(mail.to(outsider, subject)) == 1

    # Switched off again, the stored domain no longer admits anyone.
    assert _put(test_client, org, {"enabled": False, "allowed_domains": [domain]}).status_code == 200
    result, subject = _notify(org, [outsider])
    assert result["rejected"] == [outsider]
    assert not mail.to(outsider, subject)


def test_only_the_exact_approved_domain_is_admitted(test_client, org, mail):
    domain = _domain()
    _approve(test_client, org, domain)
    ok = f"Dana@{domain.upper()}"                 # case does not matter
    sub = f"dana@mail.{domain}"                   # a subdomain is another domain
    lookalike = f"dana@{domain}.evil.example"     # so is a suffix
    other = f"dana@{_domain()}"

    result, subject = _notify(org, [ok, sub, lookalike, other])

    assert sorted(result["rejected"]) == sorted([sub, lookalike, other])
    assert len(mail.to(ok.lower(), subject)) == 1
    for refused in (sub, lookalike, other):
        assert not mail.to(refused, subject)


@pytest.mark.parametrize("address", [
    "dana@{d}\nBcc: thief@evil.example",   # header injection
    "dana smith@{d}",
    "<dana@{d}>, thief@evil.example",
    "@{d}",
])
def test_a_malformed_address_on_an_approved_domain_is_not_mailed(test_client, org, mail, address):
    domain = _domain()
    _approve(test_client, org, domain)

    result, subject = _notify(org, [address.format(d=domain)])

    assert len(result["rejected"]) == 1
    reached = {e for m in mail.sent if m["subject"] == subject for e in m["to"]}
    assert reached == {org["sender"]["email"]}


def test_outside_recipient_gets_the_email_only_and_members_are_unaffected(test_client, org, mail):
    from sqlalchemy import select
    from app.models.notification import Notification

    domain = _domain()
    _approve(test_client, org, domain)
    outsider = f"dana@{domain}"
    member = org["member"]["email"]

    result, subject = _notify(org, [outsider, member])

    by_email = {r["email"]: r for r in result["results"]}
    assert by_email[outsider]["external"] is True
    assert by_email[outsider]["delivered"] == ["email"]
    assert by_email[member]["external"] is False
    assert set(by_email[member]["delivered"]) == {"in_app", "email"}

    # A member can open the report, so their copy links to it. The outside
    # reader cannot: theirs names who sent it instead.
    link = f"/sessions/{org['report_id']}"
    (to_member,) = mail.to(member, subject)
    (to_outsider,) = mail.to(outsider, subject)
    assert link in to_member["body"]
    assert link not in to_outsider["body"]
    assert org["sender"]["email"] in to_outsider["body"]

    async def _inbox_owners():
        async with async_session_maker() as db:
            rows = await db.execute(select(Notification.user_id).where(Notification.title == subject))
            return {r[0] for r in rows}
    assert _run(_inbox_owners()) == {org["sender"]["user_id"], org["member"]["user_id"]}


def test_a_message_sent_outside_the_organization_is_audited(test_client, org, mail):
    from sqlalchemy import select
    from app.ee.audit.models import AuditLog

    domain = _domain()
    _approve(test_client, org, domain)
    outsider = f"dana@{domain}"

    async def _events():
        async with async_session_maker() as db:
            rows = await db.execute(select(AuditLog).where(
                AuditLog.organization_id == org["id"],
                AuditLog.action == "report.notified_outside_organization",
            ))
            return rows.scalars().all()

    _notify(org, [org["member"]["email"]])
    assert _run(_events()) == [], "a message to members only is not an outside send"

    _, subject = _notify(org, [outsider, org["member"]["email"]])
    (event,) = _run(_events())
    assert event.user_id == org["sender"]["user_id"]
    assert event.resource_id == org["report_id"]
    assert event.details["recipients"] == [outsider]
    assert event.details["delivered"] == [outsider]
    assert event.details["subject"] == subject


def test_a_full_list_is_delivered_once_each_a_few_at_a_time(test_client, org, mail):
    from app.ai.tools.schemas.notify import NotifyInput
    from app.services.notify_recipient_policy import MAX_RECIPIENTS
    from app.services.notify_service import EMAIL_CONCURRENCY

    domain = _domain()
    _approve(test_client, org, domain)
    people = [f"person{i}@{domain}" for i in range(MAX_RECIPIENTS)]

    # The tool accepts a full list and nothing longer.
    assert len(NotifyInput(subject="s", body="b", recipients=people).recipients) == MAX_RECIPIENTS
    with pytest.raises(ValueError):
        NotifyInput(subject="s", body="b", recipients=people + [f"extra@{domain}"])

    result, subject = _notify(org, people)

    assert result["rejected"] == []
    got = [e for m in mail.sent if m["subject"] == subject for e in m["to"]]
    assert sorted(got) == sorted(people + [org["sender"]["email"]])
    assert all(r["delivered"] for r in result["results"])
    assert 1 < mail.max_in_flight <= EMAIL_CONCURRENCY
