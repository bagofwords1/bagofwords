"""How long a sign-in lasts, and what ends it early.

The contract (app/services/access_lifetime.py, Admin > Security):

- a chat link (WhatsApp, Slack, ...) stands for its person only while their
  account is active, and only for as long as the organization's
  re-verification period; a new verification link is short-lived;
- a web session lasts the organization's ``session_lifetime_hours``;
- an MCP connection lasts ``mcp_token_lifetime_days`` from its sign-in;
- every default is the behaviour from before the settings existed, and only a
  holder of ``manage_settings`` can change them.

Boundaries mocked: Meta's send API and the agent run (the inbound fixtures of
test_whatsapp_agent_scope). Routing, identity, settings and tokens are real.
"""
import asyncio
import re
import uuid
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import jwt
import pytest

from app.services.platform_adapters.whatsapp_adapter import WhatsAppAdapter
from tests.e2e.test_oauth_mcp import _pkce_pair
from tests.e2e.test_scim import (  # noqa: F401  (fixtures)
    _scim_headers, enterprise_license, license_env_cleanup, patch_license_key, scim_setup,
)
from tests.e2e.test_whatsapp_agent_scope import (  # noqa: F401  (fixtures)
    _inbound_event, _post_inbound, inbound_boundaries, mock_whatsapp_probe,
)
from tests.fixtures.http import auth_headers as _hdr

HOUR, DAY = 3600, 86400


def _put_setting(test_client, token, org_id, key, value):
    return test_client.put("/api/organization/settings", json={"config": {key: value}},
                           headers=_hdr(token, org_id))


def _set(test_client, token, org_id, key, value):
    res = _put_setting(test_client, token, org_id, key, value)
    assert res.status_code == 200, res.text


def _admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    return user, token, me["organizations"][0]["id"], me["id"]


def _member(test_client, create_user, login_user, admin_token, org_id):
    email = f"member_{uuid.uuid4().hex[:8]}@test.com"
    invite = test_client.post(f"/api/organizations/{org_id}/members",
                              json={"organization_id": org_id, "email": email, "role": "member"},
                              headers=_hdr(admin_token, org_id))
    assert invite.status_code == 200, invite.text
    create_user(email=email, password="test123")
    return login_user(email, "test123")


# ---------------------------------------------------------------------------
# The settings themselves
# ---------------------------------------------------------------------------

@pytest.mark.e2e
@pytest.mark.parametrize("key,bad", [
    ("session_lifetime_hours", 0), ("session_lifetime_hours", 24 * 7 + 1),
    ("whatsapp_reverify_days", -1), ("slack_reverify_days", 366),
    ("api_key_max_lifetime_days", 3651), ("mcp_token_lifetime_days", 366),
    ("email_reverify_days", "30"), ("teams_reverify_days", True),
])
def test_lifetime_settings_refuse_values_outside_their_range(
    key, bad, test_client, create_user, login_user, whoami
):
    _, token, org_id, _ = _admin(create_user, login_user, whoami)
    assert _put_setting(test_client, token, org_id, key, bad).status_code == 400
    stored = test_client.get("/api/organization/settings", headers=_hdr(token, org_id)).json()["config"]
    assert stored.get(key) != bad


@pytest.mark.e2e
def test_only_settings_managers_change_lifetimes(test_client, create_user, login_user, whoami):
    _, admin_token, org_id, _ = _admin(create_user, login_user, whoami)
    member_token = _member(test_client, create_user, login_user, admin_token, org_id)

    assert _put_setting(test_client, member_token, org_id, "session_lifetime_hours", 1).status_code == 403
    assert _put_setting(test_client, admin_token, org_id, "session_lifetime_hours", 1).status_code == 200


# ---------------------------------------------------------------------------
# Web session
# ---------------------------------------------------------------------------

def _expiry(token) -> int:
    return jwt.decode(token, options={"verify_signature": False})["exp"]


@pytest.mark.e2e
@pytest.mark.parametrize("hours", [1, 36])
def test_new_sessions_last_the_configured_time(hours, test_client, create_user, login_user, whoami):
    user, default_token, org_id, _ = _admin(create_user, login_user, whoami)
    _set(test_client, default_token, org_id, "session_lifetime_hours", hours)

    short_token = login_user(user["email"], user["password"])

    # Both tokens were minted seconds apart, so the gap between their expiries
    # is the gap between the two lifetimes (7 days by default).
    gap = _expiry(default_token) - _expiry(short_token)
    assert abs(gap - (24 * 7 - hours) * HOUR) < 120
    # The session that was already out keeps the lifetime it was issued with.
    assert test_client.get("/api/users/whoami", headers=_hdr(default_token, org_id)).status_code == 200
    assert test_client.get("/api/users/whoami", headers=_hdr(short_token, org_id)).status_code == 200


# ---------------------------------------------------------------------------
# Chat links
# ---------------------------------------------------------------------------

@pytest.fixture
def sent_messages(monkeypatch, inbound_boundaries):
    """Text of every WhatsApp message the bot sends, plus the reports the agent
    was run on (``inbound_boundaries``)."""
    texts = []

    async def _sent(self, payload):
        texts.append(((payload.get("text") or {}).get("body")) or "")
        return True

    monkeypatch.setattr(WhatsAppAdapter, "_post_message", _sent)
    return texts, inbound_boundaries


def _connect_number(test_client, token, org_id):
    pnid = "PNID_" + uuid.uuid4().hex[:8]
    res = test_client.post(
        "/api/settings/integrations/whatsapp",
        json={"access_token": "tok", "phone_number_id": pnid, "waba_id": "waba-1",
              "app_secret": "secret", "verify_token": "verify-" + pnid},
        headers=_hdr(token, org_id),
    )
    assert res.status_code == 200, res.json()
    return res.json()["id"], pnid


def _seed_link(org_id, platform_id, wa_id, app_user_id, verified_days_ago=0):
    # Direct DB write: a link is verified out of band (the person opens a link
    # while signed in) and its age cannot be produced through the API.
    from app.dependencies import async_session_maker
    from app.models.external_user_mapping import ExternalUserMapping

    async def _run():
        async with async_session_maker() as db:
            db.add(ExternalUserMapping(
                organization_id=org_id, platform_id=platform_id, platform_type="whatsapp",
                external_user_id=wa_id, app_user_id=app_user_id, is_verified=True,
                last_verified_at=datetime.utcnow() - timedelta(days=verified_days_ago),
            ))
            await db.commit()

    asyncio.run(_run())


def _link(test_client, token, org_id, platform_id, wa_id):
    res = test_client.get(f"/api/settings/integrations/{platform_id}/users", headers=_hdr(token, org_id))
    assert res.status_code == 200, res.text
    return next(m for m in res.json() if m["external_user_id"] == wa_id)


def _write(test_client, pnid, wa_id, text="hello"):
    assert _post_inbound(test_client, _inbound_event(pnid, wa_id, text)).status_code == 200


def _link_token(texts) -> str:
    return re.search(r"/settings/integrations/verify/([\w-]+)", "\n".join(texts)).group(1)


@pytest.mark.e2e
@pytest.mark.parametrize("period,age,answered", [
    (0, 400, True),     # default: a link never ages out
    (30, 29, True),
    (30, 31, False),
    (7, 8, False),
])
def test_a_chat_link_is_trusted_for_the_re_verification_period(
    period, age, answered, mock_whatsapp_probe, sent_messages,
    test_client, create_user, login_user, whoami,
):
    texts, runs = sent_messages
    _, token, org_id, user_id = _admin(create_user, login_user, whoami)
    platform_id, pnid = _connect_number(test_client, token, org_id)
    wa_id = "1555" + uuid.uuid4().hex[:7]
    _seed_link(org_id, platform_id, wa_id, user_id, verified_days_ago=age)
    if period:
        _set(test_client, token, org_id, "whatsapp_reverify_days", period)

    _write(test_client, pnid, wa_id)

    assert bool(runs) is answered
    assert _link(test_client, token, org_id, platform_id, wa_id)["is_verified"] is answered
    assert ("/settings/integrations/verify/" in "\n".join(texts)) is (not answered)


@pytest.mark.e2e
def test_signing_in_again_restores_an_aged_out_link(
    mock_whatsapp_probe, sent_messages, test_client, create_user, login_user, whoami,
):
    texts, runs = sent_messages
    _, token, org_id, user_id = _admin(create_user, login_user, whoami)
    platform_id, pnid = _connect_number(test_client, token, org_id)
    wa_id = "1555" + uuid.uuid4().hex[:7]
    _seed_link(org_id, platform_id, wa_id, user_id, verified_days_ago=90)
    _set(test_client, token, org_id, "whatsapp_reverify_days", 14)

    _write(test_client, pnid, wa_id)
    assert not runs

    done = test_client.post(f"/api/settings/integrations/verify/{_link_token(texts)}/complete",
                            headers=_hdr(token, org_id))
    assert done.status_code == 200, done.text
    assert done.json()["success"] is True

    _write(test_client, pnid, wa_id)
    assert len(runs) == 1


@pytest.mark.e2e
def test_a_verification_link_is_short_lived(
    mock_whatsapp_probe, sent_messages, test_client, create_user, login_user, whoami,
):
    texts, _ = sent_messages
    _, token, org_id, _ = _admin(create_user, login_user, whoami)
    platform_id, pnid = _connect_number(test_client, token, org_id)
    wa_id = "1555" + uuid.uuid4().hex[:7]

    _write(test_client, pnid, wa_id)  # an unknown sender is sent a link

    link = _link(test_client, token, org_id, platform_id, wa_id)
    assert _link_token(texts)
    left = datetime.fromisoformat(link["verification_expires_at"].replace("Z", "+00:00")).replace(tzinfo=None) \
        - datetime.utcnow()
    assert timedelta(0) < left <= timedelta(hours=24)


@pytest.mark.e2e
@pytest.mark.parametrize("deprovision", ["scim_delete", "scim_deactivate"])
def test_a_deprovisioned_person_is_not_answered_on_chat(
    deprovision, mock_whatsapp_probe, sent_messages, scim_setup, test_client,
):
    """SCIM deprovisions by switching the account off and keeps the membership
    row, so "is still a member" alone would keep answering them."""
    _, runs = sent_messages
    token, org_id = scim_setup["user_token"], scim_setup["org_id"]
    scim = _scim_headers(scim_setup["scim_token"])
    platform_id, pnid = _connect_number(test_client, token, org_id)

    email = f"leaver_{uuid.uuid4().hex[:8]}@example.com"
    created = test_client.post("/scim/v2/Users", headers=scim, json={
        "schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"],
        "userName": email, "displayName": "Leaver", "active": True,
    })
    assert created.status_code == 201, created.text
    user_id = created.json()["id"]
    wa_id = "1555" + uuid.uuid4().hex[:7]
    _seed_link(org_id, platform_id, wa_id, user_id)

    _write(test_client, pnid, wa_id)
    assert len(runs) == 1, "an active, linked member is answered"

    if deprovision == "scim_delete":
        assert test_client.delete(f"/scim/v2/Users/{user_id}", headers=scim).status_code == 204
        # The link is dropped with the account, before they write again.
        assert _link(test_client, token, org_id, platform_id, wa_id)["is_verified"] is False
    else:
        res = test_client.patch(f"/scim/v2/Users/{user_id}", headers=scim, json={
            "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
            "Operations": [{"op": "replace", "value": {"active": False}}],
        })
        assert res.status_code == 200, res.text

    _write(test_client, pnid, wa_id)

    assert len(runs) == 1
    assert _link(test_client, token, org_id, platform_id, wa_id)["is_verified"] is False


# ---------------------------------------------------------------------------
# MCP / OAuth connections
# ---------------------------------------------------------------------------

REDIRECT = "https://claude.ai/api/mcp/auth_callback"


def _connect_mcp(test_client, token, org_id, client):
    verifier, challenge = _pkce_pair()
    authorized = test_client.post("/api/oauth/authorize", headers=_hdr(token, org_id), json={
        "client_id": client["client_id"], "redirect_uri": REDIRECT, "state": "s", "scope": "mcp",
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    code = parse_qs(urlparse(authorized.json()["redirect_url"]).query)["code"][0]
    res = test_client.post("/api/oauth/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
        "client_id": client["client_id"], "client_secret": client["client_secret"],
        "code_verifier": verifier,
    })
    assert res.status_code == 200, res.text
    return res.json()


def _refresh(test_client, client, refresh_token):
    return test_client.post("/api/oauth/token", data={
        "grant_type": "refresh_token", "refresh_token": refresh_token,
        "client_id": client["client_id"], "client_secret": client["client_secret"],
    })


def _mcp_ok(test_client, access_token) -> bool:
    res = test_client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                           headers={"Authorization": f"Bearer {access_token}"})
    return res.status_code == 200


def _age_connection(access_token, days):
    # Direct DB write: stands in for time passing since the sign-in.
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.oauth_server import OAuthAccessToken
    from app.services.oauth_server_service import _hash

    async def _run():
        async with async_session_maker() as db:
            row = (await db.execute(
                select(OAuthAccessToken).where(OAuthAccessToken.token_hash == _hash(access_token))
            )).scalar_one()
            for column in ("created_at", "expires_at", "refresh_expires_at"):
                setattr(row, column, getattr(row, column) - timedelta(days=days))
            await db.commit()

    asyncio.run(_run())


@pytest.mark.e2e
@pytest.mark.parametrize("days", [1, 30])
def test_an_mcp_connection_ends_after_the_configured_lifetime(
    days, enable_mcp, create_oauth_client, test_client, create_user, login_user, whoami,
):
    _, token, org_id, _ = _admin(create_user, login_user, whoami)
    enable_mcp(user_token=token, org_id=org_id)
    client = create_oauth_client(user_token=token, org_id=org_id)

    assert _connect_mcp(test_client, token, org_id, client)["expires_in"] == 365 * DAY  # default

    _set(test_client, token, org_id, "mcp_token_lifetime_days", days)
    first = _connect_mcp(test_client, token, org_id, client)
    assert first["expires_in"] == days * DAY

    # A refresh does not push the end of the connection out.
    _age_connection(first["access_token"], days / 2)
    second = _refresh(test_client, client, first["refresh_token"])
    assert second.status_code == 200, second.text
    assert abs(second.json()["expires_in"] - days * DAY / 2) < 120
    assert _mcp_ok(test_client, second.json()["access_token"])

    # Past the lifetime the person has to connect again.
    _age_connection(second.json()["access_token"], days)
    assert not _mcp_ok(test_client, second.json()["access_token"])
    assert _refresh(test_client, client, second.json()["refresh_token"]).status_code != 200


@pytest.mark.e2e
def test_shortening_the_mcp_lifetime_reaches_tokens_already_issued(
    enable_mcp, create_oauth_client, test_client, create_user, login_user, whoami,
):
    _, token, org_id, _ = _admin(create_user, login_user, whoami)
    enable_mcp(user_token=token, org_id=org_id)
    client = create_oauth_client(user_token=token, org_id=org_id)
    issued = _connect_mcp(test_client, token, org_id, client)
    _age_connection(issued["access_token"], 10)   # still inside its own 365 days
    assert _mcp_ok(test_client, issued["access_token"])

    _set(test_client, token, org_id, "mcp_token_lifetime_days", 7)

    assert not _mcp_ok(test_client, issued["access_token"])
