"""Kerberos (SPNEGO) sign-in for Trino / Starburst.

The production client, ticket manager, auth handler and engine pool run for
real, with the real ``trino`` driver over HTTPS. What is substituted is the
boundary below them: libkrb5 / the KDC (the simulated realm in
``tools/agent/fake_kerberos``) and the coordinator
(``tools/agent/fake_starburst_kerberos.py``, served in-process), which refuses
any request without a valid token for its own service principal and derives
the session user from the Kerberos principal — as a coordinator with
``http-server.authentication.type=KERBEROS`` does.

Promises covered:

- a typed principal + password, the app's keytab identity and per-user
  delegation each reach the coordinator as the right user, and stay apart
  under interleaving (the URL is identical for all of them);
- every request is signed, not only the first;
- a refused password costs the account one logon, however many queries retry;
- a ticket near expiry is replaced rather than presented;
- the coordinator's principal (service name, host) is configurable and a
  wrong one is explained;
- the form schemas, per-user defaults and stale-field handling.

See docs/feedback-loops/starburst-kerberos.md for the sandbox loop.
"""
from __future__ import annotations

import importlib.util
import json
import os
import ssl
import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.data_sources import engine_pool, kerberos
from app.data_sources.clients.trino_client import TrinoClient

REPO = Path(__file__).resolve().parents[3]
REALM = "BOWLAB.TEST"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _spnego_module(gssapi):
    """What ``requests-gssapi`` does for a request sent with its token (the
    package is an optional extra, absent from the test environment)."""
    module = types.ModuleType("requests_gssapi")

    class SPNEGOExchangeError(Exception):
        pass

    class HTTPSPNEGOAuth:
        def __init__(self, mutual_authentication=None, target_name="HTTP", opportunistic_auth=False,
                     creds=None, **_kwargs):
            self.target_name, self.creds = target_name, creds

        def generate_request_header(self, response, host, is_preemptive=False):
            import base64

            target = self.target_name if "@" in self.target_name else f"{self.target_name}@{host}"
            try:
                # requests-gssapi negotiates SPNEGO unless told otherwise.
                token = gssapi.SecurityContext(
                    name=gssapi.Name(target, gssapi.NameType.hostbased_service),
                    creds=self.creds, usage="initiate",
                    mech=gssapi.OID.from_int_seq("1.3.6.1.5.5.2")).step()
            except gssapi.exceptions.GSSError as error:
                raise SPNEGOExchangeError(f"stepping context failed: {error.gen_message()}")
            return "Negotiate " + base64.b64encode(token).decode()

    module.DISABLED = 3
    module.HTTPSPNEGOAuth = HTTPSPNEGOAuth
    module.exceptions = types.SimpleNamespace(SPNEGOExchangeError=SPNEGOExchangeError)
    return module


@pytest.fixture(scope="session")
def coordinator_module():
    return _load("bow_fake_starburst_kerberos", REPO / "tools" / "agent" / "fake_starburst_kerberos.py")


@pytest.fixture(scope="session")
def tls_material(tmp_path_factory, coordinator_module):
    directory = tmp_path_factory.mktemp("starburst-tls")
    coordinator_module.write_certificates(str(directory), ["localhost", "127.0.0.1"])
    return directory


class Lab:
    """A realm, a coordinator, and helpers to look at what each of them saw."""

    def __init__(self, state: Path, module, ca: str):
        self.state, self.module, self.ca = state, module, ca
        self.servers = []
        self.port = self.serve()

    def serve(self, service="HTTP", hosts=("localhost",), user_mapping="short", coordinator_cls=None) -> int:
        cls = coordinator_cls or self.module.Coordinator
        coordinator = cls(str(self.state), list(hosts), service, user_mapping, poll_steps=2)
        server = ThreadingHTTPServer(("127.0.0.1", 0), self.module.make_handler(coordinator))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.state / "server.pem", self.state / "server.key")
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.servers.append(server)
        return server.server_address[1]

    def close(self):
        for server in self.servers:
            server.shutdown()
            server.server_close()

    # -- clients --

    def client(self, port=None, **kwargs) -> TrinoClient:
        kwargs.setdefault("host", "localhost")
        kwargs.setdefault("ca_certificate", self.ca)
        return TrinoClient(port=port or self.port, protocol="https", catalog="lake", **kwargs)

    def typed(self, name, secret, **kwargs) -> TrinoClient:
        return self.client(kerberos_principal=f"{name}@{REALM}", kerberos_password=secret, **kwargs)

    def delegated(self, principal, **kwargs) -> TrinoClient:
        return self.client(use_kerberos=True, kerberos_impersonate=principal,
                           kerberos_expected_sid="0105000000", **kwargs)

    # -- what the realm and the coordinator saw --

    def _lines(self, name):
        return [json.loads(line) for line in (self.state / name).read_text().splitlines() if line.strip()]

    def logons(self, **match):
        return [e for e in self._lines("kdc.jsonl")
                if e["kind"] == "AS_REQ" and all(e.get(k) == v for k, v in match.items())]

    def requests(self):
        return [e for e in self._lines("coordinator.jsonl") if "method" in e]

    def realm(self, **changes) -> dict:
        path = self.state / "realm.json"
        data = json.loads(path.read_text())
        for key, value in changes.items():
            if key.startswith("user:"):
                data["users"][f"{key[5:]}@{REALM}"].update(value)
            else:
                data[key] = value
        path.write_text(json.dumps(data))
        return data


def who(client: TrinoClient) -> str:
    return client.execute_query("SELECT current_user").iat[0, 0]


def failure(fn) -> str:
    with pytest.raises(Exception) as caught:
        fn()
    return str(caught.value)


@pytest.fixture
def lab(tmp_path, monkeypatch, coordinator_module, tls_material):
    for name in ("ca.pem", "server.pem", "server.key"):
        (tmp_path / name).write_bytes((tls_material / name).read_bytes())
    (tmp_path / "realm.json").write_text(json.dumps(coordinator_module.default_realm()))
    for name in ("kdc.jsonl", "coordinator.jsonl"):
        (tmp_path / name).write_text("")
    gssapi = _load("bow_fake_gssapi_under_test", REPO / "tools" / "agent" / "fake_kerberos" / "gssapi" / "__init__.py")
    monkeypatch.setitem(sys.modules, "gssapi", gssapi)
    monkeypatch.setitem(sys.modules, "requests_gssapi", _spnego_module(gssapi))
    monkeypatch.setenv("FAKE_KDC_DIR", str(tmp_path))
    monkeypatch.delenv("KRB5CCNAME", raising=False)
    monkeypatch.delenv("KRB5_CLIENT_KTNAME", raising=False)
    monkeypatch.setattr(kerberos, "_manager", kerberos.KerberosTicketManager(ccache_dir=str(tmp_path / "ccache")))
    engine_pool.dispose_all()
    laboratory = Lab(tmp_path, coordinator_module, (tmp_path / "ca.pem").read_text())
    try:
        yield laboratory
    finally:
        engine_pool.dispose_all()
        laboratory.close()


# ---------- which identity reaches the coordinator ---------- #


class TestIdentity:
    def test_typed_principal_and_password_runs_as_that_account(self, lab):
        shared = lab.typed("svc-shared", "Shared-Pass-1")

        assert shared.test_connection()["success"] is True
        assert who(shared) == "svc-shared"
        # The catalog is the one Starburst shows that account.
        assert sorted(t.name for t in shared.get_tables()) == ["sales.customers", "sales.orders"]

    def test_password_credential_covers_spnego(self, lab, monkeypatch):
        # Regression: with no mechanisms named, gss_acquire_cred_with_password
        # covers krb5 alone, and SPNEGO then fails with "cannot find mechanisms
        # to negotiate" although the KDC accepted the password.
        gssapi = sys.modules["gssapi"]
        asked = []
        real = gssapi.raw.acquire_cred_with_password

        def spy(name, password, lifetime=None, mechs=None, usage="initiate"):
            asked.append(sorted(m.dotted for m in mechs or []))
            return real(name, password, lifetime=lifetime, mechs=mechs, usage=usage)

        monkeypatch.setattr(gssapi.raw, "acquire_cred_with_password", spy)
        assert who(lab.typed("svc-shared", "Shared-Pass-1")) == "svc-shared"
        assert asked == [["1.2.840.113554.1.2.2", "1.3.6.1.5.5.2"]]

        # And the stand-in reproduces the field failure for a krb5-only
        # credential (another account, so nothing is reused from above).
        monkeypatch.setattr(gssapi.raw, "acquire_cred_with_password",
                            lambda name, password, mechs=None, **kw: real(name, password, **kw))
        message = failure(lambda: who(lab.typed("bob", "Bob-Pass-1")))
        assert "SPNEGO cannot find mechanisms to negotiate" in message

    def test_each_person_runs_as_themselves_and_starburst_enforces_their_grants(self, lab):
        alice, bob = lab.typed("asmith", "Alice-Pass-1"), lab.typed("bob", "Bob-Pass-1")

        assert (who(alice), who(bob)) == ("asmith", "bob")
        assert alice.execute_query("SELECT count(*) FROM hr.salaries").iat[0, 0] == 3
        assert "PERMISSION_DENIED" in failure(lambda: bob.execute_query("SELECT * FROM hr.salaries"))

    def test_keytab_identity_default_and_named(self, lab):
        assert who(lab.client(use_kerberos=True)) == "svc-bow"
        assert who(lab.client(use_kerberos=True, kerberos_principal=f"svc-bow@{REALM}")) == "svc-bow"
        with pytest.raises(RuntimeError, match="(?i)keytab"):
            who(lab.client(use_kerberos=True, kerberos_principal=f"not-in-keytab@{REALM}"))

    def test_delegation_runs_as_the_person_without_their_password(self, lab):
        # The sign-in name (UPN) differs from the Kerberos principal, as in AD.
        assert who(lab.delegated("alice.smith@bowlab.test")) == "asmith"
        assert "PERMISSION_DENIED" in failure(
            lambda: lab.delegated(f"bob@{REALM}").execute_query("SELECT * FROM hr.salaries"))
        assert lab.logons(how="password") == []

    def test_delegation_needs_a_verified_directory_identity(self, lab):
        unverified = lab.client(use_kerberos=True, kerberos_impersonate=f"bob@{REALM}")
        with pytest.raises(RuntimeError, match="verified directory SID"):
            who(unverified)
        assert lab.requests() == []

    def test_delegation_is_refused_where_the_realm_refuses_it(self, lab):
        # carol's account may not be delegated.
        with pytest.raises(RuntimeError, match="(?i)impersonation"):
            who(lab.delegated(f"carol@{REALM}"))
        # The service account may delegate to HTTP/<host> only.
        port = lab.serve(service="trino")
        with pytest.raises(RuntimeError, match="trino/localhost.*can't fulfill requested option"):
            who(lab.delegated(f"bob@{REALM}", port=port, kerberos_service_name="trino"))
        assert who(lab.client(use_kerberos=True, port=port, kerberos_service_name="trino")) == "svc-bow"

    @pytest.mark.parametrize("mapping, expected", [("short", "asmith"), ("full", f"asmith@{REALM}")])
    def test_delegated_identity_check_follows_the_coordinators_user_mapping(self, lab, mapping, expected):
        port = lab.serve(user_mapping=mapping)
        assert who(lab.delegated("alice.smith@bowlab.test", port=port)) == expected

    def test_delegated_session_reporting_another_user_is_refused(self, lab, coordinator_module):
        class Misattributing(coordinator_module.Coordinator):
            def session_user(self, principal):
                return "somebody-else"

        port = lab.serve(coordinator_cls=Misattributing)
        with pytest.raises(RuntimeError, match="identity mismatch"):
            lab.delegated(f"bob@{REALM}", port=port).execute_query("SELECT 1")
        # Not a delegation property of the realm: a typed login is who it says.
        assert who(lab.typed("bob", "Bob-Pass-1", port=port)) == "somebody-else"

    def test_no_session_user_is_named_and_leftover_logins_are_not_sent(self, lab):
        # Fields another sign-in method left in the saved credentials.
        client = lab.typed("bob", "Bob-Pass-1", user="someone-else", password="old", access_token="old-token")

        assert who(client) == "bob"
        assert lab.requests() and all(r["status"] == 200 and r["named_user"] is None for r in lab.requests())
        assert "old" not in client.trino_uri and "someone-else" not in client.trino_uri


# ---------- isolation ---------- #


class TestIsolation:
    def test_interleaved_queries_never_cross_identities(self, lab):
        """Fresh client objects per query (as the app builds them), a cold and
        then a warm pool, three sign-in methods at once."""
        makers = [
            ("asmith", lambda: lab.typed("asmith", "Alice-Pass-1")),
            ("bob", lambda: lab.typed("bob", "Bob-Pass-1")),
            ("svc-bow", lambda: lab.client(use_kerberos=True)),
            ("bob", lambda: lab.delegated(f"bob@{REALM}")),
            ("asmith", lambda: lab.delegated("alice.smith@bowlab.test")),
        ]
        barrier = threading.Barrier(len(makers), timeout=20)

        def one(index):
            expected, make = makers[index % len(makers)]
            client = make()
            if index < len(makers):
                barrier.wait()  # the first wave opens its engines together
            return expected, who(client)

        with ThreadPoolExecutor(max_workers=len(makers)) as pool:
            results = list(pool.map(one, range(len(makers) * 8)))

        assert all(expected == actual for expected, actual in results)
        # Nothing selected an identity through the process environment.
        assert "KRB5CCNAME" not in os.environ

    def test_every_request_is_signed_as_the_same_principal(self, lab):
        who(lab.typed("bob", "Bob-Pass-1"))
        lab.typed("asmith", "Alice-Pass-1").get_tables()

        requests = lab.requests()
        assert {r["method"] for r in requests} == {"POST", "GET"}  # statements and result polls
        assert all(r["status"] == 200 for r in requests)
        assert {r["principal"] for r in requests} == {f"bob@{REALM}", f"asmith@{REALM}"}

    def test_one_logon_serves_many_queries_and_clients(self, lab):
        for _ in range(5):
            who(lab.typed("bob", "Bob-Pass-1"))

        assert len(lab.logons(client=f"bob@{REALM}")) == 1

    def test_a_changed_password_does_not_reuse_the_old_passwords_sessions(self, lab):
        before = lab.typed("bob", "Bob-Pass-1")
        who(before)
        lab.realm(**{"user:bob": {"password": "Bob-Pass-2"}})
        after = lab.typed("bob", "Bob-Pass-2")

        assert who(after) == "bob"
        assert after._kerberos_identity != before._kerberos_identity
        assert len(lab.logons(client=f"bob@{REALM}", ok=True)) == 2


# ---------- refused sign-ins ---------- #


class TestRefusals:
    def test_a_wrong_password_costs_the_account_one_logon(self, lab):
        errors = [failure(lambda: who(lab.typed("bob", "not-the-password"))) for _ in range(6)]

        assert all("password is incorrect" in e for e in errors)
        assert all("not-the-password" not in e for e in errors)
        assert len(lab.logons(ok=False)) == 1
        # The realm locks an account at three wrong passwords.
        assert not lab.realm()["users"][f"bob@{REALM}"].get("locked")
        # Entering the right one is not held back by the remembered refusal.
        assert who(lab.typed("bob", "Bob-Pass-1")) == "bob"

    def test_concurrent_queries_with_a_wrong_password_share_one_logon(self, lab):
        with ThreadPoolExecutor(max_workers=8) as pool:
            errors = list(pool.map(lambda _: failure(lambda: who(lab.typed("bob", "wrong"))), range(8)))

        assert all("password is incorrect" in e for e in errors)
        assert len(lab.logons(ok=False)) == 1

    @pytest.mark.parametrize("state, said", [
        ({"locked": True}, "locked or disabled"),
        ({"password_expired": True}, "password has expired"),
    ])
    def test_account_state_is_reported_and_not_retried(self, lab, state, said):
        lab.realm(**{"user:bob": state})

        errors = [failure(lambda: who(lab.typed("bob", "Bob-Pass-1"))) for _ in range(3)]

        assert all(said in e for e in errors)
        assert len(lab.logons(ok=False)) == 1

    def test_unknown_principal_is_reported(self, lab):
        assert "not known to the realm" in failure(lambda: who(lab.typed("nobody", "x")))

    def test_an_unreachable_kdc_is_not_remembered_as_a_refusal(self, lab):
        lab.realm(unreachable=True)
        assert "Could not get a Kerberos ticket" in failure(lambda: who(lab.typed("bob", "Bob-Pass-1")))
        lab.realm(unreachable=False)

        assert who(lab.typed("bob", "Bob-Pass-1")) == "bob"

    def test_missing_kerberos_packages_are_explained(self, lab, monkeypatch):
        monkeypatch.setitem(sys.modules, "gssapi", None)
        monkeypatch.setitem(sys.modules, "requests_gssapi", None)

        result = lab.typed("bob", "Bob-Pass-1").test_connection()

        assert result["success"] is False
        assert "gssapi" in result["message"]


# ---------- ticket lifetime ---------- #


class TestTicketLifetime:
    def test_a_ticket_inside_the_renewal_margin_is_replaced_not_reused(self, lab):
        # Tickets shorter than the renewal margin are always "about to expire".
        lab.realm(ticket_lifetime=60)
        client = lab.typed("bob", "Bob-Pass-1")

        assert [who(client) for _ in range(3)] == ["bob"] * 3
        assert len(lab.logons(ok=True)) >= 3
        assert all(r["status"] == 200 for r in lab.requests())

    def test_a_long_lived_ticket_is_kept(self, lab):
        client = lab.typed("bob", "Bob-Pass-1")

        assert [who(client) for _ in range(3)] == ["bob"] * 3
        assert len(lab.logons(ok=True)) == 1

    def test_a_rotated_password_fails_at_renewal_with_one_logon(self, lab):
        lab.realm(ticket_lifetime=60)
        client = lab.typed("bob", "Bob-Pass-1")
        assert who(client) == "bob"
        lab.realm(**{"user:bob": {"password": "Bob-Pass-2"}})

        errors = [failure(lambda: who(client)) for _ in range(4)]

        assert all("password is incorrect" in e for e in errors)
        assert len(lab.logons(ok=False)) == 1
        assert who(lab.typed("bob", "Bob-Pass-2")) == "bob"

    def test_delegated_and_keytab_tickets_are_renewed_too(self, lab):
        lab.realm(ticket_lifetime=60)
        person, service = lab.delegated(f"bob@{REALM}"), lab.client(use_kerberos=True)

        assert [who(person), who(person), who(service), who(service)] == ["bob", "bob", "svc-bow", "svc-bow"]
        assert all(r["status"] == 200 for r in lab.requests())


# ---------- the coordinator's principal and TLS trust ---------- #


class TestCoordinatorPrincipal:
    def test_a_host_the_principal_is_not_registered_for_is_explained(self, lab):
        message = failure(lambda: who(lab.typed("bob", "Bob-Pass-1", host="127.0.0.1")))

        assert "HTTP/127.0.0.1" in message
        assert "hostname override" in message
        assert lab.requests() == []  # nothing was sent without a ticket

    def test_hostname_override_names_the_principal_when_connecting_through_an_alias(self, lab):
        client = lab.typed("bob", "Bob-Pass-1", host="127.0.0.1", kerberos_hostname_override="localhost")

        assert who(client) == "bob"

    def test_service_name_other_than_http(self, lab):
        port = lab.serve(service="trino")

        assert "401" in failure(lambda: who(lab.typed("bob", "Bob-Pass-1", port=port)))
        assert who(lab.typed("bob", "Bob-Pass-1", port=port, kerberos_service_name="trino")) == "bob"

    def test_user_mapping_that_keeps_the_realm_needs_no_configuration(self, lab):
        port = lab.serve(user_mapping="full")

        assert who(lab.typed("bob", "Bob-Pass-1", port=port)) == f"bob@{REALM}"


class TestTlsTrust:
    """The connection's own trust setting wins over a deployment-wide bundle."""

    def test_pasted_ca_is_used_even_when_the_environment_names_a_bundle(self, lab, monkeypatch, tmp_path):
        other = tmp_path / "other-ca.pem"
        other.write_text("")  # a bundle that does not contain the coordinator's CA
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(other))
        monkeypatch.setenv("CURL_CA_BUNDLE", str(other))

        assert who(lab.typed("bob", "Bob-Pass-1")) == "bob"

    def test_verification_off_is_honoured_and_on_is_enforced(self, lab):
        assert who(lab.typed("bob", "Bob-Pass-1", ca_certificate=None, verify_ssl=False)) == "bob"
        with pytest.raises(RuntimeError, match="(?i)certificate"):
            who(lab.typed("bob", "Bob-Pass-1", ca_certificate=None))


# ---------- construction ---------- #


class TestClientRules:
    def test_kerberos_requires_https(self):
        with pytest.raises(ValueError, match="HTTPS"):
            TrinoClient(host="h", port=8080, protocol="http", catalog="c", use_kerberos=True)
        with pytest.raises(ValueError, match="HTTPS"):
            TrinoClient(host="h", port=8080, protocol="http", catalog="c",
                        kerberos_principal="a@R", kerberos_password="p")

    def test_typed_sign_in_needs_a_full_principal(self):
        for principal in (None, "", "alice"):
            with pytest.raises(ValueError, match="principal"):
                TrinoClient(host="h", protocol="https", catalog="c",
                            kerberos_principal=principal, kerberos_password="p")

    def test_delegation_takes_no_password(self):
        with pytest.raises(ValueError, match="password"):
            TrinoClient(host="h", protocol="https", catalog="c", use_kerberos=True,
                        kerberos_impersonate="a@R", kerberos_password="p")

    def test_the_mode_follows_the_credentials_given(self):
        def mode(**kw):
            return TrinoClient(host="h", protocol="https", catalog="c", **kw).kerberos_mode

        assert mode(user="u", password="p") is None
        assert mode(use_kerberos=True) == "service"
        assert mode(kerberos_principal="a@R", kerberos_password="p") == "password"
        assert mode(use_kerberos=True, kerberos_impersonate="a@R", kerberos_expected_sid="01") == "delegated"

    def test_identity_names_no_secret(self, lab):
        client = lab.typed("bob", "Bob-Pass-1")

        assert "Bob-Pass-1" not in client._kerberos_identity
        assert "Bob-Pass-1" not in repr(client._connect_args())
        assert "Bob-Pass-1" not in client.trino_uri


# ---------- form schemas, registry, defaults ---------- #


class TestRegistry:
    @pytest.mark.parametrize("ds_type", ["trino", "starburst"])
    def test_kerberos_methods_and_who_may_use_them(self, ds_type):
        from app.schemas.data_source_registry import get_entry

        by_auth = get_entry(ds_type).credentials_auth.by_auth
        assert set(by_auth["kerberos_password"].scopes) == {"system", "user"}
        assert by_auth["kerberos"].scopes == ["system"]          # the app's own identity
        assert by_auth["kerberos_delegated"].scopes == ["user"]  # derived, never typed
        assert {"userpass", "token"} <= set(by_auth)             # existing methods stay

    @pytest.mark.parametrize("ds_type", ["trino", "starburst"])
    def test_every_method_builds_a_client_from_its_form(self, ds_type):
        from app.schemas.data_source_registry import get_entry, resolve_client_class

        entry = get_entry(ds_type)
        config = entry.config_schema(host="coordinator.corp.example.com", catalog="lake", protocol="https",
                                     kerberos_service_name=" trino ").model_dump()
        samples = {
            "kerberos_password": {"kerberos_principal": "alice@CORP.EXAMPLE.COM", "kerberos_password": "p"},
            "kerberos": {"kerberos_principal": "svc-bow@CORP.EXAMPLE.COM"},
            "kerberos_delegated": {},
        }
        modes = {}
        for auth, values in samples.items():
            creds = entry.credentials_auth.by_auth[auth].schema(**values).model_dump()
            if auth == "kerberos_delegated":  # what the server derives for a member
                creds.update(kerberos_impersonate="alice@CORP.EXAMPLE.COM", kerberos_expected_sid="0105")
            client = resolve_client_class(ds_type)(**{k: v for k, v in {**config, **creds}.items() if v is not None})
            modes[auth] = client.kerberos_mode
            assert client.kerberos_service_name == "trino"
        assert modes == {"kerberos_password": "password", "kerberos": "service", "kerberos_delegated": "delegated"}

    def test_principal_and_password_are_validated(self):
        from app.schemas.data_sources.configs import TrinoKerberosPasswordCredentials as Typed

        assert Typed(kerberos_principal=" alice@CORP.EXAMPLE.COM ", kerberos_password="p").kerberos_principal \
            == "alice@CORP.EXAMPLE.COM"
        for bad in ("alice", "@CORP", "alice@", "al ice@CORP"):
            with pytest.raises(ValidationError):
                Typed(kerberos_principal=bad, kerberos_password="p")
        with pytest.raises(ValidationError):
            Typed(kerberos_principal="alice@CORP", kerberos_password="")

    def test_keytab_and_delegation_cannot_be_switched_off_in_place(self):
        from app.schemas.data_sources.configs import TrinoKerberosCredentials, TrinoKerberosDelegatedCredentials

        for schema in (TrinoKerberosCredentials, TrinoKerberosDelegatedCredentials):
            assert schema().use_kerberos is True
            with pytest.raises(ValidationError):
                schema(use_kerberos=False)

    def test_principal_parts_in_the_config_are_single_names(self):
        from app.schemas.data_sources.configs import TrinoConfig

        base = {"host": "h", "catalog": "c"}
        assert TrinoConfig(**base).kerberos_service_name is None
        assert TrinoConfig(**base, kerberos_hostname_override=" coordinator.corp ").kerberos_hostname_override \
            == "coordinator.corp"
        for bad in ("HTTP/host", "svc@REALM", "two words"):
            with pytest.raises(ValidationError):
                TrinoConfig(**base, kerberos_service_name=bad)

    @pytest.mark.parametrize("ds_type", ["trino", "starburst"])
    def test_switching_method_drops_the_fields_of_the_one_left_behind(self, ds_type):
        from app.schemas.data_source_registry import credentials_for_auth_method

        saved = {"user": "svc", "password": "old", "access_token": "tok", "use_kerberos": True,
                 "kerberos_principal": "svc-bow@CORP", "kerberos_password": "kp"}

        assert credentials_for_auth_method(ds_type, "userpass", saved) == {"user": "svc", "password": "old"}
        assert credentials_for_auth_method(ds_type, "kerberos", saved) == {
            "use_kerberos": True, "kerberos_principal": "svc-bow@CORP"}
        assert credentials_for_auth_method(ds_type, "kerberos_password", saved) == {
            "kerberos_principal": "svc-bow@CORP", "kerberos_password": "kp"}

    @pytest.mark.parametrize("ds_type", ["trino", "starburst"])
    def test_per_user_defaults_follow_the_admins_method(self, ds_type):
        from app.services.connection_service import default_user_auth_modes

        # Keytab → delegation, with a typed login for members it cannot cover.
        assert default_user_auth_modes(ds_type, {"auth_type": "kerberos"}, {}) == [
            "kerberos_delegated", "kerberos_password"]
        assert default_user_auth_modes(ds_type, {"auth_type": "kerberos_password"}, {}) == ["kerberos_password"]
        # Unchanged for the existing methods: members bring their own login.
        assert default_user_auth_modes(ds_type, {"auth_type": "userpass"}, {}) is None
        assert default_user_auth_modes(ds_type, {}, {}) is None
