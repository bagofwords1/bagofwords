"""A public folder is viewable by every workspace member of its organization."""

import pytest


@pytest.mark.e2e
def test_public_folder_opens_to_every_member(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    members = [invite_user_to_org(org_id=org, admin_token=admin["token"]) for _ in range(2)]

    def request(actor, method, path, body=None, status=200):
        response = test_client.request(
            method,
            "/api/" + path,
            json=body,
            headers={"Authorization": "Bearer " + actor["token"], "X-Organization-Id": str(org)},
        )
        assert response.status_code == status, response.text
        return response.json()

    def visible(actor):
        folders = {f["id"]: f for f in request(actor, "GET", "folders")["folders"]}
        agents = {d["id"] for d in request(actor, "GET", "data_sources/active")}
        return folders, agents

    root = request(admin, "POST", "folders", {"name": "Company metrics"})["id"]
    child = request(admin, "POST", "folders", {"name": "Finance", "parent_id": root})["id"]
    closed = request(admin, "POST", "folders", {"name": "Payroll", "parent_id": root})["id"]
    request(
        admin, "PUT", f"folders/{closed}/share",
        {"principal_type": "user", "principal_id": admin["user_id"], "role": "Manager"},
    )
    request(admin, "PUT", f"folders/{closed}/inheritance", {"limited_access": True})
    agents = {}
    for folder in (root, child, closed):
        agents[folder] = sqlite_data_source(name=f"agent-{folder[:8]}", user_token=admin["token"], org_id=org)["id"]
        request(admin, "PUT", f"folders/items/agent/{agents[folder]}/placement", {"parent_id": folder})

    for member in members:
        folders, reachable = visible(member)
        assert not {root, child, closed} & folders.keys()
        assert not set(agents.values()) & reachable
        # Viewing is not managing: a member cannot open the folder up themselves.
        request(member, "PUT", f"folders/{root}/visibility", {"is_public": True}, status=403)

    assert request(admin, "PUT", f"folders/{root}/visibility", {"is_public": True}) == {"is_public": True}
    assert next(f for f in request(admin, "GET", "folders")["folders"] if f["id"] == root)["is_public"] is True

    for member in members:
        folders, reachable = visible(member)
        assert {root, child} <= folders.keys()
        assert folders[root]["is_public"] is True
        assert folders[root]["can_query"] and not folders[root]["can_manage"]
        assert {agents[root], agents[child]} <= reachable
        # A limited-access subfolder keeps its own audience.
        assert closed not in folders
        assert agents[closed] not in reachable
        request(member, "POST", "folders", {"name": "Nope", "parent_id": root}, status=403)

    request(admin, "PUT", f"folders/{root}/visibility", {"is_public": False})
    for member in members:
        folders, reachable = visible(member)
        assert not {root, child} & folders.keys()
        assert not {agents[root], agents[child]} & reachable


@pytest.mark.e2e
def test_public_folder_keeps_direct_grants(test_client, bootstrap_admin, invite_user_to_org):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    lead = invite_user_to_org(org_id=org, admin_token=admin["token"])
    headers = lambda actor: {"Authorization": "Bearer " + actor["token"], "X-Organization-Id": str(org)}

    root = test_client.post("/api/folders", headers=headers(admin), json={"name": "Shared"}).json()["id"]
    shared = test_client.put(
        f"/api/folders/{root}/share", headers=headers(admin),
        json={"principal_type": "user", "principal_id": lead["user_id"], "role": "Manager"},
    )
    assert shared.is_success, shared.text
    for is_public in (True, False):
        response = test_client.put(f"/api/folders/{root}/visibility", headers=headers(lead), json={"is_public": is_public})
        assert response.is_success, response.text
        row = next(f for f in test_client.get("/api/folders", headers=headers(lead)).json()["folders"] if f["id"] == root)
        assert row["is_public"] is is_public
        assert row["can_manage"] is True
