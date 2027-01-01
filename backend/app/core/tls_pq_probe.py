"""Report whether a TLS server accepts post-quantum (hybrid) key exchange.

    cd backend && python -m app.core.tls_pq_probe api.anthropic.com db.internal:5432

One line per host:

    hybrid      the server completed a handshake with X25519MLKEM768
    classical   the server speaks TLS but refused that group
    unreachable no TLS handshake at all (DNS, TCP, proxy, not a TLS port)

Why a child process per host: the negotiated group is not visible from Python
3.13 and the group cannot be selected from code there either (see
app/core/tls.py). What does work on every supported Python is OpenSSL's own
configuration file, read once per process. So each probe starts a short-lived
interpreter whose OpenSSL is restricted to the one hybrid group
(``OPENSSL_CONF``): if that handshake completes, the server supports it.

The probe opens a direct TCP connection; it does not go through an HTTP(S)
proxy, and it does not verify the certificate (it reports on key exchange,
not on identity, and sends nothing after the handshake).
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from typing import Optional

from app.core.tls import PQ_HYBRID_GROUP, pq_key_exchange_available

HYBRID = "hybrid"
CLASSICAL = "classical"
UNREACHABLE = "unreachable"

_CNF = """openssl_conf = openssl_init
[openssl_init]
ssl_conf = ssl_sect
[ssl_sect]
system_default = system_default_sect
[system_default_sect]
Groups = {groups}
"""

# Runs in the child. Exit code: 0 handshake completed, 3 TLS refused it,
# 4 could not get as far as TLS.
_CHILD = r"""
import socket, ssl, sys
host, port, timeout = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE
if sys.argv[4] == "1.3":
    # The hybrid group only exists in TLS 1.3.
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
try:
    raw = socket.create_connection((host, port), timeout=timeout)
except OSError:
    sys.exit(4)
try:
    with ctx.wrap_socket(raw, server_hostname=host):
        sys.exit(0)
except ssl.SSLError:
    sys.exit(3)
except OSError:
    sys.exit(4)
"""


def _handshake(host: str, port: int, groups: Optional[str], timeout: float) -> int:
    env = dict(os.environ)
    with tempfile.TemporaryDirectory() as tmp:
        if groups is None:
            env.pop("OPENSSL_CONF", None)
        else:
            path = os.path.join(tmp, "openssl.cnf")
            with open(path, "w", encoding="ascii") as handle:
                handle.write(_CNF.format(groups=groups))
            env["OPENSSL_CONF"] = path
        try:
            return subprocess.run(
                [sys.executable, "-I", "-c", _CHILD, host, str(port), str(timeout),
                 "1.3" if groups else "any"],
                env=env, capture_output=True, timeout=timeout + 10,
            ).returncode
        except subprocess.TimeoutExpired:
            return 4


def probe(host: str, port: int = 443, timeout: float = 10.0) -> str:
    """``hybrid``, ``classical`` or ``unreachable`` for one TLS endpoint."""
    if not pq_key_exchange_available():
        raise RuntimeError(
            f"This interpreter's OpenSSL cannot offer {PQ_HYBRID_GROUP} (needs OpenSSL 3.5+)."
        )
    code = _handshake(host, port, PQ_HYBRID_GROUP, timeout)
    if code == 0:
        return HYBRID
    if code == 3:
        # Refused with only the hybrid group on offer. It is "classical" only
        # if the same server does complete an unrestricted handshake (any TLS
        # version: a TLS 1.2-only server is classical by definition);
        # otherwise the refusal says nothing about key exchange.
        return CLASSICAL if _handshake(host, port, None, timeout) == 0 else UNREACHABLE
    return UNREACHABLE


def _split(target: str) -> tuple[str, int]:
    host, sep, port = target.rpartition(":")
    if sep and port.isdigit() and not host.endswith(":"):
        return host.strip("[]"), int(port)
    return target.strip("[]"), 443


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__.strip().splitlines()[0])
        print("usage: python -m app.core.tls_pq_probe host[:port] [host[:port] ...]")
        return 2
    worst = 0
    for target in argv:
        host, port = _split(target)
        result = probe(host, port)
        print(f"{result:<12}{host}:{port}")
        if result != HYBRID:
            worst = 1
    return worst


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
