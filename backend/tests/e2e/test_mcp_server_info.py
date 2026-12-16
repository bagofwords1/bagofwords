"""The MCP server tells clients and the model which BOW release it runs."""

import json

import pytest

from app.routes.changelog import _load_changelog
from app.settings.config import settings


@pytest.fixture
def mcp_api_key(enable_mcp, create_api_key, create_user, login_user, whoami):
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]
    enable_mcp(user_token=user_token, org_id=org_id)
    return create_api_key(user_token=user_token, org_id=org_id)["key"]


def _rpc(test_client, api_key, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        body["params"] = params
    response = test_client.post("/api/mcp", json=body, headers={"X-API-Key": api_key})
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.e2e
def test_handshake_and_get_report_the_running_release(test_client, mcp_api_key):
    """Both server-info answers carry the release from VERSION, not a fixed string."""
    init = _rpc(test_client, mcp_api_key, "initialize")["result"]["serverInfo"]
    get = test_client.get("/api/mcp", headers={"X-API-Key": mcp_api_key}).json()["result"]["serverInfo"]
    assert init == get == {"name": "bow", "title": "Bag of Words", "version": settings.PROJECT_VERSION}


@pytest.mark.e2e
def test_get_server_info_is_listed_to_the_model_as_read_only(test_client, mcp_api_key):
    tools = _rpc(test_client, mcp_api_key, "tools/list")["result"]["tools"]
    tool = next(t for t in tools if t["name"] == "get_server_info")
    assert tool["annotations"]["readOnlyHint"] is True
    assert tool["inputSchema"]["type"] == "object"
    assert not tool["inputSchema"].get("required")
    # Visible to the model, not an app-only tool.
    assert (tool.get("_meta") or {}).get("ui", {}).get("visibility") != ["app"]


@pytest.mark.e2e
def test_get_server_info_returns_version_and_its_release_notes(test_client, mcp_api_key):
    data = _rpc(test_client, mcp_api_key, "tools/call",
                {"name": "get_server_info", "arguments": {}})
    assert data["result"]["isError"] is False
    info = json.loads(data["result"]["content"][0]["text"])

    assert info["name"] == "bow"
    assert info["version"] == settings.PROJECT_VERSION
    listed = {v["version"]: v for v in _load_changelog()["versions"]}
    expected = listed.get(settings.PROJECT_VERSION)
    assert info["release_notes"] == (expected["entries"] if expected else [])
    assert info["release_date"] == (expected["date"] if expected else None)
