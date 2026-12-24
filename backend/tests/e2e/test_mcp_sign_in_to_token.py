"""An MCP connection can move from per-user sign-in (DCR) to one shared token.

The connect form sends the same PUT for every preset that offers both methods
(GitLab, Linear). After the switch the connection must authenticate with the
token alone: nobody signs in, so scheduled runs can use it.
"""
import socket
import threading
import time
import uuid

import pytest
import uvicorn
from starlette.responses import JSONResponse

from tests.mocks import echo_mcp_http_server as echo

TOKEN = "good-token"


def _require_token(app):
    async def guarded(scope, receive, send):
        if scope["type"] == "http" and dict(scope["headers"]).get(b"authorization") != f"Bearer {TOKEN}".encode():
            response = JSONResponse({"error": "unauthorized"}, 401, {"WWW-Authenticate": "Bearer"})
            await response(scope, receive, send)
            return
        await app(scope, receive, send)

    return guarded


@pytest.fixture(scope="module")
def guarded_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        _require_token(echo.mcp.streamable_http_app()), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "MCP server did not start"
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def tracker(test_client, create_user, login_user, whoami, guarded_url):
    email = f"mcptoken_{uuid.uuid4().hex[:8]}@test.com"
    create_user(email=email, password="test123")
    user_token = login_user(email, "test123")
    org_id = whoami(user_token)["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {user_token}", "X-Organization-Id": str(org_id)}
    config = {"server_url": guarded_url, "transport": "streamable_http"}
    created = test_client.post("/api/connections", headers=headers, json={
        "name": "Tracker", "type": "mcp", "config": {**config, "auth_type": "dcr"}, "credentials": {},
        "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"],
    })
    assert created.status_code == 200, created.text

    def switch_to(token):
        return test_client.put(f"/api/connections/{created.json()['id']}", headers=headers, json={
            "name": "Tracker", "config": {**config, "auth_type": "bearer"}, "credentials": {"token": token},
            "auth_policy": "system_only",
        })

    return {"connection_id": created.json()["id"], "user_token": user_token, "org_id": org_id}, switch_to


@pytest.mark.e2e
def test_valid_token_replaces_sign_in(tracker, refresh_connection_tools, get_connection_tools):
    who, switch_to = tracker
    assert get_connection_tools(**who) == []

    switched = switch_to(TOKEN)

    assert switched.status_code == 200, switched.text
    assert switched.json()["auth_policy"] == "system_only"
    assert TOKEN not in switched.text
    refresh_connection_tools(**who)
    assert "query_production_orders" in {t["name"] for t in get_connection_tools(**who)}


@pytest.mark.e2e
def test_rejected_token_keeps_sign_in(tracker, get_connection):
    who, switch_to = tracker

    refused = switch_to("wrong-token")

    assert refused.status_code == 400, refused.text
    assert "wrong-token" not in refused.text
    kept = get_connection(**who)
    assert kept["auth_policy"] == "user_required"
    assert kept["config"]["auth_type"] == "dcr"
