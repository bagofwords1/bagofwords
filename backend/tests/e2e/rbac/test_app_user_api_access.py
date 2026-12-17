"""`access_api`: an app user who uses BOW from their own application.

An app user (a member without `access_workspace`) whose roles carry
`access_api`:

* with an API key (or OAuth token), uses the workspace API as a member would:
  creates a report and reads it back, reaches MCP;
* in a login session, is still an app user: refused outside their apps, except
  for managing their own API keys;
* keeps the `app_user` label (whoami, the members list), whoever reads it.

The built-in app_user role carries `access_api` by default (migration
appuserapi01). An admin who takes it away closes all of this again.
"""
import json

import pytest

REFUSED = "workspace.access_required"


def _h(token, org_id=None):
    headers = {"Authorization": f"Bearer {token}"}
    if org_id:
        headers["X-Organization-Id"] = str(org_id)
    return headers


@pytest.fixture
def org(create_user, login_user, whoami):
    """An organization and its admin."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    return {"token": token, "id": whoami(token)["organizations"][0]["id"]}


def _set_role(client, org, member, role):
    r = client.put(f"/api/organizations/{org['id']}/members/{member['membership_id']}", json={"role": role},
                   headers=_h(org["token"], org["id"]))
    assert r.status_code == 200, r.text


def _grant_app_users(client, org, *permissions):
    """Edit this organization's app_user role to carry ``permissions``."""
    roles = client.get(f"/api/organizations/{org['id']}/roles", headers=_h(org["token"], org["id"]))
    assert roles.status_code == 200, roles.text
    role = next(r for r in roles.json() if r["name"] == "app_user")
    r = client.put(f"/api/organizations/{org['id']}/roles/{role['id']}",
                   json={"permissions": sorted(set(role["permissions"]) | set(permissions))},
                   headers=_h(org["token"], org["id"]))
    assert r.status_code == 200, r.text


def _withhold_from_app_users(client, org, *permissions):
    """Edit this organization's app_user role to drop ``permissions``."""
    roles = client.get(f"/api/organizations/{org['id']}/roles", headers=_h(org["token"], org["id"]))
    assert roles.status_code == 200, roles.text
    role = next(r for r in roles.json() if r["name"] == "app_user")
    r = client.put(f"/api/organizations/{org['id']}/roles/{role['id']}",
                   json={"permissions": [p for p in role["permissions"] if p not in permissions]},
                   headers=_h(org["token"], org["id"]))
    assert r.status_code == 200, r.text


def _app_user_with_key(client, org, invite_user_to_org):
    """An app user holding `access_api` who created their own key in a session."""
    person = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    _set_role(client, org, person, "app_user")
    _grant_app_users(client, org, "access_api")
    created = client.post("/api/api_keys", json={"name": "my app"}, headers=_h(person["token"], org["id"]))
    assert created.status_code == 200, created.text
    key = {"Authorization": f"Bearer {created.json()['key']}", "X-Organization-Id": org["id"]}
    return person, key


@pytest.mark.e2e
@pytest.mark.parametrize("header", ["bearer", "x-api-key"])
def test_with_a_key_the_app_user_uses_the_workspace_api(test_client, org, invite_user_to_org, header):
    person, key = _app_user_with_key(test_client, org, invite_user_to_org)
    if header == "x-api-key":
        key = {"X-API-Key": key["Authorization"][len("Bearer "):], "X-Organization-Id": org["id"]}

    assert test_client.get("/api/reports", headers=key).status_code == 200
    created = test_client.post("/api/reports", json={"title": "From my app"}, headers=key)
    assert created.status_code == 200, created.text
    # Their own report, read back through the per-report access check.
    read = test_client.get(f"/api/reports/{created.json()['id']}", headers=key)
    assert read.status_code == 200, read.text


@pytest.mark.e2e
def test_in_a_session_the_app_user_still_has_only_their_apps(test_client, org, invite_user_to_org):
    person, _ = _app_user_with_key(test_client, org, invite_user_to_org)
    session = _h(person["token"], org["id"])

    for method, path in (("GET", "/api/reports"), ("POST", "/api/reports"), ("GET", "/api/data_sources")):
        r = test_client.request(method, path, headers=session, json={"title": "x"} if method == "POST" else None)
        assert r.status_code == 403 and r.json()["error_code"] == REFUSED, (method, path, r.text)
    # Their own keys are the exception.
    listed = test_client.get("/api/api_keys", headers=session)
    assert listed.status_code == 200 and len(listed.json()) == 1
    assert test_client.get("/api/api_keys/policy", headers=session).status_code == 200


@pytest.mark.e2e
def test_the_app_user_keeps_their_label(test_client, org, invite_user_to_org, whoami):
    person, key = _app_user_with_key(test_client, org, invite_user_to_org)

    as_seen = next(o for o in whoami(person["token"])["organizations"] if o["id"] == org["id"])
    assert as_seen["role"] == "app_user" and "access_api" in as_seen["permissions"]
    assert "access_workspace" not in as_seen["permissions"]
    members = test_client.get(f"/api/organizations/{org['id']}/members", headers=_h(org["token"], org["id"]))
    assert members.status_code == 200
    row = next(m for m in members.json() if m["id"] == person["membership_id"])
    assert row["role"] == "app_user"
    # Using the key does not promote them either.
    assert test_client.get("/api/reports", headers=key).status_code == 200
    as_seen = next(o for o in whoami(person["token"])["organizations"] if o["id"] == org["id"])
    assert as_seen["role"] == "app_user"


@pytest.mark.e2e
@pytest.mark.parametrize("method,path", [("GET", "/api/mcp/tools"), ("POST", "/api/mcp")])
def test_mcp_with_a_key_not_with_a_session(test_client, org, invite_user_to_org, method, path):
    person, key = _app_user_with_key(test_client, org, invite_user_to_org)
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"} if method == "POST" else None

    with_key = test_client.request(method, path, headers=key, json=body)
    assert with_key.status_code == 200, with_key.text
    in_session = test_client.request(method, path, headers=_h(person["token"], org["id"]), json=body)
    assert in_session.status_code == 403 and in_session.json()["error_code"] == REFUSED


@pytest.mark.e2e
def test_the_built_in_app_user_role_carries_access_api(test_client, org, invite_user_to_org):
    """No admin edit: a new app user creates a key and uses the API."""
    roles = test_client.get(f"/api/organizations/{org['id']}/roles", headers=_h(org["token"], org["id"])).json()
    assert "access_api" in next(r for r in roles if r["name"] == "app_user")["permissions"]
    person = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    _set_role(test_client, org, person, "app_user")
    made = test_client.post("/api/api_keys", json={"name": "mine"}, headers=_h(person["token"], org["id"]))
    assert made.status_code == 200, made.text
    key = {"Authorization": f"Bearer {made.json()['key']}", "X-Organization-Id": org["id"]}
    assert test_client.get("/api/reports", headers=key).status_code == 200


@pytest.mark.e2e
def test_without_access_api_nothing_opens(test_client, org, invite_user_to_org):
    person = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    made = test_client.post("/api/api_keys", json={"name": "before"}, headers=_h(person["token"], org["id"]))
    assert made.status_code == 200, made.text
    key = {"Authorization": f"Bearer {made.json()['key']}", "X-Organization-Id": org["id"]}
    _withhold_from_app_users(test_client, org, "access_api")
    _set_role(test_client, org, person, "app_user")

    assert test_client.get("/api/reports", headers=key).json()["error_code"] == REFUSED
    refused = test_client.post("/api/api_keys", json={"name": "k"}, headers=_h(person["token"], org["id"]))
    assert refused.status_code == 403 and refused.json()["error_code"] == REFUSED


@pytest.mark.e2e
def test_taking_access_api_away_closes_the_key(test_client, org, invite_user_to_org):
    person, key = _app_user_with_key(test_client, org, invite_user_to_org)
    assert test_client.get("/api/reports", headers=key).status_code == 200

    roles = test_client.get(f"/api/organizations/{org['id']}/roles", headers=_h(org["token"], org["id"])).json()
    role = next(r for r in roles if r["name"] == "app_user")
    r = test_client.put(f"/api/organizations/{org['id']}/roles/{role['id']}",
                        json={"permissions": [p for p in role["permissions"] if p != "access_api"]},
                        headers=_h(org["token"], org["id"]))
    assert r.status_code == 200, r.text

    refused = test_client.get("/api/reports", headers=key)
    assert refused.status_code == 403 and refused.json()["error_code"] == REFUSED


@pytest.mark.e2e
def test_an_app_user_manages_their_keys_where_they_have_access(test_client, org, invite_user_to_org):
    """`access_api` here, the workspace in another organization: all their
    keys are listed, and each can be revoked."""
    person = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    other = test_client.post("/api/organizations", json={"name": "Elsewhere"}, headers=_h(person["token"]))
    assert other.status_code == 200, other.text
    other_id = other.json()["id"]
    elsewhere = test_client.post("/api/api_keys", json={"name": "elsewhere"}, headers=_h(person["token"], other_id))
    assert elsewhere.status_code == 200, elsewhere.text
    _set_role(test_client, org, person, "app_user")
    _grant_app_users(test_client, org, "access_api")
    here_key = test_client.post("/api/api_keys", json={"name": "here"}, headers=_h(person["token"], org["id"]))
    assert here_key.status_code == 200, here_key.text
    # In "Elsewhere" they hold the workspace (they made it): every key listed.
    assert {k["name"] for k in test_client.get("/api/api_keys", headers=_h(person["token"])).json()} == {
        "here", "elsewhere"}
    # What is listed can be revoked.
    for key in (elsewhere, here_key):
        assert test_client.delete(f"/api/api_keys/{key.json()['id']}",
                                  headers=_h(person["token"], org["id"])).status_code == 200


@pytest.mark.e2e
def test_keys_of_an_organization_without_access_are_not_listed(test_client, org, invite_user_to_org):
    """An app user's key made while they were a member, in an organization
    where they have no `access_api`, is not listed by `access_api` elsewhere."""
    second = test_client.post("/api/organizations", json={"name": "Second"}, headers=_h(org["token"]))
    assert second.status_code == 200, second.text
    second_org = {"token": org["token"], "id": second.json()["id"]}
    person = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    added = test_client.post(f"/api/organizations/{second_org['id']}/members",
                             json={"organization_id": second_org["id"], "email": person["email"], "role": "member"},
                             headers=_h(org["token"], second_org["id"]))
    assert added.status_code == 200, added.text
    in_second = {"membership_id": added.json()["id"]}
    old = test_client.post("/api/api_keys", json={"name": "old"}, headers=_h(person["token"], second_org["id"]))
    assert old.status_code == 200, old.text
    _withhold_from_app_users(test_client, second_org, "access_api")
    _set_role(test_client, second_org, in_second, "app_user")
    _set_role(test_client, org, person, "app_user")
    _grant_app_users(test_client, org, "access_api")
    test_client.post("/api/api_keys", json={"name": "here"}, headers=_h(person["token"], org["id"]))

    listed = test_client.get("/api/api_keys", headers=_h(person["token"], org["id"]))
    assert listed.status_code == 200
    assert [k["name"] for k in listed.json()] == ["here"]
    # Nor revoked, with a session or with their key of this organization.
    refused = test_client.delete(f"/api/api_keys/{old.json()['id']}", headers=_h(person["token"], org["id"]))
    assert refused.status_code == 404


def _mcp_tool(client, headers, name, arguments):
    r = client.post("/api/mcp", headers={**headers, "Accept": "application/json, text/event-stream"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                          "params": {"name": name, "arguments": arguments}})
    assert r.status_code == 200, r.text
    body = r.text
    if body.lstrip().startswith("{"):
        return json.loads(body)
    return [json.loads(line[5:]) for line in body.splitlines() if line.startswith("data:") and line[5:].strip()][-1]


@pytest.mark.e2e
def test_mcp_with_a_session_and_a_key_uses_the_key(test_client, org, invite_user_to_org):
    """A client that sends the login session AND the key (a browser-based MCP
    client): the session is refused, the key is used, with all its permissions."""
    person, key = _app_user_with_key(test_client, org, invite_user_to_org)
    headers = {"Authorization": f"Bearer {person['token']}", "X-API-Key": key["Authorization"][len("Bearer "):]}

    result = _mcp_tool(test_client, headers, "create_report", {"title": "From an MCP client"})
    assert "error" not in result, result
    assert not result["result"].get("isError"), result


_OAUTH_REDIRECT = "http://localhost:4173/callback"


def _oauth_token(client, *, login_token, oauth_client, scope):
    """Authorization code + PKCE, as test_oauth_app.py does."""
    import base64
    import hashlib
    import secrets
    from urllib.parse import parse_qs, urlparse

    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    authorize = client.post("/api/oauth/authorize", headers={"Authorization": f"Bearer {login_token}"}, json={
        "client_id": oauth_client["client_id"], "redirect_uri": _OAUTH_REDIRECT, "state": "s", "scope": scope,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    assert authorize.status_code == 200, authorize.text
    code = parse_qs(urlparse(authorize.json()["redirect_url"]).query)["code"][0]
    token = client.post("/api/oauth/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": _OAUTH_REDIRECT,
        "client_id": oauth_client["client_id"], "code_verifier": verifier})
    assert token.status_code == 200, token.text
    return token.json()["access_token"]


@pytest.mark.e2e
def test_an_application_the_app_user_signs_in_to_with_bow_queries_for_them(test_client, org, invite_user_to_org,
                                                                            create_oauth_client):
    """The organization's own application, with "Sign in with BOW": the app
    user approves it and it calls the API for them, as it did while they were
    a member. Without `access_api` it is refused; their browser session is
    refused either way. MCP takes an OAuth token too."""
    person = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    _set_role(test_client, org, person, "app_user")
    app_client = create_oauth_client(user_token=org["token"], org_id=org["id"], redirect_uris=[_OAUTH_REDIRECT],
                                     scopes="app", trusted=True)
    mcp_client = create_oauth_client(user_token=org["token"], org_id=org["id"], redirect_uris=[_OAUTH_REDIRECT],
                                     scopes="mcp", trusted=True)

    app_token = _oauth_token(test_client, login_token=person["token"], oauth_client=app_client, scope="app")
    assert test_client.get("/api/reports", headers=_h(app_token, org["id"])).status_code == 200
    created = test_client.post("/api/reports", headers=_h(app_token, org["id"]), json={"title": "from the app"})
    assert created.status_code == 200, created.text
    session = test_client.get("/api/reports", headers=_h(person["token"], org["id"]))
    assert session.status_code == 403 and session.json()["error_code"] == REFUSED

    mcp_token = _oauth_token(test_client, login_token=person["token"], oauth_client=mcp_client, scope="mcp")
    listed = test_client.post("/api/mcp", headers={"Authorization": f"Bearer {mcp_token}"},
                              json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert listed.status_code == 200, listed.text

    _withhold_from_app_users(test_client, org, "access_api")
    refused = test_client.get("/api/reports", headers=_h(app_token, org["id"]))
    assert refused.status_code == 403 and refused.json()["error_code"] == REFUSED


def _run_upgrade_migration():
    """Run appuserapi01's upgrade on this test's database, as an upgrade of an
    installation that already has app users would (it is idempotent)."""
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import create_engine

    from tests.fixtures.dashboard_corpus.alembic_at import script_directory
    from tests.fixtures.dashboard_corpus.rows import sync_test_url

    engine = create_engine(sync_test_url())
    try:
        with engine.begin() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                script_directory().get_revision("appuserapi01").module.upgrade()
    finally:
        engine.dispose()


@pytest.mark.e2e
def test_the_upgrade_revokes_app_users_old_keys_and_keeps_members(test_client, org, invite_user_to_org):
    """A key made while its owner was a member, refused since the demotion,
    must not come back to life with `access_api`: the upgrade revokes it. A
    member's key is untouched, and the app user makes a new one that works."""
    demoted = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    member = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    keys = {}
    for name, person in (("demoted", demoted), ("member", member)):
        made = test_client.post("/api/api_keys", json={"name": name}, headers=_h(person["token"], org["id"]))
        assert made.status_code == 200, made.text
        keys[name] = {"Authorization": f"Bearer {made.json()['key']}", "X-Organization-Id": org["id"]}
    _set_role(test_client, org, demoted, "app_user")

    _run_upgrade_migration()

    assert test_client.get("/api/reports", headers=keys["demoted"]).status_code == 401
    assert test_client.get("/api/reports", headers=keys["member"]).status_code == 200
    fresh = test_client.post("/api/api_keys", json={"name": "new"}, headers=_h(demoted["token"], org["id"]))
    assert fresh.status_code == 200, fresh.text
    new_key = {"Authorization": f"Bearer {fresh.json()['key']}", "X-Organization-Id": org["id"]}
    assert test_client.get("/api/reports", headers=new_key).status_code == 200


@pytest.mark.e2e
def test_the_upgrade_turns_it_on_in_an_edited_app_user_role_too(test_client, org, invite_user_to_org):
    """An organization that edited its app_user role before this version holds
    a copy without `access_api` (the permission did not exist yet). The
    upgrade adds it there too and keeps the rest of the admin's edit."""
    _grant_app_users(test_client, org, "view_members")
    _withhold_from_app_users(test_client, org, "access_api")  # the copy as it was before the upgrade
    person = invite_user_to_org(org_id=org["id"], admin_token=org["token"])
    _set_role(test_client, org, person, "app_user")
    session = _h(person["token"], org["id"])
    assert test_client.post("/api/api_keys", json={"name": "k"}, headers=session).status_code == 403

    _run_upgrade_migration()

    roles = test_client.get(f"/api/organizations/{org['id']}/roles", headers=_h(org["token"], org["id"])).json()
    edited = next(r for r in roles if r["name"] == "app_user")
    assert "access_api" in edited["permissions"] and "view_members" in edited["permissions"]
    made = test_client.post("/api/api_keys", json={"name": "my app"}, headers=session)
    assert made.status_code == 200, made.text
    key = {"Authorization": f"Bearer {made.json()['key']}", "X-Organization-Id": org["id"]}
    assert test_client.get("/api/reports", headers=key).status_code == 200
    assert test_client.get("/api/reports", headers=session).status_code == 403
