"""Unit tests for the MCP connector presets and the data_shape license gate."""
import pytest

from app.schemas.data_source_registry import (
    mcp_presets, mcp_preset,
)
from app.services.connection_service import (
    ConnectionService, _user_auth_needs_enterprise, _looks_like_auth_challenge,
)


def test_presets_include_default_dcr_set():
    keys = {p["key"] for p in mcp_presets()}
    assert {"monday", "notion", "atlassian", "linear", "sentry", "fathom"} <= keys


def test_dcr_presets_are_oauth():
    # The zero-setup (DCR) set connects via per-user OAuth.
    for key in ("monday", "notion", "atlassian", "linear", "sentry", "fathom"):
        assert mcp_preset(key).auth == "oauth"
    # GitHub needs an OAuth app.
    assert mcp_preset("github").auth == "oauth_app"


def test_fathom_preset():
    f = mcp_preset("fathom")
    assert f.server_url == "https://api.fathom.ai/mcp"
    assert f.transport == "streamable_http"
    assert f.allowed_auth == ["dcr"]
    assert f.title == "Fathom"
    assert f.sample_tools == [
        "get_identity", "list_teams", "list_meetings", "get_meeting_summary",
        "get_meeting_transcript", "find_person", "find_relevant_meetings",
        "get_relevant_meetings_result", "scan_meeting_summaries", "search_meetings",
        "get_recording_by_call_id", "get_recording_by_url",
    ]


def test_linear_preset_is_per_user_oauth_with_token_fallback():
    p = mcp_preset("linear")
    assert p.server_url == "https://mcp.linear.app/mcp"
    assert p.auth == "oauth"
    assert p.allowed_auth == ["dcr", "bearer"]


def test_microsoft_learn_preset_is_public():
    m = mcp_preset("microsoft_learn")
    assert m.server_url == "https://learn.microsoft.com/api/mcp"
    assert m.transport == "streamable_http"
    assert m.auth == "none"
    assert m.allowed_auth == ["none"]
    assert m.oauth_defaults is None
    assert m.sample_tools == [
        "microsoft_docs_search", "microsoft_code_sample_search", "microsoft_docs_fetch",
    ]


def test_x_preset_is_bearer():
    # X has no DCR — it connects with an app-only bearer token from the
    # X Developer Portal, over streamable HTTP.
    x = mcp_preset("x")
    assert x.auth == "bearer"
    assert x.server_url == "https://api.x.com/mcp"
    assert x.transport == "streamable_http"


def test_license_gate_is_data_shape_scoped():
    # Integrations (tools/files/objects) → per-user auth is free.
    assert _user_auth_needs_enterprise("mcp") is False
    assert _user_auth_needs_enterprise("onedrive") is False
    # Warehouses/databases (tables) → Enterprise.
    assert _user_auth_needs_enterprise("postgresql") is True
    # Unknown type → conservative (gated).
    assert _user_auth_needs_enterprise("totally_unknown_type") is True


# ── Preset-scoped form defaults ────────────────────────────────────────────
# oauth_app presets carry their provider OAuth constants so the connect form can
# pre-fill them (the admin only supplies client_id/secret) instead of asking for
# invariant endpoints by hand.

def test_oauth_app_presets_prefill_endpoints():
    for key in ("x", "github", "google_drive", "hubspot"):
        d = mcp_preset(key).oauth_defaults
        assert d is not None, f"{key} should carry oauth_defaults"
        assert d.authorize_url and d.authorize_url.startswith("https://")
        assert d.token_url and d.token_url.startswith("https://")


def test_x_oauth_defaults_are_correct():
    d = mcp_preset("x").oauth_defaults
    assert d.authorize_url == "https://x.com/i/oauth2/authorize"
    assert d.token_url == "https://api.x.com/2/oauth2/token"
    # tweet.write (not the invalid twitter.write) is the X scope for posting.
    assert "tweet.write" in d.scopes
    assert "twitter.write" not in d.scopes
    # X spells the refresh-token scope offline.access (dot), never
    # offline_access (underscore) — the underscore makes X drop the refresh
    # token. Guard both directions.
    assert "offline.access" in d.scopes
    assert "offline_access" not in d.scopes
    # X is a confidential client: token exchange must use HTTP Basic auth.
    assert d.token_endpoint_auth_method == "client_secret_basic"


def test_dcr_presets_have_no_oauth_defaults():
    # DCR discovers its endpoints — no admin-entered constants needed.
    for key in ("monday", "notion", "atlassian", "linear", "sentry", "fathom"):
        assert mcp_preset(key).oauth_defaults is None


def test_preset_allowed_auth_gating():
    # X's server has no DCR, so the tile must not offer it.
    assert "dcr" not in (mcp_preset("x").allowed_auth or [])
    assert "oauth_app" in mcp_preset("x").allowed_auth
    # DCR presets offer only the zero-setup sign-in path.
    assert mcp_preset("monday").allowed_auth == ["dcr"]
    # oauth_app-only presets.
    assert mcp_preset("hubspot").allowed_auth == ["oauth_app"]
    # GitHub also takes a personal access token; the OAuth app stays the default.
    assert mcp_preset("github").allowed_auth == ["oauth_app", "bearer"]
    assert mcp_preset("github").auth == "oauth_app"
    assert any(s.code == "{oauth_redirect_uri}" for s in mcp_preset("github").setup_guide)


# ── HubSpot ────────────────────────────────────────────────────────────────
# HubSpot's hosted CRM MCP server. Probed live 2026-09; each assertion below
# pins something the probe established and that is easy to "correct" wrongly.

def test_hubspot_preset_is_oauth_app_not_dcr():
    # HubSpot's AS metadata advertises no registration_endpoint, so the tile must
    # not offer the zero-setup DCR path — it needs a registered HubSpot app.
    hs = mcp_preset("hubspot")
    assert hs is not None, "hubspot must be in the MCP catalog"
    assert hs.auth == "oauth_app"
    assert "dcr" not in (hs.allowed_auth or [])


def test_hubspot_server_url_has_no_path():
    # HubSpot serves MCP at the ROOT of mcp.hubspot.com; /mcp is a 404. The
    # connect form matches presets by exact server_url, so a path here breaks
    # both the connection and preset recognition in edit mode.
    assert mcp_preset("hubspot").server_url == "https://mcp.hubspot.com"


def test_hubspot_uses_mcp_scoped_oauth_endpoints():
    # The MCP server advertises its own endpoints, NOT HubSpot's classic
    # app.hubspot.com / api.hubapi.com OAuth pair.
    d = mcp_preset("hubspot").oauth_defaults
    assert d.authorize_url == "https://mcp.hubspot.com/oauth/authorize/user"
    assert d.token_url == "https://mcp.hubspot.com/oauth/v3/token"
    assert "app.hubspot.com" not in d.authorize_url
    assert "api.hubapi.com" not in d.token_url


def test_hubspot_token_auth_and_audience_defaults():
    d = mcp_preset("hubspot").oauth_defaults
    # HubSpot advertises client_secret_post, which is our default → left unset
    # rather than restated (X sets client_secret_basic because it differs).
    assert d.token_endpoint_auth_method is None
    # HubSpot does not advertise RFC 8707 resource indicators; sending an
    # unexpected `resource` on the token request risks a rejection.
    assert d.audience is None


def test_hubspot_scopes_are_read_only_and_normalize():
    from app.routes.connection_oauth import _normalize_scopes
    d = mcp_preset("hubspot").oauth_defaults
    normalized = _normalize_scopes(d.scopes)
    scopes = normalized.split()
    # `oauth` is required of every HubSpot app; the CRM scopes are the read-only
    # set available on every portal tier.
    assert "oauth" in scopes
    assert "crm.objects.contacts.read" in scopes
    # Default must not request write access.
    assert not [s for s in scopes if s.endswith(".write")]
    # RFC 6749 wants space-delimited scopes on the authorize request.
    assert "," not in normalized


def test_hubspot_sample_tools_are_the_discovered_ones():
    # Filled from a live tools/list against a real portal (2026-09), not guessed.
    # query_crm_data is the one that matters: HubSpot CRM over SQL.
    tools = mcp_preset("hubspot").sample_tools
    assert tools and "query_crm_data" in tools
    assert {"search_crm_objects", "get_properties", "search_properties"} <= set(tools)


def test_hubspot_preset_scopes_are_documentation_only():
    # A HubSpot MCP Connector app grants a fixed bundle from its own config; the
    # `scope` parameter does not control it (verified live: 4 requested, 37
    # granted). The value is kept as guidance for configuring the app, so it must
    # stay read-only and must not imply write access.
    from app.routes.connection_oauth import _normalize_scopes
    scopes = _normalize_scopes(mcp_preset("hubspot").oauth_defaults.scopes).split()
    assert not [s for s in scopes if s.endswith(".write")]


def test_hubspot_is_a_services_tile_and_serializes():
    hs = next(p for p in mcp_presets() if p["key"] == "hubspot")
    assert hs["category"] == "services"          # a SaaS app, like Salesforce
    assert hs["transport"] == "streamable_http"
    assert hs["title"] == "HubSpot"
    assert hs["oauth_defaults"]["authorize_url"].startswith("https://mcp.hubspot.com/")


def test_hubspot_catalog_guide_shows_the_oauth_redirect_uri():
    from app.core.base_url import connection_oauth_redirect_uri
    guide = next(p for p in mcp_presets() if p["key"] == "hubspot")["setup_guide"]
    assert guide and all(step["title"] and step["body"] for step in guide)
    assert [step["code"] for step in guide if step["code"]] == [connection_oauth_redirect_uri()]


def test_presets_with_a_guide_do_not_share_a_registry_type_name():
    from app.schemas.data_source_registry import REGISTRY
    guided = {p["key"] for p in mcp_presets() if p["setup_guide"]}
    assert guided and not guided & set(REGISTRY)


def test_presets_without_a_guide_serialize_it_as_none():
    assert next(p for p in mcp_presets() if p["key"] == "notion")["setup_guide"] is None


def test_scope_normalization_comma_or_space():
    # The form accepts comma- or space-separated scopes; the authorize request
    # must be space-delimited (RFC 6749).
    from app.routes.connection_oauth import _normalize_scopes
    assert _normalize_scopes("tweet.read, tweet.write, users.read") == "tweet.read tweet.write users.read"
    assert _normalize_scopes("openid profile offline_access") == "openid profile offline_access"
    assert _normalize_scopes("a,b,  c ,") == "a b c"
    assert _normalize_scopes("") == ""


def test_catalog_exposes_preset_form_spec():
    # The new fields must serialize through mcp_presets() → GET /connectors/catalog.
    x = next(p for p in mcp_presets() if p["key"] == "x")
    assert "allowed_auth" in x and "oauth_defaults" in x and "sample_tools" in x
    assert x["oauth_defaults"]["authorize_url"] == "https://x.com/i/oauth2/authorize"
    # token_endpoint_auth_method must serialize through so the connect form can
    # prefill it (X → client_secret_basic).
    assert x["oauth_defaults"]["token_endpoint_auth_method"] == "client_secret_basic"


def test_sample_tools_present():
    # X keeps a hand-curated sample (not in the Anthropic directory).
    assert "get_users_by_username" in (mcp_preset("x").sample_tools or [])
    # Directory-sourced previews for the DCR / Google presets.
    assert "search" in (mcp_preset("notion").sample_tools or [])
    assert mcp_preset("monday").sample_tools  # populated from the directory
    assert mcp_preset("linear").sample_tools
    # GitHub isn't in the directory → no static preview.
    assert mcp_preset("github").sample_tools is None


# ── Test-connection reinterpretation for per-user OAuth MCP ─────────────────

class _FakeClient:
    """Stub MCP client: atest_connection returns a preset result, no network."""
    def __init__(self, fail_message=None):
        self._fail_message = fail_message

    async def atest_connection(self):
        if self._fail_message:
            return {"success": False, "message": self._fail_message}
        return {"success": True, "message": "ok"}

    async def alist_tools(self):
        return [{"name": "a"}, {"name": "b"}]


def test_auth_challenge_detection():
    assert _looks_like_auth_challenge("Client error '401 Unauthorized' for url ...")
    assert _looks_like_auth_challenge("403 Forbidden")
    assert not _looks_like_auth_challenge("Name or service not known")
    assert not _looks_like_auth_challenge(None)


@pytest.mark.asyncio
async def test_oauth_mcp_test_treats_auth_challenge_as_pass(monkeypatch):
    # oauth_app has no token at config time; a 401 means "reachable, needs
    # sign-in" — the healthy state, so the test should PASS.
    svc = ConnectionService()
    fake = _FakeClient(fail_message="Failed to connect to MCP server: Client error '401 Unauthorized' for url 'https://api.x.com/mcp'")
    monkeypatch.setattr(svc, "_resolve_client_by_type", lambda **kw: fake)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://api.x.com/mcp", "auth_type": "oauth_app"}, {}
    )
    assert res["success"] is True
    assert res.get("requires_user_auth") is True


@pytest.mark.asyncio
async def test_oauth_mcp_test_unreachable_still_fails(monkeypatch):
    # A non-auth error (DNS/refused) is a real failure even in oauth mode.
    svc = ConnectionService()
    fake = _FakeClient(fail_message="Failed to connect to MCP server: [Errno -2] Name or service not known")
    monkeypatch.setattr(svc, "_resolve_client_by_type", lambda **kw: fake)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://nope.invalid/mcp", "auth_type": "oauth_app"}, {}
    )
    assert res["success"] is False


@pytest.mark.asyncio
async def test_bearer_mcp_401_still_fails(monkeypatch):
    # bearer mode carries a token — a 401 is a genuine failure (bad token),
    # NOT "needs sign-in". Must not be reinterpreted as a pass.
    svc = ConnectionService()
    fake = _FakeClient(fail_message="Failed to connect to MCP server: Client error '401 Unauthorized'")
    monkeypatch.setattr(svc, "_resolve_client_by_type", lambda **kw: fake)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://api.x.com/mcp", "auth_type": "bearer"}, {"token": "bad"}
    )
    assert res["success"] is False


# ── DCR Verify runs discovery ──────────────────────────────────────────────
# Reachability alone is a false green for DCR: the 401 is the healthy state,
# and the step that can actually fail — discovery — used to run only at Sign in.

_DISCOVERED = {
    "issuer": "https://auth.vendor.example.com",
    "authorize_url": "https://auth.vendor.example.com/authorize",
    "token_url": "https://auth.vendor.example.com/oauth/token",
    "registration_endpoint": "https://auth.vendor.example.com/oidc/register",
    "resource": "https://mcp.vendor.example.com/mcp",
    "scopes": "mcp:read offline_access",
    "scopes_source": "challenge",
}


def _dcr_setup(monkeypatch, discover):
    import app.services.mcp_dcr_service as dcr
    svc = ConnectionService()
    fake = _FakeClient(fail_message="Failed to connect to MCP server: Client error '401 Unauthorized'")
    monkeypatch.setattr(svc, "_resolve_client_by_type", lambda **kw: fake)
    monkeypatch.setattr(dcr, "discover_mcp_oauth", discover)
    return svc


@pytest.mark.asyncio
async def test_dcr_verify_reports_what_sign_in_will_request(monkeypatch):
    async def discover(url, **_):
        return dict(_DISCOVERED)
    svc = _dcr_setup(monkeypatch, discover)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://mcp.vendor.example.com/mcp", "auth_type": "dcr"}, {}
    )
    assert res["success"] is True
    assert res["requires_user_auth"] is True
    assert res["detected"]["scopes"] == "mcp:read offline_access"
    assert res["detected"]["scopes_source"] == "challenge"
    assert res["detected"]["effective_scopes"] == "mcp:read offline_access"
    assert "mcp:read offline_access" in res["message"]


@pytest.mark.asyncio
async def test_dcr_verify_shows_admin_override_as_effective(monkeypatch):
    async def discover(url, **_):
        return dict(_DISCOVERED)
    svc = _dcr_setup(monkeypatch, discover)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://mcp.vendor.example.com/mcp", "auth_type": "dcr"},
        {"scopes": "custom:one"},
    )
    assert res["success"] is True
    assert res["detected"]["scopes"] == "mcp:read offline_access"   # what the server says
    assert res["detected"]["effective_scopes"] == "custom:one"      # what will be sent
    assert "custom:one" in res["message"]


@pytest.mark.asyncio
async def test_dcr_verify_fails_when_discovery_fails(monkeypatch):
    async def discover(url, **_):
        raise ValueError(f"Could not discover OAuth metadata for MCP server {url}")
    svc = _dcr_setup(monkeypatch, discover)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://mcp.vendor.example.com/mcp", "auth_type": "dcr"}, {}
    )
    assert res["success"] is False
    assert "discovery failed" in res["message"]
    assert "Could not discover OAuth metadata" in res["message"]


@pytest.mark.asyncio
async def test_dcr_verify_fails_when_server_cannot_register_clients(monkeypatch):
    async def discover(url, **_):
        return {**_DISCOVERED, "registration_endpoint": None}
    svc = _dcr_setup(monkeypatch, discover)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://mcp.vendor.example.com/mcp", "auth_type": "dcr"}, {}
    )
    assert res["success"] is False
    assert "registration_endpoint" in res["message"]
    assert "admin-registered OAuth app" in res["message"]


@pytest.mark.asyncio
async def test_oauth_app_verify_does_not_run_discovery(monkeypatch):
    # An admin-registered app has its endpoints already; nothing to discover.
    called = []
    async def discover(url, **_):
        called.append(url)
        return dict(_DISCOVERED)
    svc = _dcr_setup(monkeypatch, discover)
    res = await svc.test_connection_params(
        "mcp", {"server_url": "https://mcp.vendor.example.com/mcp", "auth_type": "oauth_app"}, {}
    )
    assert res["success"] is True
    assert called == []
    assert "detected" not in res


# ── 2026-12 catalog expansion ──────────────────────────────────────────────

NEW_DCR = (
    "stripe", "airtable", "clickup", "miro", "attio", "pylon", "granola", "zapier",
    "tavily", "datadog", "grafana", "cloudflare", "supabase", "postman",
)
NEW_PUBLIC = ("exa", "parallel_search", "context7", "deepwiki", "aws_knowledge", "hugging_face")
NEW_OAUTH_APP = (
    "google_calendar", "google_sheets", "google_docs", "google_slides",
    "asana", "box", "dropbox", "zoom", "docusign", "azure_devops",
)


def test_catalog_keys_and_urls_are_unique():
    # Edit mode and agent icons resolve a connection to its tile by exact
    # server_url, so two presets sharing one would swap brands.
    presets = mcp_presets()
    assert len({p["key"] for p in presets}) == len(presets)
    assert len({p["server_url"] for p in presets}) == len(presets)


@pytest.mark.parametrize("key", NEW_DCR)
def test_new_dcr_presets(key):
    p = mcp_preset(key)
    assert (p.auth, p.allowed_auth, p.oauth_defaults) == ("oauth", ["dcr"], None)


@pytest.mark.parametrize("key", NEW_PUBLIC)
def test_new_public_presets(key):
    p = mcp_preset(key)
    assert (p.auth, p.allowed_auth, p.oauth_defaults) == ("none", ["none"], None)
    assert p.sample_tools


@pytest.mark.parametrize("key", NEW_OAUTH_APP)
def test_new_oauth_app_presets(key):
    p = mcp_preset(key)
    assert (p.auth, p.allowed_auth) == ("oauth_app", ["oauth_app"])
    assert p.oauth_defaults.authorize_url.startswith("https://")
    assert p.oauth_defaults.token_url.startswith("https://")
    # The admin has to register an app, so the form must show the redirect URL.
    assert any(s.code == "{oauth_redirect_uri}" for s in p.setup_guide)


@pytest.mark.parametrize("key", ["google_calendar", "google_sheets", "google_docs", "google_slides"])
def test_google_workspace_presets_are_read_only_and_audience_bound(key):
    p = mcp_preset(key)
    assert p.oauth_defaults.audience == p.server_url
    google_scopes = [s for s in p.oauth_defaults.scopes.split(", ") if s.startswith("https://")]
    assert google_scopes
    assert all(s.endswith((".readonly", ".freebusy")) for s in google_scopes)


def test_vendor_specific_oauth_quirks():
    # Asana fails sign-in with "Invalid scope(s) requested" on any scope.
    assert not mcp_preset("asana").oauth_defaults.scopes
    # Zoom's token endpoint takes HTTP Basic only.
    assert mcp_preset("zoom").oauth_defaults.token_endpoint_auth_method == "client_secret_basic"
    # Dropbox advertises DCR but refuses clients it does not know.
    assert "dcr" not in mcp_preset("dropbox").allowed_auth


@pytest.mark.parametrize("preset", mcp_presets(), ids=lambda p: p["key"])
def test_every_preset_has_an_icon(preset):
    from pathlib import Path
    import re
    frontend = Path(__file__).resolve().parents[3] / "frontend"
    vue = (frontend / "components/DataSourceIcon.vue").read_text()
    block = vue[vue.index("const CONNECTOR_ICON_FILE"):]
    files = dict(re.findall(r"^\s+(\w+): '([^']+)'", block[:block.index("};")], re.M))
    assert (frontend / "public/data_sources_icons" / files[preset["key"]]).is_file()
