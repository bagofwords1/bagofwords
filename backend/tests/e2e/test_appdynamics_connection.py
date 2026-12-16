"""AppDynamics connections through the real API: EUM discovery and optional Analytics.

Runs against the synthetic Controller + Events Service simulator
(`tools/appdynamics/mock_synthetic.py`) over loopback HTTP — two servers on
two ports, because Analytics is a different origin from the Controller. The
simulator checks every request exactly and records anything it does not
know, so each test also asserts that nothing unexpected was sent.

What is held here is what the connect form relies on:

- a connection saved before Analytics existed keeps working and never talks
  to an Events Service;
- Analytics is all-or-nothing on shared credentials: incomplete settings are
  refused naming the field, a key is required, and a wrong key is refused
  while the Controller part is still reported as fine;
- an ordinary edit keeps every stored secret; rotating the Analytics key
  touches only that key; nothing ever returns a secret;
- a saved key follows its destination: change the Events Service URL and it
  must be entered again; turn Analytics off and it is removed;
- on a per-user connection every member uses their own key and nobody
  silently inherits someone else's.
"""
import asyncio
import importlib.util
import json
import sys
import uuid
from pathlib import Path

import pytest

_SIM = Path(__file__).parents[3] / "tools/appdynamics/mock_synthetic.py"
KEY = "synthetic-analytics-key"
PASSWORD = "synthetic-controller-pw"
OAUTH_SECRET = "synthetic-oauth-secret"


@pytest.fixture
def appd():
    if "appdynamics_mock_synthetic" not in sys.modules:
        spec = importlib.util.spec_from_file_location("appdynamics_mock_synthetic", _SIM)
        module = importlib.util.module_from_spec(spec)
        sys.modules["appdynamics_mock_synthetic"] = module
        spec.loader.exec_module(module)
    mock = sys.modules["appdynamics_mock_synthetic"]
    sim = mock.Sim()
    controller, events = mock.serve(sim)
    yield {
        "sim": sim, "mock": mock,
        "controller": f"http://127.0.0.1:{controller.server_address[1]}",
        "events": f"http://127.0.0.1:{events.server_address[1]}",
        # Same server, another origin: what "the Events Service URL changed" means.
        "events_alias": f"http://localhost:{events.server_address[1]}",
    }
    controller.shutdown()
    events.shutdown()
    assert sim.unexpected == [], f"requests outside the fixture: {sim.unexpected}"


def _admin(create_user, login_user, whoami):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    return token, org, {"Authorization": f"Bearer {token}", "X-Organization-Id": org}


def _controller_only(appd, **extra):
    return {"controller_url": appd["controller"], "account_name": "greenhouse", "verify_ssl": True, **extra}


def _with_analytics(appd, **extra):
    return _controller_only(appd, **{"analytics_enabled": True, "events_service_url": appd["events"],
                                     "analytics_account_name": "greenhouse-global_a1b2", **extra})


def _userpass(**extra):
    return {"username": "reader", "password": PASSWORD, **extra}


def _table_names(wait_for_connection_indexing, get_connection_tables, conn_id, token, org):
    run = wait_for_connection_indexing(connection_id=conn_id, user_token=token, org_id=org)
    assert run is None or run["status"] == "completed", run
    return {t["name"] for t in get_connection_tables(connection_id=conn_id, user_token=token, org_id=org)}


def _analytics_status(result):
    return result["details"]["capabilities"]["analytics"]["status"]


def _keys_sent(sim):
    return [headers.get("x-events-api-key") for _, _, headers, _ in sim.events_log]


def _stored_status(data_source_id, user_id):
    """The connection test run by the client an agent builds for this member —
    the same credential resolution a query of theirs goes through."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.user import User
    from app.services.data_source_service import DataSourceService

    async def go():
        async with async_session_maker() as db:
            ds = (await db.execute(
                select(DataSource).options(selectinload(DataSource.connections))
                .where(DataSource.id == data_source_id)
            )).scalar_one()
            clients = await DataSourceService().construct_clients(db, ds, await db.get(User, user_id))
            (client,) = set(clients.values())
            return await client.atest_connection()

    return asyncio.run(go())


def _leaks(payload, *secrets):
    text = json.dumps(payload)
    return [s for s in secrets if s in text]


@pytest.mark.parametrize("auth_type,credentials", [
    ("userpass", {"username": "reader", "password": PASSWORD}),
    ("api_client", {"client_name": "bow_api", "client_secret": OAUTH_SECRET}),
])
def test_controller_only_connection_discovers_eum_and_never_calls_events(
    appd, create_user, login_user, whoami, create_connection, get_connection,
    test_connection_connectivity, wait_for_connection_indexing, get_connection_tables,
    auth_type, credentials,
):
    token, org, _ = _admin(create_user, login_user, whoami)
    # Exactly the config an existing connection has: no Analytics or discovery keys.
    conn = create_connection(name=f"AppD {auth_type}", type="appdynamics",
                             config={**_controller_only(appd), "auth_type": auth_type},
                             credentials=credentials, user_token=token, org_id=org)

    result = test_connection_connectivity(connection_id=conn["id"], user_token=token, org_id=org)
    assert result["success"] is True, result
    caps = result["details"]["capabilities"]
    assert caps["controller"]["status"] == "ok"
    assert (caps["browser_applications"]["count"], caps["mobile_containers"]["count"],
            caps["mobile_children"]["count"]) == (2, 2, 3)
    assert caps["analytics"]["status"] == "disabled"

    names = _table_names(wait_for_connection_indexing, get_connection_tables, conn["id"], token, org)
    assert {"applications", "eum_applications", "metric_data"} <= names
    assert not ({"browser_records", "mobile_snapshots"} & names)

    sim = appd["sim"]
    assert sim.events_log == [], "a connection without Analytics must not reach the Events Service"
    restui = [entry for entry in sim.controller_log if "/restui/" in entry[1]]
    assert restui and {entry[3] for entry in restui} == {"basic" if auth_type == "userpass" else "bearer"}
    assert not _leaks(get_connection(connection_id=conn["id"], user_token=token, org_id=org),
                      PASSWORD, OAUTH_SECRET)


def test_partial_eum_discovery_is_reported_and_does_not_fail_the_connection(
    appd, create_user, login_user, whoami, create_connection, test_connection_connectivity,
):
    token, org, _ = _admin(create_user, login_user, whoami)
    appd["sim"].mobile_children = "denied"
    conn = create_connection(name="AppD partial", type="appdynamics", config=_controller_only(appd),
                             credentials=_userpass(), user_token=token, org_id=org)
    result = test_connection_connectivity(connection_id=conn["id"], user_token=token, org_id=org)
    assert result["success"] is True, result
    caps = result["details"]["capabilities"]
    assert caps["browser_applications"]["status"] == "ok"
    assert caps["mobile_children"]["status"] == "denied"
    assert "denied" in result["message"]


@pytest.mark.parametrize("config_change,credentials,field", [
    ({"events_service_url": ""}, {"analytics_api_key": KEY}, "Events Service URL"),
    ({"events_service_url": "ftp://events.invalid"}, {"analytics_api_key": KEY}, "Events Service URL"),
    ({"analytics_account_name": ""}, {"analytics_api_key": KEY}, "Global Account Name"),
    ({}, {}, "Analytics API Key"),
])
def test_incomplete_analytics_is_refused_naming_the_field(
    appd, test_client, create_user, login_user, whoami, config_change, credentials, field,
):
    _, _, headers = _admin(create_user, login_user, whoami)
    payload = {"name": "AppD incomplete", "type": "appdynamics",
               "config": {**_with_analytics(appd), **config_change},
               "credentials": _userpass(**credentials), "auth_policy": "system_only"}

    probe = test_client.post("/api/data_sources/test_connection", json=payload, headers=headers)
    if probe.status_code == 200:
        assert probe.json()["success"] is False and field in probe.json()["message"], probe.json()
    else:
        assert probe.status_code == 400 and field in json.dumps(probe.json()), probe.json()

    created = test_client.post("/api/connections", json=payload, headers=headers)
    assert created.status_code == 400, created.json()
    assert field in json.dumps(created.json())
    assert appd["sim"].events_log == []


def test_wrong_analytics_key_is_refused_while_the_controller_is_reported_fine(
    appd, test_client, create_user, login_user, whoami,
):
    _, _, headers = _admin(create_user, login_user, whoami)
    payload = {"name": "AppD bad key", "type": "appdynamics", "config": _with_analytics(appd),
               "credentials": _userpass(analytics_api_key="not-the-key"), "auth_policy": "system_only"}
    probe = test_client.post("/api/data_sources/test_connection", json=payload, headers=headers).json()
    assert probe["success"] is False
    assert probe.get("connectivity") is True, "the Controller part passed and must say so"
    assert "authentication" in probe["message"].lower()
    assert not _leaks(probe, "not-the-key", PASSWORD)
    assert test_client.post("/api/connections", json=payload, headers=headers).status_code == 400


def test_analytics_lifecycle_save_reopen_rotate_move_disable_reconnect(
    appd, test_client, create_user, login_user, whoami, create_connection, get_connection,
    test_connection_connectivity, wait_for_connection_indexing, get_connection_tables,
):
    sim = appd["sim"]
    token, org, headers = _admin(create_user, login_user, whoami)

    def put(payload):
        # An edit made while the previous edit is still being indexed joins
        # that run; let it finish so each step's catalog is its own.
        wait_for_connection_indexing(connection_id=conn["id"], user_token=token, org_id=org)
        return test_client.put(f"/api/connections/{conn['id']}", json=payload, headers=headers)

    def probe():
        sim.reset_logs()
        return test_connection_connectivity(connection_id=conn["id"], user_token=token, org_id=org)

    def tables():
        return _table_names(wait_for_connection_indexing, get_connection_tables, conn["id"], token, org)

    # create + test + save
    conn = create_connection(name="AppD analytics", type="appdynamics", config=_with_analytics(appd),
                             credentials=_userpass(analytics_api_key=KEY), user_token=token, org_id=org)
    result = probe()
    assert result["success"] is True and _analytics_status(result) == "ok", result
    assert set(_keys_sent(sim)) == {KEY}
    assert {"browser_records", "mobile_snapshots", "eum_applications"} <= tables()

    # reopen: settings come back, secrets never do
    reopened = get_connection(connection_id=conn["id"], user_token=token, org_id=org)
    assert reopened["config"]["analytics_enabled"] is True
    assert reopened["config"]["events_service_url"] == appd["events"]
    assert not _leaks(reopened, KEY, PASSWORD)

    # an ordinary edit (no credentials sent) keeps both secrets
    assert put({"name": "AppD analytics renamed", "config": _with_analytics(appd)}).status_code == 200
    assert probe()["success"] is True

    # rotate the Analytics key only
    rotated = "rotated-analytics-key"
    sim.analytics_keys = {rotated}
    stale = probe()
    # A health check, not a save: the Controller still answers, so the
    # connection is healthy and Analytics is reported as the part that is not.
    assert stale["success"] is True and _analytics_status(stale) == "authentication", stale
    assert put({"credentials": {"analytics_api_key": rotated}}).status_code == 200
    result = probe()
    assert result["success"] is True, result
    assert set(_keys_sent(sim)) == {rotated}
    assert {entry[3] for entry in sim.controller_log} == {"basic"}, "the Controller password survived the rotation"

    # the UI's mask is not a key
    assert put({"credentials": {"analytics_api_key": "••••••••"}}).status_code == 400
    assert probe()["success"] is True, "a refused edit leaves the working key in place"

    # move the Events Service: the saved key is not carried to a new address
    moved = _with_analytics(appd, events_service_url=appd["events_alias"])
    refused = put({"config": moved})
    assert refused.status_code == 400 and "Analytics API Key" in json.dumps(refused.json())
    assert put({"config": moved, "credentials": {"analytics_api_key": rotated}}).status_code == 200
    assert probe()["success"] is True

    # disable: no Events traffic, no Analytics tables, Controller unaffected
    assert put({"config": _controller_only(appd, analytics_enabled=False)}).status_code == 200
    result = probe()
    assert result["success"] is True and _analytics_status(result) == "disabled"
    assert sim.events_log == []
    names = tables()
    assert "eum_applications" in names and not ({"browser_records", "mobile_snapshots"} & names)

    # reconnect: the key was removed on disable, so it has to be given again
    back_on = _with_analytics(appd, events_service_url=appd["events_alias"])
    assert put({"config": back_on}).status_code == 400
    assert sim.events_log == [], "no saved key was replayed on re-enable"
    assert put({"config": back_on, "credentials": {"analytics_api_key": rotated}}).status_code == 200
    result = probe()
    assert result["success"] is True and _analytics_status(result) == "ok"
    assert {"browser_records", "mobile_snapshots"} <= tables()
    assert not _leaks(get_connection(connection_id=conn["id"], user_token=token, org_id=org),
                      KEY, rotated, PASSWORD)


def test_an_edited_analytics_key_is_tested_as_save_will_judge_it(
    appd, test_client, create_user, login_user, whoami, create_connection, get_connection,
    test_connection_connectivity, wait_for_connection_indexing,
):
    sim = appd["sim"]
    token, org, headers = _admin(create_user, login_user, whoami)
    conn = create_connection(name="AppD edit", type="appdynamics", config=_with_analytics(appd),
                             credentials=_userpass(analytics_api_key=KEY), user_token=token, org_id=org)
    wait_for_connection_indexing(connection_id=conn["id"], user_token=token, org_id=org)

    def health():
        saved = get_connection(connection_id=conn["id"], user_token=token, org_id=org)
        return {k: saved.get(k) for k in ("is_active", "last_connection_status", "last_connection_checked_at")}

    def probe():
        sim.reset_logs()
        return test_connection_connectivity(connection_id=conn["id"], user_token=token, org_id=org)

    assert _analytics_status(probe()) == "ok"
    before = health()

    # The edit form's Test button: the saved connection, with the unsaved key.
    edit = {"config": _with_analytics(appd), "credentials": {"analytics_api_key": "not-the-key"}}
    sim.reset_logs()
    tested = test_client.post(f"/api/connections/{conn['id']}/test", json=edit, headers=headers).json()
    assert set(_keys_sent(sim)) == {"not-the-key"}
    assert tested["success"] is False, tested
    assert tested.get("connectivity") is True, "the Controller part passed and must say so"
    assert "authentication" in tested["message"].lower()
    assert not _leaks(tested, "not-the-key", KEY, PASSWORD)

    # Save agrees with Test.
    saved = test_client.put(f"/api/connections/{conn['id']}", json=edit, headers=headers)
    assert saved.status_code == 400, saved.text
    assert not _leaks(saved.json(), "not-the-key", KEY, PASSWORD)

    # Neither touched the saved connection: same health, same working key.
    assert health() == before
    result = probe()
    assert result["success"] is True and _analytics_status(result) == "ok", result
    assert set(_keys_sent(sim)) == {KEY}

    # A working replacement passes the same Test.
    sim.analytics_keys = {KEY, "second-key"}
    edit["credentials"]["analytics_api_key"] = "second-key"
    tested = test_client.post(f"/api/connections/{conn['id']}/test", json=edit, headers=headers).json()
    assert tested["success"] is True and _analytics_status(tested) == "ok", tested


def _apm_rows(connection_id):
    """A Controller query through the client the app builds for this connection."""
    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.services.connection_service import ConnectionService

    async def go():
        async with async_session_maker() as db:
            client = await ConnectionService().construct_client(db, await db.get(Connection, connection_id), None)
            return await client.aexecute_query({"table": "applications"})

    return asyncio.run(go())


def test_an_analytics_outage_does_not_take_controller_queries_down(
    appd, create_user, login_user, whoami, create_connection, get_connection,
    test_connection_connectivity, wait_for_connection_indexing, monkeypatch,
):
    # The default is three failed probes in a row; pinned so the test says it.
    monkeypatch.setenv("BOW_CONN_DEACTIVATE_AFTER_FAILURES", "3")
    sim = appd["sim"]
    token, org, _ = _admin(create_user, login_user, whoami)
    conn = create_connection(name="AppD outage", type="appdynamics", config=_with_analytics(appd),
                             credentials=_userpass(analytics_api_key=KEY), user_token=token, org_id=org)
    wait_for_connection_indexing(connection_id=conn["id"], user_token=token, org_id=org)

    def probe():
        return test_connection_connectivity(connection_id=conn["id"], user_token=token, org_id=org)

    assert _analytics_status(probe()) == "ok"

    # The Events Service starts refusing the key; the Controller is untouched.
    sim.analytics_keys = set()
    for _ in range(4):
        result = probe()
        assert result["success"] is True, result
        assert _analytics_status(result) == "authentication"
        assert "Analytics (ADQL) is not working" in result["message"]
    saved = get_connection(connection_id=conn["id"], user_token=token, org_id=org)
    assert saved["is_active"] is True, "an Analytics outage deactivated a connection whose Controller works"
    assert len(_apm_rows(conn["id"])) == 2

    # Recovery: the warning goes away on the next check.
    sim.analytics_keys = {KEY}
    result = probe()
    assert result["success"] is True and _analytics_status(result) == "ok"
    assert "not working" not in result["message"]


def test_a_controller_outage_still_deactivates_the_connection(
    appd, create_user, login_user, whoami, create_connection, get_connection,
    test_connection_connectivity, wait_for_connection_indexing, monkeypatch,
):
    # The other side of the rule above: Controller health is what counts.
    monkeypatch.setenv("BOW_CONN_DEACTIVATE_AFTER_FAILURES", "3")
    token, org, _ = _admin(create_user, login_user, whoami)
    conn = create_connection(name="AppD down", type="appdynamics", config=_with_analytics(appd),
                             credentials=_userpass(analytics_api_key=KEY), user_token=token, org_id=org)
    wait_for_connection_indexing(connection_id=conn["id"], user_token=token, org_id=org)
    appd["sim"].users = {}
    for _ in range(3):
        result = test_connection_connectivity(connection_id=conn["id"], user_token=token, org_id=org)
        assert result["success"] is False
    assert get_connection(connection_id=conn["id"], user_token=token, org_id=org)["is_active"] is False


def test_each_member_uses_their_own_analytics_key(
    appd, test_client, create_user, login_user, whoami, create_connection,
    wait_for_connection_indexing, monkeypatch,
):
    # Per-user credentials on a table connector are an enterprise feature.
    from app.ee import license as ee_license
    monkeypatch.setattr(ee_license, "is_enterprise_licensed", lambda: True)

    sim = appd["sim"]
    token, org, admin = _admin(create_user, login_user, whoami)

    def member(name):
        email = f"appd-{name}-{uuid.uuid4().hex[:6]}@example.com"
        r = test_client.post(f"/api/organizations/{org}/members",
                             json={"organization_id": org, "email": email, "role": "admin"}, headers=admin)
        assert r.status_code == 200, r.json()
        user = create_user(email=email)
        member_token = login_user(user["email"], user["password"])
        return whoami(member_token)["id"], {"Authorization": f"Bearer {member_token}", "X-Organization-Id": org}

    (ada_id, ada), (bo_id, bo), (cy_id, cy) = member("ada"), member("bo"), member("cy")
    # The shared credentials hold a key of their own; members' keys are distinct.
    sim.analytics_keys = {"key-shared", "key-ada", "key-bo"}
    conn = create_connection(name="AppD per-user", type="appdynamics", config=_with_analytics(appd),
                             credentials=_userpass(analytics_api_key="key-shared"),
                             auth_policy="user_required", allowed_user_auth_modes=["userpass"],
                             user_token=token, org_id=org)
    ds = test_client.post("/api/data_sources", headers=admin, json={
        "name": "appd-agent", "connection_ids": [conn["id"]], "generate_summary": False,
        "generate_conversation_starters": False, "generate_ai_rules": False})
    assert ds.status_code == 200, ds.text
    ds_id = ds.json()["id"]
    wait_for_connection_indexing(connection_id=conn["id"], user_token=token, org_id=org)
    mine = f"/api/data_sources/{ds_id}/my-credentials"

    def save(headers, **extra):
        body = {"auth_mode": "userpass", "credentials": _userpass(**extra)}
        tested = test_client.post(f"{mine}/test", headers=headers, json=body)
        assert tested.status_code == 200 and tested.json()["success"] is True, tested.text
        r = test_client.post(mine, headers=headers, json=body)
        assert r.status_code == 200, r.text
        assert not _leaks(r.json(), PASSWORD, *extra.values())

    def probe(user_id):
        sim.reset_logs()
        return _stored_status(ds_id, user_id)

    save(ada, analytics_api_key="key-ada")
    save(bo, analytics_api_key="key-bo")
    save(cy)

    for user_id, key in ((ada_id, "key-ada"), (bo_id, "key-bo")):
        result = probe(user_id)
        assert result["success"] is True and _analytics_status(result) == "ok", result
        assert set(_keys_sent(sim)) == {key}, "each member's requests carry that member's key"

    # No key of their own: connected for Controller queries, and neither the
    # shared key nor a colleague's is borrowed.
    result = probe(cy_id)
    assert result["success"] is True and _analytics_status(result) == "no_key", result
    assert sim.events_log == []

    # The destination changes: members' keys were entered for the old one.
    r = test_client.put(f"/api/connections/{conn['id']}", headers=admin, json={
        "config": _with_analytics(appd, events_service_url=appd["events_alias"]),
        "credentials": {"analytics_api_key": "key-shared"}})
    assert r.status_code == 200, r.json()
    # The edit reindexes with the shared credentials; let that finish so the
    # traffic counted below is ada's alone.
    wait_for_connection_indexing(connection_id=conn["id"], user_token=token, org_id=org)
    result = probe(ada_id)
    assert result["success"] is True and _analytics_status(result) == "no_key", result
    assert sim.events_log == [], "a key saved for the previous address was sent to the new one"
    assert {entry[3] for entry in sim.controller_log} == {"basic"}, "ada's Controller login was kept"
    save(ada, analytics_api_key="key-ada")
    assert _analytics_status(probe(ada_id)) == "ok"
    assert set(_keys_sent(sim)) == {"key-ada"}
