"""Real connection API/DB flow; only the Exchange HTTP server is simulated."""
import uuid

import pytest

from tests.fixtures.fake_exchange import READ_OPERATIONS
from tests.unit.test_exchange_onprem_client import SUPPORT, URL, exchange  # noqa: F401  (fixture)

CONFIG = {"ews_url": URL, "shared_mailboxes": SUPPORT}


def _headers(token, org):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org)}


def _member(test_client, create_user, login_user, admin_headers, org):
    email = f"mail-member-{uuid.uuid4().hex[:8]}@example.com"
    invited = test_client.post(f"/api/organizations/{org}/members",
                               json={"organization_id": org, "email": email, "role": "member"}, headers=admin_headers)
    assert invited.status_code == 200, invited.json()
    member = create_user(email=email)
    return _headers(login_user(member["email"], member["password"]), org)


@pytest.mark.e2e
def test_connection_lifecycle_keeps_secrets_and_the_member_boundary(
    exchange, test_client, create_user, login_user, whoami,
    create_connection, get_connection, test_connection_connectivity,
):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    secret = "unique-windows-secret-never-returned"
    conn = create_connection(name="Exchange QA", type="exchange_onprem", config=CONFIG,
                             credentials={"username": "CORP\\reader", "password": secret},
                             user_token=token, org_id=org)
    assert conn["type"] == "exchange_onprem"
    assert secret not in str(get_connection(connection_id=conn["id"], user_token=token, org_id=org))

    probe = test_connection_connectivity(connection_id=conn["id"], user_token=token, org_id=org)
    assert probe["success"] is True
    assert secret not in str(probe)

    member_headers = _member(test_client, create_user, login_user, _headers(token, org), org)
    changed = test_client.put(f"/api/connections/{conn['id']}", json={"name": "Unauthorized change"},
                              headers=member_headers)
    assert changed.status_code == 403 and secret not in changed.text


@pytest.mark.e2e
def test_bad_input_is_refused_before_or_at_the_server(exchange, test_client, create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    headers = _headers(token, whoami(token)["organizations"][0]["id"])
    good_credentials = {"username": "CORP\\reader", "password": "test-only"}

    def create(config, credentials):
        return test_client.post("/api/connections", headers=headers, json={
            "name": f"Exchange {uuid.uuid4().hex[:6]}", "type": "exchange_onprem",
            "config": config, "credentials": credentials, "auth_policy": "system_only"})

    assert create(CONFIG, {}).status_code in (400, 422)
    for bad in ({"ews_url": "http://mail.example.com"},                          # plain HTTP
                {"ews_url": URL, "shared_mailboxes": "not-an-address"},
                {"ews_url": URL, "include_own_mailbox": False}):                 # no mailbox at all
        before = exchange.state["posts"]
        response = create(bad, good_credentials)
        assert response.status_code in (400, 422), (bad, response.text)
        assert exchange.state["posts"] == before, "an invalid config must not reach the server"

    exchange.state["status"] = 401
    rejected = test_client.post("/api/connections/test-params", headers=headers, json={
        "name": "Bad credentials", "type": "exchange_onprem", "config": CONFIG,
        "credentials": {"username": "CORP\\wrong", "password": "incorrect-password"}})
    assert rejected.status_code == 200 and rejected.json()["success"] is False, rejected.json()
    assert "incorrect-password" not in rejected.text


@pytest.mark.e2e
def test_mailbox_is_browsed_live_as_messages(exchange, test_client, create_user, login_user, whoami, create_data_source):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    headers = _headers(token, org)
    ds = create_data_source(name="Team mail", type="exchange_onprem", config=CONFIG,
                            credentials={"username": "CORP\\reader", "password": "system-secret"},
                            user_token=token, org_id=org)
    connections = test_client.get(f"/api/data_sources/{ds['id']}/connections", headers=headers).json()
    listing = test_client.get(f"/api/data_sources/{ds['id']}/connections/{connections[0]['id']}/files", headers=headers)
    assert listing.status_code == 200, listing.text
    body = listing.json()
    listed = {f["name"] for f in body["files"]}
    assert {m.subject for m in exchange.own.by_role("inbox").messages} <= listed
    assert "Apollo launch checklist" in listed, "mail filed into a subfolder is part of the mailbox"
    assert not listed & {m.subject for m in exchange.own.by_role("deleteditems").messages}
    # Worded as mail and marked live: nothing was indexed or stored.
    assert body.get("live") is True and (body.get("catalog_nouns") or [None, None])[1] == "messages"
    assert "system-secret" not in listing.text
    tables = test_client.get(f"/api/connections/{connections[0]['id']}/tables", headers=headers)
    assert tables.status_code == 200 and not (tables.json() or []), "a mailbox must not create catalog rows"


@pytest.mark.e2e
@pytest.mark.parametrize("role", ["admin", "member"])
@pytest.mark.parametrize("legacy_credentials", [False, True])
def test_personal_exchange_requires_own_login(
    role, legacy_credentials,
    exchange, test_client, create_user, login_user, whoami, create_data_source,
):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    headers = _headers(token, org)
    ds = create_data_source(name="Personal mail", type="exchange_onprem", config=CONFIG,
                            credentials={"username": "CORP\\service", "password": "system-secret"} if legacy_credentials else {},
                            auth_policy="user_required", user_token=token, org_id=org)
    assert test_client.put(f"/api/data_sources/{ds['id']}", json={"is_public": True}, headers=headers).status_code == 200
    viewer = headers if role == "admin" else _member(test_client, create_user, login_user, headers, org)
    connection_id = test_client.get(f"/api/data_sources/{ds['id']}/connections", headers=headers).json()[0]["id"]
    files = f"/api/data_sources/{ds['id']}/connections/{connection_id}/files"
    mine = f"/api/connections/{connection_id}/my-credentials"

    def check_identity(expected):
        active = test_client.get("/api/data_sources/active", params={"include_unconnected": "true"}, headers=viewer)
        source = next(item for item in active.json() if item["id"] == ds["id"])
        status = source["connections"][0]["user_status"]
        assert status["effective_auth"] == expected
        assert status["has_user_credentials"] == (expected == "user")
        assert not status.get("can_switch_identity")

    check_identity("none")
    if role == "admin":
        details = test_client.get(f"/api/connections/{connection_id}", headers=headers)
        assert details.json()["management_auth"] == "user"

    # Before signing in the member reads nothing — and nothing is sent as the service account.
    exchange.state["identities"].clear()
    blocked = test_client.get(files, headers=viewer)
    assert blocked.status_code == 403 or blocked.json().get("connect_required") is True, blocked.json()
    assert not exchange.state["identities"]

    assert test_client.post(mine, json={"auth_mode": "kerberos", "credentials": {}}, headers=viewer).status_code == 400
    assert test_client.post(mine, json={"auth_mode": "ntlm", "credentials": {}}, headers=viewer).status_code == 422
    saved = test_client.post(mine, headers=viewer, json={
        "auth_mode": "ntlm", "credentials": {"username": "CORP\\member", "password": "member-secret"}})
    assert saved.status_code == 200 and "member-secret" not in saved.text, saved.text

    exchange.state["identities"].clear()
    listed = test_client.get(files, headers=viewer)
    assert listed.status_code == 200 and listed.json()["files"], listed.json()
    assert set(exchange.state["identities"]) == {"CORP\\member"}

    check_identity("user")
    if role == "admin":
        exchange.state["identities"].clear()
        probe = test_client.post(f"/api/connections/{connection_id}/test", headers=headers, json={})
        assert probe.status_code == 200 and probe.json()["success"]
        assert set(exchange.state["identities"]) == {"CORP\\member"}

    replacement = test_client.post(mine, headers=viewer, json={
        "auth_mode": "ntlm", "credentials": {"username": "CORP\\other", "password": "other-secret"}})
    assert replacement.status_code == 200
    exchange.state["identities"].clear()
    assert test_client.get(files, headers=viewer).status_code == 200
    assert set(exchange.state["identities"]) == {"CORP\\other"}

    assert test_client.delete(mine, headers=viewer).status_code == 200
    check_identity("none")
    exchange.state["identities"].clear()
    again = test_client.get(files, headers=viewer)
    assert again.status_code == 403 or again.json().get("connect_required") is True, again.json()
    assert not exchange.state["identities"]


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_agent_mail_tools_work_over_the_connection(exchange, monkeypatch):
    """The planner only reads tool observations: they must name the scope,
    carry every row, and let it open what it found."""
    from app.ai.tools.implementations import _file_tool_common
    from app.ai.tools.implementations.email_tools import ListEmailsTool, SearchEmailsTool
    from app.data_sources.clients.exchange_onprem_client import ExchangeOnpremClient

    client = ExchangeOnpremClient(ews_url=URL, username="CORP\\reader", password="pw", shared_mailboxes=SUPPORT)

    # Connection resolution needs a report; the subject here is the tool contract.
    async def resolve(runtime_ctx, connection_id, capability):
        assert capability in client.capabilities
        return client, None
    monkeypatch.setattr(_file_tool_common, "resolve_file_client", resolve)

    async def run(tool, **kw):
        events = [e async for e in tool.run_stream({"connection_id": "c1", **kw}, {})]
        return events[-1].payload

    folders = await run(ListEmailsTool(), list_folders=True)
    assert f"{SUPPORT}/Inbox/Escalations" in folders["observation"]["details"]
    assert "NOT reachable" not in folders["observation"]["summary"]

    # A mailbox this identity cannot open is named, never silently skipped.
    exchange.denied.add(SUPPORT)
    full, client = client, ExchangeOnpremClient(ews_url=URL, username="CORP\\reader", password="pw",
                                                shared_mailboxes=SUPPORT)
    narrowed = await run(ListEmailsTool(), list_folders=True)
    assert "NOT reachable" in narrowed["observation"]["summary"] and SUPPORT in narrowed["observation"]["summary"]
    refused_mailbox = await run(ListEmailsTool(), folder_id=SUPPORT)
    assert refused_mailbox["output"]["success"] is False
    assert "cannot be opened with this account" in refused_mailbox["output"]["error"]
    exchange.denied.clear()
    client = full

    listed = await run(ListEmailsTool(), unread_only=True)
    assert listed["output"]["success"] and "Complete" in listed["observation"]["summary"]
    assert [f["name"] for f in listed["output"]["files"]] == ["Quarterly revenue report", "Apollo launch checklist"]
    # The observation says what was covered and that another mailbox exists.
    assert "every folder" in listed["observation"]["summary"] and SUPPORT in listed["observation"]["summary"]

    inbox = await run(ListEmailsTool(), unread_only=True, folder_id="Inbox")
    assert "in Inbox" in inbox["observation"]["summary"]
    assert [f["name"] for f in inbox["output"]["files"]] == ["Quarterly revenue report"]

    found = await run(SearchEmailsTool(), query="revenue", max_results=1)
    assert found["output"]["truncated"] and found["output"]["next_cursor"] in found["observation"]["summary"]
    rest = await run(SearchEmailsTool(), query="revenue", cursor=found["output"]["next_cursor"])
    names = [f["name"] for f in found["output"]["files"] + rest["output"]["files"]]
    assert sorted(names) == sorted(["Quarterly revenue report", "Customer cannot log in", "Revenue forecast 2025"])

    # A folder tree cut at the limit: the observation must not say "Complete".
    for i in range(510):
        exchange.own.add_folder(f"Folder {i:03d}")
    full, client = client, ExchangeOnpremClient(ews_url=URL, username="CORP\\reader", password="pw")
    cut = await run(ListEmailsTool())
    assert "NOT COMPLETE" in cut["observation"]["summary"]
    assert "Complete: these are all" not in cut["observation"]["summary"]
    searched = await run(SearchEmailsTool(), query="revenue")
    assert "NOT COMPLETE" in searched["observation"]["summary"]
    assert "Complete: these are all" not in searched["observation"]["summary"]
    tree = await run(ListEmailsTool(), list_folders=True)
    assert "NOT COMPLETE" in tree["observation"]["summary"]
    client = full

    missing = await run(ListEmailsTool(), folder_id="No Such Folder")
    assert missing["output"]["success"] is False and "Inbox/Projects/Apollo" in missing["output"]["error"]

    exchange.state["status"] = 401
    refused = await run(SearchEmailsTool(), query="anything else")
    assert refused["output"]["success"] is False
    assert "Do NOT retry" in refused["output"]["error"] and "pw" not in refused["output"]["error"].split()


@pytest.mark.e2e
def test_personal_mail_is_a_connector_and_a_team_inbox_is_an_agent(
    exchange, test_client, create_user, login_user, whoami, create_data_source,
):
    """Each person signing in reads their own mailbox: a connector, offered in
    the prompt box and never picked by Auto. A service account reading a team
    inbox is a source the org curates: an agent."""
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    headers = _headers(token, org)
    credentials = {"username": "CORP\\service", "password": "system-secret"}
    create_data_source(name="Personal mail", type="exchange_onprem", config=CONFIG, credentials=credentials,
                       auth_policy="user_required", user_token=token, org_id=org)
    create_data_source(name="Team inbox", type="exchange_onprem", config=CONFIG, credentials=credentials,
                       auth_policy="system_only", user_token=token, org_id=org)
    listed = test_client.get("/api/data_sources/active", params={"include_unconnected": "true"}, headers=headers)
    assert listed.status_code == 200, listed.text
    kinds = {row["name"]: row["kind"] for row in listed.json()}
    assert kinds == {"Personal mail": "connector", "Team inbox": "agent"}


@pytest.mark.e2e
def test_calendar_tools_are_listed_off_and_read_only(exchange, test_client, create_user, login_user, whoami,
                                                     create_connection):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    headers = _headers(token, org)
    conn = create_connection(name="Exchange calendar", type="exchange_onprem", config=CONFIG,
                             credentials={"username": "CORP\\reader", "password": "test-only"},
                             user_token=token, org_id=org)
    tools = test_client.get(f"/api/connections/{conn['id']}/tools", headers=headers)
    assert tools.status_code == 200, tools.text
    native = {t["name"]: t for t in tools.json() if t["source"] == "native"}
    assert {n: t["effect"] for n, t in native.items()} == {
        "list_calendar_events": "read", "read_calendar_event": "read", "find_meeting_times": "read"}
    assert all(t["is_enabled"] is False for t in native.values()), "calendar access is opt-in"

    member = _member(test_client, create_user, login_user, headers, org)
    tool = native["list_calendar_events"]
    refused = test_client.put(f"/api/connections/{conn['id']}/tools/{tool['id']}", headers=member,
                              json={"is_enabled": True})
    assert refused.status_code in (403, 404), refused.text
    enabled = test_client.put(f"/api/connections/{conn['id']}/tools/{tool['id']}", headers=headers,
                              json={"is_enabled": True})
    assert enabled.status_code == 200, enabled.text
    again = {t["name"]: t for t in test_client.get(f"/api/connections/{conn['id']}/tools", headers=headers).json()}
    assert again["list_calendar_events"]["is_enabled"] is True
    assert again["find_meeting_times"]["is_enabled"] is False
    assert set(exchange.operations) <= READ_OPERATIONS


@pytest.mark.e2e
def test_per_user_connection_needs_no_shared_account(exchange, monkeypatch, test_client, create_user, login_user, whoami):
    """With per-user authentication the connect form sends no system
    credentials: the test checks the server asks for Windows sign-in, the
    connection saves, and each member then reads as themselves."""
    import requests

    class _Challenge:
        status_code = 401
        headers = {"WWW-Authenticate": "Negotiate, NTLM"}

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    probes = []

    def get(session, url, **kwargs):
        probes.append((url, session.auth))
        return _Challenge()
    monkeypatch.setattr(requests.Session, "get", get)

    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    headers = _headers(token, org)

    fields = test_client.get("/api/data_sources/exchange_onprem/fields?auth_policy=system_only", headers=headers)
    assert fields.status_code == 200 and fields.json()["user_auth_without_system_credentials"] is True

    tested = test_client.post("/api/connections/test-params", headers=headers, json={
        "name": "Personal mail", "type": "exchange_onprem", "config": CONFIG, "credentials": {}})
    body = tested.json()
    assert tested.status_code == 200 and body["connectivity"] is True and body["success"] is False, body
    assert probes == [(URL, None)]

    # The create flow of the agent wizard tests through /data_sources: no
    # credentials are sent there either.
    via_agent = test_client.post("/api/data_sources/test_connection", headers=headers, json={
        "name": "Personal mail", "type": "exchange_onprem", "config": {**CONFIG, "auth_type": "ntlm"}, "credentials": {}})
    assert via_agent.status_code == 200 and via_agent.json()["connectivity"] is True, via_agent.text

    # A shared connection still needs its account: without one nothing can sign in.
    shared = test_client.post("/api/connections", headers=headers, json={
        "name": "Shared mail", "type": "exchange_onprem", "config": CONFIG, "credentials": {}, "auth_policy": "system_only"})
    assert shared.status_code == 400, shared.text
    assert exchange.state["posts"] == 0, "nothing may be sent to EWS without an identity"

    created = test_client.post("/api/connections", headers=headers, json={
        "name": "Personal mail", "type": "exchange_onprem", "config": {**CONFIG, "auth_type": "ntlm"},
        "credentials": {}, "auth_policy": "user_required"})
    assert created.status_code == 200, created.text
    connection_id = created.json()["id"]

    saved_test = test_client.post(f"/api/connections/{connection_id}/test", headers=headers, json={})
    assert saved_test.status_code == 200, saved_test.text
    assert saved_test.json()["success"] is True and saved_test.json()["connectivity"] is True, saved_test.json()
    assert exchange.state["posts"] == 0

    mine = f"/api/connections/{connection_id}/my-credentials"
    saved = test_client.post(mine, headers=headers, json={
        "auth_mode": "ntlm", "credentials": {"username": "CORP\\dana", "password": "dana-secret"}})
    assert saved.status_code == 200, saved.text
