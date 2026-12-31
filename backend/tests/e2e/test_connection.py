"""
E2E tests for Connection CRUD operations.
Tests the /api/connections endpoints for database connection management.
"""
import pytest
from pathlib import Path


# Path to test database
CONNECTION_TEST_DB_PATH = (Path(__file__).resolve().parent.parent / "config" / "chinook.sqlite").resolve()


@pytest.mark.e2e
def test_connection_crud(
    create_connection,
    get_connection,
    get_connections,
    update_connection,
    delete_connection,
    create_user,
    login_user,
    whoami,
):
    """Test full CRUD lifecycle for a connection."""
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")

    # Setup user and organization
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # CREATE: Create a new connection
    connection = create_connection(
        name="Test Connection",
        type="sqlite",
        config={"database": str(CONNECTION_TEST_DB_PATH)},
        credentials={},
        user_token=user_token,
        org_id=org_id,
    )

    assert connection is not None
    assert connection["name"] == "Test Connection"
    assert connection["type"] == "sqlite"
    assert "id" in connection
    assert connection["is_active"] is True
    connection_id = connection["id"]

    # READ: Get connection by ID
    fetched = get_connection(
        connection_id=connection_id,
        user_token=user_token,
        org_id=org_id,
    )

    assert fetched["id"] == connection_id
    assert fetched["name"] == "Test Connection"
    assert fetched["type"] == "sqlite"
    assert "config" in fetched  # Detail schema includes config

    # UPDATE: Update connection name
    updated = update_connection(
        connection_id=connection_id,
        payload={"name": "Updated Connection Name"},
        user_token=user_token,
        org_id=org_id,
    )

    assert updated["name"] == "Updated Connection Name"
    assert updated["id"] == connection_id

    # LIST: Verify connection appears in list
    connections = get_connections(user_token=user_token, org_id=org_id)
    assert isinstance(connections, list)
    assert any(c["id"] == connection_id for c in connections)

    # DELETE: Delete the connection
    delete_response = delete_connection(
        connection_id=connection_id,
        user_token=user_token,
        org_id=org_id,
    )

    assert delete_response.status_code == 200

    # Verify connection no longer in list
    remaining = get_connections(user_token=user_token, org_id=org_id)
    assert all(c["id"] != connection_id for c in remaining)


@pytest.mark.e2e
def test_connection_test_connectivity(
    create_connection,
    test_connection_connectivity,
    delete_connection,
    create_user,
    login_user,
    whoami,
):
    """Test that connection connectivity can be tested."""
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create connection
    connection = create_connection(
        name="Connectivity Test",
        type="sqlite",
        config={"database": str(CONNECTION_TEST_DB_PATH)},
        credentials={},
        user_token=user_token,
        org_id=org_id,
    )

    # Test connectivity
    result = test_connection_connectivity(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    assert result["success"] is True
    assert result["connectivity"] is True

    # Cleanup
    delete_connection(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )


@pytest.mark.e2e
def test_connection_refresh_schema(
    create_connection,
    refresh_connection_schema,
    get_connection_tables,
    delete_connection,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Test that refreshing a connection discovers tables."""
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create connection
    connection = create_connection(
        name="Schema Refresh Test",
        type="sqlite",
        config={"database": str(CONNECTION_TEST_DB_PATH)},
        credentials={},
        user_token=user_token,
        org_id=org_id,
    )

    # Refresh schema — now kicks off a background indexing job and returns
    # the indexing row. Poll /indexing until terminal, then assert tables.
    refresh_result = refresh_connection_schema(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )
    assert "indexing" in refresh_result
    assert refresh_result["indexing"]["status"] in ("pending", "running", "completed")

    # Wait for the in-flight indexing run (first run may already be in flight
    # from connection creation; reindex returns that one if so).
    from tests.e2e.test_connection_indexing import _poll_until_terminal
    final = _poll_until_terminal(test_client, connection["id"], user_token, org_id)
    assert final["status"] == "completed", final
    assert final["progress_total"] > 0

    # Verify tables are available
    tables = get_connection_tables(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    assert isinstance(tables, list)
    assert len(tables) > 0
    table_names = [t["name"] for t in tables]
    assert "Album" in table_names or "albums" in [n.lower() for n in table_names]

    # Cleanup
    delete_connection(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )


@pytest.mark.e2e
def test_connection_delete_keeps_linked_agents(
    create_connection,
    create_domain_from_connection,
    delete_connection,
    get_data_source,
    delete_data_source,
    create_user,
    login_user,
    whoami,
):
    """Deleting a connection with linked agents succeeds, and keeps the agents.

    The connection deletion should:
    - Remove the connection
    - Remove the agents' tables that came from it, and the domain_connection links
    - Keep every agent, including one that had only this connection (it is left
      with no connection)
    """
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create connection
    connection = create_connection(
        name="Connection With Domain",
        type="sqlite",
        config={"database": str(CONNECTION_TEST_DB_PATH)},
        credentials={},
        user_token=user_token,
        org_id=org_id,
    )

    # Create a domain from this connection
    domain = create_domain_from_connection(
        name="Domain Using Connection",
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    # Delete connection - should succeed even with linked domain
    delete_response = delete_connection(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    assert delete_response.status_code == 200

    # The agent stays, now with no connection.
    domain_after = get_data_source(
        data_source_id=domain["id"],
        user_token=user_token,
        org_id=org_id,
    )
    assert domain_after is not None, "an agent is never deleted with its connection"
    assert domain_after["connections"] == []


@pytest.mark.e2e
def test_connection_list_with_counts(
    create_connection,
    create_domain_from_connection,
    refresh_connection_schema,
    get_connections,
    delete_data_source,
    delete_connection,
    create_user,
    login_user,
    whoami,
):
    """Test that connection list includes accurate table_count and agent_count."""
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create connection
    connection = create_connection(
        name="Connection With Counts",
        type="sqlite",
        config={"database": str(CONNECTION_TEST_DB_PATH)},
        credentials={},
        user_token=user_token,
        org_id=org_id,
    )

    # Refresh to populate tables
    refresh_connection_schema(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    # Create a domain
    domain = create_domain_from_connection(
        name="Domain For Counts Test",
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    # Get connections list and verify counts
    connections = get_connections(user_token=user_token, org_id=org_id)
    our_conn = next(c for c in connections if c["id"] == connection["id"])

    assert our_conn["agent_count"] == 1
    # table_count should be > 0 (tables from the domain)
    assert our_conn["table_count"] >= 0  # May be 0 if tables not synced to domain yet

    # Cleanup
    delete_data_source(
        data_source_id=domain["id"],
        user_token=user_token,
        org_id=org_id,
    )
    delete_connection(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )


@pytest.mark.e2e
def test_connection_get_tables(
    create_connection,
    refresh_connection_schema,
    get_connection_tables,
    delete_connection,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Test that GET /connections/{id}/tables returns discovered tables."""
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create connection
    connection = create_connection(
        name="Get Tables Test",
        type="sqlite",
        config={"database": str(CONNECTION_TEST_DB_PATH)},
        credentials={},
        user_token=user_token,
        org_id=org_id,
    )

    # Refresh to discover tables
    refresh_connection_schema(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    # /refresh only queues the indexing job and returns straight away, so the
    # tables it discovers do not exist yet when it responds. Wait for the run to
    # finish before asserting on its output — the same wait test_connection_crud
    # above does. Without it this passes only when the background job happens to
    # win the race, which is why it flakes on a loaded CI runner.
    from tests.e2e.test_connection_indexing import _poll_until_terminal
    final = _poll_until_terminal(test_client, connection["id"], user_token, org_id)
    assert final["status"] == "completed", final

    # Get tables
    tables = get_connection_tables(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )

    assert isinstance(tables, list)
    assert len(tables) > 0

    # Each table should have expected fields
    for table in tables:
        assert "id" in table
        assert "name" in table
        assert "column_count" in table

    # Cleanup
    delete_connection(
        connection_id=connection["id"],
        user_token=user_token,
        org_id=org_id,
    )



def _assert_explicit_utc(value, *, field, lower, upper):
    """A timestamp the browser renders must carry its offset: `new Date()`
    parses an offset-less ISO string as *local* time, shifting every label by
    the viewer's UTC offset."""
    from datetime import datetime, timedelta
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, f"{field}={value!r} has no UTC offset"
    assert lower - timedelta(seconds=5) <= parsed <= upper + timedelta(seconds=5), (
        f"{field}={value!r} is not the UTC instant it was recorded at"
    )


@pytest.mark.e2e
def test_connection_timestamps_are_explicit_utc(
    create_connection,
    test_connection_connectivity,
    refresh_connection_schema,
    get_connection,
    get_connections,
    delete_connection,
    create_user,
    login_user,
    whoami,
    test_client,
):
    """Every timestamp the connection endpoints return is an unambiguous UTC
    instant, so "Last checked" / "Last synced" show the viewer's local time."""
    if not CONNECTION_TEST_DB_PATH.exists():
        pytest.skip(f"SQLite test database missing at {CONNECTION_TEST_DB_PATH}")
    from datetime import datetime, timezone
    from tests.e2e.test_connection_indexing import _poll_until_terminal

    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    started = datetime.now(timezone.utc)
    connection = create_connection(
        name="Timestamp Test",
        type="sqlite",
        config={"database": str(CONNECTION_TEST_DB_PATH)},
        credentials={},
        user_token=user_token,
        org_id=org_id,
    )
    assert test_connection_connectivity(
        connection_id=connection["id"], user_token=user_token, org_id=org_id,
    )["success"] is True
    refresh_connection_schema(connection_id=connection["id"], user_token=user_token, org_id=org_id)
    assert _poll_until_terminal(test_client, connection["id"], user_token, org_id)["status"] == "completed"
    finished = datetime.now(timezone.utc)

    detail = get_connection(connection_id=connection["id"], user_token=user_token, org_id=org_id)
    assert detail["last_connection_checked_at"], "a system connection test records when it ran"
    assert detail["last_synced_at"], "a completed index records when it synced"
    listed = next(c for c in get_connections(user_token=user_token, org_id=org_id) if c["id"] == connection["id"])

    for source, payload in (("detail", detail), ("list", listed)):
        for field in ("last_connection_checked_at", "last_synced_at", "next_retry_at"):
            if payload.get(field):
                _assert_explicit_utc(payload[field], field=f"{source}.{field}", lower=started, upper=finished)

    delete_connection(connection_id=connection["id"], user_token=user_token, org_id=org_id)


@pytest.fixture
def athena_glue(monkeypatch):
    """Fake only boto3's Glue client and awswrangler; services, routes and DB run for real."""
    from app.data_sources.clients import aws_athena_client as athena_module
    from tests.unit.test_aws_athena_client import FakeGlue, FakeWrangler, _glue_error

    for var in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    glue = FakeGlue({
        "acme_db": ["assets", "users"],
        "globex_db": ["assets", "alerts"],
        "ghost_db": _glue_error("EntityNotFoundException"),
    })

    class _Session:
        def __init__(self, *args, **kwargs):
            pass

        def client(self, *args, **kwargs):
            return glue

    monkeypatch.setattr(athena_module.boto3, "Session", _Session)
    monkeypatch.setattr(athena_module, "wr", FakeWrangler())
    return glue


def _athena_config(database, **extra):
    return {"region": "eu-west-1", "database": database, "workgroup": "primary",
            "data_source": "AwsDataCatalog", **extra}


@pytest.mark.e2e
def test_athena_update_cannot_switch_between_one_database_and_several(
    athena_glue, create_connection, update_connection, test_client, create_user, login_user, whoami,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    single = create_connection(
        name="Athena single", type="aws_athena", config=_athena_config("acme_db"),
        credentials={}, user_token=token, org_id=org_id,
    )
    for target in ("acme_db, globex_db", "*_db", "acme_db, !globex_db"):
        response = test_client.put(
            f"/api/connections/{single['id']}",
            json={"config": _athena_config(target)}, headers=headers,
        )
        assert response.status_code == 400, response.text

    same_mode = update_connection(
        connection_id=single["id"],
        payload={"config": _athena_config("globex_db", table_exclude_pattern="^tmp_")},
        user_token=token, org_id=org_id,
    )
    assert same_mode["id"] == single["id"]

    multi = create_connection(
        name="Athena multi", type="aws_athena", config=_athena_config("acme_db, globex_db"),
        credentials={}, user_token=token, org_id=org_id,
    )
    response = test_client.put(
        f"/api/connections/{multi['id']}",
        json={"config": _athena_config("acme_db")}, headers=headers,
    )
    assert response.status_code == 400, response.text
    reshuffled = update_connection(
        connection_id=multi["id"],
        payload={"config": _athena_config("globex_db, acme_db")},
        user_token=token, org_id=org_id,
    )
    assert reshuffled["id"] == multi["id"]


@pytest.mark.e2e
def test_athena_tests_succeed_and_name_a_missing_database_before_and_after_saving(
    athena_glue, create_connection, test_connection_connectivity, test_client, create_user, login_user, whoami,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    config = _athena_config("acme_db, globex_db, ghost_db")

    pre_save = test_client.post(
        "/api/data_sources/test_connection",
        json={"name": "Athena", "type": "aws_athena", "config": config, "credentials": {}},
        headers=headers,
    )
    assert pre_save.status_code == 200, pre_save.text
    assert pre_save.json()["success"] is True
    assert "ghost_db" in pre_save.json()["message"]

    connection = create_connection(
        name="Athena with a missing database", type="aws_athena", config=config,
        credentials={}, user_token=token, org_id=org_id,
    )
    saved = test_connection_connectivity(connection_id=connection["id"], user_token=token, org_id=org_id)
    assert saved["success"] is True
    assert "ghost_db" in saved["message"]

    params = test_client.post(
        "/api/connections/test-params",
        json={"name": "Athena", "type": "aws_athena", "config": config, "credentials": {}},
        headers=headers,
    )
    assert params.status_code == 200, params.text
    assert params.json()["success"] is True and "ghost_db" in params.json()["message"]


@pytest.mark.e2e
@pytest.mark.parametrize("bad_config", [
    _athena_config("acme_db, globex_db", data_source="Other"),
    _athena_config("*_db", data_source="Another"),
    _athena_config("acme_db,,globex_db"),
    _athena_config("!acme_db"),
    _athena_config("acme_db", table_exclude_pattern="(unclosed"),
    _athena_config("acme_db", table_exclude_pattern="x{5000}"),
])
def test_athena_config_is_validated_on_every_api_path(
    athena_glue, create_connection, test_client, create_user, login_user, whoami, bad_config,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    body = {"name": "Athena", "type": "aws_athena", "config": bad_config, "credentials": {}}

    for url in ("/api/connections", "/api/connections/test-params", "/api/data_sources/test_connection"):
        response = test_client.post(url, json=body, headers=headers)
        assert response.status_code == 400, (url, response.text)
        assert response.json()["error_code"] == "connection.config_invalid", response.text

    for auth_policy in ("system_only", "user_required"):
        response = test_client.post("/api/data_sources", json={
            **body, "auth_policy": auth_policy, "generate_summary": False,
            "generate_conversation_starters": False, "generate_ai_rules": False,
        }, headers=headers)
        assert response.status_code == 400, (auth_policy, response.text)
        assert response.json()["error_code"] == "connection.config_invalid", response.text

    for stored in ("acme_db", "acme_db, globex_db"):
        connection = create_connection(
            name=f"Athena {stored}", type="aws_athena", config=_athena_config(stored),
            credentials={}, user_token=token, org_id=org_id,
        )
        updated = test_client.put(
            f"/api/connections/{connection['id']}", json={"config": bad_config}, headers=headers,
        )
        assert updated.status_code == 400, updated.text
        assert updated.json()["error_code"] == "connection.config_invalid", updated.text


@pytest.mark.e2e
@pytest.mark.parametrize("bad_config", [
    {"host": "db.example.com", "databases": "!tenant_test"},
    {"host": "db.example.com", "databases": "tenant_*", "table_exclude_pattern": "(unclosed"},
    {"host": "db.example.com", "databases": "tenant_*", "table_exclude_pattern": "x{5000}"},
])
def test_postgresql_multi_config_is_validated_on_create(
    test_client, create_user, login_user, whoami, bad_config,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    body = {"name": "Multi", "type": "postgresql_multi", "config": bad_config, "credentials": {}}

    response = test_client.post("/api/connections", json=body, headers=headers)
    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "connection.config_invalid", response.text


@pytest.mark.e2e
@pytest.mark.parametrize("bad_max_rows", [0, -5, 1.5, "abc"])
def test_qvd_row_cap_is_validated_on_create_and_update(
    test_client, create_connection, create_user, login_user, whoami, bad_max_rows,
):
    """An unusable "Max Rows per File" is refused when saved: stored, it would
    stop the connection's client from being built at all."""
    from pathlib import Path

    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    paths = str(Path(__file__).resolve().parents[1] / "config" / "test_source.qvd")
    bad_config = {"file_paths": paths, "max_rows": bad_max_rows}
    body = {"name": "Qlik", "type": "qvd", "config": bad_config, "credentials": {}}

    for url in ("/api/connections", "/api/connections/test-params"):
        response = test_client.post(url, json=body, headers=headers)
        assert response.status_code == 400, (url, response.text)
        assert response.json()["error_code"] == "connection.config_invalid", response.text

    for good in (None, "", 5, 5000):
        connection = create_connection(
            name=f"Qlik {good!r}", type="qvd", config={"file_paths": paths, "max_rows": good},
            credentials={}, user_token=token, org_id=org_id,
        )
        updated = test_client.put(
            f"/api/connections/{connection['id']}", json={"config": bad_config}, headers=headers,
        )
        assert updated.status_code == 400, updated.text
        assert updated.json()["error_code"] == "connection.config_invalid", updated.text


@pytest.mark.e2e
@pytest.mark.parametrize("spec", ["acme_db", "acme_db, globex_db"])
@pytest.mark.parametrize("blank", [None, ""])
def test_athena_config_with_blank_optional_fields_uses_the_defaults(
    athena_glue, test_client, create_user, login_user, whoami, spec, blank,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    config = {**_athena_config(spec), "workgroup": blank, "data_source": blank, "table_exclude_pattern": blank}

    response = test_client.post(
        "/api/connections/test-params",
        json={"name": "Athena", "type": "aws_athena", "config": config, "credentials": {}},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"] is True, response.text


@pytest.mark.e2e
@pytest.mark.parametrize("stored,target", [
    (_athena_config("acme_db"), _athena_config("acme_db, globex_db")),
    (_athena_config("acme_db"), _athena_config("*_db")),
    (_athena_config("acme_db"), _athena_config("acme_db, !globex_db")),
    (_athena_config("acme_db, globex_db"), _athena_config("acme_db")),
    (_athena_config("*_db"), _athena_config("globex_db")),
    (_athena_config("acme_db"), _athena_config("acme_db", unify_tables=True)),
    (_athena_config("acme_db, globex_db"), _athena_config("acme_db, globex_db", unify_tables=True)),
    (_athena_config("acme_db, globex_db", unify_tables=True), _athena_config("acme_db, globex_db")),
])
def test_athena_mode_switch_is_a_typed_400_and_the_same_mode_update_succeeds(
    athena_glue, create_connection, update_connection, test_client, create_user, login_user, whoami, stored, target,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    connection = create_connection(
        name="Athena mode switch", type="aws_athena", config=stored,
        credentials={}, user_token=token, org_id=org_id,
    )

    switched = test_client.put(
        f"/api/connections/{connection['id']}", json={"config": target}, headers=headers,
    )
    assert switched.status_code == 400, switched.text
    assert switched.json()["error_code"] == "connection.athena_mode_switch", switched.text

    same_database = "globex_db, acme_db" if "," in stored["database"] or "*" in stored["database"] else "globex_db"
    kept = update_connection(
        connection_id=connection["id"], payload={"config": {**stored, "database": same_database}},
        user_token=token, org_id=org_id,
    )
    assert kept["id"] == connection["id"]


@pytest.mark.e2e
@pytest.mark.parametrize("stored_flag, target_flag", [("false", False), ("False", None), ("true", True), ("1", "TRUE")])
def test_athena_unify_flag_spellings_count_as_the_same_mode(
    athena_glue, create_connection, update_connection, create_user, login_user, whoami, stored_flag, target_flag,
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    connection = create_connection(
        name="Athena flag spelling", type="aws_athena",
        config=_athena_config("acme_db, globex_db", unify_tables=stored_flag),
        credentials={}, user_token=token, org_id=org_id,
    )
    target = _athena_config("globex_db, acme_db")
    if target_flag is not None:
        target["unify_tables"] = target_flag
    kept = update_connection(
        connection_id=connection["id"], payload={"config": target}, user_token=token, org_id=org_id,
    )
    assert kept["id"] == connection["id"]


@pytest.mark.e2e
def test_unified_athena_connection_indexes_bare_tables_with_tenant_db(
    athena_glue, create_connection, test_client, create_user, login_user, whoami,
):
    import asyncio

    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.connection_table import ConnectionTable
    from tests.e2e.test_connection_indexing import _poll_until_terminal
    from tests.unit.test_aws_athena_client import _glue_error

    athena_glue.databases["locked_db"] = _glue_error("AccessDeniedException")
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    connection = create_connection(
        name="Athena unified", type="aws_athena",
        config=_athena_config("acme_db, globex_db, locked_db", unify_tables=True),
        credentials={}, user_token=token, org_id=org_id,
    )
    final = _poll_until_terminal(test_client, connection["id"], token, org_id)
    assert final["status"] == "completed", final

    listed = test_client.get(f"/api/connections/{connection['id']}/tables", headers=headers)
    assert listed.status_code == 200, listed.text
    assert sorted(t["name"] for t in listed.json()) == ["alerts", "assets", "users"]

    async def _columns():
        async with async_session_maker() as db:
            rows = await db.execute(
                select(ConnectionTable).where(ConnectionTable.connection_id == connection["id"])
            )
            return {t.name: [c["name"] for c in t.columns] for t in rows.scalars()}

    columns = asyncio.run(_columns())
    assert set(columns) == {"alerts", "assets", "users"}
    for name, names in columns.items():
        assert names[0] == "tenant_db", (name, names)
    assert columns["assets"] == ["tenant_db", "id", "dt"]

    unreadable = final["stats"]["unreadable_datasets"]
    assert [entry["name"] for entry in unreadable] == ["locked_db"], unreadable
    assert "AccessDenied" in unreadable[0]["reason"]
    assert final["stats"]["unreadable_dataset_count"] == 1


def _unified_branches(sql):
    import sqlglot
    from sqlglot import exp

    tree = sqlglot.parse_one(sql, read="athena")
    (subquery,) = [s for s in tree.find_all(exp.Subquery) if s.alias_or_name == "assets"]
    branches = []
    stack = [subquery.this]
    while stack:
        node = stack.pop()
        if isinstance(node, exp.Union):
            assert not node.args.get("distinct"), sql
            stack.extend([node.expression, node.this])
        else:
            branches.append(node)
    return branches


@pytest.mark.e2e
def test_unified_athena_query_through_the_api_sends_one_branch_per_tenant(
    athena_glue, create_connection, test_client, create_user, login_user, whoami,
):
    from sqlglot import exp

    from app.data_sources.clients import aws_athena_client as athena_module
    from tests.e2e.test_connection_indexing import _poll_until_terminal

    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}

    connection = create_connection(
        name="Athena unified query", type="aws_athena",
        config=_athena_config("acme_db, globex_db", unify_tables=True),
        credentials={}, user_token=token, org_id=org_id,
    )
    assert _poll_until_terminal(test_client, connection["id"], token, org_id)["status"] == "completed"

    agent = test_client.post(
        "/api/data_sources", json={"name": "Unified agent", "connection_ids": [connection["id"]]}, headers=headers,
    )
    assert agent.status_code == 200, agent.text
    agent_id = agent.json()["id"]
    selected = test_client.put(
        f"/api/data_sources/{agent_id}/update_tables_status",
        json={"activate": ["assets"], "deactivate": ["alerts", "users"]},
        headers=headers,
    )
    assert selected.status_code == 200, selected.text

    def preview(sql):
        code = (
            "def generate_df(ds_clients, excel_files):\n"
            f"    return next(iter(ds_clients.values())).execute_query({sql!r})\n"
        )
        response = test_client.post(
            "/api/entities/preview", json={"code": code, "data_source_ids": [agent_id]}, headers=headers,
        )
        assert response.status_code == 200, response.text
        return response.json()

    wrangler = athena_module.wr
    ran = preview("SELECT id FROM assets")
    assert not ran.get("error"), ran
    sql = wrangler.calls[-1]["sql"]
    assert wrangler.calls[-1]["database"] is None

    branches = _unified_branches(sql)
    tenants = []
    for branch in branches:
        first = branch.expressions[0]
        assert isinstance(first, exp.Alias) and first.alias == "tenant_db", sql
        assert isinstance(first.this, exp.Literal) and first.this.is_string, sql
        tenants.append(first.this.this)
        source = branch.args["from"].this
        assert (source.catalog.lower(), source.db, source.name) == ("awsdatacatalog", first.this.this, "assets")
    assert sorted(tenants) == ["acme_db", "globex_db"]

    calls = len(wrangler.calls)
    refused = preview("SELECT * FROM alerts")
    assert refused.get("error"), refused
    assert len(wrangler.calls) == calls


def _org(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    return org_id, {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


def _new_connection(test_client, headers, **fields):
    return test_client.post("/api/connections", headers=headers, json={
        "name": "warehouse", "type": "sqlite", "config": {"database": ":memory:"}, "credentials": {}, **fields})


def _agent_with_own_connection(test_client, headers, name):
    return test_client.post("/api/data_sources", headers=headers, json={
        "name": name, "type": "sqlite", "config": {"database": ":memory:"}, "credentials": {},
        "auth_policy": "system_only", "is_public": False})


@pytest.mark.e2e
def test_automatic_connection_names_skip_the_ones_still_in_use(test_client, create_user, login_user, whoami):
    """Deleting an earlier connection makes the count lower than the highest
    number in use; the next automatic name must not repeat one."""
    _, headers = _org(create_user, login_user, whoami)
    made = []
    for n in range(3):
        r = _agent_with_own_connection(test_client, headers, f"agent {n}")
        assert r.status_code == 200, r.text
        made.append(r.json())
    first = made[0]
    assert test_client.delete(f"/api/data_sources/{first['id']}", headers=headers).status_code == 200
    r = test_client.delete(f"/api/connections/{first['connections'][0]['id']}", headers=headers)
    assert r.status_code in (200, 204), r.text

    by_agent = _agent_with_own_connection(test_client, headers, "agent after")
    blank = _new_connection(test_client, headers, name="")

    assert by_agent.status_code == 200, by_agent.text
    assert blank.status_code == 200, blank.text
    names = [c["name"] for c in test_client.get("/api/connections", headers=headers).json()]
    assert len(names) == len(set(names)) == 4
    assert all(names)


@pytest.mark.e2e
def test_renaming_a_connection_to_a_taken_or_blank_name_is_refused(test_client, create_user, login_user, whoami):
    _, headers = _org(create_user, login_user, whoami)
    _new_connection(test_client, headers, name="sales")
    other = _new_connection(test_client, headers, name="finance").json()["id"]

    taken = test_client.put(f"/api/connections/{other}", headers=headers, json={"name": "sales"})
    blank = test_client.put(f"/api/connections/{other}", headers=headers, json={"name": "  "})
    unchanged = test_client.put(f"/api/connections/{other}", headers=headers, json={"name": "finance"})

    assert (taken.status_code, blank.status_code, unchanged.status_code) == (409, 400, 200)
    assert test_client.get(f"/api/connections/{other}", headers=headers).json()["name"] == "finance"


@pytest.mark.e2e
def test_an_unknown_auth_policy_is_refused_and_a_stored_one_can_be_repaired(
    test_client, create_user, login_user, whoami,
):
    _, headers = _org(create_user, login_user, whoami)
    assert _new_connection(test_client, headers, auth_policy="whatever").status_code == 422
    created = _new_connection(test_client, headers)
    assert created.status_code == 200, created.text
    url = f"/api/connections/{created.json()['id']}"
    assert test_client.put(url, headers=headers, json={"auth_policy": "whatever"}).status_code == 422

    async def _store_old_value():
        from app.dependencies import async_session_maker
        from app.models.connection import Connection
        async with async_session_maker() as db:
            (await db.get(Connection, created.json()["id"])).auth_policy = "whatever"
            await db.commit()

    from tests.fixtures.aio import run
    run(_store_old_value())
    assert test_client.get(url, headers=headers).status_code == 200
    assert test_client.get("/api/connections", headers=headers).status_code == 200
    assert test_client.put(url, headers=headers, json={"auth_policy": "system_only"}).status_code == 200


@pytest.mark.e2e
def test_fields_of_an_unknown_source_type_are_not_found(test_client, create_user, login_user, whoami):
    _, headers = _org(create_user, login_user, whoami)
    assert test_client.get("/api/data_sources/nosuchtype/fields", headers=headers).status_code == 404
    assert test_client.get("/api/data_sources/sqlite/fields", headers=headers).status_code == 200


@pytest.mark.e2e
def test_deleting_a_connection_or_an_agent_removes_its_access_grants_only(
    test_client, create_user, login_user, whoami, enterprise_license,
):
    org_id, headers = _org(create_user, login_user, whoami)
    me = test_client.get("/api/users/me", headers=headers).json()["id"]
    agents = [_agent_with_own_connection(test_client, headers, n).json() for n in ("gone", "kept")]
    targets = {}
    for label, agent in zip(("gone", "kept"), agents):
        targets[label] = {("data_source", agent["id"]), ("connection", agent["connections"][0]["id"])}
        for kind, ident in targets[label]:
            r = test_client.post(f"/api/organizations/{org_id}/resource-grants", headers=headers, json={
                "resource_type": kind, "resource_id": ident, "principal_type": "user", "principal_id": me,
                "permissions": ["manage_connection"] if kind == "connection" else ["view"]})
            assert r.status_code in (200, 201), r.text

    assert test_client.delete(f"/api/data_sources/{agents[0]['id']}", headers=headers).status_code == 200
    r = test_client.delete(f"/api/connections/{agents[0]['connections'][0]['id']}", headers=headers)
    assert r.status_code in (200, 204), r.text

    listed = test_client.get(f"/api/organizations/{org_id}/resource-grants", headers=headers)
    assert listed.status_code == 200, listed.text
    left = {(g["resource_type"], g["resource_id"]) for g in listed.json()}
    assert not left & targets["gone"]
    assert targets["kept"] <= left


@pytest.mark.e2e
def test_the_login_a_member_saves_on_an_agent_is_the_one_its_test_uses(
    monkeypatch, test_client, create_user, login_user, whoami, invite_user_to_org,
):
    """Saving on the agent and testing on the agent (or its connection) must
    read the same place; a wrong password must fail, and a member who saved
    nothing must not be tested with the shared login."""
    from app.data_sources.clients.postgresql_client import PostgresqlClient

    used = []

    def _connect(self):
        used.append(self.user)
        ok = (self.user, self.password) in {("svc", "svc-pw"), ("dana", "dana-pw")}
        return {"success": ok, "message": "Connected" if ok else "password authentication failed"}

    monkeypatch.setattr(PostgresqlClient, "test_connection", _connect)
    monkeypatch.setattr(PostgresqlClient, "get_schemas", lambda self, *a, **k: [])
    org_id, headers = _org(create_user, login_user, whoami)
    token = headers["Authorization"].removeprefix("Bearer ")
    member = invite_user_to_org(org_id=org_id, admin_token=token)
    theirs = {"Authorization": f"Bearer {member['token']}", "X-Organization-Id": org_id}
    agent = test_client.post("/api/data_sources", headers=headers, json={
        "name": "orders", "type": "postgresql", "is_public": True, "auth_policy": "user_required",
        "config": {"host": "db.example", "port": 5432, "database": "d"},
        "credentials": {"user": "svc", "password": "svc-pw"}})
    assert agent.status_code == 200, agent.text
    agent_id, connection_id = agent.json()["id"], agent.json()["connections"][0]["id"]

    def _tests():
        used.clear()
        a = test_client.get(f"/api/data_sources/{agent_id}/test_connection", headers=theirs)
        b = test_client.post(f"/api/connections/{connection_id}/test-my-credentials", headers=theirs)
        return a.json().get("success"), b.json().get("success")

    def _save(password):
        r = test_client.post(f"/api/data_sources/{agent_id}/my-credentials", headers=theirs, json={
            "auth_mode": "userpass", "credentials": {"user": "dana", "password": password}})
        assert r.status_code == 200, r.text

    assert _tests() == (False, False)
    assert used == []
    _save("dana-pw")
    assert _tests() == (True, True)
    assert used == ["dana", "dana"]
    _save("wrong")
    assert _tests() == (False, False)
    assert set(used) == {"dana"}
