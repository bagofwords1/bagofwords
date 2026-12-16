"""End-to-end tests for MCP (Model Context Protocol) API routes."""

import json
import pytest
from pathlib import Path

from app.settings.config import settings

# Path to demo database for tests requiring data sources
CHINOOK_DB_PATH = (Path(__file__).resolve().parent.parent.parent / "demo-datasources" / "chinook.sqlite").resolve()


# ============================================================================
# Authentication and Authorization Tests
# ============================================================================

@pytest.mark.e2e
def test_mcp_requires_api_key(test_client, create_user, login_user):
    """Verify MCP endpoints reject requests without valid auth with 401 + WWW-Authenticate."""
    # Setup user to ensure DB is populated
    user = create_user()
    login_user(user["email"], user["password"])

    # Without any API key, get 401 with WWW-Authenticate header
    response = test_client.get("/api/mcp")
    assert response.status_code == 401
    assert "www-authenticate" in {k.lower(): v for k, v in response.headers.items()}

    # POST endpoint without API key
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    )
    assert response.status_code == 401

    # REST tools endpoint without API key
    response = test_client.get("/api/mcp/tools")
    assert response.status_code == 401


@pytest.mark.e2e
def test_mcp_rejects_invalid_api_key(test_client, create_user, login_user):
    """Invalid API keys starting with bow_ are rejected with 401."""
    # Setup user to ensure DB is populated
    user = create_user()
    login_user(user["email"], user["password"])

    # Try with invalid API key that starts with bow_
    response = test_client.get(
        "/api/mcp",
        headers={"X-API-Key": "bow_invalid_key_that_does_not_exist"}
    )
    assert response.status_code == 401
    assert "not authenticated" in response.json()["detail"].lower()


@pytest.mark.e2e
def test_mcp_disabled_returns_403(
    disable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """When MCP is disabled, endpoints return 403."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]
    
    # Verify the API key starts with bow_
    assert api_key.startswith("bow_"), f"API key should start with bow_, got: {api_key[:20]}..."

    # Disable MCP
    disable_mcp(user_token=user_token, org_id=org_id)

    # Verify GET returns 403
    response = test_client.get(
        "/api/mcp",
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 403, f"Expected 403, got {response.status_code}: {response.json()}"
    assert "not enabled" in response.json()["detail"].lower()

    # Verify POST returns 403
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 403


# ============================================================================
# MCP Enable/Disable Settings Tests
# ============================================================================

@pytest.mark.e2e
def test_mcp_enable_disable_toggle(
    enable_mcp,
    disable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """Test that MCP can be enabled and disabled via organization settings."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]
    
    # Verify API key format
    assert api_key.startswith("bow_"), f"API key should start with bow_, got: {api_key[:20]}..."

    # Enable MCP and verify it works
    enable_mcp(user_token=user_token, org_id=org_id)
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    # Disable MCP and verify 403
    disable_mcp(user_token=user_token, org_id=org_id)
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 403


@pytest.mark.e2e
def test_mcp_reenable_after_disable(
    enable_mcp,
    disable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """Disable then re-enable MCP, verify it works again."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_post(method):
        return test_client.post(
            "/api/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": method},
            headers={"X-API-Key": api_key}
        )

    # Enable MCP initially
    enable_mcp(user_token=user_token, org_id=org_id)
    response = mcp_post("tools/list")
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    # Disable MCP
    disable_mcp(user_token=user_token, org_id=org_id)
    response = mcp_post("tools/list")
    assert response.status_code == 403

    # Re-enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)
    response = mcp_post("tools/list")
    assert response.status_code == 200

    # Verify response is valid
    data = response.json()
    assert data["jsonrpc"] == "2.0"
    assert "result" in data
    assert "tools" in data["result"]


# ============================================================================
# MCP Protocol Tests
# ============================================================================

@pytest.mark.e2e
def test_mcp_get_server_info(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """GET /mcp returns server info (protocol version, capabilities)."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Test GET endpoint
    response = test_client.get("/api/mcp", headers={"X-API-Key": api_key})
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    data = response.json()
    assert data["jsonrpc"] == "2.0"
    assert "result" in data
    result = data["result"]
    assert result["protocolVersion"] == "2025-11-25"
    assert result["serverInfo"]["name"] == "bow"
    assert result["serverInfo"]["title"] == "Bag of Words"
    assert result["serverInfo"]["version"] == settings.PROJECT_VERSION
    assert "capabilities" in result
    assert "tools" in result["capabilities"]


@pytest.mark.e2e
def test_mcp_initialize(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """POST with `initialize` method returns handshake response."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Test initialize method
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 42, "method": "initialize"},
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    data = response.json()
    assert data["jsonrpc"] == "2.0"
    assert data["id"] == 42
    assert "result" in data
    result = data["result"]
    assert result["protocolVersion"] == "2025-11-25"
    assert result["serverInfo"]["name"] == "bow"
    assert result["serverInfo"]["title"] == "Bag of Words"
    assert result["serverInfo"]["version"] == settings.PROJECT_VERSION
    assert "capabilities" in result


# Every version the MCP spec released with the initialize handshake. A client
# asking for any of them must get it back, or clients built on an older MCP
# SDK disconnect with "Unsupported protocol version from the server".
HANDSHAKE_ERA_VERSIONS = ["2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"]


def _initialize(test_client, api_key, params):
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    if params is not None:
        body["params"] = params
    response = test_client.post("/api/mcp", json=body, headers={"X-API-Key": api_key})
    assert response.status_code == 200, response.text
    return response


@pytest.fixture
def mcp_api_key(enable_mcp, create_api_key, create_user, login_user, whoami):
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    enable_mcp(user_token=user_token, org_id=org_id)
    return create_api_key(user_token=user_token, org_id=org_id)["key"]


@pytest.mark.e2e
def test_mcp_initialize_echoes_each_supported_version(test_client, mcp_api_key):
    """The server answers initialize with the version the client asked for."""
    for version in HANDSHAKE_ERA_VERSIONS:
        response = _initialize(test_client, mcp_api_key, {
            "protocolVersion": version,
            "capabilities": {},
            "clientInfo": {"name": "older-client", "version": "1.0"},
        })
        assert response.json()["result"]["protocolVersion"] == version
        assert response.headers["MCP-Protocol-Version"] == version


@pytest.mark.e2e
@pytest.mark.parametrize("params", [
    {"protocolVersion": "2099-01-01"},
    {"protocolVersion": "2026-07-28"},
    {"protocolVersion": 20251125},
    {},
    None,
])
def test_mcp_initialize_unknown_version_gets_latest_supported(test_client, mcp_api_key, params):
    """Unknown, malformed or missing versions get our latest, never an error."""
    response = _initialize(test_client, mcp_api_key, params)
    answered = response.json()["result"]["protocolVersion"]
    assert answered in HANDSHAKE_ERA_VERSIONS
    assert answered == max(HANDSHAKE_ERA_VERSIONS)


@pytest.mark.e2e
def test_mcp_tools_list(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """POST with `tools/list` returns available tools with correct schema."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Test tools/list method
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    data = response.json()
    assert data["jsonrpc"] == "2.0"
    assert "result" in data
    assert "tools" in data["result"]

    tools = data["result"]["tools"]
    # JSON-RPC tools/list additionally filters out tools the caller can't use
    # (required_ds_permission, send_email without outbound mail; see
    # routes/mcp.py), so the count here is one lower than the unfiltered REST
    # endpoint. The caller is the org admin, so every builder and eval tool is listed.
    assert len(tools) == 36

    tool_names = [t["name"] for t in tools]
    for name in ("run_completion", "get_completion", "stop_completion", "list_models",
                 "list_reports", "get_report", "get_artifact"):
        assert name in tool_names, name
    # Eval management tools (#1696), listed for an org admin.
    for name in ("search_evals", "create_eval", "edit_eval", "run_eval",
                 "stop_eval_run", "get_eval_runs", "get_eval_run"):
        assert name in tool_names, name
    assert "create_report" in tool_names
    assert "browse_agents" in tool_names
    assert "get_context" in tool_names
    assert "inspect_data" in tool_names
    assert "create_data" in tool_names
    assert "create_artifact" in tool_names
    assert "manage_artifact_resources" in tool_names
    assert "list_instructions" in tool_names
    assert "create_instruction" in tool_names
    assert "delete_instruction" in tool_names
    assert "read_instruction" in tool_names
    assert "edit_instruction" in tool_names
    assert "describe_tables" in tool_names
    assert "edit_schema" in tool_names
    assert "list_agent_tools" in tool_names
    assert "execute_mcp" in tool_names
    assert "get_server_info" in tool_names
    # App-only tools (hidden from LLM, used by MCP App UIs)
    assert "get_visualization" in tool_names
    assert "get_artifact_data" in tool_names

    # Verify each tool has required fields
    for tool in tools:
        assert "name" in tool
        assert "description" in tool
        assert "inputSchema" in tool
        assert isinstance(tool["inputSchema"], dict)

    # Verify app-only tools have correct visibility metadata
    app_only_tools = [t for t in tools if t["name"] in ("get_visualization", "get_artifact_data")]
    for tool in app_only_tools:
        assert "_meta" in tool
        assert tool["_meta"]["ui"]["visibility"] == ["app"]


@pytest.mark.e2e
def test_mcp_create_data_preview_rows_is_an_org_setting(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami,
    get_organization_settings,
    update_organization_settings,
):
    """create_data's inline row count defaults to 1000, an admin can change it,
    and the saved value is what the MCP tool resolves."""
    from app.ai.tools.mcp.create_data import resolve_preview_limit
    from app.models.organization_settings import OrganizationSettings

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]
    enable_mcp(user_token=user_token, org_id=org_id)

    settings = get_organization_settings(user_token=user_token, org_id=org_id)
    assert settings["config"]["mcp_create_data_preview_rows"]["value"] == 1000
    assert resolve_preview_limit(OrganizationSettings(config=settings["config"]), None) == 1000

    updated = update_organization_settings(
        config={"mcp_create_data_preview_rows": {"value": 5000}},
        user_token=user_token,
        org_id=org_id,
    )
    assert updated["config"]["mcp_create_data_preview_rows"]["value"] == 5000
    saved = OrganizationSettings(
        config=get_organization_settings(user_token=user_token, org_id=org_id)["config"]
    )
    assert resolve_preview_limit(saved, None) == 5000
    assert resolve_preview_limit(saved, 20) == 20
    assert resolve_preview_limit(saved, 9000) == 5000

    # The advertised schema leaves the default to the org, not a fixed number.
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-API-Key": api_key},
    )
    create_data = next(t for t in response.json()["result"]["tools"] if t["name"] == "create_data")
    limit = create_data["inputSchema"]["properties"]["limit"]
    assert limit.get("default") is None
    int_branch = next(b for b in limit["anyOf"] if b.get("type") == "integer")
    assert int_branch["minimum"] == 1
    assert int_branch["maximum"] == 10000


@pytest.mark.e2e
def test_mcp_invalid_method(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """Unknown methods return -32601 error."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Test unknown method
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 99, "method": "unknown/method"},
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200  # JSON-RPC returns 200 with error in body

    data = response.json()
    assert data["jsonrpc"] == "2.0"
    assert data["id"] == 99
    assert "error" in data
    assert data["error"]["code"] == -32601
    assert "not found" in data["error"]["message"].lower()


@pytest.mark.e2e
def test_mcp_invalid_json(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """Malformed JSON returns -32700 parse error."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Send invalid JSON
    response = test_client.post(
        "/api/mcp",
        content="not valid json {{{",
        headers={
            "X-API-Key": api_key,
            "Content-Type": "application/json"
        }
    )
    assert response.status_code == 200  # JSON-RPC returns 200 with error

    data = response.json()
    assert data["jsonrpc"] == "2.0"
    assert "error" in data
    assert data["error"]["code"] == -32700


@pytest.mark.e2e
def test_mcp_rest_tools_endpoint(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """GET /mcp/tools REST endpoint works."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Test REST endpoint
    response = test_client.get("/api/mcp/tools", headers={"X-API-Key": api_key})
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    data = response.json()
    assert "tools" in data

    tools = data["tools"]
    assert len(tools) == 37

    tool_names = [t["name"] for t in tools]
    # Eval management tools (#1696), listed for an org admin.
    for name in ("search_evals", "create_eval", "edit_eval", "run_eval",
                 "stop_eval_run", "get_eval_runs", "get_eval_run"):
        assert name in tool_names, name
    assert "create_report" in tool_names
    assert "browse_agents" in tool_names
    assert "get_context" in tool_names
    assert "inspect_data" in tool_names
    assert "create_data" in tool_names
    assert "create_artifact" in tool_names
    assert "manage_artifact_resources" in tool_names
    assert "list_instructions" in tool_names
    assert "create_instruction" in tool_names
    assert "delete_instruction" in tool_names
    assert "read_instruction" in tool_names
    assert "edit_instruction" in tool_names
    assert "describe_tables" in tool_names
    assert "edit_schema" in tool_names
    assert "edit_artifact" in tool_names
    assert "list_agent_tools" in tool_names
    assert "execute_mcp" in tool_names
    assert "send_email" in tool_names
    # App-only tools
    assert "get_visualization" in tool_names
    assert "get_artifact_data" in tool_names


# ============================================================================
# Tool Tests - create_report
# ============================================================================

@pytest.mark.e2e
def test_mcp_create_report(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """Creates a report and returns report_id, url, data_sources."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Call create_report tool
    response = test_client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "create_report", "arguments": {"title": "Test MCP Report"}}
        },
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    data = response.json()
    assert data["jsonrpc"] == "2.0"
    assert "result" in data
    assert data["result"]["isError"] is False

    # Parse the content (it's returned as text)
    content = data["result"]["content"]
    assert len(content) == 1
    assert content[0]["type"] == "text"

    # The result is a string representation of a dict
    result_text = content[0]["text"]
    assert "report_id" in result_text
    assert "title" in result_text
    assert "Test MCP Report" in result_text
    assert "url" in result_text


@pytest.mark.e2e
def test_mcp_create_report_with_custom_title(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """Custom title is used in the created report."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Call create_report with specific title
    custom_title = "Q4 Revenue Analysis Dashboard"
    response = test_client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "create_report", "arguments": {"title": custom_title}}
        },
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200, f"Expected 200, got {response.status_code}: {response.json()}"

    data = response.json()
    assert data["result"]["isError"] is False
    result_text = data["result"]["content"][0]["text"]
    assert custom_title in result_text


@pytest.mark.e2e
def test_mcp_tools_call_missing_tool_name(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """tools/call without tool name returns error."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Call tools/call without name
    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}},
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200

    data = response.json()
    assert "error" in data
    assert data["error"]["code"] == -32602
    assert "missing" in data["error"]["message"].lower()


@pytest.mark.e2e
def test_mcp_tools_call_unknown_tool(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami
):
    """tools/call with unknown tool name returns error."""
    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Call unknown tool
    response = test_client.post(
        "/api/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "unknown_tool", "arguments": {}}
        },
        headers={"X-API-Key": api_key}
    )
    assert response.status_code == 200

    data = response.json()
    assert "error" in data
    assert data["error"]["code"] == -32602
    assert "unknown" in data["error"]["message"].lower()


# ============================================================================
# Tool Tests - get_context
# ============================================================================

@pytest.mark.e2e
def test_mcp_get_context(
    enable_mcp,
    test_client,
    create_api_key,
    install_demo_data_source,
    create_user,
    login_user,
    whoami
):
    """get_context returns data sources and tables for a report."""
    if not CHINOOK_DB_PATH.exists():
        pytest.skip(f"Chinook demo database missing at {CHINOOK_DB_PATH}")

    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_tool_call(tool_name, arguments):
        return test_client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments}
            },
            headers={"X-API-Key": api_key}
        )

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Install demo data source
    install_demo_data_source(
        demo_id="chinook",
        user_token=user_token,
        org_id=org_id,
    )
    # No need to track data_source_id - cleanup handled by run_migrations fixture

    # Create a report first
    report_response = mcp_tool_call("create_report", {"title": "Context Test Report"})
    assert report_response.status_code == 200, f"Expected 200, got {report_response.status_code}: {report_response.json()}"

    # Extract report_id from the response
    report_result_text = report_response.json()["result"]["content"][0]["text"]
    # Parse the report_id from the JSON response
    report_result = json.loads(report_result_text)
    report_id = report_result["report_id"]

    # Call get_context
    context_response = mcp_tool_call("get_context", {"report_id": report_id})
    assert context_response.status_code == 200

    data = context_response.json()
    assert data["result"]["isError"] is False

    context_text = data["result"]["content"][0]["text"]
    # Verify context contains expected data
    assert "data_sources" in context_text
    assert "Music Store" in context_text or "music store" in context_text.lower()
    # No manual cleanup needed - database reset by run_migrations fixture


@pytest.mark.e2e
@pytest.mark.parametrize("tool", ["get_context", "create_data"])
def test_mcp_tool_runs_are_indexed_when_they_finish(
    enable_mcp,
    test_client,
    create_api_key,
    create_user,
    login_user,
    whoami,
    tool,
):
    """An MCP tool call is a tracked agent run. It must be indexed for the
    monitoring explorer and the BOW source when it finishes (success or error),
    like any agent-loop run, not left for the next restart's sweep."""
    import asyncio
    import os
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]
    enable_mcp(user_token=user_token, org_id=org_id)

    def call(name, arguments):
        response = test_client.post(
            "/api/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}},
            headers={"X-API-Key": api_key},
        )
        assert response.status_code == 200, response.text
        return response.json()["result"]

    report_id = json.loads(call("create_report", {"title": "Indexed MCP run"})["content"][0]["text"])["report_id"]
    # create_data with no data source finishes as an error run; get_context as a success.
    call(tool, {"report_id": report_id, "prompt": "count rows"} if tool == "create_data" else {"report_id": report_id})

    async def runs():
        from app.models.agent_execution import AgentExecution
        url = os.environ["TEST_DATABASE_URL"].replace("sqlite://", "sqlite+aiosqlite://", 1).replace("postgresql://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(url)
        try:
            async with engine.connect() as conn:
                return (await conn.execute(
                    select(AgentExecution.status, AgentExecution.rollup_version)
                    .where(AgentExecution.report_id == report_id)
                )).all()
        finally:
            await engine.dispose()

    rows = asyncio.run(runs())
    assert rows, "the MCP call must be tracked as an agent run"
    assert all(status != "in_progress" for status, _ in rows)
    assert all(version is not None for _, version in rows)


@pytest.mark.e2e
def test_mcp_get_context_with_patterns(
    enable_mcp,
    test_client,
    create_api_key,
    install_demo_data_source,
    create_user,
    login_user,
    whoami
):
    """get_context with regex patterns filters results."""
    if not CHINOOK_DB_PATH.exists():
        pytest.skip(f"Chinook demo database missing at {CHINOOK_DB_PATH}")

    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_tool_call(tool_name, arguments):
        return test_client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments}
            },
            headers={"X-API-Key": api_key}
        )

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Install demo data source
    install_demo_data_source(
        demo_id="chinook",
        user_token=user_token,
        org_id=org_id,
    )
    # No need to track data_source_id - cleanup handled by run_migrations fixture

    # Create a report first
    report_response = mcp_tool_call("create_report", {"title": "Pattern Test Report"})
    assert report_response.status_code == 200, f"Expected 200, got {report_response.status_code}: {report_response.json()}"

    # Extract report_id
    report_result_text = report_response.json()["result"]["content"][0]["text"]
    report_result = json.loads(report_result_text)
    report_id = report_result["report_id"]

    # Call get_context with pattern filter
    context_response = mcp_tool_call("get_context", {"report_id": report_id, "patterns": ["album", "artist"]})
    assert context_response.status_code == 200

    data = context_response.json()
    assert data["result"]["isError"] is False
    # No manual cleanup needed - database reset by run_migrations fixture


# ============================================================================
# Tool Tests - inspect_data (error case only)
# ============================================================================

@pytest.mark.e2e
def test_mcp_inspect_data_no_llm(
    enable_mcp,
    test_client,
    create_api_key,
    install_demo_data_source,
    create_user,
    login_user,
    whoami
):
    """inspect_data returns error when no LLM is configured."""
    if not CHINOOK_DB_PATH.exists():
        pytest.skip(f"Chinook demo database missing at {CHINOOK_DB_PATH}")

    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_tool_call(tool_name, arguments):
        return test_client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments}
            },
            headers={"X-API-Key": api_key}
        )

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Install demo data source
    install_demo_data_source(
        demo_id="chinook",
        user_token=user_token,
        org_id=org_id,
    )
    # No need to track data_source_id - cleanup handled by run_migrations fixture

    # Create a report first
    report_response = mcp_tool_call("create_report", {"title": "Inspect Test Report"})
    assert report_response.status_code == 200, f"Expected 200, got {report_response.status_code}: {report_response.json()}"

    # Extract report_id
    report_result_text = report_response.json()["result"]["content"][0]["text"]
    report_result = json.loads(report_result_text)
    report_id = report_result["report_id"]

    # Call inspect_data - should fail due to no LLM
    inspect_response = mcp_tool_call("inspect_data", {"report_id": report_id, "prompt": "Show me all albums"})
    assert inspect_response.status_code == 200

    data = inspect_response.json()
    # The tool should return an error about no LLM configured
    # It may be in isError or in the text content
    content_text = data["result"]["content"][0]["text"]
    # Either isError is True or the content indicates an error
    assert data["result"]["isError"] is True or "error" in content_text.lower() or "no default" in content_text.lower() or "llm" in content_text.lower()
    # No manual cleanup needed - database reset by run_migrations fixture


# ============================================================================
# Tool Tests - create_data (error case only)
# ============================================================================

@pytest.mark.e2e
def test_mcp_create_data_no_llm(
    enable_mcp,
    test_client,
    create_api_key,
    install_demo_data_source,
    create_user,
    login_user,
    whoami
):
    """create_data returns error when no LLM is configured."""
    if not CHINOOK_DB_PATH.exists():
        pytest.skip(f"Chinook demo database missing at {CHINOOK_DB_PATH}")

    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_tool_call(tool_name, arguments):
        return test_client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments}
            },
            headers={"X-API-Key": api_key}
        )

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Install demo data source
    install_demo_data_source(
        demo_id="chinook",
        user_token=user_token,
        org_id=org_id,
    )
    # No need to track data_source_id - cleanup handled by run_migrations fixture

    # Create a report first
    report_response = mcp_tool_call("create_report", {"title": "Create Data Test Report"})
    assert report_response.status_code == 200, f"Expected 200, got {report_response.status_code}: {report_response.json()}"

    # Extract report_id
    report_result_text = report_response.json()["result"]["content"][0]["text"]
    report_result = json.loads(report_result_text)
    report_id = report_result["report_id"]

    # Call create_data - should fail due to no LLM
    create_response = mcp_tool_call("create_data", {"report_id": report_id, "prompt": "Show me total sales by artist"})
    assert create_response.status_code == 200

    data = create_response.json()
    # The tool should return an error about no LLM configured
    content_text = data["result"]["content"][0]["text"]
    # Either isError is True or the content indicates an error
    assert data["result"]["isError"] is True or "error" in content_text.lower() or "no default" in content_text.lower() or "llm" in content_text.lower()
    # No manual cleanup needed - database reset by run_migrations fixture


# ============================================================================
# Tool Tests - create_artifact
# ============================================================================

@pytest.mark.e2e
def test_mcp_create_artifact_no_visualizations(
    enable_mcp,
    test_client,
    create_api_key,
    install_demo_data_source,
    create_user,
    login_user,
    whoami
):
    """create_artifact returns error when no visualizations exist."""
    if not CHINOOK_DB_PATH.exists():
        pytest.skip(f"Chinook demo database missing at {CHINOOK_DB_PATH}")

    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_tool_call(tool_name, arguments):
        return test_client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments}
            },
            headers={"X-API-Key": api_key}
        )

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Install demo data source
    install_demo_data_source(
        demo_id="chinook",
        user_token=user_token,
        org_id=org_id,
    )

    # Create a report first (no visualizations yet)
    report_response = mcp_tool_call("create_report", {"title": "Artifact Test Report"})
    assert report_response.status_code == 200, f"Expected 200, got {report_response.status_code}: {report_response.json()}"

    # Extract report_id
    report_result_text = report_response.json()["result"]["content"][0]["text"]
    report_result = json.loads(report_result_text)
    report_id = report_result["report_id"]

    # Call create_artifact - should fail because no visualizations exist
    artifact_response = mcp_tool_call("create_artifact", {
        "report_id": report_id,
        "prompt": "Create a sales dashboard",
        "title": "Sales Dashboard"
    })
    assert artifact_response.status_code == 200

    data = artifact_response.json()
    content_text = data["result"]["content"][0]["text"]
    # Should indicate error about no visualizations
    assert data["result"]["isError"] is True or "no" in content_text.lower() and "visualization" in content_text.lower()


@pytest.mark.e2e
def test_mcp_create_artifact_invalid_mode(
    enable_mcp,
    test_client,
    create_api_key,
    install_demo_data_source,
    create_user,
    login_user,
    whoami
):
    """create_artifact returns error for invalid mode."""
    if not CHINOOK_DB_PATH.exists():
        pytest.skip(f"Chinook demo database missing at {CHINOOK_DB_PATH}")

    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_tool_call(tool_name, arguments):
        return test_client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments}
            },
            headers={"X-API-Key": api_key}
        )

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Install demo data source
    install_demo_data_source(
        demo_id="chinook",
        user_token=user_token,
        org_id=org_id,
    )

    # Create a report first
    report_response = mcp_tool_call("create_report", {"title": "Mode Test Report"})
    assert report_response.status_code == 200

    # Extract report_id
    report_result_text = report_response.json()["result"]["content"][0]["text"]
    report_result = json.loads(report_result_text)
    report_id = report_result["report_id"]

    # Call create_artifact with invalid mode
    artifact_response = mcp_tool_call("create_artifact", {
        "report_id": report_id,
        "prompt": "Create a dashboard",
        "mode": "invalid_mode"
    })
    assert artifact_response.status_code == 200

    data = artifact_response.json()
    content_text = data["result"]["content"][0]["text"]
    # Should indicate error about invalid mode
    assert data["result"]["isError"] is True or "invalid" in content_text.lower() or "mode" in content_text.lower()


@pytest.mark.e2e
def test_mcp_create_artifact_no_llm(
    enable_mcp,
    test_client,
    create_api_key,
    install_demo_data_source,
    create_user,
    login_user,
    whoami
):
    """create_artifact returns error when no LLM is configured (even with visualizations)."""
    if not CHINOOK_DB_PATH.exists():
        pytest.skip(f"Chinook demo database missing at {CHINOOK_DB_PATH}")

    # Setup
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]

    def mcp_tool_call(tool_name, arguments):
        return test_client.post(
            "/api/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool_name, "arguments": arguments}
            },
            headers={"X-API-Key": api_key}
        )

    # Enable MCP
    enable_mcp(user_token=user_token, org_id=org_id)

    # Install demo data source
    install_demo_data_source(
        demo_id="chinook",
        user_token=user_token,
        org_id=org_id,
    )

    # Create a report
    report_response = mcp_tool_call("create_report", {"title": "LLM Test Report"})
    assert report_response.status_code == 200

    # Extract report_id
    report_result_text = report_response.json()["result"]["content"][0]["text"]
    report_result = json.loads(report_result_text)
    report_id = report_result["report_id"]

    # Call create_artifact - will fail either due to no visualizations or no LLM
    # (depends on order of checks in the implementation)
    artifact_response = mcp_tool_call("create_artifact", {
        "report_id": report_id,
        "prompt": "Create a comprehensive sales dashboard",
        "title": "Sales Dashboard",
        "mode": "page"
    })
    assert artifact_response.status_code == 200

    data = artifact_response.json()
    content_text = data["result"]["content"][0]["text"]
    # Should indicate some error (either no LLM or no visualizations)
    assert data["result"]["isError"] is True or "error" in content_text.lower() or "no" in content_text.lower()


@pytest.mark.e2e
def test_tools_list_publishes_read_only_and_destructive_hints(
    enable_mcp, test_client, create_api_key, create_user, login_user, whoami
):
    """Clients (another BOW, Claude Desktop) decide approval from these hints."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)["organizations"][0]["id"]
    api_key = create_api_key(user_token=user_token, org_id=org_id)["key"]
    enable_mcp(user_token=user_token, org_id=org_id)

    response = test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-API-Key": api_key},
    )
    assert response.status_code == 200, response.text
    tools = {t["name"]: t for t in response.json()["result"]["tools"]}
    assert tools["get_context"]["annotations"]["readOnlyHint"] is True
    assert tools["delete_instruction"]["annotations"]["destructiveHint"] is True
    # A tool that writes declares no read-only hint, so clients treat it as a write.
    assert tools["create_instruction"].get("annotations", {}).get("readOnlyHint") is not True
