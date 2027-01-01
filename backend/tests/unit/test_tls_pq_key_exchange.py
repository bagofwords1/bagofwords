"""Outbound TLS and post-quantum (hybrid) key exchange.

The promise: every TLS client the app builds offers X25519MLKEM768, so a
server that supports it gets a quantum-safe key exchange, and a server that
does not is still reachable. Proven against two local TLS servers whose
OpenSSL is restricted (through ``OPENSSL_CONF``, the only knob Python 3.13
has) to the hybrid group only, or to a classical group only:

* a client that did not offer the hybrid group cannot complete a handshake
  with the first server;
* a client that offered nothing else cannot complete one with the second.
"""
import datetime
import os
import socket
import ssl
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.core import tls, tls_pq_probe

pytestmark = pytest.mark.skipif(
    not tls.pq_key_exchange_available(),
    reason=f"{ssl.OPENSSL_VERSION} has no ML-KEM (needs OpenSSL 3.5+)",
)

REQUIRED_CNF = Path(__file__).resolve().parents[2] / "configs" / "openssl-pq-required.cnf"

_CNF = """openssl_conf = openssl_init
[openssl_init]
ssl_conf = ssl_sect
[ssl_sect]
system_default = system_default_sect
[system_default_sect]
Groups = {groups}
"""

# A TLS server that accepts handshakes forever. Prints its port once listening.
_SERVER = r"""
import socket, ssl, sys
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(sys.argv[1], sys.argv[2])
sock = socket.socket()
sock.bind(("127.0.0.1", 0))
sock.listen(16)
print(sock.getsockname()[1], flush=True)
while True:
    conn, _ = sock.accept()
    try:
        with ctx.wrap_socket(conn, server_side=True) as tls_conn:
            tls_conn.recv(1)
    except OSError:
        pass
"""

# A client whose only configuration is the process environment.
_CLIENT = r"""
import socket, ssl, sys
ctx = ssl.create_default_context(cafile=sys.argv[1])
try:
    with socket.create_connection(("127.0.0.1", int(sys.argv[2])), timeout=10) as raw:
        with ctx.wrap_socket(raw, server_hostname="localhost"):
            sys.exit(0)
except ssl.SSLError:
    sys.exit(3)
"""


def _write_certificate(directory: Path) -> tuple[str, str]:
    """A self-signed certificate that passes VERIFY_X509_STRICT."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    return str(cert_path), str(key_path)


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    """``{"hybrid": port, "classical": port, "ca": path}``: one server per
    key-exchange family, each refusing the other."""
    directory = tmp_path_factory.mktemp("tls-pq")
    cert, key = _write_certificate(directory)
    started, ports = [], {}
    try:
        for label, groups in (("hybrid", tls.PQ_HYBRID_GROUP), ("classical", "X25519:prime256v1")):
            cnf = directory / f"{label}.cnf"
            cnf.write_text(_CNF.format(groups=groups))
            process = subprocess.Popen(
                [sys.executable, "-I", "-c", _SERVER, cert, key],
                env={**os.environ, "OPENSSL_CONF": str(cnf)},
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
            )
            started.append(process)
            ports[label] = int(process.stdout.readline())
        yield {**ports, "ca": cert}
    finally:
        for process in started:
            process.kill()
            process.wait()


def _handshake(context: ssl.SSLContext, port: int) -> str:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as raw:
        with context.wrap_socket(raw, server_hostname="localhost") as conn:
            return conn.version()


def _app_contexts(ca: str):
    """The client contexts the app's outbound calls are built from."""
    yield "stdlib default", ssl.create_default_context(cafile=ca)
    shared = tls.shared_ssl_context()  # the LLM providers' context
    probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    probe.options, probe.minimum_version = shared.options, shared.minimum_version
    probe.load_verify_locations(cafile=ca)
    yield "same options as the shared LLM context", probe
    try:
        from urllib3.util.ssl_ import create_urllib3_context
    except ImportError:  # pragma: no cover
        return
    urllib3_context = create_urllib3_context()
    urllib3_context.load_verify_locations(cafile=ca)
    yield "urllib3 (requests, MSAL, most connectors)", urllib3_context


@pytest.mark.parametrize("strict_x509", [True, False])
def test_every_outbound_context_offers_the_hybrid_group_and_keeps_the_fallback(servers, strict_x509):
    tls.configure_process_tls(strict_x509=strict_x509)
    try:
        for label, context in _app_contexts(servers["ca"]):
            # Only a client that offered X25519MLKEM768 gets through this one.
            assert _handshake(context, servers["hybrid"]) == "TLSv1.3", label
            # And a server without it must stay reachable.
            assert _handshake(context, servers["classical"]) == "TLSv1.3", label
    finally:
        tls.configure_process_tls(strict_x509=True)


def test_the_hybrid_only_server_really_refuses_classical_clients(servers):
    """Guards the test above: if this server accepted a classical key share,
    a passing handshake would prove nothing."""
    classical_only = Path(servers["ca"]).parent / "classical.cnf"
    result = subprocess.run(
        [sys.executable, "-I", "-c", _CLIENT, servers["ca"], str(servers["hybrid"])],
        env={**os.environ, "OPENSSL_CONF": str(classical_only)}, capture_output=True, timeout=60,
    )
    assert result.returncode == 3, result.stderr.decode()


def test_shipped_enforcement_config_refuses_classical_key_exchange(servers):
    """backend/configs/openssl-pq-required.cnf, loaded the documented way."""
    env = {**os.environ, "OPENSSL_CONF": str(REQUIRED_CNF)}

    def run(port):
        return subprocess.run(
            [sys.executable, "-I", "-c", _CLIENT, servers["ca"], str(port)],
            env=env, capture_output=True, timeout=60,
        )

    assert run(servers["hybrid"]).returncode == 0
    assert run(servers["classical"]).returncode == 3


def test_probe_tells_hybrid_classical_and_unreachable_apart(servers):
    assert tls_pq_probe.probe("127.0.0.1", servers["hybrid"]) == tls_pq_probe.HYBRID
    assert tls_pq_probe.probe("127.0.0.1", servers["classical"]) == tls_pq_probe.CLASSICAL

    # A port nothing listens on.
    with socket.socket() as placeholder:
        placeholder.bind(("127.0.0.1", 0))
        closed_port = placeholder.getsockname()[1]
    assert tls_pq_probe.probe("127.0.0.1", closed_port, timeout=5) == tls_pq_probe.UNREACHABLE

    # Something that listens but is not TLS.
    with socket.socket() as plain:
        plain.bind(("127.0.0.1", 0))
        plain.listen(4)
        plain.settimeout(0.2)
        assert tls_pq_probe.probe("127.0.0.1", plain.getsockname()[1], timeout=3) == tls_pq_probe.UNREACHABLE


def test_probe_command_line_reports_each_host_and_fails_unless_all_hybrid(servers, capsys):
    hybrid, classical = f"127.0.0.1:{servers['hybrid']}", f"127.0.0.1:{servers['classical']}"
    assert tls_pq_probe.main([hybrid]) == 0
    assert tls_pq_probe.main([hybrid, classical]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[0] for line in lines] == ["hybrid", "hybrid", "classical"]
    assert lines[-1].endswith(classical)


@pytest.mark.parametrize(
    "version, info, expected",
    [
        ("OpenSSL 3.5.0 8 Apr 2025", (3, 5, 0, 0, 0), True),
        ("OpenSSL 4.0.1 1 Jan 2027", (4, 0, 0, 1, 0), True),
        ("OpenSSL 3.4.9 1 Jan 2026", (3, 4, 0, 9, 0), False),
        ("OpenSSL 3.0.13 30 Jan 2024", (3, 0, 0, 13, 0), False),
        ("LibreSSL 4.1.0", (4, 1, 0, 0, 0), False),
    ],
)
def test_availability_follows_the_linked_openssl(monkeypatch, caplog, version, info, expected):
    monkeypatch.setattr(ssl, "OPENSSL_VERSION", version)
    monkeypatch.setattr(ssl, "OPENSSL_VERSION_INFO", info)
    assert tls.pq_key_exchange_available() is expected
    with caplog.at_level("INFO", logger="app.core.tls"):
        assert tls.log_pq_key_exchange_status() is expected
    record = caplog.records[-1]
    # An operator must be able to see the gap: a warning, never a quiet info line.
    assert record.levelname == ("INFO" if expected else "WARNING")
    assert version in record.getMessage()
