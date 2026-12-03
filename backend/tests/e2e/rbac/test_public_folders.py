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


def _api(test_client, org):
    def request(actor, method, path, body=None, status=200):
        response = test_client.request(
            method,
            "/api/" + path,
            json=body,
            headers={"Authorization": "Bearer " + actor["token"], "X-Organization-Id": str(org)},
        )
        assert response.status_code == status, response.text
        return response.json()

    return request


@pytest.mark.e2e
def test_children_report_the_public_folder_they_inherit_from(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    member = invite_user_to_org(org_id=org, admin_token=admin["token"])
    request = _api(test_client, org)

    root = request(admin, "POST", "folders", {"name": "Analytics"})["id"]
    mid = request(admin, "POST", "folders", {"name": "Sales", "parent_id": root})["id"]
    deep = request(admin, "POST", "folders", {"name": "EMEA", "parent_id": mid})["id"]
    closed = request(admin, "POST", "folders", {"name": "Comp", "parent_id": mid})["id"]
    request(admin, "PUT", f"folders/{closed}/share", {"principal_type": "user", "principal_id": admin["user_id"], "role": "Manager"})
    request(admin, "PUT", f"folders/{closed}/inheritance", {"limited_access": True})
    private_agents = []
    for name in ("a", "b"):
        agent = sqlite_data_source(name=f"own-{name}", user_token=admin["token"], org_id=org)["id"]
        request(admin, "PUT", f"folders/items/agent/{agent}/placement", {"parent_id": deep})
        request(admin, "PUT", f"folders/agents/{agent}/inheritance", {"limited_access": True})
        private_agents.append(agent)

    def rows(actor):
        return {f["id"]: f for f in request(actor, "GET", "folders")["folders"]}

    before = rows(admin)
    assert all(before[f]["public_via"] is None for f in (root, mid, deep, closed))
    # What a public setting would leave out is counted across the whole
    # inheriting branch, not just direct children.
    assert before[root]["public_excluded"] == {"folders": 1, "agents": 2}
    assert before[deep]["public_excluded"] == {"folders": 0, "agents": 2}

    request(admin, "PUT", f"folders/{root}/visibility", {"is_public": True})
    for actor in (admin, member):
        after = rows(actor)
        assert after[root]["public_via"] is None
        assert after[mid]["public_via"] == {"id": root, "name": "Analytics"}
        assert after[deep]["public_via"] == {"id": root, "name": "Analytics"}
    assert rows(admin)[closed]["public_via"] is None
    # Only managers are told what public leaves out.
    assert rows(member)[root]["public_excluded"] is None
    reachable = {d["id"] for d in request(member, "GET", "data_sources/active")}
    assert not set(private_agents) & reachable

    # The nearest public ancestor wins.
    request(admin, "PUT", f"folders/{mid}/visibility", {"is_public": True})
    assert rows(member)[deep]["public_via"] == {"id": mid, "name": "Sales"}


@pytest.mark.e2e
def test_move_preview_reports_organization_wide_access(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source):
    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    lead = invite_user_to_org(org_id=org, admin_token=admin["token"])
    request = _api(test_client, org)

    public = request(admin, "POST", "folders", {"name": "Everyone"})["id"]
    private = request(admin, "POST", "folders", {"name": "Team"})["id"]
    request(admin, "PUT", f"folders/{public}/visibility", {"is_public": True})
    nested = request(admin, "POST", "folders", {"name": "Inner", "parent_id": public})["id"]
    agent = sqlite_data_source(name="moving", user_token=admin["token"], org_id=org)["id"]
    folder = request(admin, "POST", "folders", {"name": "Box", "parent_id": private})["id"]

    def everyone(kind, item, parent):
        preview = request(admin, "PUT", f"folders/items/{kind}/{item}/placement", {"parent_id": parent, "preview": True})
        found = [c for c in preview["changes"] if c.get("everyone")]
        return (found[0]["from"], found[0]["to"]) if found else None

    request(admin, "PUT", f"folders/items/agent/{agent}/placement", {"parent_id": private})
    for kind, item in (("agent", agent), ("folder", folder)):
        # Into a public folder, directly or through an inheriting subfolder.
        assert everyone(kind, item, public) == (None, "Viewer")
        assert everyone(kind, item, nested) == (None, "Viewer")
    request(admin, "PUT", f"folders/items/agent/{agent}/placement", {"parent_id": nested})
    assert everyone("agent", agent, private) == ("Viewer", None)
    assert everyone("agent", agent, public) is None

    # A limited-access agent is not opened by the move, so nothing to warn about.
    request(admin, "PUT", f"folders/agents/{agent}/inheritance", {"limited_access": True})
    assert everyone("agent", agent, private) is None

    # The warning holds for a mover who manages the endpoints but not the
    # public ancestor (the rest of that audience stays hidden from them).
    request(admin, "PUT", f"folders/{nested}/share", {"principal_type": "user", "principal_id": lead["user_id"], "role": "Manager"})
    request(admin, "PUT", f"folders/{private}/share", {"principal_type": "user", "principal_id": lead["user_id"], "role": "Manager"})
    preview = request(lead, "PUT", f"folders/items/folder/{folder}/placement", {"parent_id": nested, "preview": True})
    assert preview["audience_hidden"] is True
    assert [c for c in preview["changes"] if c.get("everyone")] == [
        {"principal": None, "everyone": True, "from": None, "to": "Viewer"}
    ]
