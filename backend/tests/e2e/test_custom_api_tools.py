"""
E2E tests for custom API tool connections and management.
Uses MockToolProviderClient to avoid real network calls.
"""
import pytest
from unittest.mock import patch
from tests.mocks.mock_mcp_server import MockToolProviderClient


def _setup_user(create_user, login_user, whoami):
    """Helper to create a user and get auth context."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    return token, org_id


CUSTOM_API_TOOLS = [
    {
        "name": "get_customers",
        "description": "Fetch customers with optional filters",
        "input_schema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Filter by status"},
                "limit": {"type": "integer"},
            },
        },
        "output_schema": {},
    },
    {
        "name": "get_order",
        "description": "Get order details by ID",
        "input_schema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
            },
            "required": ["order_id"],
        },
        "output_schema": {},
    },
]


def _patch_construct_client(tools=None):
    """Patch ConnectionService.construct_client to return a mock."""
    client = MockToolProviderClient(tools=tools or CUSTOM_API_TOOLS)

    async def _mock_construct(self, db, connection, current_user=None, **kwargs):
        return client

    return patch(
        "app.services.connection_service.ConnectionService.construct_client",
        _mock_construct,
    ), client


@pytest.mark.e2e
def test_create_custom_api_connection_with_endpoints(
    create_custom_api_connection, create_user, login_user, whoami
):
    """Test creating a custom API connection with endpoint definitions."""
    token, org_id = _setup_user(create_user, login_user, whoami)

    endpoints = [
        {
            "name": "get_customers",
            "method": "GET",
            "path": "/customers",
            "description": "Fetch customers",
            "parameters": [
                {"name": "status", "in": "query", "type": "string", "required": False},
            ],
        },
        {
            "name": "get_order",
            "method": "GET",
            "path": "/orders/{order_id}",
            "description": "Get order by ID",
            "parameters": [
                {"name": "order_id", "in": "path", "type": "string", "required": True},
            ],
        },
    ]

    conn = create_custom_api_connection(
        name="Customer API",
        base_url="https://api.example.com/v1",
        endpoints=endpoints,
        user_token=token,
        org_id=org_id,
    )

    assert conn["type"] == "custom_api"
    assert conn["name"] == "Customer API"


@pytest.mark.e2e
def test_custom_api_refresh_tools(
    create_custom_api_connection, refresh_connection_tools,
    create_user, login_user, whoami
):
    """Test tool discovery for custom API connections."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    conn = create_custom_api_connection(user_token=token, org_id=org_id)

    patcher, _ = _patch_construct_client()
    with patcher:
        tools = refresh_connection_tools(
            connection_id=conn["id"],
            user_token=token,
            org_id=org_id,
        )

    assert len(tools) == 2
    tool_names = {t["name"] for t in tools}
    assert "get_customers" in tool_names
    assert "get_order" in tool_names


@pytest.mark.e2e
def test_custom_api_tool_enable_disable(
    create_custom_api_connection, refresh_connection_tools,
    update_connection_tool, get_connection_tools,
    create_user, login_user, whoami
):
    """Test enabling/disabling custom API tools."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    conn = create_custom_api_connection(user_token=token, org_id=org_id)

    patcher, _ = _patch_construct_client()
    with patcher:
        tools = refresh_connection_tools(
            connection_id=conn["id"], user_token=token, org_id=org_id
        )

    # Disable get_customers
    cust_tool = next(t for t in tools if t["name"] == "get_customers")
    updated = update_connection_tool(
        connection_id=conn["id"],
        tool_id=cust_tool["id"],
        payload={"is_enabled": False},
        user_token=token,
        org_id=org_id,
    )
    assert updated["is_enabled"] is False

    # Verify via list
    all_tools = get_connection_tools(
        connection_id=conn["id"], user_token=token, org_id=org_id
    )
    cust_in_list = next(t for t in all_tools if t["name"] == "get_customers")
    assert cust_in_list["is_enabled"] is False

    # get_order should still be enabled
    order_in_list = next(t for t in all_tools if t["name"] == "get_order")
    assert order_in_list["is_enabled"] is True


@pytest.mark.e2e
def test_custom_api_tool_policy_update(
    create_custom_api_connection, refresh_connection_tools,
    update_connection_tool,
    create_user, login_user, whoami
):
    """Test updating a tool's policy."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    conn = create_custom_api_connection(user_token=token, org_id=org_id)

    patcher, _ = _patch_construct_client()
    with patcher:
        tools = refresh_connection_tools(
            connection_id=conn["id"], user_token=token, org_id=org_id
        )

    tool = tools[0]
    updated = update_connection_tool(
        connection_id=conn["id"],
        tool_id=tool["id"],
        payload={"policy": "ask"},
        user_token=token,
        org_id=org_id,
    )
    assert updated["policy"] == "ask"

    # The legacy 'confirm' value is still accepted and normalized to 'ask'.
    updated = update_connection_tool(
        connection_id=conn["id"],
        tool_id=tool["id"],
        payload={"policy": "confirm"},
        user_token=token,
        org_id=org_id,
    )
    assert updated["policy"] == "ask"


@pytest.mark.e2e
def test_custom_api_tools_persist_across_list_calls(
    create_custom_api_connection, refresh_connection_tools,
    get_connection_tools,
    create_user, login_user, whoami
):
    """Test that tools persist in the database and survive multiple list calls."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    conn = create_custom_api_connection(user_token=token, org_id=org_id)

    patcher, _ = _patch_construct_client()
    with patcher:
        refresh_connection_tools(
            connection_id=conn["id"], user_token=token, org_id=org_id
        )

    # List multiple times — should return same results
    tools1 = get_connection_tools(
        connection_id=conn["id"], user_token=token, org_id=org_id
    )
    tools2 = get_connection_tools(
        connection_id=conn["id"], user_token=token, org_id=org_id
    )

    assert len(tools1) == len(tools2)
    assert {t["id"] for t in tools1} == {t["id"] for t in tools2}


# ── User headers (config.header_injection) ─────────────────────────────────

def _connection_payload(header_injection):
    return {
        "name": "Orders API",
        "type": "custom_api",
        "config": {
            "base_url": "https://api.example.com/v1",
            "headers": {"X-Tenant": "acme"},
            "header_injection": header_injection,
            "endpoints": [{"name": "get_items", "method": "GET", "path": "/items", "parameters": []}],
        },
        "credentials": {},
        "auth_policy": "system_only",
    }


@pytest.mark.e2e
def test_custom_api_user_headers_round_trip(test_client, create_user, login_user, whoami):
    """Saved user-header rules come back on the connection, and an update that
    sends none clears them."""
    from tests.fixtures.connection_tool import _skip_network

    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    rules = [
        {"header": "X-User-Email", "source": "user.email"},
        {"header": "X-Dept", "source": "membership.attr:department"},
    ]
    with _skip_network():
        created = test_client.post("/api/connections", json=_connection_payload(rules), headers=headers)
    assert created.status_code == 200, created.text
    conn_id = created.json()["id"]

    detail = test_client.get(f"/api/connections/{conn_id}", headers=headers).json()
    assert detail["config"]["header_injection"] == rules
    assert detail["config"]["headers"] == {"X-Tenant": "acme"}

    cleared = _connection_payload([])["config"]
    with _skip_network():
        updated = test_client.put(f"/api/connections/{conn_id}", json={"config": cleared}, headers=headers)
    assert updated.status_code == 200, updated.text
    detail = test_client.get(f"/api/connections/{conn_id}", headers=headers).json()
    assert detail["config"].get("header_injection") in ([], None)


@pytest.mark.e2e
@pytest.mark.parametrize(
    "bad_rules",
    [
        [{"header": "X User Email", "source": "user.email"}],
        [{"header": "X-User-Email", "source": "user.password"}],
    ],
)
def test_custom_api_rejects_malformed_user_headers(
    test_client, create_user, login_user, whoami, bad_rules
):
    """A rule that could never be sent is refused at save, on create and on
    update, and leaves the saved connection as it was."""
    from tests.fixtures.connection_tool import _skip_network

    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    with _skip_network():
        refused = test_client.post("/api/connections", json=_connection_payload(bad_rules), headers=headers)
    assert refused.status_code == 400, refused.text
    assert refused.json()["error_code"] == "connection.user_headers_invalid"

    good = [{"header": "X-User-Email", "source": "user.email"}]
    with _skip_network():
        conn_id = test_client.post(
            "/api/connections", json=_connection_payload(good), headers=headers
        ).json()["id"]
        refused = test_client.put(
            f"/api/connections/{conn_id}",
            json={"config": _connection_payload(bad_rules)["config"]},
            headers=headers,
        )
    assert refused.status_code == 400, refused.text
    assert refused.json()["error_code"] == "connection.user_headers_invalid"
    detail = test_client.get(f"/api/connections/{conn_id}", headers=headers).json()
    assert detail["config"]["header_injection"] == good


# ── Health of a saved custom API ─────────────────────────────────────────────

class _FakeApi:
    """The HTTP boundary of a custom API: what its base URL answers the health
    probe, and which Authorization headers the probe carried."""

    def __init__(self, status=None, error=None, accepts=None):
        self.status, self.error, self.accepts = status, error, accepts
        self.authorizations = []

    def __call__(self, *args, **kwargs):  # stands in for pinned_client(...)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def head(self, url, headers=None):
        from unittest.mock import MagicMock
        authorization = (headers or {}).get("Authorization")
        self.authorizations.append(authorization)
        if self.error:
            raise self.error
        if self.accepts is not None:
            return MagicMock(status_code=200 if authorization == self.accepts else 401)
        return MagicMock(status_code=self.status)


def _probe(api):
    return patch("app.data_sources.clients.custom_api_client.pinned_client", api)


def _health_checks(test_client, conn_id, headers, times, body=None):
    results = []
    for _ in range(times):
        r = test_client.post(f"/api/connections/{conn_id}/test", headers=headers, json=body or {})
        assert r.status_code == 200, r.text
        results.append(r.json())
    return results


def _saved(test_client, conn_id, headers):
    r = test_client.get(f"/api/connections/{conn_id}", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.e2e
@pytest.mark.parametrize("base_status", [400, 401, 403, 404])
def test_custom_api_that_answers_stays_healthy(
    base_status, test_client, create_custom_api_connection, create_user, login_user, whoami,
):
    """An API whose base URL answers with an error status, as one with no
    resource there does, is reachable: repeated health checks keep it up."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    conn = create_custom_api_connection(user_token=token, org_id=org_id)

    with _probe(_FakeApi(status=base_status)):
        results = _health_checks(test_client, conn["id"], headers, times=5)

    assert all(r["success"] and r["warning"] for r in results)
    assert str(base_status) in results[-1]["message"]
    saved = _saved(test_client, conn["id"], headers)
    assert saved["is_active"] is True
    assert saved["last_connection_status"] == "success"


@pytest.mark.e2e
@pytest.mark.parametrize("outage", [{"status": 503}, {"error": RuntimeError("connection refused")}])
def test_custom_api_that_does_not_answer_is_taken_down(
    outage, test_client, create_custom_api_connection, create_user, login_user, whoami,
):
    """A server error or no answer at all is still an outage."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    conn = create_custom_api_connection(user_token=token, org_id=org_id)

    with _probe(_FakeApi(**outage)):
        results = _health_checks(test_client, conn["id"], headers, times=5)

    assert not any(r["success"] or r["warning"] for r in results)
    saved = _saved(test_client, conn["id"], headers)
    assert saved["is_active"] is False
    assert saved["last_connection_status"] == "not_connected"


@pytest.mark.e2e
def test_custom_api_edit_test_uses_saved_credentials(test_client, create_user, login_user, whoami):
    """Testing unsaved settings of a saved connection with the credential
    fields left blank signs in with the saved credentials."""
    import base64
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    expected = "Basic " + base64.b64encode(b"svc-user:s3cret").decode()
    api = _FakeApi(accepts=expected)
    config = {"base_url": "https://api.example.com/v1", "auth_type": "basic", "endpoints": [
        {"name": "create_item", "method": "POST", "path": "/items", "description": "Create", "parameters": []},
    ]}
    with _probe(api):
        created = test_client.post("/api/connections", headers=headers, json={
            "name": "Basic API", "type": "custom_api", "config": config,
            "credentials": {"username": "svc-user", "password": "s3cret"}, "auth_policy": "system_only",
        })
        assert created.status_code == 200, created.text
        edited = {**config, "base_url": "https://api.example.com/v2"}
        result = _health_checks(test_client, created.json()["id"], headers, times=1, body={"config": edited})[0]

    assert result["success"] is True and result["warning"] is False
    assert api.authorizations[-1] == expected


@pytest.mark.e2e
def test_testing_unsaved_settings_leaves_the_saved_connection_alone(
    test_client, create_custom_api_connection, create_user, login_user, whoami,
):
    """Trying other settings says nothing about the saved ones, whichever way
    the try goes; saving settings that work brings a down connection back."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    conn = create_custom_api_connection(user_token=token, org_id=org_id)
    config = _saved(test_client, conn["id"], headers)["config"]
    edited = {"config": {**config, "base_url": "https://elsewhere.example.com"}}

    def health():
        saved = _saved(test_client, conn["id"], headers)
        return saved["is_active"], saved["last_connection_status"]

    with _probe(_FakeApi(status=200)):
        _health_checks(test_client, conn["id"], headers, times=1, body={"config": config})
    assert health() == (True, "success")  # unchanged settings are a health check
    with _probe(_FakeApi(error=RuntimeError("no such host"))):
        tried = _health_checks(test_client, conn["id"], headers, times=5, body=edited)
        tried += _health_checks(test_client, conn["id"], headers, times=5, body={"credentials": {"token": "other"}})
    assert not any(r["success"] for r in tried)
    assert health() == (True, "success")

    with _probe(_FakeApi(status=503)):
        _health_checks(test_client, conn["id"], headers, times=5)
    assert health() == (False, "not_connected")
    with _probe(_FakeApi(status=200)):
        assert _health_checks(test_client, conn["id"], headers, times=1, body=edited)[0]["success"]
        assert health() == (False, "not_connected")
        r = test_client.put(f"/api/connections/{conn['id']}", json=edited, headers=headers)
        assert r.status_code == 200, r.text
    assert health() == (True, "success")


def _endpoint(name, method="GET", path="/items"):
    return {"name": name, "method": method, "path": path, "description": name, "parameters": []}


@pytest.mark.e2e
def test_renaming_a_custom_api_tool_keeps_its_rules(
    test_client, create_custom_api_connection, create_domain_from_connection, create_user, login_user, whoami,
):
    """Switched off and restricted on the connection, on an agent and by a
    person, a tool stays so under its new name. A tool that is really new, or
    whose endpoint two tools share, starts with the defaults."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    before = [_endpoint("list_items"), _endpoint("twin_a", path="/twin"), _endpoint("twin_b", path="/twin")]
    conn = create_custom_api_connection(endpoints=before, user_token=token, org_id=org_id)
    agent = create_domain_from_connection(name="Items", connection_id=conn["id"], user_token=token, org_id=org_id)

    def tools():
        r = test_client.get(f"/api/data_sources/{agent['id']}/tools", headers=headers)
        assert r.status_code == 200, r.text
        return {t["name"]: t for t in r.json()}

    for tool in tools().values():
        url = f"/api/data_sources/{agent['id']}/tools/{tool['id']}"
        assert test_client.put(url, json={"is_enabled": False, "policy": "ask"}, headers=headers).status_code == 200
        assert test_client.put(f"{url}/my_policy", json={"policy": "deny"}, headers=headers).status_code == 200
    config = _saved(test_client, conn["id"], headers)["config"]
    after = [_endpoint("browse_items"), _endpoint("twin_c", path="/twin"), _endpoint("twin_d", path="/twin"),
             _endpoint("create_item", "POST")]
    with _probe(_FakeApi(status=200)):
        r = test_client.put(f"/api/connections/{conn['id']}", json={"config": {**config, "endpoints": after}},
                            headers=headers)
    assert r.status_code == 200, r.text

    now = tools()
    assert set(now) == {"browse_items", "twin_c", "twin_d", "create_item"}
    renamed = now.pop("browse_items")
    assert (renamed["is_enabled"], renamed["policy"], renamed["user_policy"]) == (False, "ask", "deny")
    assert all(t["is_enabled"] and not t["has_overlay"] and t["user_policy"] is None for t in now.values())


def _forget_authored_policies(alembic_config):
    """Leave every tool as one saved before the endpoint's policy was recorded."""
    from sqlalchemy import create_engine, select
    from app.models.connection_tool import ConnectionTool

    table = ConnectionTool.__table__
    engine = create_engine(alembic_config.get_main_option("sqlalchemy.url"))
    with engine.begin() as conn:
        for row in conn.execute(select(table.c.id, table.c.metadata_json)).all():
            kept = {k: v for k, v in (row.metadata_json or {}).items() if k in ("method", "path")}
            conn.execute(table.update().where(table.c.id == row.id).values(metadata_json=kept))
    engine.dispose()


@pytest.mark.e2e
@pytest.mark.parametrize("saved_before", [False, True])
def test_the_latest_policy_of_a_custom_api_tool_stands(
    saved_before, test_client, alembic_config, create_custom_api_connection, create_domain_from_connection,
    create_user, login_user, whoami,
):
    """The endpoint's Allow and the connection's Tools tab write one policy. A
    rename, another edit or a refresh is not a choice of policy: a later,
    locked Deny stays. Changing the endpoint's own setting is one."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    conn = create_custom_api_connection(
        endpoints=[{**_endpoint("list_items"), "confirm": False}], user_token=token, org_id=org_id)
    agent = create_domain_from_connection(name="Items", connection_id=conn["id"], user_token=token, org_id=org_id)
    config = _saved(test_client, conn["id"], headers)["config"]

    def state():
        [tool] = test_client.get(f"/api/data_sources/{agent['id']}/tools", headers=headers).json()
        return tool["name"], tool["policy_locked"], tool["effective_policy"]

    def save(**endpoint):
        with _probe(_FakeApi(status=200)):
            r = test_client.put(f"/api/connections/{conn['id']}", headers=headers,
                                json={"config": {**config, "endpoints": [{**_endpoint("browse_items"), **endpoint}]}})
        assert r.status_code == 200, r.text

    def refresh():
        with _probe(_FakeApi(status=200)):
            r = test_client.post(f"/api/connections/{conn['id']}/refresh-tools", headers=headers)
        assert r.status_code == 200, r.text

    assert state() == ("list_items", False, "allow")
    [tool] = test_client.get(f"/api/data_sources/{agent['id']}/tools", headers=headers).json()
    r = test_client.put(f"/api/connections/{conn['id']}/tools/{tool['id']}", headers=headers,
                        json={"policy": "deny", "policy_locked": True})
    assert r.status_code == 200, r.text
    if saved_before:
        _forget_authored_policies(alembic_config)
        refresh()
        assert state() == ("list_items", True, "deny")
        _forget_authored_policies(alembic_config)

    save(confirm=False)
    assert state() == ("browse_items", True, "deny")
    save(confirm=False, description="Items, newest first")
    refresh()
    assert state() == ("browse_items", True, "deny")

    save(confirm=True)
    assert state() == ("browse_items", True, "ask")
    save(confirm=False)
    assert state() == ("browse_items", True, "allow")


@pytest.mark.e2e
def test_a_policy_edit_on_a_tool_saved_before_it_was_recorded_applies(
    test_client, alembic_config, create_custom_api_connection, create_user, login_user, whoami, get_connection_tools,
):
    """The first edit after the upgrade is recognised as one."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    conn = create_custom_api_connection(
        endpoints=[{**_endpoint("list_items"), "confirm": False}], user_token=token, org_id=org_id)
    config = _saved(test_client, conn["id"], headers)["config"]
    _forget_authored_policies(alembic_config)
    with _probe(_FakeApi(status=200)):
        r = test_client.put(f"/api/connections/{conn['id']}", headers=headers,
                            json={"config": {**config, "endpoints": [{**_endpoint("list_items"), "confirm": True}]}})
    assert r.status_code == 200, r.text
    [tool] = get_connection_tools(connection_id=conn["id"], user_token=token, org_id=org_id)
    assert tool["policy"] == "ask"


@pytest.mark.e2e
def test_refreshing_tools_of_a_server_that_does_not_answer_says_so_and_keeps_them(
    test_client, create_custom_api_connection, refresh_connection_tools, create_user, login_user, whoami,
):
    """An unreachable server is its own state, not a server error of ours:
    the caller gets the reason, and the tools found earlier stay."""
    token, org_id = _setup_user(create_user, login_user, whoami)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    conn = create_custom_api_connection(user_token=token, org_id=org_id)
    patcher, _ = _patch_construct_client()
    with patcher:
        before = refresh_connection_tools(connection_id=conn["id"], user_token=token, org_id=org_id)

    class _Down:
        async def alist_tools(self, *a, **k):
            raise ConnectionError("All connection attempts failed")

        def list_tools(self, *a, **k):
            raise ConnectionError("All connection attempts failed")

    async def _construct(self, db, connection, current_user=None, **kwargs):
        return _Down()

    with patch("app.services.connection_service.ConnectionService.construct_client", _construct):
        r = test_client.post(f"/api/connections/{conn['id']}/refresh-tools", headers=headers)
    assert r.status_code == 502, r.text
    assert "All connection attempts failed" in r.json()["detail"]
    after = test_client.get(f"/api/connections/{conn['id']}/tools", headers=headers).json()
    assert {t["name"] for t in after} == {t["name"] for t in before}
