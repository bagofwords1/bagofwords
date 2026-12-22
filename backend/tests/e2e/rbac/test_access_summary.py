"""GET /folders/access: the audience label the agents org chart shows per card."""

import uuid

import pytest


@pytest.fixture
def api(test_client, bootstrap_admin):
    owner = bootstrap_admin("owner")

    def request(actor, method, path, body=None):
        response = test_client.request(
            method, "/api/" + path, json=body,
            headers={"Authorization": "Bearer " + actor["token"], "X-Organization-Id": str(owner["org_id"])},
        )
        assert response.is_success, response.text
        return response.json() if response.content else None

    return owner, request


def folder(request, actor, name, parent=None):
    return request(actor, "POST", "folders", {"name": f"{name} {uuid.uuid4().hex[:6]}", "parent_id": parent})["id"]


def share(request, actor, folder_id, kind, principal, role="Viewer"):
    request(actor, "PUT", f"folders/{folder_id}/share", {"principal_type": kind, "principal_id": principal, "role": role})


@pytest.mark.e2e
def test_audience_follows_the_folder_down(api, invite_user_to_org, sqlite_data_source):
    owner, request = api
    member = invite_user_to_org(org_id=owner["org_id"], admin_token=owner["token"])
    parent = folder(request, owner, "Parent")
    child = folder(request, owner, "Child", parent)
    agent = sqlite_data_source(name="inside", user_token=owner["token"], org_id=owner["org_id"])["id"]
    request(owner, "PUT", f"folders/items/agent/{agent}/placement", {"parent_id": child})

    def scopes(actor=owner):
        rows = request(actor, "GET", "folders/access")
        return rows["folders"].get(parent), rows["folders"].get(child), rows["agents"].get(agent)

    assert [row["scope"] for row in scopes()] == ["private"] * 3
    assert not scopes()[2]["differs"]

    share(request, owner, parent, "user", member["user_id"])
    for row in scopes():
        assert row["scope"] == "shared" and row["you"]
        assert row["others"] == len(row["principals"]) == 1, "the caller is not listed among them"

    # A closed subfolder stops both the parent's people and its public setting.
    share(request, owner, child, "user", owner["user_id"], "Manager")
    request(owner, "PUT", f"folders/{child}/inheritance", {"limited_access": True})
    request(owner, "PUT", f"folders/{parent}/visibility", {"is_public": True})
    assert [row["scope"] for row in scopes()] == ["everyone", "private", "private"]
    assert scopes(member)[1:] == (None, None)

    request(owner, "PUT", f"folders/{child}/inheritance", {"limited_access": False})
    assert [row["scope"] for row in scopes()] == ["everyone"] * 3
    assert [row["scope"] for row in scopes(member)] == ["everyone"] * 3


@pytest.mark.e2e
def test_an_agent_says_when_it_differs_from_its_folder(api, invite_user_to_org, sqlite_data_source):
    owner, request = api
    member = invite_user_to_org(org_id=owner["org_id"], admin_token=owner["token"])
    home = folder(request, owner, "Home")
    agent = sqlite_data_source(name="agent", user_token=owner["token"], org_id=owner["org_id"])["id"]
    row = lambda: request(owner, "GET", "folders/access")["agents"][agent]
    assert row()["differs"], "outside any folder it stands on its own"
    request(owner, "PUT", f"folders/items/agent/{agent}/placement", {"parent_id": home})
    assert not row()["differs"]

    request(owner, "POST", f"data_sources/{agent}/members", {"principal_type": "user", "principal_id": member["user_id"]})
    assert row()["differs"] and row()["others"] == 1
    share(request, owner, home, "user", member["user_id"])
    assert not row()["differs"], "the folder now covers that person"

    request(owner, "PUT", f"folders/agents/{agent}/inheritance", {"limited_access": True})
    assert row()["differs"]


@pytest.mark.e2e
def test_names_are_only_for_managers(api, invite_user_to_org, sqlite_data_source):
    owner, request = api
    org = owner["org_id"]
    viewer = invite_user_to_org(org_id=org, admin_token=owner["token"])
    lead = invite_user_to_org(org_id=org, admin_token=owner["token"])
    stranger = invite_user_to_org(org_id=org, admin_token=owner["token"])
    parent = folder(request, owner, "Parent")
    child = folder(request, owner, "Child", parent)
    agent = sqlite_data_source(name="inside", user_token=owner["token"], org_id=org)["id"]
    request(owner, "PUT", f"folders/items/agent/{agent}/placement", {"parent_id": child})
    share(request, owner, parent, "user", viewer["user_id"])
    share(request, owner, child, "user", lead["user_id"], "Manager")

    rows = request(viewer, "GET", "folders/access")
    for row in (rows["folders"][parent], rows["folders"][child], rows["agents"][agent]):
        assert row["scope"] == "shared" and row["hidden"]
        assert row["principals"] == [] and row["others"] == 0

    # Manages the child only: the parent's people exist but are not named, so it
    # must not read as private either.
    rows = request(lead, "GET", "folders/access")
    assert parent not in rows["folders"]
    assert rows["folders"][child]["hidden"] and rows["folders"][child]["scope"] == "shared"
    assert rows["folders"][child]["you"] and not rows["folders"][child]["principals"]

    rows = request(stranger, "GET", "folders/access")
    assert not {parent, child} & set(rows["folders"]) and agent not in rows["agents"]
