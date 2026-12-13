"""Enterprise-managed authorization (ID-JAG JWT bearer grant), end to end.

The two issuers a customer can trust are simulated at the identity boundary
only: an organization's identity provider (an Okta-like OIDC provider) and a
Claude organization's issuer, each with real signing keys served through
mocked discovery/JWKS fetches. Routes, the grant service, user resolution,
token validation at /api/mcp and the database all run for real.
"""

import asyncio
import json
import secrets
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.dependencies import async_session_maker
from app.models.oauth_account import OAuthAccount
from app.settings.bow_config import OIDCProvider
from app.settings.config import settings

GRANT = "urn:ietf:params:oauth:grant-type:jwt-bearer"
CLAUDE_PREFIX = "https://identity.anthropic.com/issuers/"


def _jwk(public_key, kid, alg):
    algo = jwt.algorithms.RSAAlgorithm if alg == "RS256" else jwt.algorithms.ECAlgorithm
    value = json.loads(algo.to_jwk(public_key))
    value.update({"kid": kid, "alg": alg})
    return value


@pytest.fixture
def issuers(monkeypatch):
    """An Okta-like IdP (RS256) and a Claude org issuer (ES256), both live."""
    okta_issuer = f"https://acme-{uuid.uuid4().hex[:8]}.okta.example/oauth2/default"
    claude_issuer = f"{CLAUDE_PREFIX}iss_{uuid.uuid4().hex[:12]}"
    okta_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    claude_key = ec.generate_private_key(ec.SECP256R1())
    provider = OIDCProvider(name=f"okta-{uuid.uuid4().hex[:6]}", label="Okta", enabled=True,
                            issuer=okta_issuer, client_id="0oa-bow", client_secret="synthetic")
    monkeypatch.setattr(settings.bow_config, "oidc_providers", [provider])
    from app.services import id_jag_grant

    id_jag_grant._CACHE.clear()
    documents = {
        f"{okta_issuer}/.well-known/openid-configuration": {"issuer": okta_issuer, "jwks_uri": f"{okta_issuer}/v1/keys"},
        f"{okta_issuer}/v1/keys": {"keys": [_jwk(okta_key.public_key(), "okta-1", "RS256")]},
        f"{claude_issuer}/.well-known/openid-configuration": {"issuer": claude_issuer, "jwks_uri": f"{claude_issuer}/jwks"},
        f"{claude_issuer}/jwks": {"keys": [_jwk(claude_key.public_key(), "claude-1", "ES256")]},
    }

    async def get(self, url, **kwargs):
        if url not in documents:
            return httpx.Response(404, json={}, request=httpx.Request("GET", url))
        return httpx.Response(200, json=documents[url], request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)

    def sign(kind, *, headers=None, key=None, **claims):
        now = int(time.time())
        body = {"jti": secrets.token_urlsafe(12), "iat": now, "exp": now + 60}
        body.update(claims)
        body = {k: v for k, v in body.items() if v is not None}  # None = leave the claim out
        if kind == "okta":
            body.setdefault("iss", okta_issuer)
            alg, kid, signer = "RS256", "okta-1", okta_key
        else:
            body.setdefault("iss", claude_issuer)
            alg, kid, signer = "ES256", "claude-1", claude_key
        head = {"kid": kid, "typ": "oauth-id-jag+jwt", **(headers or {})}
        return jwt.encode(body, key or signer, algorithm=head.pop("alg", alg), headers=head)

    return {"provider": provider, "okta_issuer": okta_issuer, "claude_issuer": claude_issuer, "sign": sign}


@pytest.fixture
def workspace(test_client, create_user, login_user, whoami, issuers):
    """An org with an admin, one more member, and a Claude app trusting both issuers."""
    domain = f"acme{uuid.uuid4().hex[:6]}.example.com"
    admin = create_user()
    admin_token = login_user(admin["email"], admin["password"])
    org_id = whoami(admin_token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {admin_token}", "X-Organization-Id": org_id}

    member_email = f"analyst.{uuid.uuid4().hex[:6]}@{domain}"
    invite = test_client.post(f"/api/organizations/{org_id}/members", headers=headers,
                              json={"organization_id": org_id, "email": member_email, "role": "member"})
    assert invite.status_code == 200, invite.text
    create_user(email=member_email, password="Password123!")
    member_token = login_user(member_email, "Password123!")
    member_id = whoami(member_token)["id"]

    app = test_client.post("/api/oauth/clients", headers=headers, json={
        "name": "Claude", "scopes": "mcp", "redirect_uris": [],
        "id_jag": {"issuers": [
            {"type": "oidc_provider", "provider": issuers["provider"].name},
            {"type": "claude", "issuer": issuers["claude_issuer"], "email_domains": [domain.upper()]},
        ]},
    })
    assert app.status_code == 200, app.text
    meta = test_client.get("/.well-known/oauth-authorization-server").json()
    resource = test_client.get("/.well-known/oauth-protected-resource").json()["resource"]
    return {
        "headers": headers, "org_id": org_id, "app": app.json(), "domain": domain,
        "member": {"email": member_email, "id": member_id, "token": member_token},
        "as_issuer": meta["issuer"], "resource": resource,
    }


def link_okta(provider, user_id, email, okta_user_id):
    # The binding is created by a real Okta sign-in in production; the e2e
    # client cannot drive a browser redirect through an external IdP, so seed
    # the same row the SSO callback writes.
    async def link():
        async with async_session_maker() as db:
            db.add(OAuthAccount(user_id=user_id, oauth_name=provider.name, account_id=okta_user_id,
                                account_email=email, access_token="unused"))
            await db.commit()

    asyncio.run(link())


def redeem(test_client, ws, assertion, **params):
    form = {"grant_type": GRANT, "assertion": assertion, "client_id": ws["app"]["client_id"],
            "client_secret": ws["app"]["client_secret"], "resource": ws["resource"], "scope": "mcp"}
    form.update(params)
    return test_client.post("/api/oauth/token", data={k: v for k, v in form.items() if v is not None})


def claims_for(ws, **extra):
    return {"aud": ws["as_issuer"], "client_id": ws["app"]["client_id"], "resource": ws["resource"], **extra}


def mcp_status(test_client, token):
    response = test_client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                headers={"Authorization": f"Bearer {token}"})
    return response.status_code


@pytest.mark.e2e
def test_metadata_advertises_the_id_jag_grant(test_client):
    meta = test_client.get("/.well-known/oauth-authorization-server").json()
    assert GRANT in meta["grant_types_supported"]
    assert "urn:ietf:params:oauth:grant-profile:id-jag" in meta["authorization_grant_profiles_supported"]


@pytest.mark.e2e
def test_idp_issued_assertion_reaches_mcp_as_the_sso_bound_member(test_client, issuers, workspace):
    ws = workspace
    okta_id = "00u" + uuid.uuid4().hex[:14]
    link_okta(issuers["provider"], ws["member"]["id"], ws["member"]["email"], okta_id)

    response = redeem(test_client, ws, issuers["sign"]("okta", **claims_for(ws, sub=okta_id)))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token_type"] == "Bearer" and body["scope"] == "mcp"
    assert 0 < body["expires_in"] <= 3600
    assert "refresh_token" not in body
    assert response.headers["cache-control"] == "no-store"
    assert mcp_status(test_client, body["access_token"]) == 200
    me = test_client.get("/api/users/whoami", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 401  # the grant opens the MCP surface only


@pytest.mark.e2e
def test_claude_issued_assertion_matches_members_by_email_in_listed_domains(test_client, issuers, workspace):
    ws = workspace
    email = ws["member"]["email"].upper()  # case-insensitive match
    response = redeem(test_client, ws, issuers["sign"]("claude", **claims_for(ws, sub="claude-sub", email=email)))
    assert response.status_code == 200, response.text
    assert mcp_status(test_client, response.json()["access_token"]) == 200

    for denied in (f"stranger@{ws['domain']}", f"{ws['member']['email'].split('@')[0]}@other.example.com"):
        response = redeem(test_client, ws, issuers["sign"]("claude", **claims_for(ws, sub="x", email=denied)))
        assert response.status_code == 400
        assert response.json()["error"] == "access_denied"


@pytest.mark.e2e
def test_idp_issuer_matches_by_binding_and_falls_back_to_email_only_when_domains_listed(test_client, issuers, workspace):
    ws = workspace
    unbound = issuers["sign"]("okta", **claims_for(ws, sub="00uunbound", email=ws["member"]["email"]))
    assert redeem(test_client, ws, unbound).json()["error"] == "access_denied"

    edit = test_client.patch(f"/api/oauth/clients/{ws['app']['id']}", headers=ws["headers"], json={"id_jag": {"issuers": [
        {"type": "oidc_provider", "provider": issuers["provider"].name, "email_domains": [ws["domain"]]},
    ]}})
    assert edit.status_code == 200, edit.text
    again = issuers["sign"]("okta", **claims_for(ws, sub="00uunbound", email=ws["member"]["email"]))
    assert redeem(test_client, ws, again).status_code == 200


@pytest.mark.e2e
def test_assertions_are_single_use(test_client, issuers, workspace):
    ws = workspace
    assertion = issuers["sign"]("claude", **claims_for(ws, sub="s", email=ws["member"]["email"]))
    assert redeem(test_client, ws, assertion).status_code == 200
    replay = redeem(test_client, ws, assertion)
    assert replay.status_code == 400 and replay.json()["error"] == "invalid_grant"


@pytest.mark.e2e
@pytest.mark.parametrize("kind", ["okta", "claude"])
@pytest.mark.parametrize(
    "change",
    [
        {"aud": "https://other-server.example.com"},
        {"aud": ["https://a.example.com", "https://b.example.com"]},
        {"client_id": "bow_client_someone_else"},
        {"resource": "https://other-server.example.com/mcp"},
        {"exp": 1, "iat": 0},
        {"iat": 9999999999},
        {"iss": f"{CLAUDE_PREFIX}iss_untrusted"},
        {"iss": "https://untrusted.okta.example"},
        {"jti": None},
        {"sub": None},
    ],
)
def test_invalid_assertions_are_refused(test_client, issuers, workspace, kind, change):
    ws = workspace
    okta_id = "00u" + uuid.uuid4().hex[:10]
    link_okta(issuers["provider"], ws["member"]["id"], ws["member"]["email"], okta_id)
    claims = {**claims_for(ws, sub=okta_id, email=ws["member"]["email"]), **change}
    response = redeem(test_client, ws, issuers["sign"](kind, **claims))
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "invalid_grant"
    assert "access_token" not in response.json()


@pytest.mark.e2e
def test_forged_or_mistyped_assertions_are_refused(test_client, issuers, workspace):
    ws = workspace
    base = claims_for(ws, sub="s", email=ws["member"]["email"])
    attacker = ec.generate_private_key(ec.SECP256R1())
    forged = [
        issuers["sign"]("claude", key=attacker, **base),                    # wrong key, right kid
        issuers["sign"]("claude", headers={"typ": "JWT"}, **base),          # not an ID-JAG
        issuers["sign"]("claude", headers={"alg": "HS256"}, key="secret-guess-long-enough-for-hmac-32b", **base),
        "not.a.jwt",
    ]
    for assertion in forged:
        response = redeem(test_client, ws, assertion)
        assert response.status_code == 400, response.text
        assert response.json()["error"] == "invalid_grant"


@pytest.mark.e2e
def test_grant_requires_client_auth_opt_in_and_known_resource(test_client, issuers, workspace):
    ws = workspace
    good = lambda: issuers["sign"]("claude", **claims_for(ws, sub="s", email=ws["member"]["email"]))  # noqa: E731
    for secret in (None, "bow_secret_wrong"):
        response = redeem(test_client, ws, good(), client_secret=secret)
        assert response.status_code == 401 and response.json()["error"] == "invalid_client"
    assert redeem(test_client, ws, good(), resource="https://other.example.com/mcp").json()["error"] == "invalid_target"
    assert redeem(test_client, ws, None).json()["error"] == "invalid_request"

    plain = test_client.post("/api/oauth/clients", headers=ws["headers"],
                             json={"name": "Plain", "scopes": "mcp", "redirect_uris": ["https://claude.ai/cb"]}).json()
    response = test_client.post("/api/oauth/token", data={
        "grant_type": GRANT, "client_id": plain["client_id"], "client_secret": plain["client_secret"],
        "assertion": issuers["sign"]("claude", **{**claims_for(ws, sub="s", email=ws["member"]["email"]),
                                                  "client_id": plain["client_id"]})})
    assert response.json()["error"] == "unauthorized_client"


@pytest.mark.e2e
def test_trust_changes_and_membership_loss_end_issued_tokens(test_client, issuers, workspace):
    ws = workspace
    first = redeem(test_client, ws, issuers["sign"]("claude", **claims_for(ws, sub="s", email=ws["member"]["email"])))
    token = first.json()["access_token"]
    assert mcp_status(test_client, token) == 200

    edit = test_client.patch(f"/api/oauth/clients/{ws['app']['id']}", headers=ws["headers"], json={"id_jag": {"issuers": [
        {"type": "oidc_provider", "provider": issuers["provider"].name}]}})
    assert edit.status_code == 200
    assert mcp_status(test_client, token) == 401
    refused = redeem(test_client, ws, issuers["sign"]("claude", **claims_for(ws, sub="s", email=ws["member"]["email"])))
    assert refused.json()["error"] == "invalid_grant"

    # The operator disabling the sign-in provider ends trust in its issuer too.
    okta_id = "00u" + uuid.uuid4().hex[:10]
    link_okta(issuers["provider"], ws["member"]["id"], ws["member"]["email"], okta_id)
    second = redeem(test_client, ws, issuers["sign"]("okta", **claims_for(ws, sub=okta_id)))
    assert second.status_code == 200, second.text
    okta_token = second.json()["access_token"]
    issuers["provider"].enabled = False
    assert mcp_status(test_client, okta_token) == 401
    assert redeem(test_client, ws, issuers["sign"]("okta", **claims_for(ws, sub=okta_id))).json()["error"] == "invalid_grant"
    issuers["provider"].enabled = True

    third = redeem(test_client, ws, issuers["sign"]("okta", **claims_for(ws, sub=okta_id)))
    okta_token = third.json()["access_token"]
    members = test_client.get(f"/api/organizations/{ws['org_id']}/members", headers=ws["headers"]).json()
    membership = next(m for m in members if (m.get("user") or {}).get("email") == ws["member"]["email"]
                      or m.get("email") == ws["member"]["email"])
    removed = test_client.delete(f"/api/organizations/{ws['org_id']}/members/{membership['id']}", headers=ws["headers"])
    assert removed.status_code == 204
    assert mcp_status(test_client, okta_token) == 401
    assert redeem(test_client, ws, issuers["sign"]("okta", **claims_for(ws, sub=okta_id))).json()["error"] == "access_denied"


@pytest.mark.e2e
@pytest.mark.parametrize(
    "id_jag",
    [
        {"issuers": []},
        {"issuers": [{"type": "claude", "issuer": "https://evil.example.com/issuers/x", "email_domains": ["a.example.com"]}]},
        {"issuers": [{"type": "claude", "issuer": f"{CLAUDE_PREFIX}x", "email_domains": []}]},
        {"issuers": [{"type": "claude", "issuer": f"{CLAUDE_PREFIX}x/extra", "email_domains": ["a.example.com"]}]},
        {"issuers": [{"type": "claude", "issuer": f"{CLAUDE_PREFIX}x", "email_domains": ["not a domain"]}]},
        {"issuers": [{"type": "oidc_provider", "provider": "not-configured"}]},
        {"issuers": [{"type": "saml"}]},
        {"issuers": [{"type": "claude", "issuer": f"{CLAUDE_PREFIX}x", "email_domains": ["a.example.com"], "extra": 1}]},
    ],
)
def test_invalid_trust_settings_are_rejected(test_client, workspace, id_jag):
    response = test_client.patch(f"/api/oauth/clients/{workspace['app']['id']}", headers=workspace["headers"],
                                 json={"id_jag": id_jag})
    assert response.status_code == 400


@pytest.mark.e2e
def test_only_settings_managers_configure_trust(test_client, issuers, workspace):
    ws = workspace
    member_headers = {"Authorization": f"Bearer {ws['member']['token']}", "X-Organization-Id": ws["org_id"]}
    assert test_client.get("/api/oauth/id-jag-providers", headers=member_headers).status_code == 403
    patch = test_client.patch(f"/api/oauth/clients/{ws['app']['id']}", headers=member_headers, json={"id_jag": None})
    assert patch.status_code == 403
    listing = test_client.get("/api/oauth/id-jag-providers", headers=ws["headers"]).json()
    assert [p["name"] for p in listing["providers"]] == [issuers["provider"].name]
    assert listing["claude_issuer_prefix"] == CLAUDE_PREFIX


@pytest.mark.e2e
def test_idp_issuer_matches_on_the_claim_sso_sign_in_stores(test_client, issuers, workspace):
    # A provider configured with uid_claim=oid stores the oid at sign-in, not
    # the sub. The assertion must be matched on the same claim, with no email
    # fallback to hide a mismatch.
    ws = workspace
    issuers["provider"].uid_claim = "oid"
    oid, sub = str(uuid.uuid4()), "pairwise-" + uuid.uuid4().hex[:10]
    link_okta(issuers["provider"], ws["member"]["id"], ws["member"]["email"], oid)

    response = redeem(test_client, ws, issuers["sign"]("okta", **claims_for(ws, sub=sub, oid=oid)))
    assert response.status_code == 200, response.text
    assert mcp_status(test_client, response.json()["access_token"]) == 200

    # Without the stored claim, the sub is not matched in its place, even when
    # it happens to equal a stored oid.
    for claims in ({"sub": sub}, {"sub": oid}):
        refused = redeem(test_client, ws, issuers["sign"]("okta", **claims_for(ws, **claims)))
        assert refused.json()["error"] == "access_denied"
    # Nor is another person's oid accepted.
    other = issuers["sign"]("okta", **claims_for(ws, sub=sub, oid=str(uuid.uuid4())))
    assert redeem(test_client, ws, other).json()["error"] == "access_denied"


@pytest.mark.e2e
def test_editing_one_trust_setting_keeps_the_other_grants_tokens(test_client, issuers, workspace, monkeypatch):
    # An application can trust both an Entra token exchange and ID-JAG issuers.
    # Editing one revokes only the tokens that grant minted.
    from datetime import datetime, timedelta

    from sqlalchemy import select

    from app.models.oauth_server import OAuthAccessToken, OAuthClient
    from app.services.oauth_server_service import _hash

    ws = workspace
    tenant, audience = str(uuid.uuid4()), str(uuid.uuid4())
    entra = OIDCProvider(name="entra-" + uuid.uuid4().hex[:6], enabled=True,
                         issuer=f"https://login.microsoftonline.com/{tenant}/v2.0", client_id=audience,
                         client_secret="synthetic", scopes=["openid", f"api://{audience}/access_as_user"])
    monkeypatch.setattr(settings.bow_config, "oidc_providers", [issuers["provider"], entra])
    url = f"/api/oauth/clients/{ws['app']['id']}"
    edit = test_client.patch(url, headers=ws["headers"], json={
        "entra_exchange": {"provider": entra.name, "external_client_id": str(uuid.uuid4())}})
    assert edit.status_code == 200, edit.text

    def entra_token():
        # An Entra-exchanged token, as the RFC 8693 exchange stores it.
        async def add():
            async with async_session_maker() as db:
                app = await db.scalar(select(OAuthClient).where(OAuthClient.client_id == ws["app"]["client_id"]))
                raw = "bow_at_" + secrets.token_urlsafe(24)
                db.add(OAuthAccessToken(token_hash=_hash(raw), client_id=app.client_id, user_id=ws["member"]["id"],
                                        organization_id=ws["org_id"], scope="mcp", exchange_context=app.entra_exchange,
                                        expires_at=datetime.utcnow() + timedelta(hours=1)))
                await db.commit()
                return raw
        return asyncio.run(add())

    def revoked(raw):
        async def read():
            async with async_session_maker() as db:
                row = await db.scalar(select(OAuthAccessToken).where(OAuthAccessToken.token_hash == _hash(raw)))
                return row.deleted_at is not None
        return asyncio.run(read())

    def id_jag_token():
        response = redeem(test_client, ws, issuers["sign"]("claude", **claims_for(ws, sub="s", email=ws["member"]["email"])))
        assert response.status_code == 200, response.text
        return response.json()["access_token"]

    claude_token, exchanged = id_jag_token(), entra_token()
    edit = test_client.patch(url, headers=ws["headers"], json={"id_jag": {"issuers": [
        {"type": "claude", "issuer": issuers["claude_issuer"], "email_domains": [ws["domain"], "other.example.com"]}]}})
    assert edit.status_code == 200, edit.text
    assert revoked(claude_token) and not revoked(exchanged)

    claude_token = id_jag_token()
    edit = test_client.patch(url, headers=ws["headers"], json={
        "entra_exchange": {"provider": entra.name, "external_client_id": str(uuid.uuid4())}})
    assert edit.status_code == 200, edit.text
    assert revoked(exchanged) and not revoked(claude_token)
    assert mcp_status(test_client, claude_token) == 200


@pytest.mark.e2e
def test_several_claude_organizations_round_trip_and_survive_unrelated_edits(test_client, issuers, workspace):
    ws = workspace
    url = f"/api/oauth/clients/{ws['app']['id']}"
    second = f"{CLAUDE_PREFIX}iss_{uuid.uuid4().hex[:12]}"
    trust = {"issuers": [
        {"type": "claude", "issuer": issuers["claude_issuer"], "email_domains": [ws["domain"]]},
        {"type": "claude", "issuer": second, "email_domains": ["subsidiary.example.com"]},
    ]}
    assert test_client.patch(url, headers=ws["headers"], json={"id_jag": trust}).status_code == 200
    token = redeem(test_client, ws, issuers["sign"]("claude", **claims_for(ws, sub="s", email=ws["member"]["email"])))
    assert token.status_code == 200, token.text

    renamed = test_client.patch(url, headers=ws["headers"], json={"name": "Claude (renamed)"})
    assert renamed.status_code == 200, renamed.text
    listed = next(c for c in test_client.get("/api/oauth/clients", headers=ws["headers"]).json()
                  if c["id"] == ws["app"]["id"])
    assert listed["name"] == "Claude (renamed)"
    assert [i["issuer"] for i in listed["id_jag"]["issuers"]] == [issuers["claude_issuer"], second]
    assert [i["email_domains"] for i in listed["id_jag"]["issuers"]] == [[ws["domain"]], ["subsidiary.example.com"]]
    assert mcp_status(test_client, token.json()["access_token"]) == 200
