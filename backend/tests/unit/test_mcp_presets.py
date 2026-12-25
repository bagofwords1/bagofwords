"""Unit tests for the MCP connector presets and the data_shape license gate."""
import pytest

from app.schemas.data_source_registry import (
    mcp_presets, mcp_preset,
)
from app.services.connection_service import (
    ConnectionService, _user_auth_needs_enterprise, _looks_like_auth_challenge,
)


def test_linear_preset_is_per_user_oauth_with_token_fallback():
    p = mcp_preset("linear")
    assert p.server_url == "https://mcp.linear.app/mcp"
    assert p.auth == "oauth"
    assert p.allowed_auth == ["dcr", "bearer"]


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


# ── HubSpot ────────────────────────────────────────────────────────────────
# HubSpot's hosted CRM MCP server. Probed live 2026-09; each assertion below
# pins something the probe established and that is easy to "correct" wrongly.


def test_hubspot_preset_scopes_are_documentation_only():
    # A HubSpot MCP Connector app grants a fixed bundle from its own config; the
    # `scope` parameter does not control it (verified live: 4 requested, 37
    # granted). The value is kept as guidance for configuring the app, so it must
    # stay read-only and must not imply write access.
    from app.routes.connection_oauth import _normalize_scopes
    scopes = _normalize_scopes(mcp_preset("hubspot").oauth_defaults.scopes).split()
    assert not [s for s in scopes if s.endswith(".write")]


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
