"""A LiteLLM provider is an OpenAI-compatible provider: it is offered, created,
edited and guarded exactly as a Custom one is."""
import uuid

import pytest


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.mark.e2e
@pytest.mark.parametrize("ptype", ["custom", "litellm"])
def test_provider_with_a_hand_typed_model_is_created_and_editable(test_client, bootstrap_admin, litellm_proxy, ptype):
    admin = bootstrap_admin("lite")
    h = _h(admin["token"], admin["org_id"])
    sfx = uuid.uuid4().hex[:6]
    r = test_client.post("/api/llm/providers", json={
        "name": f"{ptype}-{sfx}", "provider_type": ptype,
        "credentials": {"base_url": "https://proxy.example/v1", "api_key": "dummy", "verify_ssl": False, "use_responses_api": True},
        "models": [{"model_id": f"alias-{sfx}", "name": "Alias", "is_custom": True, "is_enabled": True}],
    }, headers=h)
    assert r.status_code == 200, r.json()
    cfg = r.json()["additional_config"]
    assert cfg["base_url"] == "https://proxy.example/v1" and cfg["verify_ssl"] is False and cfg["use_responses_api"] is True
    model = next(m for m in test_client.get("/api/llm/models", headers=h).json() if m["model_id"] == f"alias-{sfx}")
    assert test_client.patch(f"/api/llm/models/{model['id']}", json={"model_id": f"renamed-{sfx}"}, headers=h).status_code == 200


@pytest.mark.e2e
def test_litellm_is_offered_and_refuses_an_unsafe_base_url(test_client, bootstrap_admin):
    admin = bootstrap_admin("lite")
    h = _h(admin["token"], admin["org_id"])
    offered = {p["type"]: p for p in test_client.get("/api/llm/available_providers", headers=h).json()}
    assert "base_url" in offered["litellm"]["credentials"]["properties"]
    r = test_client.post("/api/llm/providers", json={
        "name": "bad", "provider_type": "litellm",
        "credentials": {"base_url": "http://169.254.169.254/"}, "models": [],
    }, headers=h)
    assert r.status_code == 400


@pytest.mark.e2e
def test_a_litellm_provider_needs_no_api_key(test_client, bootstrap_admin, litellm_proxy):
    admin = bootstrap_admin("lite")
    h = _h(admin["token"], admin["org_id"])
    r = test_client.post("/api/llm/providers", json={
        "name": f"open-{uuid.uuid4().hex[:6]}", "provider_type": "litellm",
        "credentials": {"base_url": "https://proxy.example"}, "models": [],
    }, headers=h)
    assert r.status_code == 200, r.json()
