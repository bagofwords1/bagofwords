"""Deleting a tool connection whose tools carry a member's own policy.

Any member may set their own policy for a tool (allow | ask | deny) from the
agent's Tools panel. Those rows belong to the tool, so they go with it: they
must never stop the connection from being deleted.
"""
import pytest

from tests.fixtures.connection_tool import _skip_network


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.mark.e2e
@pytest.mark.parametrize("kind", ["custom_api", "mcp"])
@pytest.mark.parametrize("policy", ["allow", "deny"])
def test_connection_with_personal_tool_policies_can_be_deleted(
    kind, policy, test_client, create_user, login_user, whoami,
    create_custom_api_connection, create_mcp_connection,
    create_domain_from_connections, refresh_connection_tools,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = _headers(token, org_id)

    create = create_custom_api_connection if kind == "custom_api" else create_mcp_connection
    connection = create(user_token=token, org_id=org_id)
    with _skip_network():
        tools = refresh_connection_tools(connection_id=connection["id"], user_token=token, org_id=org_id)
        assert tools, "the connection must expose at least one tool"
        agent = create_domain_from_connections(
            name="Tools agent", connection_ids=[connection["id"]], user_token=token, org_id=org_id)

        # The member's own policy, set the way the Tools panel sets it.
        for tool in tools:
            r = test_client.put(
                f"/api/data_sources/{agent['id']}/tools/{tool['id']}/my_policy",
                json={"policy": policy}, headers=headers)
            assert r.status_code == 200, r.text
            assert r.json()["user_policy"] == policy

        r = test_client.delete(f"/api/connections/{connection['id']}", headers=headers)
    assert r.status_code == 200, r.text

    assert test_client.get(f"/api/connections/{connection['id']}", headers=headers).status_code == 404
    # An agent is kept, with none of the deleted connection's tools; a
    # connector (an MCP server on its own) is deleted with its connection.
    r = test_client.get(f"/api/data_sources/{agent['id']}/tools", headers=headers)
    assert r.status_code in (200, 404), r.text
    if r.status_code == 200:
        assert r.json() == []
