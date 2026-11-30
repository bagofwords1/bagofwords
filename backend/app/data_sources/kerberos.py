"""Kerberos credential management for data source clients.

Two auth shapes are supported:

* **Service identity** — the app authenticates as itself. Either the process
  default credential cache is used untouched (populated by ``kinit`` or, better,
  ``KRB5_CLIENT_KTNAME`` pointing at the service keytab so GSSAPI initiates
  from the keytab with no renewal cron), or a specific principal is resolved
  from the client keytab into a dedicated cache.

* **Delegated identity (KCD / protocol transition)** — the app impersonates an
  end user via S4U2Self ("get a ticket *for user X* to myself"; needs only the
  UPN, no password) and the resulting proxy credential performs S4U2Proxy when
  the SQL driver initiates a context to ``MSSQLSvc/...``. Requires the service
  account to be trusted for constrained delegation with protocol transition in
  Active Directory (``msDS-AllowedToDelegateTo`` + "Use any authentication
  protocol", or resource-based delegation on the SQL service account).

The MS ODBC driver on Linux consumes whatever credential cache ``KRB5CCNAME``
points at when the connection is opened, and there is no per-connection ODBC
keyword to select a cache. ``KRB5CCNAME`` is process-global, so activation is
serialized under a lock held only for the duration of the driver connect —
established connections keep their authenticated session afterwards.

python-gssapi is imported lazily: Phase-A service auth via the default cache
needs no Python Kerberos bindings at all (the ODBC driver talks to libgssapi
directly), so the app must keep working without the ``gssapi`` package.

HTTP clients (Trino / Starburst) take a third shape and a different handoff:

* **Typed principal + password** — the ticket is acquired from a password a
  person (or the admin, for a shared connection) saved. It lives in an
  in-memory credential owned by this process, never in a file cache.

An HTTP client authenticates on every request, not once at connect, so it
cannot borrow ``KRB5CCNAME`` for the length of a handshake. It asks for a
credential object instead (``initiator_credentials``) and hands that to its
session explicitly; the process environment is never touched.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import os
import secrets
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Serializes KRB5CCNAME mutation across the whole process. Concurrent connects
# as different users queue on this lock; once the driver has opened the
# connection the env var no longer matters, so the hold time is one TCP+GSS
# handshake.
_ENV_LOCK = threading.RLock()

# Refresh a cached credential when less than this many seconds of its ticket
# lifetime remain, so a connection never starts with an about-to-expire ticket.
_REFRESH_MARGIN_SECONDS = 120
# Fallback lifetime when GSSAPI doesn't report one (0 / None): re-acquire
# every 10 minutes rather than trusting an unknown expiry.
_DEFAULT_LIFETIME_SECONDS = 600

CCACHE_DIR_ENV = "BOW_KRB5_CCACHE_DIR"
CLIENT_KEYTAB_ENV = "KRB5_CLIENT_KTNAME"
# The mechanism HTTP Negotiate (requests-gssapi, Trino/Starburst) speaks.
SPNEGO_OID = "1.3.6.1.5.5.2"


class KerberosConfigurationError(RuntimeError):
    """Kerberos support is not available or not configured on this deployment."""


class KerberosDelegationError(RuntimeError):
    """Obtaining a (delegated) Kerberos credential failed."""


class KerberosCredentialRejected(RuntimeError):
    """The KDC refused a typed principal / password.

    Raised again, without contacting the KDC, for as long as the refusal is
    remembered: every further attempt with a wrong password counts toward the
    directory's lockout threshold, and a scheduled report retrying a rotated
    password would lock the person's account.
    """


# krb5 minor status codes (krb5 error table, base -1765328384) that mean the
# principal or its password was refused, and how long each refusal is
# remembered. python-gssapi reports them as signed or unsigned 32-bit values.
_KRB5_ERR_BASE = -1765328384
_PASSWORD_REFUSALS = {
    # code offset: (seconds remembered, reason shown to the person)
    24: (3600, "the password is incorrect"),                   # KDC_ERR_PREAUTH_FAILED
    31: (3600, "the password is incorrect"),                   # KRB_AP_ERR_BAD_INTEGRITY
    23: (3600, "the password has expired"),                    # KDC_ERR_KEY_EXP
    18: (300, "the account is locked or disabled"),            # KDC_ERR_CLIENT_REVOKED
    1: (300, "the account has expired"),                       # KDC_ERR_NAME_EXP
    6: (60, "the principal is not known to the realm"),        # KDC_ERR_C_PRINCIPAL_UNKNOWN
}


def _password_refusal(error: BaseException) -> tuple[int, str] | None:
    """(seconds to remember, reason) when ``error`` is the KDC refusing the
    principal or password, else None (unreachable KDC, clock skew, config)."""
    code = getattr(error, "min_code", None)
    if isinstance(code, int):
        signed = code - (1 << 32) if code >= (1 << 31) else code
        found = _PASSWORD_REFUSALS.get(signed - _KRB5_ERR_BASE)
        if found:
            return found
    text = str(error).lower()
    if "password incorrect" in text or "preauthentication failed" in text:
        return _PASSWORD_REFUSALS[24]
    if "credentials have been revoked" in text:
        return _PASSWORD_REFUSALS[18]
    return None


def _import_gssapi():
    try:
        import gssapi  # noqa: PLC0415
        return gssapi
    except ImportError as e:
        raise KerberosConfigurationError(
            "Kerberos support requires the 'gssapi' Python package and MIT krb5 "
            "libraries (krb5-user, libgssapi-krb5-2). Install them and mount a "
            "krb5.conf plus the service keytab."
        ) from e


@dataclass
class _CachedCredential:
    ccache_path: str
    expires_at: float


class KerberosTicketManager:
    """Acquires and caches Kerberos credentials as file-based credential caches.

    One ccache file per principal, refreshed when close to expiry. Thread-safe.
    """

    def __init__(self, ccache_dir: str | None = None, client_keytab: str | None = None):
        self._ccache_dir = ccache_dir or os.environ.get(CCACHE_DIR_ENV) or "/tmp/bow_krb5"
        self._client_keytab = client_keytab or os.environ.get(CLIENT_KEYTAB_ENV)
        self._cache_namespace = f"{os.getpid()}-{secrets.token_hex(6)}"
        self._lock = threading.Lock()
        self._cache: dict[str, _CachedCredential] = {}
        # Typed-password credentials: in memory only, keyed by a digest of
        # (principal, password) salted per process, so a changed password is a
        # different entry and the old one is simply never asked for again.
        self._password_salt = secrets.token_bytes(16)
        self._password_creds: dict[str, tuple[object, float]] = {}
        self._password_rejected: dict[str, tuple[float, str]] = {}
        self._password_locks: dict[str, threading.Lock] = {}

    # ── public API ──────────────────────────────────────────────────────────

    def service_ccache(self, principal: str | None = None) -> str | None:
        """Credential cache for the app's own identity.

        With no explicit principal the process default cache is used — returns
        None, meaning "leave KRB5CCNAME alone".
        """
        if not principal:
            return None
        return self._get_or_acquire(f"svc:{principal}", lambda: self._acquire_service(principal))

    def delegated_ccache(self, user_principal: str) -> str:
        """Credential cache holding an S4U2Self proxy credential for the user.

        The credential is acquired with the service account's keytab identity
        impersonating ``user_principal`` (UPN — no password involved). When the
        SQL driver later initiates a security context from this cache toward the
        SQL Server SPN, MIT krb5 transparently performs S4U2Proxy.
        """
        principal = (user_principal or "").strip()
        if not principal or "@" not in principal:
            raise KerberosDelegationError(
                f"Cannot impersonate '{user_principal}': a full user principal name "
                "(user@REALM) is required for Kerberos delegation."
            )
        return self._get_or_acquire(f"user:{principal}", lambda: self._acquire_delegated(principal))

    @contextmanager
    def activate(self, ccache_path: str | None):
        """Point KRB5CCNAME at ``ccache_path`` for the duration of the block.

        Process-global and therefore serialized: hold only around the driver
        connect call, never around query execution. A ``None`` path leaves the
        default cache selected but still takes the lock, preventing it from
        observing a concurrently activated delegated cache.
        """
        with _ENV_LOCK:
            if not ccache_path:
                yield
                return
            previous = os.environ.get("KRB5CCNAME")
            os.environ["KRB5CCNAME"] = f"FILE:{ccache_path}"
            try:
                yield
            finally:
                if previous is None:
                    os.environ.pop("KRB5CCNAME", None)
                else:
                    os.environ["KRB5CCNAME"] = previous

    def invalidate(self, user_principal: str | None = None) -> None:
        """Drop cached credentials (all, or one user's) so the next use re-acquires."""
        with self._lock:
            if user_principal is None:
                self._cache.clear()
                self._password_creds.clear()
                self._password_rejected.clear()
            else:
                self._cache.pop(f"user:{user_principal.strip()}", None)

    def password_key(self, principal: str, password: str) -> str:
        """Stable, non-reversible name for one (principal, password) pair in
        this process: the cache key here, and what a client puts in its pool
        key so a changed password never reuses a session opened with the old
        one. Salted per process, so it says nothing outside it."""
        digest = hashlib.sha256(
            self._password_salt + (principal or "").strip().encode("utf-8") + b"\0" + (password or "").encode("utf-8")
        ).digest()
        return base64.urlsafe_b64encode(digest[:12]).decode("ascii").rstrip("=")

    def password_credentials(self, principal: str, password: str):
        """Initiate-usage credentials for ``principal``, acquired with its password.

        Held in memory and reused until close to expiry. A refusal by the KDC
        is remembered (see ``KerberosCredentialRejected``), so one wrong or
        rotated password costs the account one failed logon, not one per query.
        """
        principal = (principal or "").strip()
        if not principal or "@" not in principal:
            raise KerberosConfigurationError(
                "A full Kerberos principal (user@REALM) is required to sign in with a password."
            )
        if not password:
            raise KerberosConfigurationError("A password is required to sign in to Kerberos as a typed principal.")
        key = self.password_key(principal, password)
        with self._lock:
            flight = self._password_locks.setdefault(key, threading.Lock())
        # One acquisition per pair at a time: concurrent queries by the same
        # person must not each send their own (possibly wrong) logon.
        with flight:
            now = time.monotonic()
            with self._lock:
                rejected = self._password_rejected.get(key)
                if rejected is not None:
                    if rejected[0] > now:
                        raise KerberosCredentialRejected(rejected[1])
                    self._password_rejected.pop(key, None)
                cached = self._password_creds.get(key)
                if cached is not None and cached[1] - now > _REFRESH_MARGIN_SECONDS:
                    return cached[0]
            creds, lifetime = self._acquire_with_password(principal, password, key)
            lifetime = lifetime or _DEFAULT_LIFETIME_SECONDS
            with self._lock:
                self._password_creds[key] = (creds, time.monotonic() + lifetime)
                # Entries for a principal's earlier passwords are dead weight.
                if len(self._password_creds) > 4096:
                    cutoff = time.monotonic()
                    for stale in [k for k, v in self._password_creds.items() if v[1] <= cutoff]:
                        self._password_creds.pop(stale, None)
            return creds

    def initiator_credentials(self, *, principal: str | None = None,
                              impersonate: str | None = None, password: str | None = None):
        """A credential object for a client that authenticates per request.

        * ``password`` — ``principal`` signs in with it (in-memory credential).
        * ``impersonate`` — the service account acts for that user (S4U); the
          credential is read from the same cache the SQL Server path uses.
        * neither — the app's own identity: ``principal`` from the client
          keytab, or the process default when it is blank.

        The credential is handed to the caller's session explicitly; nothing
        here selects a cache through the process environment.
        """
        if password:
            return self.password_credentials(principal or "", password)
        gssapi = _import_gssapi()
        ccache = self.delegated_ccache(impersonate) if impersonate else self.service_ccache(principal)
        if ccache is None:
            return self._service_credentials(gssapi)
        store = {"ccache": f"FILE:{ccache}"}
        if self._client_keytab:
            # Lets krb5 renew the service ticket-granting ticket the delegated
            # credential depends on, as KRB5_CLIENT_KTNAME does for ODBC.
            store["client_keytab"] = self._client_keytab
        try:
            return gssapi.Credentials(usage="initiate", store=store)
        except Exception as e:
            raise KerberosDelegationError(f"Failed to load the Kerberos credential cache: {e}") from e

    # ── internals ───────────────────────────────────────────────────────────

    def _get_or_acquire(self, key: str, acquire) -> str:
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(key)
            if cached and cached.expires_at - now > _REFRESH_MARGIN_SECONDS:
                return cached.ccache_path
            ccache_path, lifetime = acquire()
            lifetime = lifetime or _DEFAULT_LIFETIME_SECONDS
            self._cache[key] = _CachedCredential(ccache_path=ccache_path, expires_at=now + lifetime)
            return ccache_path

    def _ccache_path_for(self, key: str) -> str:
        # os.makedirs applies `mode` to the leaf directory only — intermediate
        # ones land at 0o777 & ~umask (typically 0755). The worker dir below is
        # the leaf, so the root has to be created in its own call or the cache
        # root becomes world-traversable. Only creation is constrained: an
        # operator-supplied BOW_KRB5_CCACHE_DIR is left as configured (mounted
        # ccache dirs are group-accessible under OpenShift's arbitrary UIDs).
        os.makedirs(self._ccache_dir, mode=0o700, exist_ok=True)
        worker_dir = os.path.join(self._ccache_dir, f"worker-{self._cache_namespace}")
        os.makedirs(worker_dir, mode=0o700, exist_ok=True)
        with suppress(OSError):
            os.chmod(worker_dir, 0o700)
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        token = base64.urlsafe_b64encode(digest[:12]).decode("ascii").rstrip("=")
        return os.path.join(worker_dir, f"krb5cc_{token}")

    def _service_credentials(self, gssapi, principal: str | None = None):
        """Initiate-usage credentials for the app's service identity (keytab)."""
        store = {}
        if self._client_keytab:
            store["client_keytab"] = self._client_keytab
        name = None
        if principal:
            name = gssapi.Name(principal, gssapi.NameType.kerberos_principal)
        try:
            # Credential acquisition may consult the process-default cache.
            # Serialize it with all temporary KRB5CCNAME activations.
            with _ENV_LOCK:
                if store:
                    return gssapi.Credentials(usage="initiate", name=name, store=store)
                return gssapi.Credentials(usage="initiate", name=name)
        except Exception as e:
            raise KerberosDelegationError(
                f"Failed to acquire service credentials"
                f"{f' for {principal}' if principal else ''}: {e}. "
                f"Check the keytab ({self._client_keytab or 'default ccache'}) and krb5.conf."
            ) from e

    def _acquire_with_password(self, principal: str, password: str, key: str):
        gssapi = _import_gssapi()
        acquire = getattr(gssapi.raw, "acquire_cred_with_password", None)
        if acquire is None:
            raise KerberosConfigurationError(
                "This build of python-gssapi cannot sign in with a password "
                "(gss_acquire_cred_with_password is missing from the krb5 library)."
            )
        try:
            name = gssapi.Name(principal, gssapi.NameType.kerberos_principal)
            # Name the mechanisms. With none, MIT krb5 acquires for its first
            # mechanism only (krb5), and an HTTP client negotiating SPNEGO with
            # that credential fails with "SPNEGO cannot find mechanisms to
            # negotiate" even though the password was accepted.
            result = acquire(
                name,
                password.encode("utf-8"),
                mechs=[gssapi.OID.from_int_seq(SPNEGO_OID), gssapi.MechType.kerberos],
                usage="initiate",
            )
        except Exception as e:
            refusal = _password_refusal(e)
            if refusal is not None:
                seconds, reason = refusal
                message = (
                    f"Kerberos refused the sign-in for {principal}: {reason}. "
                    "Enter the current password in this connection's credentials. "
                    "No further sign-in is attempted with the saved password for a while, "
                    "so the account is not locked out."
                )
                with self._lock:
                    self._password_rejected[key] = (time.monotonic() + seconds, message)
                    self._password_creds.pop(key, None)
                # The KDC's own text can echo the principal but never the password.
                logger.warning("Kerberos password sign-in refused for %s: %s", principal, reason)
                raise KerberosCredentialRejected(message) from e
            raise KerberosDelegationError(
                f"Could not get a Kerberos ticket for {principal}: {e}. "
                "Check krb5.conf (realm, KDC), that the KDC is reachable from this server, "
                "and that the clocks agree."
            ) from e
        creds = gssapi.Credentials(base=result.creds)
        return creds, getattr(result, "lifetime", None)

    def _acquire_service(self, principal: str) -> tuple[str, int | None]:
        gssapi = _import_gssapi()
        creds = self._service_credentials(gssapi, principal)
        return self._store_into_ccache(gssapi, creds, f"svc:{principal}")

    def _acquire_delegated(self, user_principal: str) -> tuple[str, int | None]:
        gssapi = _import_gssapi()
        impersonator = self._service_credentials(gssapi)
        # Enterprise names let AD resolve UPN suffixes that differ from the
        # realm name; fall back to plain principal parsing on older bindings.
        name_type = getattr(gssapi.NameType, "enterprise_principal", None) \
            or gssapi.NameType.kerberos_principal
        user_name = gssapi.Name(user_principal, name_type)
        try:
            result = gssapi.raw.acquire_cred_impersonate_name(
                impersonator, user_name, usage="initiate"
            )
        except Exception as e:
            raise KerberosDelegationError(
                f"S4U2Self impersonation of '{user_principal}' failed: {e}. "
                "Verify the service account is trusted for constrained delegation "
                "with protocol transition ('Use any authentication protocol') and "
                "that the user is not marked sensitive/Protected Users."
            ) from e
        lifetime = getattr(result, "lifetime", None)
        path, _ = self._store_into_ccache(gssapi, result.creds, f"user:{user_principal}")
        return path, lifetime

    def _store_into_ccache(self, gssapi, creds, key: str) -> tuple[str, int | None]:
        path = self._ccache_path_for(key)
        try:
            gssapi.raw.store_cred_into(
                {"ccache": f"FILE:{path}"},
                creds,
                usage="initiate",
                overwrite=True,
                set_default=False,
            )
        except Exception as e:
            raise KerberosDelegationError(f"Failed to store Kerberos credential cache: {e}") from e
        with suppress(OSError):
            os.chmod(path, 0o600)
        lifetime = getattr(creds, "lifetime", None)
        return path, lifetime


_manager: KerberosTicketManager | None = None
_manager_lock = threading.Lock()


def get_ticket_manager() -> KerberosTicketManager:
    """Process-wide ticket manager singleton."""
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                _manager = KerberosTicketManager()
    return _manager
