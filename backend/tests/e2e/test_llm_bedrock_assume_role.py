"""Bedrock providers with an assumed role and temporary STS keys, through the API.

The role settings are configuration (shown back to the admin); the session
token is a secret (stored encrypted, never returned)."""
import asyncio

import pytest

ROLE = "arn:aws:iam::123456789012:role/bedrock-role-dev"
TOKEN = "IQoJb3JpZ2luX2VjEXAMPLE-session-token-SECRET"


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _stored_provider(pid):
    from app.dependencies import async_session_maker
    from app.models.llm_provider import LLMProvider

    async def _go():
        async with async_session_maker() as db:
            p = await db.get(LLMProvider, pid)
            return p.decrypt_extra_secrets(), p.extra_secrets, dict(p.additional_config or {})

    return asyncio.run(_go())


@pytest.fixture
def admin_headers(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    return _headers(token, whoami(token)["organizations"][0]["id"])


def _create(test_client, headers, credentials):
    resp = test_client.post("/api/llm/providers", json={
        "name": "Bedrock role", "provider_type": "bedrock",
        "credentials": {"region": "eu-central-1", **credentials},
        "models": [{"model_id": "eu.anthropic.claude-sonnet-4-6", "name": "Sonnet", "is_custom": True}],
    }, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


@pytest.mark.e2e
def test_role_and_session_token_round_trip(test_client, admin_headers):
    pid = _create(test_client, admin_headers, {
        "auth_mode": "access_keys",
        "aws_access_key_id": "ASIATEMPKEY", "aws_secret_access_key": "temp-secret",
        "aws_session_token": TOKEN,
        "role_arn": ROLE, "external_id": "ext-123",
    })

    listed = test_client.get("/api/llm/providers", headers=admin_headers)
    assert listed.status_code == 200
    assert TOKEN not in listed.text and "temp-secret" not in listed.text
    cfg = next(p for p in listed.json() if p["id"] == pid)["additional_config"]
    assert cfg["role_arn"] == ROLE and cfg["external_id"] == "ext-123"

    secrets, ciphertext, _ = _stored_provider(pid)
    assert secrets == {"aws_session_token": TOKEN}
    assert TOKEN not in ciphertext

    # The edit dialog echoes settings without secrets: the token survives.
    resp = test_client.put(f"/api/llm/providers/{pid}", json={"credentials": {
        "region": "eu-central-1", "auth_mode": "access_keys", "role_arn": ROLE, "external_id": "ext-123",
        "aws_access_key_id": None, "aws_secret_access_key": None, "aws_session_token": None,
    }}, headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert _stored_provider(pid)[0] == {"aws_session_token": TOKEN}

    # Clearing the role leaves plain access-key auth.
    resp = test_client.put(f"/api/llm/providers/{pid}", json={"credentials": {"role_arn": "", "external_id": ""}},
                           headers=admin_headers)
    assert resp.status_code == 200, resp.text
    assert "role_arn" not in _stored_provider(pid)[2]


@pytest.mark.e2e
def test_malformed_role_arn_is_rejected_on_save(test_client, admin_headers):
    resp = test_client.post("/api/llm/providers", json={
        "name": "Bedrock bad role", "provider_type": "bedrock",
        "credentials": {"region": "eu-central-1", "auth_mode": "iam", "role_arn": "bedrock-role-dev"},
        "models": [],
    }, headers=admin_headers)
    assert resp.status_code == 400, resp.text
    assert "Role ARN" in resp.text
