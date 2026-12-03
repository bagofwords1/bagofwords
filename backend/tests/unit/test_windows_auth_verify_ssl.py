"""Verify SSL switch for the Windows-authenticated on-prem connectors.

Exchange Server, SharePoint Server (files) and SharePoint Server (lists) share
``WindowsAuthSessions``. Each is driven against a real HTTPS server on loopback
whose self-signed certificate no trust store knows: with the switch on (the
default) the handshake is refused; with it off the request reaches the server.
The server answers 404 to everything, so getting that far proves TLS passed.
"""
import datetime
import ipaddress
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.data_sources.clients import _exchange_ews
from app.data_sources.clients._exchange_ews import ExchangeError
from app.data_sources.clients._windows_auth_session import WindowsAuthSessions
from app.data_sources.clients.exchange_onprem_client import ExchangeOnpremClient
from app.data_sources.clients.sharepoint_onprem_client import SharepointOnpremClient
from app.data_sources.clients.sharepoint_onprem_lists_client import SharepointOnpremListsClient
from app.schemas.data_sources.configs import (
    ExchangeOnpremConfig,
    SharePointOnpremConfig,
    SharePointOnpremListsConfig,
)

_PROXY_VARS = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
               "NO_PROXY", "no_proxy")
CREDS = {"username": "CORP\\svc", "password": "pw"}


def _self_signed_cert(tmp_path):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "onprem.lab")])
    now = datetime.datetime.now(datetime.timezone.utc)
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


class _NotFound(BaseHTTPRequestHandler):
    def _reply(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = _reply

    def log_message(self, *args):
        pass


@pytest.fixture
def tls_origin(tmp_path, monkeypatch):
    """``https://127.0.0.1:<port>`` served with an untrusted self-signed certificate."""
    for name in _PROXY_VARS + ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        monkeypatch.delenv(name, raising=False)
    _exchange_ews.forget_rejected_credentials()
    cert_path, key_path = _self_signed_cert(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _NotFound)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_path, key_path)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"https://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


# ------------------------------------------------------------------ helpers

def _exchange_call(origin, **kw):
    client = ExchangeOnpremClient(ews_url=origin + "/EWS/Exchange.asmx", **CREDS, **kw)
    client._ews.call(_exchange_ews.get_well_known_folders(None))


def _sharepoint_files_call(origin, **kw):
    client = SharepointOnpremClient(site_url=origin + "/sites/finance", **CREDS, **kw)
    client._request_bytes("get", origin + "/sites/finance/_api/web", byte_limit=1024)


def _sharepoint_lists_call(origin, **kw):
    client = SharepointOnpremListsClient(site_url=origin + "/sites/finance", **CREDS, **kw)
    client._get("web")


CONNECTORS = [
    pytest.param(_exchange_call, id="exchange"),
    pytest.param(_sharepoint_files_call, id="sharepoint-files"),
    pytest.param(_sharepoint_lists_call, id="sharepoint-lists"),
]


def _failure(call, origin, **kw) -> str:
    with pytest.raises((ExchangeError, ValueError)) as info:
        call(origin, **kw)
    return str(info.value)


# -------------------------------------------------------------------- tests

@pytest.mark.parametrize("call", CONNECTORS)
def test_an_untrusted_certificate_is_refused_by_default(tls_origin, call):
    message = _failure(call, tls_origin)
    assert "TLS certificate" in message
    assert "Verify SSL" in message  # the error names the switch that fixes it


@pytest.mark.parametrize("call", CONNECTORS)
@pytest.mark.parametrize("ca_bundle", [False, True], ids=["no-bundle", "with-REQUESTS_CA_BUNDLE"])
def test_verify_ssl_off_reaches_a_server_with_an_untrusted_certificate(tls_origin, monkeypatch, call, ca_bundle):
    # A deployment CA bundle in the environment must not silently re-enable verification.
    if ca_bundle:
        import certifi
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", certifi.where())
    with pytest.warns(Warning):  # urllib3's InsecureRequestWarning: the request really went out unverified
        message = _failure(call, tls_origin, verify_ssl=False)
    assert "certificate" not in message.lower()  # it got past TLS and hit the server's 404


@pytest.mark.parametrize("raw, expected", [
    (None, True), (True, True), ("true", True), (False, False), ("false", False), ("0", False),
])
def test_session_verify_follows_the_form_value(monkeypatch, raw, expected):
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    session = WindowsAuthSessions("CORP\\svc", "pw", verify_ssl=raw).get()
    assert session.verify is expected


def test_verify_ssl_on_still_uses_the_deployment_trust_store(monkeypatch, tmp_path):
    bundle = tmp_path / "ca.pem"
    bundle.write_text("")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bundle))
    assert WindowsAuthSessions("CORP\\svc", "pw").get().verify == str(bundle)
    assert WindowsAuthSessions("CORP\\svc", "pw", verify_ssl=False).get().verify is False


@pytest.mark.parametrize("config, required", [
    (ExchangeOnpremConfig, {"ews_url": "https://mail.example.com"}),
    (SharePointOnpremConfig, {"site_url": "https://sp.example.com/sites/finance"}),
    (SharePointOnpremListsConfig, {"site_url": "https://sp.example.com/sites/finance"}),
])
def test_the_form_offers_verify_ssl_on_by_default(config, required):
    field = config.model_json_schema()["properties"]["verify_ssl"]
    assert field["title"] == "Verify SSL" and field["default"] is True
    assert config(**required).verify_ssl is True
    assert config(**required, verify_ssl=False).verify_ssl is False
