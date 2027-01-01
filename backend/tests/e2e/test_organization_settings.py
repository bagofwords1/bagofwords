import pytest
from io import BytesIO


def create_test_png_image(width=100, height=100, color=(255, 0, 0)):
    """Create a valid PNG image for testing using Pillow."""
    from PIL import Image
    
    # Create a simple colored image
    img = Image.new('RGB', (width, height), color)
    
    # Save to bytes
    buffer = BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)
    return buffer.getvalue()


@pytest.mark.e2e
def test_get_organization_settings(
    get_organization_settings,
    create_user,
    login_user,
    whoami
):
    """Test fetching organization settings."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    
    settings = get_organization_settings(user_token=user_token, org_id=org_id)
    
    assert settings is not None
    assert "config" in settings or settings.get("config") is None  # May be empty initially


@pytest.mark.e2e
def test_update_organization_settings_general(
    get_organization_settings,
    update_organization_settings,
    create_user,
    login_user,
    whoami
):
    """Test updating general organization settings (AI analyst name, bow credit)."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    
    # Update general settings
    new_config = {
        "general": {
            "ai_analyst_name": "Custom AI Assistant",
            "bow_credit": False
        }
    }
    
    updated_settings = update_organization_settings(
        config=new_config,
        user_token=user_token,
        org_id=org_id
    )
    
    assert updated_settings is not None
    assert updated_settings["config"]["general"]["ai_analyst_name"] == "Custom AI Assistant"
    assert updated_settings["config"]["general"]["bow_credit"] is False
    
    # Verify settings persisted
    fetched_settings = get_organization_settings(user_token=user_token, org_id=org_id)
    assert fetched_settings["config"]["general"]["ai_analyst_name"] == "Custom AI Assistant"
    assert fetched_settings["config"]["general"]["bow_credit"] is False


@pytest.mark.e2e
def test_upload_organization_icon(
    upload_organization_icon,
    get_organization_settings,
    get_organization_icon,
    create_user,
    login_user,
    whoami
):
    """Test uploading an organization icon."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    
    # Create a test PNG image
    png_data = create_test_png_image()
    
    # Upload icon
    result = upload_organization_icon(
        icon_content=png_data,
        filename="test_icon.png",
        content_type="image/png",
        user_token=user_token,
        org_id=org_id
    )
    
    assert result is not None
    assert result["config"]["general"]["icon_key"] is not None
    assert result["config"]["general"]["icon_url"] is not None
    assert "/api/general/icon/" in result["config"]["general"]["icon_url"]
    
    # Verify icon is accessible
    icon_key = result["config"]["general"]["icon_key"]
    icon_response = get_organization_icon(icon_key)
    assert icon_response.status_code == 200


@pytest.mark.e2e
def test_delete_organization_icon(
    upload_organization_icon,
    delete_organization_icon,
    get_organization_settings,
    get_organization_icon,
    create_user,
    login_user,
    whoami
):
    """Test deleting an organization icon."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    
    # First upload an icon
    png_data = create_test_png_image()
    upload_result = upload_organization_icon(
        icon_content=png_data,
        filename="test_icon.png",
        content_type="image/png",
        user_token=user_token,
        org_id=org_id
    )
    
    icon_key = upload_result["config"]["general"]["icon_key"]
    assert icon_key is not None
    
    # Delete the icon
    delete_result = delete_organization_icon(user_token=user_token, org_id=org_id)
    
    assert delete_result["config"]["general"]["icon_key"] is None
    assert delete_result["config"]["general"]["icon_url"] is None
    
    # Verify icon is no longer accessible
    icon_response = get_organization_icon(icon_key)
    assert icon_response.status_code == 404


@pytest.mark.e2e
def test_update_organization_settings_full_workflow(
    get_organization_settings,
    update_organization_settings,
    upload_organization_icon,
    delete_organization_icon,
    create_user,
    login_user,
    whoami
):
    """Test full workflow: update settings, upload icon, update again, remove icon."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']
    
    # 1. Set initial general settings
    initial_config = {
        "general": {
            "ai_analyst_name": "Data Bot",
            "bow_credit": True
        }
    }
    result = update_organization_settings(config=initial_config, user_token=user_token, org_id=org_id)
    assert result["config"]["general"]["ai_analyst_name"] == "Data Bot"
    
    # 2. Upload an icon
    png_data = create_test_png_image()
    icon_result = upload_organization_icon(
        icon_content=png_data,
        user_token=user_token,
        org_id=org_id
    )
    icon_key = icon_result["config"]["general"]["icon_key"]
    icon_url = icon_result["config"]["general"]["icon_url"]
    assert icon_key is not None
    
    # 3. Update settings again (should preserve icon)
    updated_config = {
        "general": {
            "ai_analyst_name": "Analytics Assistant",
            "bow_credit": False,
            "icon_key": icon_key,
            "icon_url": icon_url
        }
    }
    result = update_organization_settings(config=updated_config, user_token=user_token, org_id=org_id)
    assert result["config"]["general"]["ai_analyst_name"] == "Analytics Assistant"
    assert result["config"]["general"]["icon_key"] == icon_key
    
    # 4. Remove icon
    delete_result = delete_organization_icon(user_token=user_token, org_id=org_id)
    assert delete_result["config"]["general"]["icon_key"] is None
    
    # 5. Verify final state
    final_settings = get_organization_settings(user_token=user_token, org_id=org_id)
    assert final_settings["config"]["general"]["ai_analyst_name"] == "Analytics Assistant"
    assert final_settings["config"]["general"]["bow_credit"] is False
    assert final_settings["config"]["general"]["icon_key"] is None




@pytest.mark.e2e
def test_session_staleness_settings_defaults_and_update(
    test_client,
    get_organization_settings,
    update_organization_settings,
    create_user,
    login_user,
    whoami
):
    """Teams/WhatsApp session staleness: defaults surface, valid updates persist,
    out-of-range values are rejected with 400."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    # Defaults are synced into the config on first read.
    settings = get_organization_settings(user_token=user_token, org_id=org_id)
    assert settings["config"]["teams_session_max_age_hours"] == 120
    assert settings["config"]["whatsapp_session_max_age_hours"] == 24

    # Valid updates persist.
    updated = update_organization_settings(
        config={"teams_session_max_age_hours": 48, "whatsapp_session_max_age_hours": 12},
        user_token=user_token,
        org_id=org_id
    )
    assert updated["config"]["teams_session_max_age_hours"] == 48
    assert updated["config"]["whatsapp_session_max_age_hours"] == 12

    fetched = get_organization_settings(user_token=user_token, org_id=org_id)
    assert fetched["config"]["teams_session_max_age_hours"] == 48
    assert fetched["config"]["whatsapp_session_max_age_hours"] == 12

    # Out-of-range / non-integer values are rejected.
    headers = {"Authorization": f"Bearer {user_token}", "X-Organization-Id": str(org_id)}
    for key in ("teams_session_max_age_hours", "whatsapp_session_max_age_hours"):
        for bad in (0, 721, "12"):
            response = test_client.put(
                "/api/organization/settings",
                json={"config": {key: bad}},
                headers=headers
            )
            assert response.status_code == 400, (key, bad, response.json())

    # Rejected updates must not have persisted.
    final = get_organization_settings(user_token=user_token, org_id=org_id)
    assert final["config"]["teams_session_max_age_hours"] == 48
    assert final["config"]["whatsapp_session_max_age_hours"] == 12


@pytest.mark.e2e
def test_voice_input_feature_defaults_off_and_toggle_persists(
    get_organization_settings,
    update_organization_settings,
    create_user,
    login_user,
    whoami
):
    """The composer's voice-input gate is a regular editable feature flag:
    it surfaces on first read (default off, so no org shows the microphone
    until an admin opts in), an enable persists across reads, and it can
    be turned back off."""
    user = create_user()
    user_token = login_user(user["email"], user["password"])
    org_id = whoami(user_token)['organizations'][0]['id']

    settings = get_organization_settings(user_token=user_token, org_id=org_id)
    feature = settings["config"]["enable_voice_input"]
    assert feature["value"] is False
    assert feature["editable"] is True
    assert feature["state"] == "disabled"

    for value in (True, False):
        updated = update_organization_settings(
            config={"enable_voice_input": {"value": value}},
            user_token=user_token,
            org_id=org_id,
        )
        assert updated["config"]["enable_voice_input"]["value"] is value
        fetched = get_organization_settings(user_token=user_token, org_id=org_id)
        assert fetched["config"]["enable_voice_input"]["value"] is value
        assert fetched["config"]["enable_voice_input"]["state"] == ("enabled" if value else "disabled")


def _put_settings(test_client, token, org_id, config):
    return test_client.put(
        "/api/organization/settings",
        json={"config": config},
        headers={"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)},
    )


@pytest.mark.e2e
@pytest.mark.parametrize("first, second", [
    ({"ai_analyst_name": "Insight Bot"}, {"bow_credit": False}),
    ({"bow_credit": False}, {"ai_analyst_name": "Numbers"}),
    ({"ai_analyst_name": "Ledger"}, {"bow_credit": True}),
])
def test_general_settings_saved_one_field_at_a_time_keep_each_other(
    test_client, get_organization_settings, create_user, login_user, whoami, first, second
):
    """Settings → General saves each field on its own. Saving one key of
    config.general must keep every other stored key, in any order."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)['organizations'][0]['id']

    assert _put_settings(test_client, token, org_id, {"general": first}).status_code == 200
    assert _put_settings(test_client, token, org_id, {"general": second}).status_code == 200

    general = get_organization_settings(user_token=token, org_id=org_id)["config"]["general"]
    for key, value in {**first, **second}.items():
        assert general[key] == value


@pytest.mark.e2e
@pytest.mark.parametrize("bad_name", ["", "   "])
def test_general_settings_reject_empty_analyst_name(
    test_client, get_organization_settings, create_user, login_user, whoami, bad_name
):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)['organizations'][0]['id']
    assert _put_settings(test_client, token, org_id, {"general": {"ai_analyst_name": "Kept"}}).status_code == 200

    resp = _put_settings(test_client, token, org_id, {"general": {"ai_analyst_name": bad_name}})

    assert resp.status_code == 400
    general = get_organization_settings(user_token=token, org_id=org_id)["config"]["general"]
    assert general["ai_analyst_name"] == "Kept"


@pytest.mark.e2e
def test_general_settings_writer_does_not_touch_icon(
    test_client, get_organization_settings, upload_organization_icon, create_user, login_user, whoami
):
    """The icon is owned by the icon endpoints: a settings save, whether it
    omits the icon fields or sends other values, leaves the stored icon as is."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)['organizations'][0]['id']
    uploaded = upload_organization_icon(icon_content=create_test_png_image(), user_token=token, org_id=org_id)
    icon_key = uploaded["config"]["general"]["icon_key"]
    icon_url = uploaded["config"]["general"]["icon_url"]

    assert _put_settings(test_client, token, org_id, {"general": {"bow_credit": False}}).status_code == 200
    assert _put_settings(test_client, token, org_id, {"general": {"icon_key": None, "icon_url": "https://elsewhere.example/x.png"}}).status_code == 200

    general = get_organization_settings(user_token=token, org_id=org_id)["config"]["general"]
    assert general["icon_key"] == icon_key
    assert general["icon_url"] == icon_url


@pytest.mark.e2e
def test_admin_only_settings_reach_settings_managers_alone(
    test_client, get_organization_settings, create_user, login_user, whoami, monkeypatch
):
    """Who may join, security and usage limits are for settings managers. A
    member still gets what the app itself runs on, in a response of the same
    shape, and the stored values are untouched by their reading it."""
    from app.ee import license as ee_license  # the sign-up policy is a licensed feature
    monkeypatch.setattr(ee_license, "_cached_license", ee_license.LicenseInfo(
        licensed=True, tier="enterprise", org_name="settings-tests"))
    monkeypatch.setattr(ee_license, "_cache_initialized", True)
    admin = create_user()
    admin_token = login_user(admin["email"], admin["password"])
    org_id = whoami(admin_token)['organizations'][0]['id']
    headers = {"Authorization": f"Bearer {admin_token}", "X-Organization-Id": org_id}

    r = test_client.put("/api/organization/signup-policy", headers=headers, json={
        "enabled": True, "allowed_domains": ["internal.example"], "auto_invite_role": "member"})
    assert r.status_code == 200, r.text
    assert _put_settings(test_client, admin_token, org_id, {
        "general": {"ai_analyst_name": "Ada"},
        "session_lifetime_hours": 5,
        "prompt_rate_limit_per_hour": 41,
        "suggest_instructions": {"value": False},
    }).status_code == 200
    r = test_client.post(f"/api/organizations/{org_id}/members", headers=headers,
                         json={"organization_id": org_id, "email": "reader@internal.example", "role": "member"})
    assert r.status_code == 200, r.text
    create_user(email="reader@internal.example", password="test123")
    member_token = login_user("reader@internal.example", "test123")

    seen = get_organization_settings(user_token=member_token, org_id=org_id)["config"]
    full = get_organization_settings(user_token=admin_token, org_id=org_id)["config"]

    assert full["signup_policy"]["allowed_domains"] == ["internal.example"]
    assert full["session_lifetime_hours"] == 5
    assert full["prompt_rate_limit_per_hour"]["value"] == 41
    assert "internal.example" not in str(seen)
    assert seen["session_lifetime_hours"] != 5
    assert seen["prompt_rate_limit_per_hour"]["value"] != 41

    assert seen["general"]["ai_analyst_name"] == "Ada"
    assert seen["suggest_instructions"]["value"] is False
    assert set(seen) == set(full)
