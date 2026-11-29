"""A stand-in for python-gssapi backed by a simulated Kerberos realm.

FOR SANDBOXES ONLY. This is not Kerberos: there is no cryptography, and a
"ticket" is a signed JSON blob that only ``tools/agent/fake_starburst_kerberos.py``
accepts. It exists so that everything *above* libkrb5 — the ticket manager, the
Trino/Starburst auth handler, the real ``requests-gssapi`` and ``trino`` drivers,
the engine pool, credential resolution and the UI — can be driven end to end on
a machine with no KDC (see ``docs/feedback-loops/starburst-kerberos.md``).

Put this directory on ``PYTHONPATH`` *instead of* installing the real package.
It implements the calls the app and ``requests-gssapi`` make, with the realm's
rules enforced where a real KDC would enforce them:

* password sign-in (``raw.acquire_cred_with_password``): unknown principal,
  wrong password, expired password, locked account — and a lockout threshold,
  so repeated wrong passwords really do lock the account;
* keytab identities (``Credentials(name=…)`` / the default principal);
* protocol transition (``raw.acquire_cred_impersonate_name``) and constrained
  delegation, refused for a service the account may not delegate to;
* service tickets only for service principals the realm knows;
* ticket lifetimes, so expiry and renewal can be exercised in seconds.

The realm lives in ``$FAKE_KDC_DIR/realm.json`` (re-read on every call, so a
test can rotate a password or lock an account mid-run) and every exchange is
appended to ``$FAKE_KDC_DIR/kdc.jsonl`` — the evidence a real KDC's log gives.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import types

__fake__ = True

_KRB5_BASE = -1765328384
_CODES = {
    "NAME_EXP": 1, "C_PRINCIPAL_UNKNOWN": 6, "S_PRINCIPAL_UNKNOWN": 7, "BADOPTION": 13,
    "CLIENT_REVOKED": 18, "KEY_EXP": 23, "PREAUTH_FAILED": 24, "TKT_EXPIRED": 32,
}
_TEXT = {
    "C_PRINCIPAL_UNKNOWN": "Client not found in Kerberos database",
    "S_PRINCIPAL_UNKNOWN": "Server not found in Kerberos database",
    "BADOPTION": "KDC can't fulfill requested option",
    "CLIENT_REVOKED": "Clients credentials have been revoked",
    "KEY_EXP": "Password has expired",
    "PREAUTH_FAILED": "Preauthentication failed",
    "TKT_EXPIRED": "Ticket expired",
    "KDC_UNREACH": "Cannot contact any KDC for requested realm",
    "NO_CREDS": "No Kerberos credentials available (default cache: none)",
    "KEYTAB_NOKEY": "Client not found in keytab",
    "SPNEGO_NO_MECHS": "SPNEGO cannot find mechanisms to negotiate",
}
_LOCK = threading.Lock()


def _dir() -> str:
    return os.environ.get("FAKE_KDC_DIR", "/tmp/bow-fake-kdc")


def _realm() -> dict:
    with open(os.path.join(_dir(), "realm.json")) as fh:
        return json.load(fh)


def _save(realm: dict) -> None:
    path = os.path.join(_dir(), "realm.json")
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w") as fh:
        json.dump(realm, fh, indent=1)
    os.replace(tmp, path)


def _log(kind: str, **fields) -> None:
    line = json.dumps({"t": round(time.time(), 3), "pid": os.getpid(), "kind": kind, **fields})
    with open(os.path.join(_dir(), "kdc.jsonl"), "a") as fh:
        fh.write(line + "\n")


class _GSSError(Exception):
    def __init__(self, name: str):
        self.name = name
        self.maj_code = 851968  # GSS_S_FAILURE
        offset = _CODES.get(name)
        signed = (_KRB5_BASE + offset) if offset is not None else -1765328228
        self.min_code = signed & 0xFFFFFFFF  # python-gssapi reports it unsigned
        if name == "SPNEGO_NO_MECHS":  # what MIT's SPNEGO mechanism reports
            self.maj_code, self.min_code = 458752, 100001  # GSS_S_NO_CRED
        super().__init__(self.gen_message())

    def gen_message(self) -> str:
        if self.maj_code == 458752:
            major = ("No credentials were supplied, or the credentials were unavailable "
                     "or inaccessible")
            return f"Major (458752): {major}, Minor ({self.min_code}): {_TEXT.get(self.name, self.name)}"
        return f"Major (851968): Unspecified GSS failure.  Minor ({self.min_code}): {_TEXT.get(self.name, self.name)}"


exceptions = types.SimpleNamespace(GSSError=_GSSError)


class OID:
    def __init__(self, dotted: str):
        self.dotted = dotted

    @classmethod
    def from_int_seq(cls, seq):
        return cls(seq if isinstance(seq, str) else ".".join(str(i) for i in seq))


MechType = types.SimpleNamespace(kerberos=OID("1.2.840.113554.1.2.2"))
_KRB5 = MechType.kerberos.dotted
_SPNEGO = "1.3.6.1.5.5.2"
# What a credential covers when the caller names no mechanisms. Credentials
# loaded from a keytab or a cache cover every mechanism (SPNEGO included);
# gss_acquire_cred_with_password covers only MIT's first mechanism, krb5.
_ALL_MECHS = frozenset({_KRB5, _SPNEGO})


def _dotted(mechs, default):
    if not mechs:
        return default
    return frozenset(getattr(m, "dotted", str(m)) for m in mechs)
NameType = types.SimpleNamespace(
    kerberos_principal="kerberos_principal", enterprise_principal="enterprise_principal",
    hostbased_service="hostbased_service", user="user",
)
RequirementFlag = types.SimpleNamespace(delegate_to_peer=1, mutual_authentication=2)


class Name:
    def __init__(self, base=None, name_type=None):
        self.base, self.name_type = str(base), name_type

    def __str__(self) -> str:
        return self.base


def _canonical_user(realm: dict, name: str):
    """(principal, record) for a principal or one of its UPN aliases."""
    wanted = name.casefold()
    for principal, record in (realm.get("users") or {}).items():
        aliases = [principal] + list(record.get("aliases") or [])
        if wanted in (a.casefold() for a in aliases):
            return principal, record
    return None, None


class _RawCred:
    def __init__(self, client: str, expires: float, impersonator: str | None = None,
                 mechs: frozenset = _ALL_MECHS):
        self.client, self.expires, self.impersonator = client, expires, impersonator
        self.mechs = mechs


def _lifetime(realm: dict) -> float:
    return float(realm.get("ticket_lifetime", 3600))


def _keytab_cred(name: str | None) -> _RawCred:
    realm = _realm()
    principal = name or realm.get("default_principal")
    if not principal:
        raise _GSSError("NO_CREDS")
    if principal not in (realm.get("keytab") or {}):
        raise _GSSError("KEYTAB_NOKEY")
    _log("AS_REQ", client=principal, how="keytab", ok=True)
    return _RawCred(principal, time.time() + _lifetime(realm))


class Credentials:
    def __init__(self, base=None, usage=None, name=None, store=None, **_ignored):
        store = store or {}
        if base is not None:
            raw = base
        elif store.get("ccache"):
            path = str(store["ccache"]).split(":", 1)[-1]
            try:
                with open(path) as fh:
                    saved = json.load(fh)
            except (OSError, ValueError):
                raise _GSSError("NO_CREDS") from None
            raw = _RawCred(saved["client"], saved["expires"], saved.get("impersonator"))
        else:
            raw = _keytab_cred(str(name) if name is not None else None)
        self._raw = raw
        self.usage = usage

    @property
    def lifetime(self) -> int:
        return max(0, int(self._raw.expires - time.time()))

    @property
    def name(self) -> Name:
        return Name(self._raw.client, NameType.kerberos_principal)


def _acquire_cred_with_password(name, password, lifetime=None, mechs=None, usage="initiate"):
    with _LOCK:
        realm = _realm()
        if realm.get("unreachable"):
            _log("AS_REQ", client=str(name), how="password", ok=False, error="KDC_UNREACH")
            raise _GSSError("KDC_UNREACH")
        principal, record = _canonical_user(realm, str(name))
        if record is None:
            _log("AS_REQ", client=str(name), how="password", ok=False, error="C_PRINCIPAL_UNKNOWN")
            raise _GSSError("C_PRINCIPAL_UNKNOWN")
        error = None
        if record.get("locked"):
            error = "CLIENT_REVOKED"
        elif (password.decode("utf-8") if isinstance(password, bytes) else password) != record.get("password"):
            error = "PREAUTH_FAILED"
            record["bad_password_count"] = int(record.get("bad_password_count", 0)) + 1
            threshold = int(realm.get("lockout_threshold", 0))
            if threshold and record["bad_password_count"] >= threshold:
                record["locked"] = True
            _save(realm)
        elif record.get("password_expired"):
            error = "KEY_EXP"
        _log("AS_REQ", client=principal, how="password", ok=error is None, error=error)
        if error:
            raise _GSSError(error)
        if record.get("bad_password_count"):
            record["bad_password_count"] = 0
            _save(realm)
        life = _lifetime(realm)
        covered = _dotted(mechs, frozenset({_KRB5}))
        return types.SimpleNamespace(creds=_RawCred(principal, time.time() + life, mechs=covered),
                                     mechs=covered, lifetime=int(life))


def _acquire_cred_impersonate_name(impersonator, name, lifetime=None, mechs=None, usage="initiate"):
    realm = _realm()
    service = impersonator._raw.client
    rights = (realm.get("keytab") or {}).get(service) or {}
    principal, record = _canonical_user(realm, str(name))
    error = None
    if record is None:
        error = "C_PRINCIPAL_UNKNOWN"
    elif not rights.get("protocol_transition") or record.get("not_delegable"):
        error = "BADOPTION"
    _log("S4U2SELF", client=principal or str(name), impersonator=service, ok=error is None, error=error)
    if error:
        raise _GSSError(error)
    life = _lifetime(realm)
    return types.SimpleNamespace(creds=_RawCred(principal, time.time() + life, impersonator=service),
                                 mechs=None, lifetime=int(life))


def _store_cred_into(store, creds, usage=None, mech=None, overwrite=False, set_default=False):
    raw = creds._raw if isinstance(creds, Credentials) else creds
    path = str(store["ccache"]).split(":", 1)[-1]
    with open(path, "w") as fh:
        json.dump({"client": raw.client, "expires": raw.expires, "impersonator": raw.impersonator}, fh)


class _ChannelBindings:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


raw = types.SimpleNamespace(
    acquire_cred_with_password=_acquire_cred_with_password,
    acquire_cred_impersonate_name=_acquire_cred_impersonate_name,
    store_cred_into=_store_cred_into,
    ChannelBindings=_ChannelBindings,
)


def sign(realm: dict, payload: dict) -> str:
    body = json.dumps(payload, sort_keys=True).encode()
    return hmac.new(str(realm["secret"]).encode(), body, hashlib.sha256).hexdigest()


class SecurityContext:
    def __init__(self, name=None, creds=None, usage="initiate", flags=None, mech=None,
                 channel_bindings=None, **_ignored):
        self.name, self.creds, self.mech = name, creds, mech
        self.complete = False

    def step(self, token=None) -> bytes:
        realm = _realm()
        raw_cred = (self.creds if self.creds is not None else Credentials(usage="initiate"))._raw
        service, _, host = str(self.name).partition("@")
        spn = f"{service}/{host}"
        error = None
        if getattr(self.mech, "dotted", None) == _SPNEGO and _SPNEGO not in raw_cred.mechs:
            # MIT's SPNEGO finds nothing to negotiate with a credential that
            # was acquired for krb5 alone; no ticket is requested.
            raise _GSSError("SPNEGO_NO_MECHS")
        if raw_cred.expires <= time.time():
            error = "TKT_EXPIRED"
        elif spn.casefold() not in (s.casefold() for s in realm.get("services") or []):
            error = "S_PRINCIPAL_UNKNOWN"
        elif raw_cred.impersonator:
            allowed = ((realm.get("keytab") or {}).get(raw_cred.impersonator) or {}).get("delegate_to") or []
            if spn.casefold() not in (s.casefold() for s in allowed):
                error = "BADOPTION"
        kind = "S4U2PROXY" if raw_cred.impersonator else "TGS_REQ"
        if error:
            _log(kind, client=raw_cred.client, service=spn, ok=False, error=error)
            raise _GSSError(error)
        payload = {
            "client": raw_cred.client, "service": spn, "impersonator": raw_cred.impersonator,
            "expires": raw_cred.expires, "mech": getattr(self.mech, "dotted", None),
            "nonce": base64.b64encode(os.urandom(6)).decode(),
        }
        payload["sig"] = sign(realm, payload)
        self.complete = True
        return json.dumps(payload).encode()
