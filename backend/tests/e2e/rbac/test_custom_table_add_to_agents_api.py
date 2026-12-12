"""Which agents a new custom table is switched on for, through the API.

A custom table belongs to the connection; each agent on that connection gets
its own row for it and decides whether it is on. The save dialog's "Add to
agents" list is sent with the create request, and exactly the agents in it
start with the table switched on — the others have it, switched off.
"""
import sqlite3
import uuid

import pytest

WAIT = {"wait": True}


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def shop(tmp_path, test_client, create_user, login_user, whoami, create_connection):
    """A connection with three agents on it."""
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    h = _headers(token, org_id)
    db_path = tmp_path / f"shop_{uuid.uuid4().hex[:8]}.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, total INTEGER)")
    con.executemany("INSERT INTO orders VALUES (?, ?)", [(i, i * 2) for i in range(1, 51)])
    con.commit()
    con.close()
    conn = create_connection(name=f"Shop {uuid.uuid4().hex[:6]}", type="sqlite",
                             config={"database": str(db_path)}, user_token=token, org_id=org_id)
    res = test_client.put("/api/organization/settings", headers=h,
                          json={"config": {"enable_custom_queries": {"value": True}}})
    assert res.status_code == 200, res.text
    agents = {}
    for name in ("Sales", "Finance", "Support"):
        made = test_client.post("/api/data_sources", headers=h,
                                json={"name": f"{name} {uuid.uuid4().hex[:4]}", "connection_ids": [conn["id"]]})
        assert made.status_code == 200, made.text
        agents[name] = made.json()
    return {"token": token, "org_id": org_id, "h": h, "agents": agents, "connection_id": conn["id"],
            "base": f"/api/connections/{conn['id']}/custom-queries"}


def _create(test_client, shop, **extra):
    name = f"orders_copy_{uuid.uuid4().hex[:6]}"
    res = test_client.post(shop["base"], headers=shop["h"], params=WAIT,
                           json={"name": name, "definition_sql": "SELECT * FROM orders", **extra})
    assert res.status_code == 200, res.text
    return name


def _switched_on_for(test_client, shop, table_name):
    """The names (as keyed in the fixture) of the agents that have the table on."""
    on = set()
    for key, agent in shop["agents"].items():
        res = test_client.get(f"/api/data_sources/{agent['id']}/full_schema", headers=shop["h"])
        assert res.status_code == 200, res.text
        body = res.json()
        tables = body if isinstance(body, list) else body.get("tables") or body.get("items") or []
        row = next((t for t in tables if t.get("name") == table_name), None)
        assert row is not None, f"{key} has no row for {table_name}"
        if row.get("is_active"):
            on.add(key)
    return on


@pytest.mark.e2e
def test_the_agents_list_names_every_agent_on_the_connection(test_client, shop):
    listed = test_client.get(f"{shop['base']}/agents", headers=shop["h"])
    assert listed.status_code == 200, listed.text
    assert {a["id"]: a["name"] for a in listed.json()} == {
        a["id"]: a["name"] for a in shop["agents"].values()}


@pytest.mark.e2e
def test_a_table_is_switched_on_for_exactly_the_agents_chosen(test_client, shop):
    chosen = [shop["agents"]["Sales"]["id"], shop["agents"]["Support"]["id"]]
    name = _create(test_client, shop, activate_for_datasource_ids=chosen)
    assert _switched_on_for(test_client, shop, name) == {"Sales", "Support"}


@pytest.mark.e2e
def test_an_empty_choice_leaves_the_table_switched_off_everywhere(test_client, shop):
    name = _create(test_client, shop, activate_for_datasource_ids=[])
    assert _switched_on_for(test_client, shop, name) == set()


@pytest.mark.e2e
def test_the_agent_it_was_created_from_and_the_chosen_agents_add_up(test_client, shop):
    name = _create(test_client, shop, activate_for_datasource_id=shop["agents"]["Finance"]["id"],
                   activate_for_datasource_ids=[shop["agents"]["Sales"]["id"]])
    assert _switched_on_for(test_client, shop, name) == {"Sales", "Finance"}


@pytest.mark.e2e
def test_an_agent_of_another_connection_is_not_given_the_table(test_client, shop, tmp_path, create_connection):
    other_db = tmp_path / "other.sqlite"
    sqlite3.connect(other_db).execute("CREATE TABLE t (id INTEGER)").connection.close()
    other = create_connection(name=f"Other {uuid.uuid4().hex[:6]}", type="sqlite",
                              config={"database": str(other_db)}, user_token=shop["token"], org_id=shop["org_id"])
    outsider = test_client.post("/api/data_sources", headers=shop["h"],
                                json={"name": "Outsider", "connection_ids": [other["id"]]}).json()

    name = _create(test_client, shop, activate_for_datasource_ids=[outsider["id"], shop["agents"]["Sales"]["id"]])

    assert _switched_on_for(test_client, shop, name) == {"Sales"}
    res = test_client.get(f"/api/data_sources/{outsider['id']}/full_schema", headers=shop["h"])
    body = res.json()
    tables = body if isinstance(body, list) else body.get("tables") or body.get("items") or []
    assert name not in {t.get("name") for t in tables}


@pytest.fixture
def connection_manager(shop, invite_user_to_org, create_role, assign_role):
    """Someone who manages connections but is not a member of any agent."""
    member = invite_user_to_org(org_id=shop["org_id"], admin_token=shop["token"])
    role = create_role(name=f"conn-{uuid.uuid4().hex[:6]}", permissions=["manage_connections"],
                       user_token=shop["token"], org_id=shop["org_id"])
    assert role.status_code == 200, role.json()
    assigned = assign_role(role_id=role.json()["id"], principal_type="user", principal_id=member["user_id"],
                           user_token=shop["token"], org_id=shop["org_id"])
    assert assigned.status_code in (200, 201), assigned.json()
    return _headers(member["token"], shop["org_id"])


@pytest.mark.e2e
def test_managing_the_connection_does_not_list_agents_one_does_not_manage(test_client, shop, connection_manager):
    listed = test_client.get(f"{shop['base']}/agents", headers=connection_manager)
    assert listed.status_code == 200, listed.text
    assert listed.json() == [], "the agents here are private to their owner"


@pytest.mark.e2e
def test_a_table_cannot_be_switched_on_for_an_agent_one_does_not_manage(test_client, shop, connection_manager):
    name = f"orders_copy_{uuid.uuid4().hex[:6]}"
    refused = test_client.post(shop["base"], headers=connection_manager, params=WAIT, json={
        "name": name, "definition_sql": "SELECT * FROM orders",
        "activate_for_datasource_ids": [shop["agents"]["Finance"]["id"]]})
    assert refused.status_code == 403, refused.text
    refused = test_client.post(shop["base"], headers=connection_manager, params=WAIT, json={
        "name": name, "definition_sql": "SELECT * FROM orders",
        "activate_for_datasource_id": shop["agents"]["Finance"]["id"]})
    assert refused.status_code == 403, "the agent it was created from is checked the same way"
    assert name not in {t["name"] for t in test_client.get(shop["base"], headers=shop["h"]).json()}, \
        "a refused request creates nothing"

    created = test_client.post(shop["base"], headers=connection_manager, params=WAIT, json={
        "name": name, "definition_sql": "SELECT * FROM orders", "activate_for_datasource_ids": []})
    assert created.status_code == 200, created.text
    assert _switched_on_for(test_client, shop, name) == set()


@pytest.mark.e2e
def test_someone_who_cannot_manage_the_connection_cannot_read_its_agents(test_client, shop, invite_user_to_org):
    member = invite_user_to_org(org_id=shop["org_id"], admin_token=shop["token"])
    res = test_client.get(f"{shop['base']}/agents", headers=_headers(member["token"], shop["org_id"]))
    assert res.status_code == 403
