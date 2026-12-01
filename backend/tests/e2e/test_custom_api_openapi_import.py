"""POST /api/connections/custom-api/openapi-import — OpenAPI/Swagger → Custom API tools.

Contract: a connection creator gets every operation back as an endpoint the
Custom API connector can save and expose as a tool; members without
connection rights are refused; bad input and refused URLs come back as typed
errors the UI can localize. The route is read-only — nothing is created until
the normal connection create.
"""
import json
import uuid

import pytest
import yaml

pytestmark = pytest.mark.e2e

URL = "/api/connections/custom-api/openapi-import"

SPEC = {
    "openapi": "3.0.3",
    "info": {"title": f"Inventory {uuid.uuid4().hex[:6]}", "version": "3.1"},
    "servers": [{"url": "https://inventory.example/api"}],
    "components": {"securitySchemes": {"key": {"type": "apiKey", "in": "header", "name": "X-Inv-Key"}}},
    "security": [{"key": []}],
    "paths": {
        "/items": {
            "get": {"operationId": "listItems", "tags": ["items"],
                    "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}]},
            "post": {"operationId": "createItem", "tags": ["items"], "requestBody": {"content": {"application/json": {
                "schema": {"type": "object", "required": ["sku"], "properties": {"sku": {"type": "string"}, "qty": {"type": "integer"}}}}}}},
        },
        "/items/{id}": {"get": {"operationId": "getItem", "tags": ["items"],
                                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}]}},
        "/items/{id}/image": {"put": {"operationId": "putImage", "requestBody": {"content": {"image/png": {}}}}},
    },
}


def _admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org = whoami(token)["organizations"][0]["id"]
    return token, org, {"Authorization": f"Bearer {token}", "X-Organization-Id": org}


def _member_headers(test_client, create_user, login_user, org, admin_headers):
    email = f"openapi-member-{uuid.uuid4().hex[:6]}@example.com"
    r = test_client.post(f"/api/organizations/{org}/members",
                         json={"organization_id": org, "email": email, "role": "member"}, headers=admin_headers)
    assert r.status_code == 200, r.json()
    user = create_user(email=email)
    token = login_user(user["email"], user["password"])
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org}


@pytest.mark.parametrize("encode", [json.dumps, lambda d: yaml.safe_dump(d, sort_keys=False)], ids=["json", "yaml"])
def test_import_returns_candidates_and_hints(test_client, create_user, login_user, whoami, encode):
    _, _, headers = _admin(create_user, login_user, whoami)
    r = test_client.post(URL, json={"spec": encode(SPEC)}, headers=headers)
    assert r.status_code == 200, r.json()
    body = r.json()
    assert body["title"] == SPEC["info"]["title"]
    assert body["base_url"] == "https://inventory.example/api"
    assert body["auth"]["type"] == "api_key" and body["auth"]["header_name"] == "X-Inv-Key"
    ops = {o["key"]: o for o in body["operations"]}
    assert set(ops) == {"GET /items", "POST /items", "GET /items/{id}", "PUT /items/{id}/image"}
    assert ops["PUT /items/{id}/image"]["supported"] is False
    assert all(o["supported"] for k, o in ops.items() if k != "PUT /items/{id}/image")


def test_imported_endpoints_save_and_become_tools(
    test_client, create_user, login_user, whoami, create_custom_api_connection,
    refresh_connection_tools, get_connection_tools,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    body = test_client.post(URL, json={"spec": json.dumps(SPEC)}, headers=headers).json()
    picked = [o["endpoint"] for o in body["operations"] if o["supported"]]

    conn = create_custom_api_connection(
        name=f"inv-{uuid.uuid4().hex[:6]}", base_url=body["base_url"], endpoints=picked,
        user_token=token, org_id=org,
    )
    refresh_connection_tools(connection_id=conn["id"], user_token=token, org_id=org)
    tools = get_connection_tools(connection_id=conn["id"], user_token=token, org_id=org)
    by_name = {t["name"]: t for t in tools}
    assert set(by_name) == {e["name"] for e in picked}
    create = by_name["createItem"]
    assert set(create["input_schema"]["properties"]) == {"sku", "qty"}
    assert create["input_schema"].get("required") == ["sku"]


def test_member_without_connection_rights_is_refused(test_client, create_user, login_user, whoami):
    _, org, admin_headers = _admin(create_user, login_user, whoami)
    member = _member_headers(test_client, create_user, login_user, org, admin_headers)
    r = test_client.post(URL, json={"spec": json.dumps(SPEC)}, headers=member)
    assert r.status_code == 403


@pytest.mark.parametrize("payload,code", [
    ({"spec": '{"hello": "world"}'}, "connection.openapi_invalid"),
    ({"spec": "not: [valid"}, "connection.openapi_invalid"),
    ({}, "connection.openapi_invalid"),
    ({"spec": json.dumps(SPEC), "url": "https://x.example/openapi.json"}, "connection.openapi_invalid"),
    ({"url": "ftp://x.example/openapi.json"}, "connection.openapi_fetch_failed"),
    # Cloud metadata is refused by the admin egress policy, on every deployment.
    ({"url": "http://169.254.169.254/latest/meta-data/openapi.json"}, "connection.openapi_fetch_failed"),
])
def test_bad_input_returns_typed_error(test_client, create_user, login_user, whoami, payload, code):
    _, _, headers = _admin(create_user, login_user, whoami)
    r = test_client.post(URL, json=payload, headers=headers)
    assert r.status_code == 400, r.json()
    assert r.json()["error_code"] == code
