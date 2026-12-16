#!/usr/bin/env python3
"""A stand-in Starburst Enterprise coordinator that authenticates with Kerberos.

FOR SANDBOXES ONLY. It speaks enough of the Trino client protocol for the real
``trino`` driver (statement, result polling, cancel) over HTTPS, and — like a
coordinator with ``http-server.authentication.type=KERBEROS`` — refuses every
request that does not carry a valid ``Authorization: Negotiate`` token for its
own service principal. Tokens come from the simulated realm in
``tools/agent/fake_kerberos`` (no real Kerberos is involved; see that package).

What it enforces, because these are the things the connector must get right:

* **every** request is authenticated on its own (Trino keeps no session): the
  statement POST, each poll of ``nextUri``, and the cancelling DELETE;
* the token must be for this coordinator's service principal and unexpired;
* the session user is derived from the Kerberos principal (user mapping:
  ``short`` strips the realm, ``full`` keeps it). An ``X-Trino-User`` header
  naming anybody else is an impersonation attempt and is refused;
* per-user grants: a user sees and reads only the tables granted to them.

SQL runs on an in-memory DuckDB with a small ``lake`` catalog, so the agent can
ask real questions. Every request is appended to ``<state>/coordinator.jsonl``
(principal, session user, method, path) — the query history a real cluster keeps.

    python tools/agent/fake_starburst_kerberos.py --state /tmp/bow-fake-kdc init
    python tools/agent/fake_starburst_kerberos.py --state /tmp/bow-fake-kdc serve --port 8443

``init`` writes the realm (users, service principals, keytab identities), a CA
and a server certificate; ``serve`` runs the coordinator.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import ipaddress
import json
import os
import re
import secrets
import ssl
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def _load_fake_realm():
    """The simulated realm's module (for its token signer), loaded under a
    private name: importing this file must not put a fake ``gssapi`` on
    ``sys.path`` or in ``sys.modules`` of whoever imports it (tests do)."""
    import importlib.util

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_kerberos", "gssapi", "__init__.py")
    spec = importlib.util.spec_from_file_location("_bow_fake_gssapi_for_coordinator", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fake_gssapi = _load_fake_realm()

REALM = "BOWLAB.TEST"
COORDINATOR = "coordinator.bowlab.test"


# ── realm + certificates ────────────────────────────────────────────────────


def default_realm() -> dict:
    return {
        "realm": REALM,
        "secret": secrets.token_hex(16),
        "ticket_lifetime": 3600,
        "lockout_threshold": 3,
        "users": {
            # alice's sign-in name (UPN) differs from her Kerberos principal,
            # as it commonly does in Active Directory.
            f"asmith@{REALM}": {"password": "Alice-Pass-1", "aliases": ["alice.smith@bowlab.test"]},
            f"bob@{REALM}": {"password": "Bob-Pass-1"},
            f"carol@{REALM}": {"password": "Carol-Pass-1", "not_delegable": True},
            f"svc-shared@{REALM}": {"password": "Shared-Pass-1"},
        },
        "services": [f"HTTP/{COORDINATOR}", "HTTP/localhost", f"trino/{COORDINATOR}", "trino/localhost"],
        "keytab": {
            f"svc-bow@{REALM}": {"protocol_transition": True, "delegate_to": [f"HTTP/{COORDINATOR}", "HTTP/localhost"]},
            f"svc-nodeleg@{REALM}": {},
        },
        "default_principal": f"svc-bow@{REALM}",
        # Starburst-side grants, by session user (after user mapping).
        "grants": {
            "asmith": ["sales.orders", "sales.customers", "hr.salaries"],
            "bob": ["sales.orders", "sales.customers"],
            "carol": ["sales.orders"],
            "svc-shared": ["sales.orders", "sales.customers"],
            "svc-bow": ["sales.orders", "sales.customers", "hr.salaries"],
        },
    }


def write_certificates(state: str, hosts: list[str]) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    now = datetime.datetime.now(datetime.UTC)

    def key():
        return rsa.generate_private_key(public_exponent=65537, key_size=2048)

    ca_key = key()
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "BOW sandbox CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
          .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
          .not_valid_after(now + datetime.timedelta(days=30))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                       content_commitment=False, key_encipherment=False, data_encipherment=False,
                                       key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))
    srv_key = key()
    sans = []
    for h in hosts:
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            sans.append(x509.DNSName(h))
    srv = (x509.CertificateBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])]))
           .issuer_name(ca_name).public_key(srv_key.public_key())
           .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
           .not_valid_after(now + datetime.timedelta(days=30))
           .add_extension(x509.SubjectAlternativeName(sans), critical=False)
           .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
           .add_extension(x509.SubjectKeyIdentifier.from_public_key(srv_key.public_key()), critical=False)
           .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
           .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
           .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    with open(os.path.join(state, "ca.pem"), "wb") as fh:
        fh.write(ca.public_bytes(pem))
    with open(os.path.join(state, "server.pem"), "wb") as fh:
        fh.write(srv.public_bytes(pem))
    with open(os.path.join(state, "server.key"), "wb") as fh:
        fh.write(srv_key.private_bytes(pem, serialization.PrivateFormat.TraditionalOpenSSL,
                                       serialization.NoEncryption()))


def init(state: str) -> None:
    os.makedirs(state, exist_ok=True)
    with open(os.path.join(state, "realm.json"), "w") as fh:
        json.dump(default_realm(), fh, indent=1)
    for name in ("kdc.jsonl", "coordinator.jsonl"):
        open(os.path.join(state, name), "w").close()
    write_certificates(state, ["localhost", COORDINATOR, "127.0.0.1"])
    print(f"realm, CA and certificate written to {state}")


# ── data ────────────────────────────────────────────────────────────────────


def build_database():
    import duckdb

    db = duckdb.connect(":memory:")
    db.execute("ATTACH ':memory:' AS lake")
    db.execute("CREATE SCHEMA lake.sales")
    db.execute("CREATE SCHEMA lake.hr")
    db.execute("CREATE TABLE lake.sales.customers (customer_id BIGINT, name VARCHAR, region VARCHAR)")
    db.execute("CREATE TABLE lake.sales.orders (order_id BIGINT, customer_id BIGINT, order_date DATE, amount DOUBLE)")
    db.execute("CREATE TABLE lake.hr.salaries (employee VARCHAR, salary DOUBLE)")
    db.execute("""INSERT INTO lake.sales.customers VALUES
        (1,'Acme','EMEA'),(2,'Globex','AMER'),(3,'Initech','AMER'),(4,'Umbrella','APAC')""")
    db.execute("""INSERT INTO lake.sales.orders VALUES
        (100,1,DATE '2026-01-05',1200.0),(101,2,DATE '2026-01-09',800.0),(102,2,DATE '2026-02-11',450.5),
        (103,3,DATE '2026-02-20',3000.0),(104,4,DATE '2026-03-02',150.0),(105,1,DATE '2026-03-15',975.25)""")
    db.execute("INSERT INTO lake.hr.salaries VALUES ('asmith',120000),('bob',95000),('carol',101000)")
    return db


COMMENTS = {("sales", "orders"): "One row per customer order", ("sales", "customers"): "Customer master data"}


def trino_type(duck_type: str) -> str:
    t = str(duck_type).upper()
    if t in ("BIGINT", "INTEGER", "HUGEINT", "SMALLINT", "TINYINT", "UBIGINT", "UINTEGER"):
        return "bigint"
    if t in ("DOUBLE", "FLOAT") or t.startswith("DECIMAL"):
        return "double"
    if t == "BOOLEAN":
        return "boolean"
    if t == "DATE":
        return "date"
    return "varchar"


def column(name: str, ttype: str) -> dict:
    arguments = [{"kind": "LONG", "value": 2147483647}] if ttype == "varchar" else []
    return {"name": name, "type": ttype, "typeSignature": {"rawType": ttype, "arguments": arguments}}


class AccessDenied(Exception):
    pass


class Coordinator:
    def __init__(self, state: str, spn_hosts: list[str], service: str, user_mapping: str, poll_steps: int):
        self.state, self.spn_hosts, self.service = state, [h.casefold() for h in spn_hosts], service
        self.user_mapping, self.poll_steps = user_mapping, poll_steps
        self.db = build_database()
        self.queries: dict[str, dict] = {}
        self.lock = threading.Lock()

    # -- authentication --

    def realm(self) -> dict:
        with open(os.path.join(self.state, "realm.json")) as fh:
            return json.load(fh)

    def authenticate(self, header: str | None) -> tuple[str | None, str]:
        """(principal, "") or (None, reason)."""
        if not header or not header.lower().startswith("negotiate "):
            return None, "no Negotiate token"
        try:
            token = json.loads(base64.b64decode(header.split(None, 1)[1]))
            sig = token.pop("sig")
        except Exception:
            return None, "malformed token"
        if sig != fake_gssapi.sign(self.realm(), token):
            return None, "bad signature"
        if float(token["expires"]) <= time.time():
            return None, "ticket expired"
        service, _, host = str(token["service"]).partition("/")
        if service != self.service or host.casefold() not in self.spn_hosts:
            return None, f"ticket is for {token['service']}, not this coordinator"
        return token["client"], ""

    def session_user(self, principal: str) -> str:
        return principal.rsplit("@", 1)[0] if self.user_mapping == "short" else principal

    def log(self, **fields) -> None:
        with self.lock, open(os.path.join(self.state, "coordinator.jsonl"), "a") as fh:
            fh.write(json.dumps({"t": round(time.time(), 3), **fields}) + "\n")

    # -- authorization --

    def granted(self, user: str) -> set[tuple[str, str]]:
        short = user.rsplit("@", 1)[0]
        out = set()
        for item in (self.realm().get("grants") or {}).get(short, []):
            schema, _, table = item.partition(".")
            out.add((schema, table))
        return out

    def check_access(self, sql: str, user: str) -> None:
        granted = self.granted(user)
        rows = self.db.cursor().execute(
            "SELECT table_schema, table_name FROM information_schema.tables WHERE table_catalog='lake'"
        ).fetchall()
        lowered = sql.casefold()
        for schema, table in rows:
            if re.search(rf"(?<![\w.]){re.escape(schema)}\.{re.escape(table)}\b", lowered) or \
                    re.search(rf"\blake\.{re.escape(schema)}\.{re.escape(table)}\b", lowered) or \
                    re.search(rf"\b(from|join)\s+\"?{re.escape(table)}\"?\b", lowered):
                if (schema, table) not in granted:
                    raise AccessDenied(f"Access Denied: Cannot select from table lake.{schema}.{table}")

    # -- execution --

    def run(self, sql: str, user: str, catalog: str | None, schema: str | None):
        """(columns, rows) for one statement."""
        text = self._inline_execute_immediate(sql.strip().rstrip(";"))
        low = " ".join(text.casefold().split())
        granted = self.granted(user)
        cur = self.db.cursor()

        def visible(rows, schema_idx=0, table_idx=1):
            return [r for r in rows if (r[schema_idx], r[table_idx]) in granted]

        if "information_schema.schemata" in low:
            # Like Trino, every schema is listed, whatever the user may read in it.
            rows = cur.execute("SELECT schema_name FROM information_schema.schemata WHERE catalog_name='lake' "
                               "AND schema_name NOT IN ('main')").fetchall()
            return [column("schema_name", "varchar")], rows
        if "system.metadata.table_comments" in low:
            rows = [(s, t, c) for (s, t), c in COMMENTS.items() if (s, t) in granted]
            rows = self._schema_filter(rows, text)
            return [column("schema_name", "varchar"), column("table_name", "varchar"), column("comment", "varchar")], rows
        if "information_schema.tables" in low and "count(*)" in low:
            rows = cur.execute("SELECT table_schema, table_name FROM information_schema.tables "
                               "WHERE table_catalog='lake' AND table_schema NOT IN ('information_schema','main')").fetchall()
            rows = self._schema_filter(visible(rows), text)
            return [column("_col0", "bigint")], [(len(rows),)]
        if "information_schema.tables" in low:
            rows = cur.execute("SELECT table_schema, table_name, table_type FROM information_schema.tables "
                               "WHERE table_catalog='lake' AND table_schema NOT IN ('information_schema','main')").fetchall()
            rows = self._schema_filter(visible(rows), text)
            return [column(n, "varchar") for n in ("table_schema", "table_name", "table_type")], rows
        if "information_schema.columns" in low:
            rows = cur.execute("SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns "
                               "WHERE table_catalog='lake' AND table_schema NOT IN ('information_schema','main') "
                               "ORDER BY table_schema, table_name, ordinal_position").fetchall()
            rows = self._schema_filter(visible(rows), text)
            names = ["table_schema", "table_name", "column_name", "data_type"]
            out = [(s, t, c, trino_type(d)) for s, t, c, d in rows]
            if re.search(r"data_type\s*,\s*comment", low):
                names.append("comment")
                out = [r + (None,) for r in out]
            return [column(n, "varchar") for n in names], out
        if low.startswith("select bow_sleep("):
            # A slow query: the result is ready only after N seconds of polling
            # (see Handler.do_POST / _result), so a client can cancel it meanwhile.
            return [column("_col0", "bigint")], [(1,)]

        self.check_access(text, user)
        if catalog and schema:
            cur.execute(f'USE "{catalog}"."{schema}"')
        elif catalog:
            cur.execute(f'USE "{catalog}"')
        quoted = "'" + user.replace("'", "''") + "'"
        text = re.sub(r"\bcurrent_user\b", quoted, text, flags=re.I)
        cur.execute(text)
        cols = [column(d[0], trino_type(d[1])) for d in cur.description]
        rows = []
        for raw in cur.fetchall():
            rows.append(tuple(v.isoformat() if isinstance(v, (datetime.date, datetime.datetime)) else v for v in raw))
        return cols, rows

    @staticmethod
    def _inline_execute_immediate(sql: str) -> str:
        """`EXECUTE IMMEDIATE '<sql>' [USING a, b]` (how the driver sends bound
        parameters) as plain SQL with the arguments substituted."""
        m = re.match(r"\s*execute\s+immediate\s+'((?:[^']|'')*)'(?:\s+using\s+(.*))?\s*$", sql, flags=re.I | re.S)
        if not m:
            return sql
        inner = m.group(1).replace("''", "'")
        args = re.findall(r"'(?:[^']|'')*'|[^,\s][^,]*", m.group(2) or "")
        for arg in args:
            inner = inner.replace("?", arg.strip(), 1)
        return inner

    @staticmethod
    def _schema_filter(rows, sql: str):
        """Honour the client's schema filter: `table_schema = '<name>'` /
        `schema_name = '<name>'` (catalog discovery reads one schema per
        statement) or `table_schema IN (…)` (the table count)."""
        flat = " ".join(sql.split())
        m = re.search(r"(?:table_schema|schema_name)\s*=\s*'((?:[^']|'')*)'", flat, flags=re.I)
        if m:
            wanted = {m.group(1).replace("''", "'")}
        else:
            m = re.search(r"table_schema\s+in\s*\(([^)]*)\)", flat, flags=re.I)
            if not m:
                return rows
            wanted = set(re.findall(r"'([^']*)'", m.group(1)))
        return [r for r in rows if r[0] in wanted] if wanted else rows


def make_handler(co: Coordinator):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # the jsonl log is the record
            pass

        def _send(self, status: int, payload: dict | None = None, headers: dict | None = None):
            body = json.dumps(payload).encode() if payload is not None else b""
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _auth(self) -> str | None:
            """The session user, or None after answering 401/403."""
            length = int(self.headers.get("Content-Length") or 0)
            self._body = self.rfile.read(length).decode("utf-8") if length else ""
            principal, reason = co.authenticate(self.headers.get("Authorization"))
            named = self.headers.get("X-Trino-User")
            if principal is None:
                co.log(method=self.command, path=self.path, status=401, reason=reason, named_user=named)
                self._send(401, {"error": reason}, {"WWW-Authenticate": "Negotiate"})
                return None
            user = co.session_user(principal)
            if named and named != user:
                co.log(method=self.command, path=self.path, status=403, principal=principal, user=user, named_user=named)
                self._send(403, {"error": f"Access Denied: User {principal} cannot impersonate user {named}"})
                return None
            co.log(method=self.command, path=self.path, status=200, principal=principal, user=user,
                   named_user=named, source=self.headers.get("X-Trino-Source"))
            return user

        def _base(self) -> str:
            return f"https://{self.headers.get('Host')}"

        def _result(self, qid: str, entry: dict, step: int) -> dict:
            out = {"id": qid, "infoUri": f"{self._base()}/ui/query.html?{qid}", "stats": {"state": "RUNNING"}}
            if "error" in entry:
                out["error"] = entry["error"]
                out["stats"]["state"] = "FAILED"
                return out
            if time.time() < entry.get("ready_at", 0):
                time.sleep(0.2)
                out["nextUri"] = f"{self._base()}/v1/statement/executing/{qid}/{step}"
                return out
            if step < co.poll_steps:
                out["nextUri"] = f"{self._base()}/v1/statement/executing/{qid}/{step + 1}"
                return out
            out["columns"], out["data"] = entry["columns"], entry["rows"]
            out["stats"]["state"] = "FINISHED"
            return out

        def do_POST(self):
            user = self._auth()
            if user is None:
                return
            if not self.path.startswith("/v1/statement"):
                return self._send(404, {"error": "not found"})
            qid = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
            entry: dict = {"user": user, "sql": self._body}
            try:
                cols, rows = co.run(self._body, user, self.headers.get("X-Trino-Catalog"), self.headers.get("X-Trino-Schema"))
                entry["columns"], entry["rows"] = cols, [list(r) for r in rows]
                slow = re.match(r"\s*select\s+bow_sleep\(([\d.]+)\)", self._body, flags=re.I)
                if slow:
                    entry["ready_at"] = time.time() + float(slow.group(1))
            except AccessDenied as e:
                entry["error"] = {"message": str(e), "errorCode": 4, "errorName": "PERMISSION_DENIED",
                                  "errorType": "USER_ERROR", "failureInfo": {"type": "io.trino.spi.security.AccessDeniedException", "message": str(e)}}
            except Exception as e:  # SQL the stand-in engine cannot run
                entry["error"] = {"message": str(e), "errorCode": 1, "errorName": "SYNTAX_ERROR",
                                  "errorType": "USER_ERROR", "failureInfo": {"type": "io.trino.spi.TrinoException", "message": str(e)}}
            co.queries[qid] = entry
            co.log(event="query", id=qid, user=user, sql=self._body[:300], failed="error" in entry)
            self._send(200, self._result(qid, entry, 0))

        def do_GET(self):
            user = self._auth()
            if user is None:
                return
            m = re.match(r"/v1/statement/executing/([^/]+)/(\d+)", self.path)
            entry = co.queries.get(m.group(1)) if m else None
            if entry is None:
                return self._send(404, {"error": "no such query"})
            if entry["user"] != user:
                return self._send(403, {"error": "Access Denied: query belongs to another user"})
            self._send(200, self._result(m.group(1), entry, int(m.group(2))))

        def do_DELETE(self):
            user = self._auth()
            if user is None:
                return
            m = re.match(r"/v1/statement/executing/([^/]+)/", self.path)
            if m:
                co.queries.pop(m.group(1), None)
                co.log(event="cancel", id=m.group(1), user=user)
            self._send(204)

    return Handler


def serve(args) -> None:
    co = Coordinator(args.state, args.spn_host or [COORDINATOR, "localhost"], args.service,
                     args.user_mapping, args.poll_steps)
    server = ThreadingHTTPServer((args.bind, args.port), make_handler(co))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(os.path.join(args.state, "server.pem"), os.path.join(args.state, "server.key"))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    print(f"fake Starburst coordinator on https://{args.bind}:{args.port} "
          f"(service {args.service}, hosts {co.spn_hosts}, user mapping {args.user_mapping})", flush=True)
    server.serve_forever()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--state", default=os.environ.get("FAKE_KDC_DIR", "/tmp/bow-fake-kdc"))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    s = sub.add_parser("serve")
    s.add_argument("--bind", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8443)
    s.add_argument("--service", default="HTTP")
    s.add_argument("--spn-host", action="append", help="host name(s) this coordinator's principal is registered for")
    s.add_argument("--user-mapping", choices=["short", "full"], default="short")
    s.add_argument("--poll-steps", type=int, default=2, help="result polls before a query finishes")
    args = p.parse_args()
    os.environ["FAKE_KDC_DIR"] = args.state
    if args.cmd == "init":
        init(args.state)
    else:
        serve(args)


if __name__ == "__main__":
    main()
