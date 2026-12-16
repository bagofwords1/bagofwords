"""Context profiles: who sets them, and what the settings accept.

- An org admin (manage_settings) sets the organization's profile and the
  per-tool overrides through PUT /organization/settings; a member cannot.
- Bad values are refused with 400 and change nothing: an unknown profile, an
  unknown tool, an unknown override, or switching off a core tool.
- Overrides merge: setting one tool keeps the others; "default" removes one.
- A model's own profile is set by whoever manages that model (manage_llm, or
  the provider's manager); auto removes it so the organization's applies.
- GET /organization/context_profile reports the profile, a size estimate per
  profile, and each tool's state under the current overrides.
"""
import uuid

import pytest


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def org(test_client, bootstrap_admin, invite_user_to_org):
    admin = bootstrap_admin("ctxprof")
    t, org_id = admin["token"], admin["org_id"]
    sfx = uuid.uuid4().hex[:6]
    r = test_client.post("/api/llm/providers", json={
        "name": f"small-{sfx}", "provider_type": "anthropic",
        "credentials": {"api_key": "dummy-key"},
        "models": [{"model_id": f"small-{sfx}", "name": f"Small {sfx}", "is_custom": True}],
    }, headers=_h(t, org_id))
    assert r.status_code == 200, r.text
    provider_id = r.json()["id"]
    models = test_client.get("/api/llm/models", params={"kind": "all"}, headers=_h(t, org_id)).json()
    model_id = next(m["id"] for m in models if m["model_id"] == f"small-{sfx}")
    member = invite_user_to_org(org_id=org_id, admin_token=t)

    def call(who, method, path, **kw):
        token = t if who == "admin" else member["token"]
        return test_client.request(method, f"/api/{path}", headers=_h(token, org_id), **kw)

    def config(key):
        return call("admin", "GET", "organization/settings").json()["config"][key]["value"]

    return type("Org", (), dict(call=staticmethod(call), config=staticmethod(config), model=model_id,
                                provider=provider_id, member=member, admin=admin))


def _put(org, who, key, value):
    return org.call(who, "PUT", "organization/settings", json={"config": {key: {"value": value}}})


# ── organization profile ───────────────────────────────────────────────────

@pytest.mark.e2e
def test_admin_sets_the_organization_profile(org):
    assert org.config("context_profile") == "auto"
    for choice in ("slim", "compact", "regular", "auto"):
        assert _put(org, "admin", "context_profile", choice).status_code == 200
        assert org.config("context_profile") == choice
    assert _put(org, "admin", "context_profile", " Compact ").status_code == 200
    assert org.config("context_profile") == "compact"


@pytest.mark.e2e
@pytest.mark.parametrize("bad", ["huge", "", 7, None, ["slim"]])
def test_an_unknown_profile_is_refused(org, bad):
    _put(org, "admin", "context_profile", "slim")
    assert _put(org, "admin", "context_profile", bad).status_code in (400, 422)
    assert org.config("context_profile") == "slim"


@pytest.mark.e2e
@pytest.mark.parametrize("key,value", [("context_profile", "slim"), ("context_tool_overrides", {"send_email": "off"})])
def test_a_member_cannot_change_context_settings(org, key, value):
    before = org.config(key)
    assert _put(org, "member", key, value).status_code == 403
    assert org.config(key) == before


# ── tool overrides ─────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_overrides_merge_and_default_removes_one(org):
    assert _put(org, "admin", "context_tool_overrides", {"send_email": "off", "create_doc": "always"}).status_code == 200
    assert org.config("context_tool_overrides") == {"create_doc": "always", "send_email": "off"}
    assert _put(org, "admin", "context_tool_overrides", {"generate_image": "OFF"}).status_code == 200
    assert org.config("context_tool_overrides") == {"create_doc": "always", "generate_image": "off", "send_email": "off"}
    assert _put(org, "admin", "context_tool_overrides", {"send_email": "default"}).status_code == 200
    assert org.config("context_tool_overrides") == {"create_doc": "always", "generate_image": "off"}


@pytest.mark.e2e
@pytest.mark.parametrize("bad", [
    {"create_data": "off"},            # core: cannot be switched off
    {"read_instruction": "off"},
    {"no_such_tool": "always"},        # unknown tool
    {"search_tools": "off"},           # the search path itself is not a setting
    {"send_email": "sometimes"},       # unknown override
    ["send_email"],                    # not an object
])
def test_bad_overrides_are_refused_and_change_nothing(org, bad):
    _put(org, "admin", "context_tool_overrides", {"send_email": "off"})
    assert _put(org, "admin", "context_tool_overrides", bad).status_code in (400, 422)
    assert org.config("context_tool_overrides") == {"send_email": "off"}


@pytest.mark.e2e
def test_core_tools_may_still_be_always_on(org):
    assert _put(org, "admin", "context_tool_overrides", {"create_data": "always"}).status_code == 200
    assert org.config("context_tool_overrides") == {"create_data": "always"}


# ── overview ───────────────────────────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("who", ["admin", "member"])
def test_overview_reports_profiles_and_tool_states(org, who):
    _put(org, "admin", "context_profile", "compact")
    _put(org, "admin", "context_tool_overrides", {"send_email": "off", "create_doc": "always"})
    r = org.call(who, "GET", "organization/context_profile")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["organization_profile"] == "compact"
    sizes = {p: body["profiles"][p]["total"] for p in ("slim", "compact", "regular")}
    assert 0 < sizes["slim"] < sizes["compact"] < sizes["regular"]
    tools = {t["name"]: t for t in body["tools"]}
    assert tools["create_data"]["locked"] and set(tools["create_data"]["states"].values()) == {"native"}
    assert set(tools["send_email"]["states"].values()) == {"off"} and tools["send_email"]["override"] == "off"
    assert set(tools["create_doc"]["states"].values()) == {"native"}
    assert not any(n.startswith(("mcp__", "browser_", "submit_")) or n in ("search_tools", "call_tool") for n in tools)


# ── a model's own profile ──────────────────────────────────────────────────

@pytest.mark.e2e
def test_admin_sets_a_models_profile_and_auto_resets_it(org):
    r = org.call("admin", "GET", f"llm/models/{org.model}/context_profile")
    assert r.status_code == 200 and r.json()["choice"] == "auto"
    _put(org, "admin", "context_profile", "compact")
    assert org.call("admin", "GET", f"llm/models/{org.model}/context_profile").json() == {
        "choice": "auto", "profile": "compact", "source": "organization"}

    r = org.call("admin", "POST", f"llm/models/{org.model}/set_context_profile", params={"profile": "slim"})
    assert r.status_code == 200, r.text
    assert r.json()["choice"] == "slim" and r.json()["profile"] == "slim" and r.json()["source"] == "model"
    model = next(m for m in org.call("admin", "GET", "llm/models", params={"kind": "all"}).json() if m["id"] == org.model)
    assert (model.get("config") or {}).get("context_profile") == "slim"

    r = org.call("admin", "POST", f"llm/models/{org.model}/set_context_profile", params={"profile": "auto"})
    assert r.status_code == 200 and r.json()["choice"] == "auto" and r.json()["profile"] == "compact"


@pytest.mark.e2e
def test_a_bad_model_profile_is_refused(org):
    r = org.call("admin", "POST", f"llm/models/{org.model}/set_context_profile", params={"profile": "huge"})
    assert r.status_code == 400
    assert org.call("admin", "GET", f"llm/models/{org.model}/context_profile").json()["choice"] == "auto"


@pytest.mark.e2e
def test_a_member_cannot_set_a_models_profile(org):
    r = org.call("member", "POST", f"llm/models/{org.model}/set_context_profile", params={"profile": "slim"})
    assert r.status_code == 403
    assert org.call("admin", "GET", f"llm/models/{org.model}/context_profile").json()["choice"] == "auto"


@pytest.mark.e2e
def test_the_providers_manager_sets_its_models_profile(org, test_client, enterprise_license):
    uid = org.member["user_id"]
    r = test_client.put(f"/api/llm/providers/{org.provider}/managers/{uid}", headers=_h(org.admin["token"], org.admin["org_id"]))
    assert r.status_code == 200, r.text
    r = org.call("member", "POST", f"llm/models/{org.model}/set_context_profile", params={"profile": "compact"})
    assert r.status_code == 200, r.text
    assert org.call("admin", "GET", f"llm/models/{org.model}/context_profile").json()["choice"] == "compact"
