"""OpenAPI / Swagger → Custom API endpoint conversion (app.services.openapi_import).

The contract: every operation the importer marks ``supported`` must become an
endpoint that ``CustomApiClient`` can expose as a tool and call correctly —
path params substituted, query params in the query string, the JSON body
rebuilt from body params. Operations the client cannot call are returned
``supported=False`` with a reason, never silently mangled. Plus the hints the
form applies (base URL, auth type, extra headers) and the input guards.
"""
import json
from unittest.mock import MagicMock, patch

import pytest
import yaml

from app.data_sources.clients.custom_api_client import CustomApiClient
from app.services.openapi_import import (
    MAX_SPEC_BYTES,
    OpenAPIImportError,
    convert_spec,
    parse_spec_text,
)

PETS_V3 = {
    "openapi": "3.0.3",
    "info": {"title": "Pet Store", "version": "1.2.0"},
    "servers": [{"url": "https://{region}.pets.example/v1", "variables": {"region": {"default": "eu"}}}],
    "components": {
        "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}},
        "parameters": {
            "PetId": {"name": "petId", "in": "path", "required": True, "schema": {"type": "integer"}},
        },
        "schemas": {
            "NewPet": {
                "type": "object",
                "required": ["name"],
                "properties": {
                    "name": {"type": "string", "description": "Pet name"},
                    "tag": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                    "owner": {"$ref": "#/components/schemas/Owner"},
                    "id": {"type": "integer", "readOnly": True},
                },
            },
            "Owner": {"type": "object", "properties": {"email": {"type": "string"}}},
            "Node": {  # recursive
                "type": "object",
                "properties": {"children": {"type": "array", "items": {"$ref": "#/components/schemas/Node"}}},
            },
        },
    },
    "security": [{"bearerAuth": []}],
    "paths": {
        "/pets": {
            "get": {
                "operationId": "listPets", "tags": ["pets"], "summary": "List pets",
                "parameters": [
                    {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 20}},
                    {"name": "status", "in": "query", "schema": {"type": "string", "enum": ["available", "sold"]}},
                ],
            },
            "post": {
                "operationId": "createPet", "tags": ["pets"], "summary": "Create a pet",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/NewPet"}}}},
            },
        },
        "/pets/{petId}": {
            "parameters": [{"$ref": "#/components/parameters/PetId"}],
            "get": {"operationId": "getPet", "tags": ["pets"], "summary": "Get one pet"},
            "delete": {"tags": ["pets"], "summary": "Delete a pet"},  # no operationId
        },
        "/pets/{petId}/photo": {
            "parameters": [{"$ref": "#/components/parameters/PetId"}],
            "post": {
                "operationId": "uploadPhoto", "tags": ["pets"],
                "requestBody": {"content": {"multipart/form-data": {"schema": {"type": "object"}}}},
            },
        },
        "/pets/batch": {
            "post": {
                "operationId": "batchCreate",
                "requestBody": {"content": {"application/json": {"schema": {"type": "array", "items": {"$ref": "#/components/schemas/NewPet"}}}}},
            },
        },
        "/trees": {
            "put": {
                "operationId": "putTree",
                "requestBody": {"content": {"application/json": {"schema": {
                    "type": "object", "properties": {"root": {"$ref": "#/components/schemas/Node"}},
                }}}},
            },
        },
        "/session": {
            "get": {
                "operationId": "whoami",
                "parameters": [{"name": "sid", "in": "cookie", "required": True, "schema": {"type": "string"}}],
            },
            "options": {"operationId": "ignoredOptions"},
        },
    },
}


def _ops(result):
    return {o["key"]: o for o in result["operations"]}


def _mock_response():
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"ok": True}
    resp.text = '{"ok": true}'
    resp.content = b'{"ok": true}'
    resp.headers = {"content-type": "application/json"}
    resp.request = MagicMock()
    resp.request.url = "https://x/called"
    return resp


def _call(base_url, endpoint, args):
    client = CustomApiClient(base_url=base_url, endpoints=[endpoint])
    with patch("httpx.Client") as MockClient:
        inst = MockClient.return_value.__enter__.return_value
        inst.request.return_value = _mock_response()
        result = client.call_tool(endpoint["name"], args)
    return result, inst.request.call_args


# ── the core contract ─────────────────────────────────────────────────────

def test_every_supported_operation_becomes_a_listable_tool():
    result = convert_spec(PETS_V3)
    supported = [o["endpoint"] for o in result["operations"] if o["supported"]]
    assert supported, "expected importable operations"
    client = CustomApiClient(base_url=result["base_url"], endpoints=supported)
    tools = {t["name"]: t for t in client.list_tools()}
    assert set(tools) == {e["name"] for e in supported}
    for ep in supported:
        tool = tools[ep["name"]]
        assert tool["metadata"] == {"method": ep["method"], "path": ep["path"]}
        declared = {p["name"] for p in ep.get("parameters", [])}
        assert set(tool["input_schema"]["properties"]) == declared


def test_path_query_and_json_body_reach_the_right_place():
    ops = _ops(convert_spec(PETS_V3))
    base = "https://eu.pets.example/v1"

    _, (args, kwargs) = _call(base, ops["GET /pets/{petId}"]["endpoint"], {"petId": 7})
    assert args[0] == "GET" and args[1] == f"{base}/pets/7"

    _, (args, kwargs) = _call(base, ops["GET /pets"]["endpoint"], {"limit": 5, "status": "sold"})
    assert kwargs["params"] == {"limit": 5, "status": "sold"}

    _, (args, kwargs) = _call(
        base, ops["POST /pets"]["endpoint"], {"name": "Rex", "tag": "dog", "owner": {"email": "a@b.c"}},
    )
    assert args[0] == "POST" and args[1] == f"{base}/pets"
    assert kwargs["json"] == {"name": "Rex", "tag": "dog", "owner": {"email": "a@b.c"}}


def test_request_body_flattened_with_required_and_refs_resolved():
    create = _ops(convert_spec(PETS_V3))["POST /pets"]
    params = {p["name"]: p for p in create["endpoint"]["parameters"]}
    assert set(params) == {"name", "tag", "owner"}, "readOnly fields are not inputs"
    assert all(p["in"] == "body" for p in params.values())
    assert params["name"].get("required") is True
    assert not params["tag"].get("required")
    assert params["tag"]["type"] == "string", "Optional[X] (anyOf X|null) reads as X"
    assert params["owner"]["type"] == "object"
    assert params["owner"]["schema"]["properties"]["email"]["type"] == "string"
    assert "$ref" not in json.dumps(create)


def test_query_param_details_carried_over():
    params = {p["name"]: p for p in _ops(convert_spec(PETS_V3))["GET /pets"]["endpoint"]["parameters"]}
    assert params["limit"]["type"] == "integer" and params["limit"]["default"] == 20
    assert params["status"]["enum"] == ["available", "sold"]
    assert all(p["in"] == "query" for p in params.values())


def test_path_level_parameters_apply_and_are_required():
    get_pet = _ops(convert_spec(PETS_V3))["GET /pets/{petId}"]
    (pet_id,) = get_pet["endpoint"]["parameters"]
    assert pet_id["in"] == "path" and pet_id["required"] is True and pet_id["type"] == "integer"


def test_recursive_schema_terminates():
    tree = _ops(convert_spec(PETS_V3))["PUT /trees"]
    assert tree["supported"]
    assert "$ref" not in json.dumps(tree)


@pytest.mark.parametrize("key", ["POST /pets/{petId}/photo", "POST /pets/batch", "GET /session"])
def test_operations_the_client_cannot_call_are_flagged_not_dropped(key):
    op = _ops(convert_spec(PETS_V3))[key]
    assert op["supported"] is False
    assert op["unsupported_reason"]


def test_non_http_methods_ignored():
    assert not any(o["endpoint"]["name"] == "ignoredOptions" for o in convert_spec(PETS_V3)["operations"])


# ── names ─────────────────────────────────────────────────────────────────

def test_tool_names_valid_unique_and_generated_when_missing():
    ops = convert_spec(PETS_V3)["operations"]
    names = [o["endpoint"]["name"] for o in ops]
    assert len(names) == len(set(names))
    import re
    assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", n) for n in names)
    delete = _ops(convert_spec(PETS_V3))["DELETE /pets/{petId}"]
    assert delete["name_generated"] is True
    assert delete["endpoint"]["name"].startswith("delete_pets")


def test_fastapi_generated_operation_ids_are_shortened():
    spec = {
        "openapi": "3.1.0", "info": {"title": "x", "version": "1"},
        "paths": {
            "/api/reports/{report_id}": {"get": {"operationId": "get_report_api_reports__report_id__get"}},
            "/api/items": {"get": {"operationId": "listItems"}},
        },
    }
    names = {o["key"]: o["endpoint"]["name"] for o in convert_spec(spec)["operations"]}
    assert names["GET /api/reports/{report_id}"] == "get_report"
    assert names["GET /api/items"] == "listItems"


def test_duplicate_operation_ids_deduplicated():
    spec = {
        "openapi": "3.0.0", "info": {"title": "x", "version": "1"},
        "paths": {
            "/a": {"get": {"operationId": "fetch"}},
            "/b": {"get": {"operationId": "fetch"}},
            "/c": {"get": {"operationId": "x" * 100}},
        },
    }
    names = [o["endpoint"]["name"] for o in convert_spec(spec)["operations"]]
    assert len(set(names)) == 3
    assert all(len(n) <= 64 for n in names)


# ── hints ─────────────────────────────────────────────────────────────────

def test_base_url_from_server_variables_and_relative_servers():
    assert convert_spec(PETS_V3)["base_url"] == "https://eu.pets.example/v1"
    rel = {**PETS_V3, "servers": [{"url": "/api/v2"}]}
    assert convert_spec(rel, source_url="https://host.example/docs/openapi.json")["base_url"] == "https://host.example/api/v2"
    none = {k: v for k, v in PETS_V3.items() if k != "servers"}
    assert convert_spec(none, source_url="http://localhost:8000/openapi.json")["base_url"] == "http://localhost:8000"
    assert convert_spec(none)["base_url"] is None


@pytest.mark.parametrize("schemes,security,expected", [
    ({"b": {"type": "http", "scheme": "bearer"}}, [{"b": []}], {"type": "bearer"}),
    ({"b": {"type": "http", "scheme": "basic"}}, [{"b": []}], {"type": "basic"}),
    ({"k": {"type": "apiKey", "in": "header", "name": "X-Key"}}, [{"k": []}], {"type": "api_key", "header_name": "X-Key"}),
    ({"o": {"type": "oauth2", "flows": {"authorizationCode": {
        "authorizationUrl": "https://id/authorize", "tokenUrl": "https://id/token", "scopes": {"read": "", "write": ""}}}}},
     [{"o": []}], {"type": "oauth_app", "authorize_url": "https://id/authorize", "token_url": "https://id/token", "scopes": "read write"}),
    # password flow + a tenant header in the same requirement (FastAPI apps)
    ({"p": {"type": "oauth2", "flows": {"password": {"tokenUrl": "/login", "scopes": {}}}},
      "t": {"type": "apiKey", "in": "header", "name": "X-Tenant"}},
     [{"p": [], "t": []}], {"type": "bearer", "headers": ["X-Tenant"]}),
    ({}, [], {"type": "none"}),
])
def test_auth_hint(schemes, security, expected):
    spec = {"openapi": "3.0.0", "info": {"title": "x", "version": "1"}, "paths": {},
            "components": {"securitySchemes": schemes}, "security": security}
    hint = convert_spec(spec)["auth"]
    for k, v in expected.items():
        assert hint[k] == v
    assert "headers" in hint


# ── Swagger 2.0 ───────────────────────────────────────────────────────────

SWAGGER_2 = {
    "swagger": "2.0",
    "info": {"title": "Legacy", "version": "0.9"},
    "host": "legacy.example", "basePath": "/api", "schemes": ["https"],
    "securityDefinitions": {"key": {"type": "apiKey", "in": "header", "name": "api_key"}},
    "security": [{"key": []}],
    "definitions": {"Order": {"type": "object", "required": ["qty"], "properties": {"qty": {"type": "integer"}}}},
    "paths": {
        "/orders": {
            "get": {"operationId": "listOrders", "parameters": [
                {"name": "ids", "in": "query", "type": "array", "items": {"type": "string"}},
            ]},
            "post": {"operationId": "createOrder", "parameters": [
                {"name": "body", "in": "body", "required": True, "schema": {"$ref": "#/definitions/Order"}},
            ]},
        },
        "/upload": {"post": {"operationId": "upload", "parameters": [{"name": "file", "in": "formData", "type": "file"}]}},
    },
}


def test_swagger_2_converts_body_params_types_and_host():
    result = convert_spec(SWAGGER_2)
    assert result["base_url"] == "https://legacy.example/api"
    assert result["auth"]["type"] == "api_key" and result["auth"]["header_name"] == "api_key"
    ops = _ops(result)
    ids = ops["GET /orders"]["endpoint"]["parameters"][0]
    assert ids["type"] == "array" and ids["items"] == {"type": "string"}
    qty = ops["POST /orders"]["endpoint"]["parameters"][0]
    assert qty == {"name": "qty", "in": "body", "type": "integer", "required": True}
    assert ops["POST /upload"]["supported"] is False
    _, (args, kwargs) = _call(result["base_url"], ops["POST /orders"]["endpoint"], {"qty": 3})
    assert args[1] == "https://legacy.example/api/orders" and kwargs["json"] == {"qty": 3}


# ── input guards ──────────────────────────────────────────────────────────

def test_yaml_and_json_inputs_parse_to_the_same_result():
    from_json = convert_spec(parse_spec_text(json.dumps(PETS_V3)))
    from_yaml = convert_spec(parse_spec_text(yaml.safe_dump(PETS_V3, sort_keys=False)))
    assert from_json == from_yaml


@pytest.mark.parametrize("text", [
    "", "   ", "[1, 2]", "just some words", '{"hello": "world"}',
    '{"openapi": "3.0.0", "info": {}}',  # no paths
    "a: &x [1]\nb: *x\nopenapi: 3.0.0\npaths: {}",  # YAML alias
])
def test_non_specs_rejected(text):
    with pytest.raises(OpenAPIImportError):
        parse_spec_text(text)


def test_oversized_spec_rejected():
    with pytest.raises(OpenAPIImportError) as e:
        parse_spec_text('{"openapi": "3.0.0", "paths": {}, "x": "' + "a" * MAX_SPEC_BYTES + '"}')
    assert e.value.reason == "too_large"
