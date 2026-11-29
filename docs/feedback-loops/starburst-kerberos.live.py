#!/usr/bin/env python3
"""Loop A for Starburst / Trino Kerberos: the production client against a
coordinator that enforces SPNEGO on every request.

What is real: `TrinoClient`, the ticket manager (`app/data_sources/kerberos.py`),
the auth handler (`clients/_trino_kerberos.py`), the engine pool, query
cancellation, and the upstream `trino`, `SQLAlchemy`, `requests` and
`requests-gssapi` packages, over HTTPS with a private CA.

What is simulated: libkrb5 and the KDC (`tools/agent/fake_kerberos`) and the
coordinator (`tools/agent/fake_starburst_kerberos.py`). See
`docs/feedback-loops/starburst-kerberos.md` for what that does and does not prove.

    cd backend
    uv pip install --target /tmp/bow-rg --no-deps requests-gssapi
    PYTHONPATH=../tools/agent/fake_kerberos:/tmp/bow-rg TESTING=true \\
      BOW_DATABASE_URL=sqlite:///db/app.db \\
      uv run python ../docs/feedback-loops/starburst-kerberos.live.py

Exits non-zero on the first failed check.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
COORDINATOR = os.path.join(ROOT, "tools", "agent", "fake_starburst_kerberos.py")
STATE = tempfile.mkdtemp(prefix="bow-fake-kdc-")
os.environ["FAKE_KDC_DIR"] = STATE
os.environ["BOW_KRB5_CCACHE_DIR"] = os.path.join(STATE, "ccache")
os.environ.pop("KRB5CCNAME", None)
sys.path.insert(0, os.path.join(ROOT, "backend"))

import gssapi  # noqa: E402

if not getattr(gssapi, "__fake__", False):
    sys.exit("This loop runs on the simulated realm: put tools/agent/fake_kerberos first on PYTHONPATH.")

from app.data_sources import engine_pool, kerberos  # noqa: E402
from app.data_sources import query_cancellation as qc  # noqa: E402
from app.data_sources.clients.trino_client import TrinoClient  # noqa: E402

REALM = "BOWLAB.TEST"
PASSED = []


def check(name: str, condition, detail="") -> None:
    if not condition:
        print(f"FAIL  {name}  {detail}")
        sys.exit(1)
    PASSED.append(name)
    print(f"ok    {name}" + (f"  [{detail}]" if detail else ""))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def coordinator(*args):
    port = free_port()
    proc = subprocess.Popen([sys.executable, COORDINATOR, "--state", STATE, "serve", "--port", str(port), *args],
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        yield port
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def log(name: str) -> list[dict]:
    with open(os.path.join(STATE, name)) as fh:
        return [json.loads(line) for line in fh if line.strip()]


def realm(**changes):
    path = os.path.join(STATE, "realm.json")
    with open(path) as fh:
        data = json.load(fh)
    for key, value in changes.items():
        if key.startswith("user:"):
            data["users"][f"{key[5:]}@{REALM}"].update(value)
        else:
            data[key] = value
    with open(path, "w") as fh:
        json.dump(data, fh, indent=1)
    return data


def fresh_process_state() -> None:
    """A new ticket manager and empty pools, as after a restart."""
    engine_pool.dispose_all()
    kerberos._manager = kerberos.KerberosTicketManager()


def as_requests(since: int = 0, **match) -> list[dict]:
    return [e for e in log("kdc.jsonl")[since:] if e["kind"] == "AS_REQ" and all(e.get(k) == v for k, v in match.items())]


def error_of(fn) -> str:
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return str(e)
    return ""


def main() -> None:
    subprocess.check_call([sys.executable, COORDINATOR, "--state", STATE, "init"], stdout=subprocess.DEVNULL)
    with open(os.path.join(STATE, "ca.pem")) as fh:
        ca = fh.read()
    # A deployment-wide CA bundle (as behind a corporate proxy) must not
    # override the CA pasted on the connection.
    os.environ.setdefault("REQUESTS_CA_BUNDLE", "/etc/ssl/certs/ca-certificates.crt")

    def client(port, **kw):
        kw.setdefault("host", "localhost")
        return TrinoClient(port=port, protocol="https", catalog="lake", ca_certificate=ca, **kw)

    def typed(port, name, secret, **kw):
        return client(port, kerberos_principal=f"{name}@{REALM}", kerberos_password=secret, **kw)

    def who(c) -> str:
        return c.execute_query("SELECT current_user").iat[0, 0]

    with coordinator() as port:
        # ── typed principal + password: shared account ─────────────────────
        fresh_process_state()
        shared = typed(port, "svc-shared", "Shared-Pass-1")
        check("password/shared: test connection", shared.test_connection()["success"])
        check("password/shared: Starburst sees the configured account", who(shared) == "svc-shared")
        check("password/shared: catalog follows that account's grants",
              sorted(t.name for t in shared.get_tables()) == ["sales.customers", "sales.orders"])
        check("password/shared: one sign-in for the whole run", len(as_requests(client=f"svc-shared@{REALM}")) == 1)

        # ── typed principal + password: per user ───────────────────────────
        alice, bob = typed(port, "asmith", "Alice-Pass-1"), typed(port, "bob", "Bob-Pass-1")
        check("password/per-user: each person is themselves", (who(alice), who(bob)) == ("asmith", "bob"))
        check("password/per-user: a table only one of them may read",
              alice.execute_query("SELECT count(*) FROM hr.salaries").iat[0, 0] == 3
              and "PERMISSION_DENIED" in error_of(lambda: bob.execute_query("SELECT * FROM hr.salaries")))
        check("password/per-user: schema filter reaches the coordinator",
              [t.name for t in typed(port, "asmith", "Alice-Pass-1", schema="hr").get_tables()] == ["hr.salaries"])

        # Concurrency: interleaved queries from many threads, fresh client
        # objects each time (as the app builds them), cold and warm pools.
        people = [("asmith", "Alice-Pass-1"), ("bob", "Bob-Pass-1"), ("svc-shared", "Shared-Pass-1")]
        mark = len(log("coordinator.jsonl"))

        def one(i):
            user, password = people[i % len(people)]
            return user, who(typed(port, user, password))

        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(one, range(90)))
        check("password/per-user: 90 interleaved queries, none crossed", all(a == b for a, b in results))
        requests_seen = [e for e in log("coordinator.jsonl")[mark:] if "method" in e]
        check("every request is signed, statement and polls alike",
              requests_seen and all(e["status"] == 200 for e in requests_seen)
              and {e["method"] for e in requests_seen} >= {"POST", "GET"},
              f"{len(requests_seen)} requests, 0 unauthenticated")
        check("no session user is named: the coordinator derives it from the principal",
              all(e.get("named_user") is None for e in requests_seen))
        check("queries are attributed to this app in the coordinator's history",
              all(e.get("source") == "bagofwords" for e in requests_seen))
        check("one sign-in per person, however many queries",
              all(len(as_requests(client=f"{u}@{REALM}", ok=True)) == 1 for u, _ in people))
        keys = [k for k in engine_pool._engines if "lake" in str(k[0])]
        # (alice also has an engine for her schema-scoped connection above.)
        check("pool: one engine per identity and URL, shared across client objects",
              len({k[2] for k in keys}) == 3 and len(keys) == 4, f"{len(keys)} engines for 90+ client objects")

        # A login left in the saved credentials by another method is not sent.
        stale = typed(port, "bob", "Bob-Pass-1", user="someone-else", password="old", access_token="old-token")
        check("leftover login/token from another method is ignored", who(stale) == "bob")

        # ── wrong password: one failed logon, then none ────────────────────
        fresh_process_state()
        mark = len(log("kdc.jsonl"))
        wrong = [error_of(lambda: who(typed(port, "bob", "not-bobs-password"))) for _ in range(6)]
        check("wrong password: reported as such", all("password is incorrect" in e for e in wrong), wrong[0][:90])
        check("wrong password: never echoed in the error", all("not-bobs-password" not in e for e in wrong))
        check("wrong password: one failed logon for six attempts",
              len(as_requests(mark, ok=False)) == 1)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: error_of(lambda: who(typed(port, "bob", "another-wrong-one"))), range(8)))
        check("wrong password: concurrent attempts share one logon too", len(as_requests(mark, ok=False)) == 2)
        state = realm()["users"][f"bob@{REALM}"]
        check("wrong password: the account is not locked (realm locks at 3)",
              not state.get("locked") and state.get("bad_password_count") == 2)
        check("wrong password: the right one works at once", who(typed(port, "bob", "Bob-Pass-1")) == "bob")

        # Without the guard the same six attempts lock the account.
        fresh_process_state()
        for _ in range(3):
            kerberos._manager._password_rejected.clear()
            error_of(lambda: who(typed(port, "carol", "nope")))
        check("(control) retrying a wrong password does lock the account",
              realm()["users"][f"carol@{REALM}"].get("locked") is True)
        check("locked account: reported as locked",
              "locked or disabled" in error_of(lambda: who(typed(port, "carol", "Carol-Pass-1"))))
        realm(**{"user:carol": {"locked": False, "bad_password_count": 0}})

        # ── other refusals ────────────────────────────────────────────────
        fresh_process_state()
        check("unknown principal: reported",
              "not known to the realm" in error_of(lambda: who(typed(port, "nobody", "x"))))
        realm(**{"user:bob": {"password_expired": True}})
        check("expired password: reported",
              "password has expired" in error_of(lambda: who(typed(port, "bob", "Bob-Pass-1"))))
        realm(**{"user:bob": {"password_expired": False}})
        fresh_process_state()
        realm(unreachable=True)
        down = error_of(lambda: who(typed(port, "bob", "Bob-Pass-1")))
        realm(unreachable=False)
        check("KDC unreachable: reported, and not remembered as a refusal",
              "Could not get a Kerberos ticket" in down and who(typed(port, "bob", "Bob-Pass-1")) == "bob", down[:80])

        # ── ticket expiry and password rotation ───────────────────────────
        fresh_process_state()
        realm(ticket_lifetime=122)  # 2 s before the 120 s renewal margin
        mark = len(log("kdc.jsonl"))
        cmark = len(log("coordinator.jsonl"))
        long_lived = typed(port, "bob", "Bob-Pass-1")
        check("expiry: first query", who(long_lived) == "bob")
        time.sleep(3)
        check("expiry: the same pooled client keeps working past the renewal point", who(long_lived) == "bob")
        check("expiry: the ticket was renewed, not reused", len(as_requests(mark, ok=True)) == 2)
        check("expiry: no request was refused by the coordinator",
              all(e["status"] == 200 for e in log("coordinator.jsonl")[cmark:] if "method" in e))
        realm(**{"user:bob": {"password": "Bob-Pass-2"}})
        time.sleep(3)
        mark = len(log("kdc.jsonl"))
        rotated = [error_of(lambda: who(long_lived)) for _ in range(4)]
        check("rotation: the saved password stops working at renewal, with the reason",
              all("password is incorrect" in e for e in rotated))
        check("rotation: one failed logon, not one per query", len(as_requests(mark, ok=False)) == 1)
        check("rotation: the new password works", who(typed(port, "bob", "Bob-Pass-2")) == "bob")
        check("rotation: the old password got its own pool, the new one another",
              len({k[2] for k in engine_pool._engines if "password|bob@" in k[2]}) == 2)
        realm(ticket_lifetime=3600, **{"user:bob": {"password": "Bob-Pass-1", "bad_password_count": 0}})

        # ── the app's own identity (keytab) ───────────────────────────────
        fresh_process_state()
        check("keytab: default identity", who(client(port, use_kerberos=True)) == "svc-bow")
        check("keytab: named principal",
              who(client(port, use_kerberos=True, kerberos_principal=f"svc-bow@{REALM}")) == "svc-bow")
        check("keytab: a principal the keytab does not hold is refused",
              "keytab" in error_of(lambda: who(client(port, use_kerberos=True, kerberos_principal=f"other@{REALM}"))).lower())

        # ── per-user delegation, as for SQL Server ────────────────────────
        fresh_process_state()
        mark = len(log("kdc.jsonl"))

        def delegated(user, **kw):
            return client(port, use_kerberos=True, kerberos_impersonate=user, kerberos_expected_sid="0105", **kw)

        # alice signs in to the app with her UPN; her Kerberos principal differs.
        check("delegation: runs as the person (UPN differs from the principal)",
              who(delegated("alice.smith@bowlab.test")) == "asmith")
        check("delegation: per-user grants apply",
              "PERMISSION_DENIED" in error_of(lambda: delegated(f"bob@{REALM}").execute_query("SELECT * FROM hr.salaries")))
        exchanges = log("kdc.jsonl")[mark:]
        check("delegation: protocol transition from the keytab, no password involved",
              any(e["kind"] == "S4U2SELF" and e["ok"] for e in exchanges)
              and not [e for e in exchanges if e.get("how") == "password"])
        check("delegation: an account that may not be delegated is refused",
              "impersonation" in error_of(lambda: who(delegated(f"carol@{REALM}"))).lower())
        check("delegation: needs the verified directory identity",
              "verified directory SID" in error_of(
                  lambda: who(client(port, use_kerberos=True, kerberos_impersonate=f"bob@{REALM}"))))
        mixed = [(f"bob@{REALM}", "bob"), ("alice.smith@bowlab.test", "asmith")]
        with ThreadPoolExecutor(max_workers=8) as pool:
            got = list(pool.map(lambda i: (mixed[i % 2][1], who(delegated(mixed[i % 2][0]))), range(40)))
        check("delegation: 40 interleaved queries, none crossed", all(a == b for a, b in got))
        check("delegation: the process Kerberos environment was never touched", "KRB5CCNAME" not in os.environ)
        both = [who(delegated(f"bob@{REALM}")), who(client(port, use_kerberos=True)),
                who(typed(port, "asmith", "Alice-Pass-1"))]
        check("all three methods side by side keep their identities", both == ["bob", "svc-bow", "asmith"])

        # ── cancellation is authenticated too ─────────────────────────────
        slow = typed(port, "bob", "Bob-Pass-1")
        out = {}

        def run_slow():
            out["error"] = error_of(lambda: slow.execute_query("SELECT bow_sleep(20)"))

        t = threading.Thread(target=run_slow)
        started = time.time()
        t.start()
        time.sleep(1.5)
        outcome = qc.cancel_thread(slow, t.ident)
        t.join(timeout=15)
        cancels = [e for e in log("coordinator.jsonl") if e.get("event") == "cancel" and e["user"] == "bob"]
        check("cancel: the coordinator received it, signed as the same person",
              "cancelled" in outcome and cancels and time.time() - started < 10, outcome)

        # ── the coordinator's principal: host and service name ────────────
        fresh_process_state()
        by_ip = error_of(lambda: who(typed(port, "bob", "Bob-Pass-1", host="127.0.0.1")))
        check("host is not the principal's name: the error names the principal",
              "HTTP/127.0.0.1" in by_ip and "hostname override" in by_ip, by_ip[:100])
        check("hostname override: connecting through another name works",
              who(typed(port, "bob", "Bob-Pass-1", host="127.0.0.1",
                        kerberos_hostname_override="coordinator.bowlab.test")) == "bob")

    with coordinator("--service", "trino", "--user-mapping", "full", "--spn-host", "coordinator.bowlab.test") as port:
        fresh_process_state()
        over = {"kerberos_hostname_override": "coordinator.bowlab.test"}
        refused = error_of(lambda: who(typed(port, "bob", "Bob-Pass-1", **over)))
        check("service name mismatch: the default HTTP ticket is refused", "401" in refused, refused[:80])
        check("service name: a coordinator registered as trino/<host>",
              who(typed(port, "bob", "Bob-Pass-1", kerberos_service_name="trino", **over)) == f"bob@{REALM}")
        check("user mapping that keeps the realm: still no impersonation needed",
              who(client(port, use_kerberos=True, kerberos_service_name="trino", **over)) == f"svc-bow@{REALM}")
        # svc-bow may delegate to HTTP/coordinator only, not to trino/coordinator.
        not_allowed = error_of(lambda: who(client(
            port, use_kerberos=True, kerberos_impersonate=f"bob@{REALM}", kerberos_expected_sid="0105",
            kerberos_service_name="trino", **over)))
        check("delegation: a service the account may not delegate to is refused by the realm",
              "can't fulfill requested option" in not_allowed, not_allowed[:110])

    with coordinator("--user-mapping", "full") as port:
        fresh_process_state()
        check("delegation: identity check accepts a mapping that keeps the realm",
              who(client(port, use_kerberos=True, kerberos_impersonate="alice.smith@bowlab.test",
                         kerberos_expected_sid="0105")) == f"asmith@{REALM}")

    engine_pool.dispose_all()
    print(f"\n{len(PASSED)} checks passed")


if __name__ == "__main__":
    main()
