
import pytest



@pytest.mark.e2e
def test_llm_providers(create_llm_provider_and_models, get_models, get_default_model, create_user, login_user, whoami):
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    provider_id = create_llm_provider_and_models(user_token, org_id)
    models = get_models(user_token, org_id)
    
    assert len(models) > 0

    # should have one default model
    default_model = get_default_model(user_token, org_id)
    
    assert len(default_model) == 1
    assert default_model[0]["model_id"] == "gpt-6.2-sol"

    #set_llm_provider_as_default(provider_id, user_token, org_id)
    #toggle_llm_active_status(default_model[0]["id"], True, user_token, org_id)
    #delete_llm_provider(provider_id, user_token, org_id)

@pytest.mark.e2e
def test_llm_provider_with_base_url(create_openai_provider_with_base_url, get_models, create_user, login_user, whoami, test_client):
    """Test creating an OpenAI provider with a custom base_url"""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Test with a custom base URL (e.g., for OpenAI-compatible services)
    custom_base_url = "https://api.groq.com/openai/v1"
    
    provider_response = create_openai_provider_with_base_url(
        base_url=custom_base_url,
        user_token=user_token,
        org_id=org_id,
        provider_name="Custom OpenAI Provider"
    )
    
    assert "id" in provider_response
    provider_id = provider_response["id"]
    
    # Verify the provider was created successfully
    response = test_client.get(
        "/api/llm/providers",
        headers={"Authorization": f"Bearer {user_token}", "X-Organization-Id": org_id}
    )
    
    providers = response.json()
    custom_provider = next((p for p in providers if p["id"] == provider_id), None)
    
    assert custom_provider is not None
    assert custom_provider["name"] == "Custom OpenAI Provider"
    assert custom_provider["provider_type"] == "openai"
    # Check that base_url is stored in additional_config
    assert custom_provider["additional_config"] is not None
    assert custom_provider["additional_config"]["base_url"] == custom_base_url
    
    # Verify models were created
    models = get_models(user_token, org_id)
    provider_models = [m for m in models if m["provider_id"] == provider_id]
    assert len(provider_models) > 0

@pytest.mark.e2e
def test_llm_provider_update_base_url(create_llm_provider_and_models, update_llm_provider_base_url, create_user, login_user, whoami, test_client):
    """Test updating a provider's base_url"""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create a standard OpenAI provider without base_url
    provider_response = create_llm_provider_and_models(user_token, org_id)
    provider_id = provider_response["id"]
    
    # Verify initially no base_url
    response = test_client.get(
        "/api/llm/providers",
        headers={"Authorization": f"Bearer {user_token}", "X-Organization-Id": org_id}
    )
    providers = response.json()
    provider = next((p for p in providers if p["id"] == provider_id), None)
    assert provider["additional_config"] is None or "base_url" not in provider["additional_config"]
    
    # Update to add a base_url
    new_base_url = "https://api.openai-compatible.com/v1"
    update_response = update_llm_provider_base_url(
        provider_id=provider_id,
        base_url=new_base_url,
        user_token=user_token,
        org_id=org_id
    )
    
    # Verify the update was successful
    response = test_client.get(
        "/api/llm/providers",
        headers={"Authorization": f"Bearer {user_token}", "X-Organization-Id": org_id}
    )
    providers = response.json()
    updated_provider = next((p for p in providers if p["id"] == provider_id), None)
    
    assert updated_provider["additional_config"] is not None
    assert updated_provider["additional_config"]["base_url"] == new_base_url

@pytest.mark.e2e
def test_llm_provider_clear_base_url(create_openai_provider_with_base_url, update_llm_provider_base_url, create_user, login_user, whoami, test_client):
    """Test clearing a provider's base_url"""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create a provider with base_url
    initial_base_url = "https://api.custom.com/v1"
    provider_response = create_openai_provider_with_base_url(
        base_url=initial_base_url,
        user_token=user_token,
        org_id=org_id
    )
    provider_id = provider_response["id"]
    
    # Verify base_url exists
    response = test_client.get(
        "/api/llm/providers",
        headers={"Authorization": f"Bearer {user_token}", "X-Organization-Id": org_id}
    )
    providers = response.json()
    provider = next((p for p in providers if p["id"] == provider_id), None)
    assert provider["additional_config"]["base_url"] == initial_base_url
    
    # Clear the base_url by passing None
    update_response = update_llm_provider_base_url(
        provider_id=provider_id,
        base_url=None,  # This should clear the base_url
        user_token=user_token,
        org_id=org_id
    )
    
    # Verify base_url was cleared
    response = test_client.get(
        "/api/llm/providers",
        headers={"Authorization": f"Bearer {user_token}", "X-Organization-Id": org_id}
    )
    providers = response.json()
    updated_provider = next((p for p in providers if p["id"] == provider_id), None)
    
    # base_url should be removed from additional_config
    assert updated_provider["additional_config"] is None or "base_url" not in updated_provider["additional_config"]

@pytest.mark.e2e
def test_llm_provider_with_base_url_creates_models(create_openai_provider_with_base_url, get_models, create_user, login_user, whoami):
    """Test that creating a provider with base_url still creates models correctly"""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Create provider with custom base_url
    provider_response = create_openai_provider_with_base_url(
        base_url="https://api.perplexity.ai",
        user_token=user_token,
        org_id=org_id
    )
    provider_id = provider_response["id"]
    
    # Get all models for the organization
    models = get_models(user_token, org_id)
    
    # Filter models for this provider
    provider_models = [m for m in models if m["provider_id"] == provider_id]
    
    # Should have created the expected models
    assert len(provider_models) >= 2  # At least Sol and Luna based on the fixture

    # Verify model details
    model_ids = [m["model_id"] for m in provider_models]
    assert "gpt-6.2-sol" in model_ids
    assert "gpt-6-luna" in model_ids
    
    # All models should be enabled by default
    for model in provider_models:
        assert model["is_enabled"] == True


@pytest.fixture
def llm_admin(test_client, create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": whoami(token)["organizations"][0]["id"]}

    class Api:
        def create(self, name, *models):
            return test_client.post("/api/llm/providers", headers=headers, json={
                "name": name, "provider_type": "custom",
                "credentials": {"base_url": "http://127.0.0.1:9/v1", "api_key": "sk-placeholder"},
                "models": [{"is_custom": True, "is_enabled": True, **m} for m in models],
            })

        def names(self):
            return {p["name"] for p in test_client.get("/api/llm/providers", headers=headers).json()}

        def __call__(self, method, path, **kwargs):
            return test_client.request(method, f"/api/llm{path}", headers=headers, **kwargs)

    return Api()


M1, M2 = {"model_id": "m1", "name": "M1"}, {"model_id": "m2", "name": "M2"}


@pytest.mark.e2e
@pytest.mark.parametrize("name, models", [
    ("Gateway", [M1, {"model_id": "m2", "is_custom": False}]),
    ("Gateway", [M1, {"name": "No id"}]),
    ("Gateway", [M1, dict(M1, name="Again")]),
    ("   ", [M1]),
], ids=["model-without-name", "model-without-id", "model-twice", "blank-name"])
def test_a_provider_is_saved_with_all_its_models_or_not_at_all(llm_admin, name, models):
    before = llm_admin.names()
    refused = llm_admin.create(name, *models)
    assert refused.status_code == 400, refused.text
    assert llm_admin.names() == before
    # The corrected form goes through: nothing half-saved holds the name.
    assert llm_admin.create("Gateway", M1, M2).status_code == 200


@pytest.mark.e2e
def test_renaming_a_provider_is_saved(llm_admin):
    first, second = (llm_admin.create(n, M1, M2).json()["id"] for n in ("First", "Second"))

    def m2():
        [model] = [m for m in llm_admin("GET", "/models").json() if m["provider_id"] == first and m["model_id"] == "m2"]
        return model

    renamed = llm_admin("PUT", f"/providers/{first}", json={"name": "Renamed"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Renamed"
    assert "Renamed" in llm_admin.names() and "First" not in llm_admin.names()

    # A refused name keeps nothing of what was sent with it.
    off = {"id": m2()["id"], "model_id": "m2", "name": "M2", "is_enabled": False}
    assert llm_admin("PUT", f"/providers/{first}", json={"name": "Second", "models": [off]}).status_code == 409
    assert m2()["is_enabled"] is True
    assert llm_admin("PUT", f"/providers/{first}", json={"name": "Renamed", "models": [off]}).status_code == 200
    assert m2()["is_enabled"] is False
    assert llm_admin("PUT", f"/providers/{first}", json={"name": " "}).status_code == 400
    assert "Renamed" in llm_admin.names()

    # A deleted provider does not keep its name.
    assert llm_admin("DELETE", f"/providers/{second}").status_code == 200
    assert llm_admin("PUT", f"/providers/{first}", json={"name": "Second"}).status_code == 200


@pytest.mark.e2e
def test_the_fallback_order_drops_models_that_are_gone(llm_admin, monkeypatch):
    from app.ee import license as ee_license

    monkeypatch.setattr(ee_license, "_cached_license", ee_license.LicenseInfo(
        licensed=True, tier="enterprise", org_name="llm-provider-tests",
        features=["llm_fallback"], license_id="test-llm-providers",
    ))
    monkeypatch.setattr(ee_license, "_cache_initialized", True)
    models = [dict(M1), dict(M2), {"model_id": "m3", "name": "M3"}]
    llm_admin.create("Gateway", *models)
    ids = {m["model_id"]: m["id"] for m in llm_admin("GET", "/models").json()}
    order = [ids["m1"], ids["m2"], ids["m3"]]

    def saved():
        return [m["name"] for m in llm_admin("GET", "/fallback_order").json()["order"]]

    assert llm_admin("POST", "/fallback_order", json={"model_ids": order}).status_code == 200
    assert saved() == ["M1", "M2", "M3"]

    assert llm_admin("DELETE", f"/models/{ids['m2']}").status_code == 200
    assert llm_admin("POST", f"/models/{ids['m3']}/toggle", params={"enabled": False}).status_code == 200
    assert saved() == ["M1"]
    # A settings page opened before still sends the old list.
    assert llm_admin("POST", "/fallback_order", json={"model_ids": order}).status_code == 200
    assert saved() == ["M1"]
    assert llm_admin("POST", "/fallback_order", json={"model_ids": ["unknown"]}).status_code == 400
