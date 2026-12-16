"""Every per-user sign-in indexes the member's own catalog, the way OAuth does.

On a `user_required` connection the agent reads only the member's per-user
catalog. OAuth sign-in has always started a background per-user indexing run
for it. These tests hold the other ways a member signs in to the same rule:

  - a token or login saved on the connection (Jira, Confluence, SharePoint
    Server, ...), for table catalogs and file sources alike;
  - credentials saved on an agent (`/api/data_sources/{id}/my-credentials`).

Only the remote systems are simulated: the Jira and Confluence mocks on a real
socket, and the database driver for the per-agent case.
"""
import uuid

import pytest

from tests.unit.test_confluence_dc_client import conf, confluence_server  # noqa: F401
from tests.unit.test_jira_dc_client import jira, jira_server  # noqa: F401

pytestmark = pytest.mark.e2e


def _admin(create_user, login_user, whoami):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org = whoami(token)["organizations"][0]["id"]
    return token, org, {"Authorization": f"Bearer {token}", "X-Organization-Id": org}


def _member(test_client, create_user, login_user, org, admin_headers):
    email = f"member-{uuid.uuid4().hex[:8]}@example.com"
    r = test_client.post(f"/api/organizations/{org}/members",
                         json={"organization_id": org, "email": email, "role": "member"}, headers=admin_headers)
    assert r.status_code == 200, r.json()
    user = create_user(email=email)
    token = login_user(user["email"], user["password"])
    return token, {"Authorization": f"Bearer {token}", "X-Organization-Id": org}


def _token_for(server, user):
    return next(t for t, u in server["mock"].TOKENS.items() if u == user)


# (connection type, mock fixture, what the catalog holds). Jira is a table
# catalog; Confluence a file source, whose catalog is the pages a member reads.
_MANUAL_SOURCES = [
    pytest.param("jira_dc", "jira", id="table-catalog"),
    pytest.param("confluence_dc", "conf", id="file-source"),
]


@pytest.mark.parametrize("ds_type,mock_name", _MANUAL_SOURCES)
@pytest.mark.parametrize("login", ["alice", "bob"])
def test_saving_a_member_login_indexes_that_members_own_catalog(
    request, test_client, create_user, login_user, whoami, create_data_source,
    wait_for_connection_indexing, ds_type, mock_name, login,
):
    server = request.getfixturevalue(mock_name)
    token, org, headers = _admin(create_user, login_user, whoami)
    ds = create_data_source(name=f"{ds_type} {uuid.uuid4().hex[:4]}", type=ds_type,
                            config={"base_url": server["base_url"], "allow_http": True, "auth_type": "token"},
                            credentials={"personal_access_token": _token_for(server, "svc")},
                            auth_policy="user_required", user_token=token, org_id=org)
    assert test_client.put(f"/api/data_sources/{ds['id']}", json={"is_public": True}, headers=headers).status_code == 200
    conn_id = test_client.get(f"/api/data_sources/{ds['id']}/connections", headers=headers).json()[0]["id"]
    wait_for_connection_indexing(connection_id=conn_id, user_token=token, org_id=org)

    member_token, member_h = _member(test_client, create_user, login_user, org, headers)
    # Not signed in: no catalog of their own, and nothing running for them.
    mine = test_client.get(f"/api/connections/{conn_id}/indexing", params={"scope": "user"}, headers=member_h)
    assert mine.status_code == 404, mine.text

    server["mock"].REQUEST_LOG.clear()
    r = test_client.post(f"/api/connections/{conn_id}/my-credentials",
                         json={"auth_mode": "token", "credentials": {"personal_access_token": _token_for(server, login)}},
                         headers=member_h)
    assert r.status_code == 200, r.json()
    assert r.json()["indexing_started"] is True, r.json()

    run = wait_for_connection_indexing(connection_id=conn_id, user_token=member_token, org_id=org)
    assert run is not None and run["status"] == "completed", run
    mine = test_client.get(f"/api/connections/{conn_id}/indexing", params={"scope": "user"}, headers=member_h)
    assert mine.status_code == 200 and mine.json()["status"] == "completed", mine.text
    # The run read the source as the member, never as the service account.
    seen = {user for user, _, _ in server["mock"].REQUEST_LOG}
    assert seen == {login}, seen


# --- credentials saved on an agent ---------------------------------------

_CATALOG = {"svc": ["orders", "payroll"], "alice": ["orders", "payroll"], "bob": ["orders"]}


class _PerLoginDatabase:
    """The database driver: each login sees its own slice of the catalog."""

    calls: list = []

    def __init__(self, user=None, **_):
        self._user = user

    @staticmethod
    def _table(name):
        return {"name": name, "columns": [{"name": "id", "dtype": "int"}], "pks": [], "fks": [], "metadata_json": {}}

    def test_connection(self):
        return {"success": True, "message": "ok"}

    async def aget_schemas(self, **_):
        _PerLoginDatabase.calls.append(self._user)
        return [self._table(n) for n in _CATALOG.get(self._user, [])]

    def get_schemas(self):
        return [self._table(n) for n in _CATALOG.get(self._user, [])]


@pytest.fixture
def per_login_database(monkeypatch):
    """Swap the PostgreSQL driver for `_PerLoginDatabase`, wherever it is resolved."""
    from unittest.mock import AsyncMock

    import app.schemas.data_source_registry as registry
    import app.services.connection_service as cs
    import app.services.data_source_service as dss
    from app.services.connection_service import ConnectionService

    real = registry.resolve_client_class
    fake = lambda t: _PerLoginDatabase if t == "postgresql" else real(t)  # noqa: E731
    monkeypatch.setattr(registry, "resolve_client_class", fake)
    for module in (dss, cs):
        monkeypatch.setattr(module, "resolve_client_class", fake)
    monkeypatch.setattr(ConnectionService, "test_connection_params", AsyncMock(
        return_value={"success": True, "message": "ok", "connectivity": True, "schema_access": True}))
    _PerLoginDatabase.calls = []
    return _PerLoginDatabase


def _postgres_agents(test_client, create_connection, wait_for_connection_indexing, update_tables_status_delta,
                     token, org, headers, n_agents):
    """A per-user PostgreSQL connection behind `n_agents` published agents, every table selected."""
    conn = create_connection(
        name=f"pg_{uuid.uuid4().hex[:8]}", type="postgresql",
        config={"host": "db.internal", "port": 5432, "database": "sales"},
        credentials={"user": "svc", "password": "svc-pass"}, auth_policy="user_required",
        allowed_user_auth_modes=["userpass"], user_token=token, org_id=org,
    )
    ids = []
    for i in range(n_agents):
        r = test_client.post("/api/data_sources", headers=headers, json={
            "name": f"sales-{i}-{uuid.uuid4().hex[:4]}", "connection_ids": [conn["id"]], "is_public": True,
            "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
        })
        assert r.status_code == 200, r.text
        ids.append(r.json()["id"])
    run = wait_for_connection_indexing(connection_id=conn["id"], user_token=token, org_id=org)
    assert run is not None and run["status"] == "completed", run
    for ds_id in ids:
        tables = test_client.get(f"/api/data_sources/{ds_id}/full_schema",
                                 params={"page": 1, "page_size": 500}, headers=headers).json()["tables"]
        update_tables_status_delta(data_source_id=ds_id, activate=[t["id"] for t in tables],
                                   user_token=token, org_id=org)
    return conn["id"], ids


def _member_tables(test_client, ds_id, member_h):
    r = test_client.get(f"/api/data_sources/{ds_id}/full_schema",
                        params={"page": 1, "page_size": 500}, headers=member_h)
    assert r.status_code == 200, r.text
    return {t["name"] for t in r.json()["tables"]}


@pytest.mark.parametrize("login", ["alice", "bob"])
def test_credentials_saved_on_an_agent_index_the_members_catalog_in_the_background(
    test_client, create_user, login_user, whoami, create_connection, wait_for_connection_indexing,
    update_tables_status_delta, per_login_database, login,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    conn_id, (ds_id,) = _postgres_agents(test_client, create_connection, wait_for_connection_indexing,
                                         update_tables_status_delta, token, org, headers, 1)
    member_token, member_h = _member(test_client, create_user, login_user, org, headers)
    per_login_database.calls = []   # the admin's org-wide crawl ran as the service account

    r = test_client.post(f"/api/data_sources/{ds_id}/my-credentials", headers=member_h, json={
        "auth_mode": "userpass", "credentials": {"user": login, "password": f"{login}-pw"},
    })
    assert r.status_code == 200, r.text
    # The same background run a sign-in starts, scoped to this member.
    run = wait_for_connection_indexing(connection_id=conn_id, user_token=member_token, org_id=org)
    assert run is not None and run["status"] == "completed", run
    assert test_client.get(f"/api/connections/{conn_id}/indexing", params={"scope": "user"},
                           headers=member_h).status_code == 200
    assert login in per_login_database.calls and "svc" not in per_login_database.calls

    assert _member_tables(test_client, ds_id, member_h) == set(_CATALOG[login])


def test_credentials_saved_on_one_of_several_agents_build_that_agents_catalog(
    test_client, create_user, login_user, whoami, create_connection, wait_for_connection_indexing,
    update_tables_status_delta, per_login_database,
):
    """Credentials saved on an agent belong to that agent. When its connection
    also serves other agents, a connection-wide run would read them through
    whichever agent comes first; the member's catalog on THIS agent must still
    be built from these credentials."""
    token, org, headers = _admin(create_user, login_user, whoami)
    conn_id, agents = _postgres_agents(test_client, create_connection, wait_for_connection_indexing,
                                       update_tables_status_delta, token, org, headers, 2)
    member_token, member_h = _member(test_client, create_user, login_user, org, headers)

    for ds_id in agents:
        per_login_database.calls = []
        r = test_client.post(f"/api/data_sources/{ds_id}/my-credentials", headers=member_h, json={
            "auth_mode": "userpass", "credentials": {"user": "bob", "password": "bob-pw"},
        })
        assert r.status_code == 200, r.text
        assert _member_tables(test_client, ds_id, member_h) == set(_CATALOG["bob"])
        assert "svc" not in per_login_database.calls
