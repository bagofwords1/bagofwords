"""SAP Business One through the whole platform, for a shared account and for
members on their own.

The unit tests prove the client against the mock Service Layer. These go
through what production runs: the connection and credential routes, catalog
indexing into the database, the planner's schema context, and the client the
platform builds for a given member. The Business One side is the
protocol-level mock (tools/sap_business_one/mock_server.py) over real HTTP:
the Service Layer, the System Landscape Directory and the authentication
server are the only things faked.

What must hold:

  - a line table's translation data survives indexing, reaches the client the
    platform builds, and stays out of the planner's prompt;
  - on a connection that requires each member's own sign-in, a member's
    queries run as that member's Business One user, so Business One's own
    authorizations decide what they see, whichever way they signed in
    (their user name and password, or the authentication server).
"""
import asyncio
import socket
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path

import pytest
import requests
import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.data_sources.clients import sap_business_one_client as b1
from app.dependencies import async_session_maker
from app.models.data_source import DataSource
from app.models.datasource_table import DataSourceTable
from app.models.organization import Organization
from app.models.user import User
from app.models.user_connection_credentials import UserConnectionCredentials
from tests.fixtures.aio import run as _run
from tests.fixtures.http import auth_headers as _hdr

pytestmark = pytest.mark.e2e

COMPANY = "SBODEMOUS"


def _load_mock():
    """The mock, under a name of its own: other connectors' mocks are also
    files called mock_server.py, and one process may load several."""
    import importlib.util
    name = "sap_business_one_mock_server"
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[4] / "tools" / "sap_business_one" / "mock_server.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def b1_mock():
    mock_server = _load_mock()

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(mock_server.app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 30
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        pytest.fail("mock SAP Business One server did not start")
    yield mock_server, f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _fresh(b1_mock):
    mock, _ = b1_mock
    b1.reset_shared_state()
    mock.STATE.reset()
    mock.STATE.hana = True
    mock.STATE.access_token_seconds = 300.0
    yield
    b1.reset_shared_state()


async def _activate(ds_id, deadline_s=90.0):
    """Wait for the catalog indexing that agent creation starts, then select
    every table for the agent. Written to the database directly: the tables
    are still being indexed when this runs, so there is no stable set to send
    to the selection endpoint yet."""
    end = time.monotonic() + deadline_s
    while True:
        async with async_session_maker() as db:
            rows = (await db.execute(
                select(DataSourceTable).where(DataSourceTable.datasource_id == ds_id)
            )).scalars().all()
            if any(r.name == "Orders/DocumentLines" for r in rows) or time.monotonic() > end:
                for r in rows:
                    r.is_active = True
                    db.add(r)
                await db.commit()
                return {r.name: r.metadata_json for r in rows}
        await asyncio.sleep(0.2)


async def _context_for(ds_id, org_id, user_id):
    from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
    async with async_session_maker() as db:
        ds = (await db.execute(
            select(DataSource).options(selectinload(DataSource.connections)).where(DataSource.id == ds_id)
        )).scalar_one()
        ctx = await SchemaContextBuilder(
            db=db, data_sources=[ds], organization=await db.get(Organization, org_id), report=None,
            user=await db.get(User, user_id),
        ).build(with_stats=False)
        metas = [t.metadata_json for d in (ctx.data_sources if ctx else []) for t in d.tables]
        return (ctx.render() if ctx else ""), metas


async def _client_for(ds_id, user_id):
    """The client the platform builds for one member's query."""
    from app.services.data_source_service import DataSourceService
    async with async_session_maker() as db:
        ds = (await db.execute(
            select(DataSource).options(selectinload(DataSource.connections)).where(DataSource.id == ds_id)
        )).scalar_one()
        clients = await DataSourceService().construct_clients(db, ds, current_user=await db.get(User, user_id))
        return next(iter(clients.values()))


async def _stored_sign_in(connection_id, user_id):
    async with async_session_maker() as db:
        return (await db.execute(select(UserConnectionCredentials).where(
            UserConnectionCredentials.connection_id == connection_id,
            UserConnectionCredentials.user_id == user_id,
            UserConnectionCredentials.is_active == True,  # noqa: E712
        ))).scalars().first()


def _agent(test_client, admin, conn_id):
    r = test_client.post("/api/data_sources", headers=_hdr(admin["token"], admin["org_id"]), json={
        "name": f"b1-agent-{uuid.uuid4().hex[:6]}", "connection_ids": [conn_id],
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _member(admin, invite_user_to_org, grant_resource, ds_id):
    member = invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"])
    g = grant_resource(resource_type="data_source", resource_id=ds_id, principal_type="user",
                       principal_id=member["user_id"], permissions=["view"],
                       user_token=admin["token"], org_id=admin["org_id"])
    assert g.status_code == 200, g.json()
    return member


def _ran_as(mock, entity_set):
    return [r["user"] for r in mock.STATE.requests if r["path"].endswith("/" + entity_set)]


def test_business_one_from_connect_to_query(b1_mock, test_client, bootstrap_admin, create_connection):
    mock, url = b1_mock
    admin = bootstrap_admin("admin")
    h = _hdr(admin["token"], admin["org_id"])
    conn = create_connection(
        name="b1-shared", type="sap_business_one",
        config={"server_url": url, "company_db": COMPANY},
        credentials={"username": "manager", "password": "manager"},
        user_token=admin["token"], org_id=admin["org_id"],
    )
    r = test_client.post(f"/api/connections/{conn['id']}/test", headers=h)
    assert r.status_code == 200 and r.json()["success"] is True, r.text

    ds_id = _agent(test_client, admin, conn["id"])
    tables = _run(_activate(ds_id))
    # 1. the catalog: business objects, their lines, the company's own table
    assert {"Orders", "Orders/DocumentLines", "BusinessPartners", "U_BOW_REGIONS"} <= set(tables)
    meta = tables["Orders/DocumentLines"]["sap_business_one"]
    assert meta["lines_of"] == "Orders" and "Quantity" in meta["line_columns"]

    # 2. the planner is told which table holds lines, and is not handed the
    #    client's translation data
    ctx, metas = _run(_context_for(ds_id, admin["org_id"], admin["user_id"]))
    assert 'lines_of="Orders"' in ctx
    assert 'name="DocTotal"' in ctx and "Enum(BoCardTypes)" in ctx
    assert all(k not in (m or {}).get("sap_business_one", {}) for m in metas
               for k in ("line_columns", "parent_keys"))

    # 3. a platform-built client translates a line query from the stored
    #    catalog, without reading $metadata again
    client = _run(_client_for(ds_id, admin["user_id"]))
    del mock.STATE.requests[:]
    df = client.execute_query(
        "Orders/DocumentLines?$select=ItemCode,Quantity,Orders/CardCode&$filter=Quantity gt 35")
    expected = sum(1 for o in mock.ROWS["Orders"] for line in o["DocumentLines"] if line["Quantity"] > 35)
    assert len(df) == expected > 0
    assert not [r for r in mock.STATE.requests if r["path"].endswith("/$metadata")]


@pytest.mark.parametrize("password, works", [("manager", True), ("not-it", False)])
def test_the_form_tests_a_sign_in_before_anything_is_saved(b1_mock, test_client, bootstrap_admin, password, works):
    _, url = b1_mock
    admin = bootstrap_admin("admin")
    r = test_client.post("/api/connections/test-params", headers=_hdr(admin["token"], admin["org_id"]), json={
        "name": "b1-unsaved", "type": "sap_business_one",
        "config": {"server_url": url, "company_db": COMPANY},
        "credentials": {"username": "manager", "password": password},
    })
    assert r.status_code == 200, r.text
    assert r.json()["success"] is works, r.json()
    if not works:
        assert "sign-in" in r.json()["message"].lower()


def test_each_member_queries_as_their_own_business_one_user(
    b1_mock, test_client, bootstrap_admin, invite_user_to_org, create_connection, grant_resource,
):
    mock, url = b1_mock
    admin = bootstrap_admin("admin")
    conn = create_connection(
        name="b1-per-user", type="sap_business_one",
        config={"server_url": url, "company_db": COMPANY},
        credentials={"username": "manager", "password": "manager"},
        auth_policy="user_required", allowed_user_auth_modes=["userpass"],
        user_token=admin["token"], org_id=admin["org_id"],
    )
    ds_id = _agent(test_client, admin, conn["id"])
    assert "Orders" in _run(_activate(ds_id))

    member = _member(admin, invite_user_to_org, grant_resource, ds_id)
    mh = _hdr(member["token"], admin["org_id"])
    # Before the member signs in there is no identity to query with: the
    # shared account is never lent to them.
    with pytest.raises(Exception):
        _run(_client_for(ds_id, member["user_id"]))

    r = test_client.post(f"/api/data_sources/{ds_id}/my-credentials", headers=mh,
                         json={"auth_mode": "userpass", "credentials": {"username": "sales", "password": "sales"}})
    assert r.status_code == 200, r.text

    # The member's own catalog holds what Business One lets `sales` open,
    # and that is what their agent is shown.
    r = test_client.post(f"/api/connections/{conn['id']}/my-schema/refresh", headers=mh)
    assert r.status_code == 200, r.text
    _run(_activate(ds_id))
    member_ctx, _ = _run(_context_for(ds_id, admin["org_id"], member["user_id"]))
    assert 'name="Orders"' in member_ctx and 'name="JournalEntries"' not in member_ctx

    client = _run(_client_for(ds_id, member["user_id"]))
    assert len(client.execute_query("Orders?$select=DocEntry&$top=3")) == 3
    assert _ran_as(mock, "Orders")[-1] == "sales"
    # Business One, not this platform, refuses what `sales` may not open.
    with pytest.raises(b1.SapBusinessOneError) as e:
        client.execute_query("JournalEntries?$top=1")
    assert e.value.status == 403


def _connection_with_sign_in(create_connection, mock, url, admin, **config):
    return create_connection(
        name=f"b1-sso-{uuid.uuid4().hex[:6]}", type="sap_business_one",
        config={"server_url": url, "company_db": COMPANY, "sld_url": url, **config},
        credentials={"username": "manager", "password": "manager",
                     "oauth_client_id": mock.WEB_CLIENT["client_id"],
                     "oauth_client_secret": mock.WEB_CLIENT["client_secret"]},
        auth_policy="user_required", allowed_user_auth_modes=["oauth"],
        user_token=admin["token"], org_id=admin["org_id"],
    )


def _sign_in(test_client, headers, conn_id, username, password):
    """Walk the sign-in as a browser would: our authorize route, the
    authentication server's login form, then our callback."""
    auth = test_client.get(f"/api/connections/{conn_id}/oauth/authorize", headers=headers)
    assert auth.status_code == 200, auth.text
    authorize_url = auth.json()["authorization_url"]
    login = requests.post(authorize_url, data={"username": username, "password": password},
                          allow_redirects=False, timeout=30)
    if login.status_code != 302:
        return authorize_url, login, None
    back = urllib.parse.parse_qs(urllib.parse.urlparse(login.headers["location"]).query)
    cb = test_client.get(
        f"/api/connections/oauth/callback?code={back['code'][0]}&state={urllib.parse.quote(back['state'][0])}",
        headers=headers, follow_redirects=False)
    return authorize_url, login, cb


def test_signing_in_with_sap_business_one_runs_queries_as_the_bound_user(
    b1_mock, test_client, bootstrap_admin, invite_user_to_org, create_connection, grant_resource,
):
    mock, url = b1_mock
    admin = bootstrap_admin("admin")
    conn = _connection_with_sign_in(create_connection, mock, url, admin)
    ds_id = _agent(test_client, admin, conn["id"])
    assert "Orders" in _run(_activate(ds_id))
    member = _member(admin, invite_user_to_org, grant_resource, ds_id)
    mh = _hdr(member["token"], admin["org_id"])

    authorize_url, login, cb = _sign_in(test_client, mh, conn["id"], "dana@example.com", "dana-pass")
    # The endpoints were found through the SLD, not typed in by anyone.
    asked = urllib.parse.parse_qs(urllib.parse.urlparse(authorize_url).query)
    assert authorize_url.startswith(f"{url}{mock.REALM}/protocol/openid-connect/auth?")
    assert asked["client_id"] == [mock.WEB_CLIENT["client_id"]] and asked["scope"] == ["openid"]
    assert asked["code_challenge_method"] == ["S256"]
    assert cb is not None and cb.status_code in (302, 307), login.text
    assert "oauth=success" in cb.headers.get("location", ""), cb.headers.get("location")

    stored = _run(_stored_sign_in(conn["id"], member["user_id"]))
    assert stored is not None and stored.auth_mode == "oauth"
    assert stored.decrypt_credentials().get("refresh_token")

    # dana is bound to the Business One user `sales`.
    client = _run(_client_for(ds_id, member["user_id"]))
    assert len(client.execute_query("Orders?$select=DocEntry&$top=2")) == 2
    assert _ran_as(mock, "Orders")[-1] == "sales"
    with pytest.raises(b1.SapBusinessOneError) as e:
        client.execute_query("JournalEntries?$top=1")
    assert e.value.status == 403
    assert mock.STATE.logins == 1  # only the shared account's indexing used a password


def test_a_signed_in_members_token_is_renewed_when_it_runs_out(
    b1_mock, test_client, bootstrap_admin, invite_user_to_org, create_connection, grant_resource,
):
    mock, url = b1_mock
    admin = bootstrap_admin("admin")
    conn = _connection_with_sign_in(create_connection, mock, url, admin)
    ds_id = _agent(test_client, admin, conn["id"])
    _run(_activate(ds_id))
    member = _member(admin, invite_user_to_org, grant_resource, ds_id)
    _, _, cb = _sign_in(test_client, _hdr(member["token"], admin["org_id"]), conn["id"],
                        "omar@example.com", "omar-pass")
    assert cb is not None and "oauth=success" in cb.headers.get("location", "")

    mock.STATE.tokens.clear()        # every access token has expired on the server
    b1.reset_shared_state()          # and this process restarted since the sign-in
    client = _run(_client_for(ds_id, member["user_id"]))
    assert len(client.execute_query("JournalEntries?$select=JdtNum&$top=2")) == 2
    assert "refresh_token" in mock.STATE.token_grants
    assert _ran_as(mock, "JournalEntries")[-1] == "manager"


def test_a_rejected_login_stores_no_sign_in(
    b1_mock, test_client, bootstrap_admin, invite_user_to_org, create_connection, grant_resource,
):
    mock, url = b1_mock
    admin = bootstrap_admin("admin")
    conn = _connection_with_sign_in(create_connection, mock, url, admin)
    ds_id = _agent(test_client, admin, conn["id"])
    member = _member(admin, invite_user_to_org, grant_resource, ds_id)
    _, login, cb = _sign_in(test_client, _hdr(member["token"], admin["org_id"]), conn["id"],
                            "dana@example.com", "wrong")
    assert login.status_code == 401 and cb is None
    assert _run(_stored_sign_in(conn["id"], member["user_id"])) is None


@pytest.mark.parametrize("change, word", [
    ({"config": {"sld_url": ""}}, "SLD"),
    ({"credentials": {"oauth_client_id": "", "oauth_client_secret": ""}}, "client"),
], ids=["no-sld-address", "no-sign-in-client"])
def test_sign_in_says_what_the_connection_is_missing(b1_mock, test_client, bootstrap_admin, change, word):
    mock, url = b1_mock
    admin = bootstrap_admin("admin")
    h = _hdr(admin["token"], admin["org_id"])
    payload = {
        "name": f"b1-incomplete-{uuid.uuid4().hex[:6]}", "type": "sap_business_one",
        "config": {"server_url": url, "company_db": COMPANY, "sld_url": url},
        "credentials": {"username": "manager", "password": "manager",
                        "oauth_client_id": mock.WEB_CLIENT["client_id"],
                        "oauth_client_secret": mock.WEB_CLIENT["client_secret"]},
        "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"],
    }
    for part, values in change.items():
        payload[part] = {k: v for k, v in {**payload[part], **values}.items() if v != ""}
    r = test_client.post("/api/connections", json=payload, headers=h)
    assert r.status_code == 200, r.text
    auth = test_client.get(f"/api/connections/{r.json()['id']}/oauth/authorize", headers=h)
    assert auth.status_code == 400
    assert word.lower() in auth.json()["detail"].lower()


def test_a_member_cannot_read_or_change_the_shared_credentials(
    b1_mock, test_client, bootstrap_admin, invite_user_to_org, create_connection, grant_resource,
):
    mock, url = b1_mock
    admin = bootstrap_admin("admin")
    conn = _connection_with_sign_in(create_connection, mock, url, admin)
    ds_id = _agent(test_client, admin, conn["id"])
    member = _member(admin, invite_user_to_org, grant_resource, ds_id)
    mh = _hdr(member["token"], admin["org_id"])
    r = test_client.put(f"/api/connections/{conn['id']}", headers=mh,
                        json={"config": {"server_url": "https://elsewhere.example.com", "company_db": COMPANY}})
    assert r.status_code in (403, 404), r.text
    seen = test_client.get(f"/api/connections/{conn['id']}", headers=mh)
    assert "manager" not in seen.text or seen.status_code in (403, 404)
    assert mock.WEB_CLIENT["client_secret"] not in seen.text
