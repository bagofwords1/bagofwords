"""``auth.login`` tells an account's first sign-in from every later one.

Contract: every successful sign-in records ``auth.login`` with
``details.first_login`` -- true on the account's first sign-in, false on every
later one -- whichever way the person signs in (password, OIDC, Google, SAML).
A new account that arrives through single sign-on records no
``user.registered``, so this flag is the only audit evidence that a person is
new rather than returning.

Sign-ins go through the real routes. Only the identity provider is replaced
(``FakeIdentityProvider`` for OIDC, the Google client's two network calls for
Google); SAML runs with real signatures (see ``test_saml_auth``).
"""
import asyncio
import json
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from httpx_oauth.clients.google import GoogleOAuth2
from sqlalchemy import select

from app.ee.audit.models import AuditLog
from app.settings.bow_config import GoogleOAuth
from app.settings.config import settings as bow_settings
from tests.e2e.audit.conftest import h
from tests.e2e.org_isolation import identity_helpers as idh

pytestmark = pytest.mark.e2e


def _first_login_flags(user_id: str) -> list:
    """``details.first_login`` of the account's auth.login rows, oldest first.

    Read from the table: the single-sign-on tests run without an enterprise
    license, and the audit API's own filtering is covered by the password test
    below."""
    async def _read():
        from app.dependencies import async_session_maker
        async with async_session_maker() as db:
            rows = (await db.execute(
                select(AuditLog)
                .where(AuditLog.action == "auth.login", AuditLog.user_id == str(user_id))
                .order_by(AuditLog.created_at)
            )).scalars().all()
            return [(r.details or {}).get("first_login") for r in rows]
    return asyncio.run(_read())


def _api_logins(client, admin, user_id):
    r = client.get(
        "/api/enterprise/audit",
        params={"action": "auth.login", "user_id": user_id, "page_size": 100},
        headers=h(admin["token"], admin["org_id"]),
    )
    assert r.status_code == 200, r.text
    return sorted(r.json()["items"], key=lambda i: i["occurred_at"])


class _GoogleUserinfo(idh.FakeIdentityProvider):
    def _respond(self, request):
        if "googleapis.com" in str(request.url):
            return httpx.Response(200, json={"name": "Google Person"})
        return super()._respond(request)


def test_password_sign_in_flags_only_the_first(
    test_client, enterprise_license, bootstrap_admin, invite_user_to_org, login_user,
):
    admin = bootstrap_admin()
    # Registers the invitee and signs them in once.
    member = invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"])
    for _ in range(2):
        login_user(member["email"], member["password"])

    rows = _api_logins(test_client, admin, member["user_id"])
    assert [r["details"].get("first_login") for r in rows] == [True, False, False]
    # The flag rides on the event an administrator already reads; the
    # sign-in's other details are unchanged.
    assert all(r["details"].get("email") == member["email"] for r in rows)


def test_oidc_sign_in_of_a_new_person_is_flagged_first(test_client, monkeypatch):
    admin = idh.bootstrap_admin(test_client)
    idp = idh.FakeIdentityProvider(monkeypatch, [idh.oidc_provider()])
    email = idh.unique_email("sso")
    idh.invite(test_client, admin["token"], admin["org_id"], email)

    sessions = []
    for _ in range(3):
        outcome, session = idp.sign_in(test_client, "corp", email)
        assert outcome == "ok", session
        sessions.append(session)

    user_id = idh.whoami(test_client, sessions[0])["id"]
    assert _first_login_flags(user_id) == [True, False, False]


def test_oidc_first_sign_in_of_a_returning_account_is_not_flagged(test_client, monkeypatch):
    """A person who has signed in with a password before and now uses the
    identity provider is returning, not new."""
    admin = idh.bootstrap_admin(test_client)  # registers and signs in with a password
    idp = idh.FakeIdentityProvider(monkeypatch, [idh.oidc_provider()])

    outcome, session = idp.sign_in(test_client, "corp", admin["email"])
    assert outcome == "ok", session

    flags = _first_login_flags(admin["id"])
    assert flags[0] is True  # the password sign-in
    assert flags[1:] and all(f is False for f in flags[1:])


def test_google_sign_in_of_a_new_person_is_flagged_first(test_client, monkeypatch):
    admin = idh.bootstrap_admin(test_client)
    email = idh.unique_email("google")
    idh.invite(test_client, admin["token"], admin["org_id"], email)

    monkeypatch.setattr(bow_settings.bow_config, "google_oauth",
                        GoogleOAuth(enabled=True, client_id="client", client_secret="secret"))

    async def _token(self, code, redirect_uri, code_verifier=None):
        return {"access_token": "provider-access-token", "expires_in": 3600}

    async def _id_email(self, token):
        return f"google-{email}", email

    monkeypatch.setattr(GoogleOAuth2, "get_access_token", _token)
    monkeypatch.setattr(GoogleOAuth2, "get_id_email", _id_email)
    # A new account's name comes from Google's userinfo endpoint.
    _GoogleUserinfo(monkeypatch, [])

    def sign_in():
        state = uuid.uuid4().hex
        resp = test_client.get(
            "/api/auth/google/callback",
            params={"code": "auth-code", "state": state},
            headers={"Cookie": f"oidc_google_state={state}"},
            follow_redirects=False,
        )
        assert resp.status_code == 303, resp.text
        query = parse_qs(urlparse(resp.headers["location"]).query)
        assert "login_code" in query, resp.headers["location"]
        exchanged = test_client.post("/api/auth/exchange", json={"login_code": query["login_code"][0]})
        assert exchanged.status_code == 200, exchanged.text
        return exchanged.json()["access_token"]

    session = sign_in()
    sign_in()

    user_id = idh.whoami(test_client, session)["id"]
    assert _first_login_flags(user_id) == [True, False]


def test_first_sign_ins_are_an_action_choice_in_the_audit_filter(
    test_client, enterprise_license, bootstrap_admin, invite_user_to_org, login_user,
):
    """``auth.first_login`` is offered with the action types and, used as the
    ``action`` filter on list and export, returns exactly one auth.login per
    account that has signed in: its first. Picked together with other actions
    it adds those rows instead of narrowing them."""
    admin = bootstrap_admin()
    members = [invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"]) for _ in range(2)]
    for m in members:
        login_user(m["email"], m["password"])
    login_user(admin["email"], "Test1234!")
    member_ids = {m["user_id"] for m in members}
    headers = h(admin["token"], admin["org_id"])

    types = test_client.get("/api/enterprise/audit/action-types", headers=headers)
    assert types.status_code == 200, types.text
    assert "auth.first_login" in types.json()

    def listed(**params):
        r = test_client.get("/api/enterprise/audit", params={"page_size": 100, **params}, headers=headers)
        assert r.status_code == 200, r.text
        return r.json()["items"]

    first = listed(action="auth.first_login")
    assert {r["action"] for r in first} == {"auth.login"}
    assert all(r["details"]["first_login"] is True for r in first)
    accounts = [r["user_id"] for r in first]
    assert len(accounts) == len(set(accounts))  # one per account
    assert member_ids <= set(accounts)

    # Composes with the other filters (here: one account).
    mine = listed(action="auth.first_login", user_id=members[0]["user_id"])
    assert [r["user_id"] for r in mine] == [members[0]["user_id"]]

    # With another action it is a union, like any multi-pick.
    both = listed(action="auth.first_login,member.invited")
    assert {r["action"] for r in both} == {"auth.login", "member.invited"}
    assert len([r for r in both if r["action"] == "auth.login"]) == len(first)

    exported = test_client.get("/api/enterprise/audit/export",
                               params={"format": "json", "action": "auth.first_login"}, headers=headers)
    assert exported.status_code == 200, exported.text
    lines = [json.loads(line) for line in exported.text.splitlines() if line.strip()]
    assert len(lines) == len(first)
    assert {e["action"] for e in lines} == {"auth.login"}
