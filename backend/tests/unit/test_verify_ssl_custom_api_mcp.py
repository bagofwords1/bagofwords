"""Verify SSL switch for Custom API and MCP connections.

Every HTTPS call these connections make is driven against a real HTTPS server
on loopback whose self-signed certificate no trust store knows: Custom API tool
calls and Test, MCP sessions (both transports), MCP OAuth discovery and client
registration, and the OAuth token exchange. With the switch on (the default)
the handshake is refused and the error names the fix; with it off the request
reaches the server.
"""
import datetime
import ipaddress
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from app.core.egress import CERTIFICATE_ERROR_HINT, tls_kwargs, verify_ssl_flag
from app.data_sources.clients.custom_api_client import CustomApiClient
from app.data_sources.clients.mcp_client import McpClient
from app.data_sources.clients.mcp_session_pool import session_key
from app.schemas.data_sources.configs import CustomAPIConfig, MCPConfig
from app.services import connection_oauth_service as oauth
from app.services import mcp_dcr_service as dcr

_ENV_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
             "NO_PROXY", "no_proxy", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "SSL_CERT_FILE", "SSL_CERT_DIR")


def _self_signed_cert(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.lab")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_path, key_path


class _Lab:
    """What the HTTPS server answers. ``seen`` lists every request that got past TLS."""

    def __init__(self):
        self.origin = ""
        self.seen: list[tuple[str, str]] = []

    def answer(self, method, path):
        o = self.origin
        if path == "/mcp" and method == "POST":
            # An MCP server that wants sign-in: the challenge DCR discovery starts from.
            return 401, {"WWW-Authenticate": f'Bearer resource_metadata="{o}/.well-known/oauth-protected-resource/mcp"'}, {}
        if path == "/.well-known/oauth-protected-resource/mcp":
            return 200, {}, {"resource": f"{o}/mcp", "authorization_servers": [o]}
        if path == "/.well-known/oauth-authorization-server":
            return 200, {}, {"issuer": o, "authorization_endpoint": f"{o}/authorize",
                             "token_endpoint": f"{o}/token", "registration_endpoint": f"{o}/register"}
        if path == "/register":
            return 201, {}, {"client_id": "lab-client"}
        if path == "/token":
            return 200, {}, {"access_token": "lab-token", "expires_in": 3600}
        if path.startswith("/api/items"):
            return 200, {}, [{"id": 1, "name": "widget"}]
        if path == "/" and method == "HEAD":
            return 200, {}, None
        return 404, {}, {}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    state = _Lab()

    class Handler(BaseHTTPRequestHandler):
        def _reply(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            path = self.path.split("?")[0]
            state.seen.append((self.command, path))
            status, headers, body = state.answer(self.command, path)
            raw = b"" if body is None else json.dumps(body).encode()
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        do_GET = do_POST = do_HEAD = _reply

        def log_message(self, *args):
            pass

    cert_path, key_path = _self_signed_cert(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.origin = f"https://127.0.0.1:{server.server_address[1]}"
    yield state
    server.shutdown()
    server.server_close()


def _ca_bundle_in_env(monkeypatch):
    """A deployment CA bundle in the environment must not re-enable verification."""
    import certifi
    for name in ("REQUESTS_CA_BUNDLE", "SSL_CERT_FILE"):
        monkeypatch.setenv(name, certifi.where())


# ------------------------------------------------------------- the switch

@pytest.mark.parametrize("raw, expected", [
    (None, True), (True, True), ("true", True), ("on", True), (False, False), ("false", False), ("0", False),
])
def test_form_values_are_read_as_the_switch(raw, expected):
    assert verify_ssl_flag(raw) is expected
    assert tls_kwargs(raw) == ({} if expected else {"verify": False})
    assert CustomApiClient(base_url="https://api.example.com", verify_ssl=raw).verify_ssl is expected
    assert McpClient(server_url="https://mcp.example.com/mcp", verify_ssl=raw).verify_ssl is expected


@pytest.mark.parametrize("config, required", [
    (MCPConfig, {"server_url": "https://mcp.example.com/mcp"}),
    (CustomAPIConfig, {"base_url": "https://api.example.com"}),
])
def test_the_config_has_verify_ssl_on_by_default(config, required):
    field = config.model_json_schema()["properties"]["verify_ssl"]
    assert field["title"] == "Verify SSL" and field["default"] is True
    assert config(**required).verify_ssl is True
    assert config(**required, verify_ssl=False).verify_ssl is False


# -------------------------------------------------------------- Custom API

ITEMS = {"name": "list_items", "method": "GET", "path": "/api/items"}


def _api(lab, **kw):
    return CustomApiClient(base_url=lab.origin, endpoints=[ITEMS], **kw)


def test_custom_api_refuses_an_untrusted_certificate_by_default(lab):
    test = _api(lab).test_connection()
    assert test["success"] is False and test["message"] == CERTIFICATE_ERROR_HINT
    call = _api(lab).call_tool("list_items", {})
    assert call["success"] is False and call["error"] == CERTIFICATE_ERROR_HINT
    assert lab.seen == []


@pytest.mark.parametrize("ca_bundle", [False, True], ids=["no-bundle", "with-CA-bundle-env"])
def test_custom_api_with_verify_ssl_off_reaches_the_server(lab, monkeypatch, ca_bundle):
    if ca_bundle:
        _ca_bundle_in_env(monkeypatch)
    test = _api(lab, verify_ssl=False).test_connection()
    assert test["success"] is True, test
    call = _api(lab, verify_ssl=False).call_tool("list_items", {})
    assert call["success"] is True, call
    assert ("GET", "/api/items") in lab.seen


def test_custom_api_keeps_the_shared_pool_for_verified_connections():
    """Only a connection with the switch off leaves the shared (always-verifying) pool."""
    from app.core.llm_transport import shared_transports
    shared = shared_transports(pinned=True)[0]
    with CustomApiClient(base_url="https://api.example.com")._http_client(5) as c:
        assert c._transport is shared
    with CustomApiClient(base_url="https://api.example.com", verify_ssl=False)._http_client(5) as c:
        assert c._transport is not shared


# --------------------------------------------------------------------- MCP

@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["streamable_http", "sse"])
async def test_mcp_refuses_an_untrusted_certificate_by_default(lab, transport):
    client = McpClient(server_url=lab.origin + "/mcp", transport=transport)
    result = await client.atest_connection()
    assert result["success"] is False
    assert CERTIFICATE_ERROR_HINT in result["message"]
    assert lab.seen == []


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["streamable_http", "sse"])
@pytest.mark.parametrize("ca_bundle", [False, True], ids=["no-bundle", "with-CA-bundle-env"])
async def test_mcp_with_verify_ssl_off_reaches_the_server(lab, monkeypatch, transport, ca_bundle):
    if ca_bundle:
        _ca_bundle_in_env(monkeypatch)
    client = McpClient(server_url=lab.origin + "/mcp", transport=transport, verify_ssl=False)
    result = await client.atest_connection()
    # The lab is not an MCP server, so the session itself fails, but only
    # after TLS: the request arrived and the error is not about certificates.
    assert lab.seen, result
    assert CERTIFICATE_ERROR_HINT not in result["message"]


def test_mcp_sessions_are_never_shared_across_the_switch():
    on = session_key("streamable_http", "https://mcp.example.com/mcp", {"Authorization": "Bearer t"})
    off = session_key("streamable_http", "https://mcp.example.com/mcp", {"Authorization": "Bearer t"},
                      verify_ssl=False)
    assert on != off


# ------------------------------------------------------------- MCP OAuth

@pytest.mark.asyncio
async def test_mcp_oauth_discovery_refuses_an_untrusted_certificate_by_default(lab):
    with pytest.raises(ValueError, match="Verify SSL"):
        await dcr.discover_mcp_oauth(lab.origin + "/mcp")


@pytest.mark.asyncio
async def test_mcp_oauth_discovery_and_registration_follow_verify_ssl_off(lab, monkeypatch):
    _ca_bundle_in_env(monkeypatch)
    meta = await dcr.discover_mcp_oauth(lab.origin + "/mcp", verify_ssl=False)
    assert meta["token_url"] == lab.origin + "/token"
    reg = await dcr.register_client(meta["registration_endpoint"], "https://bow.example.com/cb",
                                    verify_ssl=False)
    assert reg["client_id"] == "lab-client"
    with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
        await dcr.register_client(meta["registration_endpoint"], "https://bow.example.com/cb")


def _mcp_connection(config):
    creds = {"authorize_url": "https://idp.example.com/authorize", "token_url": "https://idp.example.com/token",
             "client_id": "c"}
    return SimpleNamespace(id="conn-1", type="mcp", config=json.dumps(config), decrypt_credentials=lambda: creds)


def test_oauth_params_carry_the_connection_switch():
    assert oauth.get_oauth_params(_mcp_connection({"server_url": "https://m"}))["verify_ssl"] is True
    assert oauth.get_oauth_params(_mcp_connection({"server_url": "https://m", "verify_ssl": False}))["verify_ssl"] is False


@pytest.mark.asyncio
async def test_token_exchange_follows_the_switch(lab):
    params = {"token_url": lab.origin + "/token", "client_id": "c", "client_secret": None,
              "token_endpoint_auth_method": "none", "provider_name": "mcp"}
    with pytest.raises(httpx.ConnectError, match="CERTIFICATE_VERIFY_FAILED"):
        await oauth.exchange_code_for_tokens(params, "code", "https://bow.example.com/cb")
    tokens = await oauth.exchange_code_for_tokens({**params, "verify_ssl": False}, "code",
                                                  "https://bow.example.com/cb")
    assert tokens["access_token"] == "lab-token"
    refreshed = await oauth.refresh_access_token({**params, "verify_ssl": False}, "refresh")
    assert refreshed["access_token"] == "lab-token"
