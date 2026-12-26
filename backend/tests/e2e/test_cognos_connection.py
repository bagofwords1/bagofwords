"""A Cognos Analytics connection through the API, against the simulator.

The simulator (tools/cognos/mock_cognos_server.py) is a real HTTP server on
loopback; routes, services, indexing and the database all run for real.
"""
from __future__ import annotations

import importlib.util
import sys
import threading
import time
from pathlib import Path

import pytest

_MOCK_PATH = Path(__file__).resolve().parents[3] / "tools" / "cognos" / "mock_cognos_server.py"


def _load_mock():
    if "cognos_mock" in sys.modules:
        return sys.modules["cognos_mock"]
    spec = importlib.util.spec_from_file_location("cognos_mock", _MOCK_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["cognos_mock"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def cognos_url():
    mock = _load_mock()
    mock.reset()
    server = mock.make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    mock.reset()


def _admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}, token, org_id


def _wait_indexed(test_client, conn_id, headers, seconds=60.0):
    deadline = time.perf_counter() + seconds
    last = None
    while time.perf_counter() < deadline:
        response = test_client.get(f"/api/connections/{conn_id}/indexing", headers=headers)
        if response.status_code == 200:
            last = response.json()
            if last["status"] in ("completed", "failed", "cancelled"):
                return last
        time.sleep(0.05)
    return last


@pytest.mark.e2e
def test_catalog_offers_cognos_with_every_sign_in_variant(test_client, create_user, login_user, whoami):
    headers, _, _ = _admin(create_user, login_user, whoami)
    response = test_client.get("/api/available_data_sources", headers=headers)
    assert response.status_code == 200, response.text
    entry = next(e for e in response.json() if e["type"] == "cognos")
    assert entry["title"] and entry["description"] and entry["category"] == "bi"

    form = test_client.get("/api/data_sources/cognos/fields", headers=headers)
    assert form.status_code == 200, form.text
    assert {"server_url", "verify_ssl", "content_paths", "adhoc_queries"} <= set(form.json()["config"]["properties"])
    rendered = form.text
    for variant in ("userpass", "api_key", "windows", "kerberos"):
        assert variant in rendered
    for field in ("namespace", "api_key", "principal"):
        assert field in rendered


@pytest.mark.e2e
@pytest.mark.parametrize("credentials,ok", [
    ({"auth_type": "userpass", "namespace": "CognosEx", "username": "alice", "password": "alice123"}, True),
    ({"auth_type": "api_key", "api_key": "key-alice"}, True),
    ({"auth_type": "userpass", "namespace": "CognosEx", "username": "alice", "password": "wrong"}, False),
    ({"auth_type": "api_key", "api_key": "not-a-key"}, False),
])
def test_connection_test_reflects_the_sign_in_outcome(
    cognos_url, test_client, create_user, login_user, whoami, credentials, ok,
):
    headers, _, _ = _admin(create_user, login_user, whoami)
    response = test_client.post(
        "/api/connections/test-params",
        json={"name": "Cognos", "type": "cognos", "config": {"server_url": cognos_url},
              "credentials": credentials},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["success"] is ok
    assert response.json()["message"]


@pytest.mark.e2e
def test_connection_indexes_models_reports_and_dashboards(
    cognos_url, create_connection, test_client, create_user, login_user, whoami,
):
    headers, token, org_id = _admin(create_user, login_user, whoami)
    connection = create_connection(
        name="Cognos", type="cognos", config={"server_url": cognos_url},
        credentials={"auth_type": "userpass", "namespace": "CognosEx", "username": "alice", "password": "alice123"},
        user_token=token, org_id=org_id,
    )
    indexing = _wait_indexed(test_client, connection["id"], headers)
    assert indexing is not None and indexing["status"] == "completed", indexing

    response = test_client.get(f"/api/connections/{connection['id']}/tables", headers=headers)
    assert response.status_code == 200, response.text
    tables = response.json()
    names = {t["name"] for t in tables}
    assert "Samples/Models/Sales Analytics/Orders" in names
    assert "Samples/Models/Sales Analytics/Calculations" in names
    assert "Samples/Reports/Orders by Country" in names
    assert "Samples/Reports/Orders by Country - Canada" in names
    assert "Samples/Reports/Sales Dashboard" in names
    # alice is not an administrator: the restricted folder never reaches the catalog.
    assert not any("Restricted" in name for name in names)
    assert (indexing.get("stats") or {}).get("table_count") == len(tables)
    orders = next(t for t in tables if t["name"] == "Samples/Models/Sales Analytics/Orders")
    assert orders["column_count"] == 7
