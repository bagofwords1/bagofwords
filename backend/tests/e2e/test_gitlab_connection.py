"""GitLab connector through the API: an instance-level connection that each
user signs in to with GitLab (OAuth application), exposing native tools.

The contract:
- an OAuth-application GitLab connection is a per-user sign-in connector
  whatever the form sent: auth_policy user_required, "oauth" allowed;
- its tools exist right after creation, without anyone signing in: reads on,
  writes (external effect) off and approval-gated;
- the authorize URL points at the connection's own GitLab instance and asks
  for read scopes only, plus "api" once a write tool is switched on;
- the callback stores the user's token; members can sign in but cannot
  change the connection or its tools.

No GitLab is contacted: creation does not need the network, and the token
exchange is the mocked OAuth provider.
"""
import urllib.parse
import uuid

import pytest

from tests.mocks.mock_oauth_provider import patch_oauth_for_tests

pytestmark = pytest.mark.e2e

INSTANCE = "https://gitlab.corp.test/gitlab"


def _h(token, org):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org)}


def _create(test_client, token, org, **overrides):
    payload = {
        "name": f"GitLab {uuid.uuid4().hex[:6]}",
        "type": "gitlab",
        "config": {"instance_url": INSTANCE + "/api/v4/", "groups": "analytics"},
        "credentials": {"client_id": "gl-app-id", "client_secret": "gl-app-secret"},
        # The form may send its default; an OAuth app must still end up per-user.
        "auth_policy": "system_only",
    }
    payload.update(overrides)
    r = test_client.post("/api/connections", json=payload, headers=_h(token, org))
    assert r.status_code == 200, r.text
    return r.json()


def _query(url):
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)


@pytest.fixture
def admin(test_client, create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    return {"token": token, "org": me["organizations"][0]["id"], "id": me["id"]}


@pytest.fixture
def member(test_client, admin, create_user, login_user, whoami):
    email = f"gitlab-member-{uuid.uuid4().hex[:8]}@example.com"
    r = test_client.post(f"/api/organizations/{admin['org']}/members",
                         json={"organization_id": admin["org"], "email": email, "role": "member"},
                         headers=_h(admin["token"], admin["org"]))
    assert r.status_code == 200, r.text
    user = create_user(email=email)
    token = login_user(user["email"], user["password"])
    return {"token": token, "org": admin["org"], "id": whoami(token)["id"]}


def test_oauth_app_connection_is_a_per_user_sign_in_connector(test_client, admin):
    conn = _create(test_client, admin["token"], admin["org"])
    assert conn["auth_policy"] == "user_required"
    assert "oauth" in (conn.get("allowed_user_auth_modes") or [])
    # The instance URL is stored normalized: relative URL root kept, /api/v4 gone.
    r = test_client.get(f"/api/connections/{conn['id']}", headers=_h(admin["token"], admin["org"]))
    assert r.status_code == 200
    assert r.json()["config"]["instance_url"] == INSTANCE
    # The app secret is never returned.
    assert "gl-app-secret" not in r.text


def test_tools_exist_before_anyone_signs_in_reads_on_writes_off(test_client, admin):
    conn = _create(test_client, admin["token"], admin["org"])
    r = test_client.get(f"/api/connections/{conn['id']}/tools", headers=_h(admin["token"], admin["org"]))
    assert r.status_code == 200, r.text
    tools = {t["name"]: t for t in r.json()}
    for name in ("list_projects", "read_file", "search", "get_merge_request_diff", "get_job_log"):
        assert tools[name]["is_enabled"] is True, name
    for name in ("comment_on_merge_request", "add_merge_request_line_comment", "approve_merge_request",
                 "create_merge_request", "create_issue"):
        assert tools[name]["is_enabled"] is False, name
        assert tools[name]["policy"] == "ask", name


def test_authorize_targets_the_instance_with_read_scopes(test_client, admin):
    conn = _create(test_client, admin["token"], admin["org"])
    r = test_client.get(f"/api/connections/{conn['id']}/oauth/authorize", headers=_h(admin["token"], admin["org"]))
    assert r.status_code == 200, r.text
    url = r.json()["authorization_url"]
    assert url.startswith(INSTANCE + "/oauth/authorize?")
    q = _query(url)
    assert q["client_id"] == ["gl-app-id"]
    assert set(q["scope"][0].split()) == {"read_api", "read_user"}
    assert q.get("code_challenge") and q.get("state")


def test_switching_on_a_write_tool_asks_for_the_api_scope(test_client, admin):
    conn = _create(test_client, admin["token"], admin["org"])
    h = _h(admin["token"], admin["org"])
    tools = {t["name"]: t for t in test_client.get(f"/api/connections/{conn['id']}/tools", headers=h).json()}
    r = test_client.put(f"/api/connections/{conn['id']}/tools/{tools['comment_on_merge_request']['id']}",
                        json={"is_enabled": True}, headers=h)
    assert r.status_code == 200, r.text
    url = test_client.get(f"/api/connections/{conn['id']}/oauth/authorize", headers=h).json()["authorization_url"]
    assert "api" in _query(url)["scope"][0].split()


def test_sign_in_stores_the_users_token(test_client, admin):
    conn = _create(test_client, admin["token"], admin["org"])
    h = _h(admin["token"], admin["org"])
    # Authorize with the real GitLab parameters; only the token exchange
    # (a call to GitLab) is mocked.
    auth = test_client.get(f"/api/connections/{conn['id']}/oauth/authorize", headers=h)
    assert auth.status_code == 200, auth.text
    state = _query(auth.json()["authorization_url"])["state"][0]
    with patch_oauth_for_tests() as mock:
        cb = test_client.get(f"/api/connections/oauth/callback?code=gl_code&state={state}",
                             headers=h, follow_redirects=False)
    assert cb.status_code in (302, 307)
    assert "oauth=success" in cb.headers.get("location", ""), cb.headers.get("location")
    assert mock.exchange_log[0]["code"] == "gl_code"

    import asyncio
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.user_connection_credentials import UserConnectionCredentials

    async def stored():
        async with async_session_maker() as db:
            return (await db.execute(select(UserConnectionCredentials).where(
                UserConnectionCredentials.connection_id == conn["id"],
                UserConnectionCredentials.user_id == admin["id"],
                UserConnectionCredentials.is_active == True,  # noqa: E712
            ))).scalars().first()

    row = asyncio.run(stored())
    assert row is not None and row.auth_mode == "oauth"
    assert row.decrypt_credentials().get("access_token")


def test_member_cannot_change_the_connection_or_its_tools(test_client, admin, member):
    conn = _create(test_client, admin["token"], admin["org"])
    mh = _h(member["token"], member["org"])
    r = test_client.post("/api/connections", json={
        "name": "member gitlab", "type": "gitlab", "config": {"instance_url": INSTANCE},
        "credentials": {"client_id": "x", "client_secret": "y"}}, headers=mh)
    assert r.status_code == 403, r.text
    r = test_client.put(f"/api/connections/{conn['id']}", json={"config": {"instance_url": "https://evil.test"}},
                        headers=mh)
    assert r.status_code in (403, 404), r.text
    r = test_client.post(f"/api/connections/{conn['id']}/refresh-tools", headers=mh)
    assert r.status_code in (403, 404), r.text
    admin_tools = test_client.get(f"/api/connections/{conn['id']}/tools",
                                  headers=_h(admin["token"], admin["org"])).json()
    tool = next(t for t in admin_tools if t["name"] == "approve_merge_request")
    r = test_client.put(f"/api/connections/{conn['id']}/tools/{tool['id']}", json={"is_enabled": True}, headers=mh)
    assert r.status_code in (403, 404), r.text


def test_unsafe_instance_url_is_refused(test_client, admin):
    r = test_client.post("/api/connections", json={
        "name": "bad", "type": "gitlab", "config": {"instance_url": "https://u:p@gitlab.corp.test"},
        "credentials": {"client_id": "x", "client_secret": "y"}}, headers=_h(admin["token"], admin["org"]))
    assert r.status_code in (400, 422), r.text
    assert "u:p" not in r.text


def test_concurrent_refreshes_do_not_spend_a_rotated_refresh_token(test_client, admin, monkeypatch):
    """GitLab revokes a refresh token when it is used. Two runs of the same user
    refreshing at once must refresh once; the second reuses the new tokens
    instead of sending the revoked one (which would sign the user out)."""
    import asyncio
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.models.user_connection_credentials import UserConnectionCredentials
    from app.services import connection_oauth_service as svc

    conn = _create(test_client, admin["token"], admin["org"])
    valid = {"r-0"}
    sent = []

    async def rotating_refresh(params, refresh_token):
        sent.append(refresh_token)
        await asyncio.sleep(0.05)  # both callers are inside the refresh window
        if refresh_token not in valid:
            raise ValueError("invalid_grant: refresh token revoked")
        valid.discard(refresh_token)
        n = len(sent)
        valid.add(f"r-{n}")
        return {"access_token": f"a-{n}", "refresh_token": f"r-{n}", "token_type": "Bearer",
                "expires_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()}

    monkeypatch.setattr(svc, "refresh_access_token", rotating_refresh)

    async def scenario():
        async with async_session_maker() as db:
            row = UserConnectionCredentials(
                connection_id=conn["id"], user_id=admin["id"], organization_id=admin["org"],
                auth_mode="oauth", is_active=True, is_primary=True,
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
            row.encrypt_credentials({"access_token": "a-0", "refresh_token": "r-0", "token_type": "Bearer",
                                     "expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()})
            db.add(row)
            await db.commit()
            row_id = row.id

        async def one():
            async with async_session_maker() as db:
                c = (await db.execute(select(Connection).where(Connection.id == conn["id"]))).scalars().first()
                r = (await db.execute(select(UserConnectionCredentials).where(
                    UserConnectionCredentials.id == row_id))).scalars().first()
                return await svc.maybe_refresh_oauth_credentials(db, c, r)

        return await asyncio.gather(one(), one())

    first, second = asyncio.run(scenario())
    assert sent == ["r-0"], f"refresh token sent more than once: {sent}"
    assert first["access_token"] == second["access_token"] == "a-1"
