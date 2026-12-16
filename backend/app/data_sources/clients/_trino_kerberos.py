"""Kerberos (SPNEGO) authentication for the Trino / Starburst driver.

The driver ships ``trino.auth.GSSAPIAuthentication``, which builds its
credential once from the process default cache. That is not enough here:

* the identity differs per connection and per person (a typed principal and
  password, the app's keytab identity, or a user the service account acts for),
  so the credential is passed in explicitly and the process Kerberos
  environment is never touched;
* a pooled engine outlives a ticket, so the credential is looked up again
  before it expires instead of being fixed at construction;
* Trino keeps no authenticated session — every HTTP request (the statement,
  each poll of its results, a cancel) carries its own token — so each request
  is signed on its own, with no state shared between threads.

The wire behaviour is the upstream one: ``requests-gssapi`` with the SPNEGO
mechanism, sent with the request rather than after a 401, no mutual
authentication (the coordinator returns no token; TLS identifies it).
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from requests.auth import AuthBase
from trino.auth import Authentication

# Look the credential up again when it has less than this left, and at least
# this often: the ticket manager may have replaced it (a renewed delegation,
# a refreshed keytab ticket) well before the old one runs out.
_RENEW_BELOW_SECONDS = 120.0
_RECHECK_SECONDS = 900.0


class KerberosHandshakeError(RuntimeError):
    """No Kerberos token could be produced for the coordinator."""


def _load_spnego():
    try:
        import requests_gssapi  # noqa: PLC0415
        return requests_gssapi
    except ImportError as e:
        from app.data_sources.kerberos import KerberosConfigurationError

        raise KerberosConfigurationError(
            "Kerberos support requires the 'gssapi' and 'requests-gssapi' Python packages "
            "and MIT krb5 libraries (krb5-user, libgssapi-krb5-2). Install the kerberos "
            "extra and mount a krb5.conf."
        ) from e


class TrinoKerberosAuthentication(Authentication):
    """One identity's SPNEGO sign-in to one coordinator.

    ``identity`` names the identity without holding a secret. It is this
    object's ``repr`` and equality, which is what the engine pool keys on:
    two clients for the same identity share a pool, two identities never do.
    """

    def __init__(
        self,
        credentials: Callable[[], Any],
        *,
        identity: str,
        service_name: str = "HTTP",
        hostname_override: str | None = None,
    ):
        self._credentials = credentials
        self.identity = identity
        self.service_name = (service_name or "HTTP").strip() or "HTTP"
        self.hostname_override = (hostname_override or "").strip() or None
        self._lock = threading.Lock()
        self._creds: Any = None
        self._renew_at = 0.0

    # ── identity (pool key) ────────────────────────────────────────────────

    def __repr__(self) -> str:
        return f"TrinoKerberosAuthentication({self.identity})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, TrinoKerberosAuthentication) and other.identity == self.identity

    def __hash__(self) -> int:
        return hash(self.identity)

    # ── credential ─────────────────────────────────────────────────────────

    def credentials(self) -> Any:
        """The current credential, looked up again when close to expiry."""
        with self._lock:
            now = time.monotonic()
            if self._creds is None or now >= self._renew_at:
                creds = self._credentials()
                lifetime = getattr(creds, "lifetime", None)
                if isinstance(lifetime, (int, float)) and lifetime > 0:
                    wait = min(float(lifetime) - _RENEW_BELOW_SECONDS, _RECHECK_SECONDS)
                else:
                    wait = 0.0  # unknown or spent: ask again on the next request
                self._creds, self._renew_at = creds, now + max(wait, 0.0)
            return self._creds

    def forget(self) -> None:
        """Drop the held credential so the next request looks it up afresh."""
        with self._lock:
            self._creds, self._renew_at = None, 0.0

    def principal(self) -> str | None:
        """The client principal the current credential belongs to."""
        name = getattr(self.credentials(), "name", None)
        return str(name) if name is not None else None

    # ── target ─────────────────────────────────────────────────────────────

    def target_for(self, host: str) -> str:
        """The coordinator's service principal, GSS host-based form."""
        return f"{self.service_name}@{self.hostname_override or host}"

    def token_header(self, host: str) -> str:
        """``Negotiate <token>`` for ``host``; raises with the Kerberos reason."""
        spnego = _load_spnego()
        target = self.target_for(host)
        try:
            return spnego.HTTPSPNEGOAuth(
                mutual_authentication=spnego.DISABLED,
                opportunistic_auth=True,
                target_name=target,
                creds=self.credentials(),
            ).generate_request_header(None, host, is_preemptive=True)
        except spnego.exceptions.SPNEGOExchangeError as e:
            # A stale or unusable credential must not be reused for the retry.
            self.forget()
            service, _, fqdn = target.partition("@")
            raise KerberosHandshakeError(
                f"Kerberos could not get a ticket for the coordinator ({service}/{fqdn}): {e}. "
                "The host must be the name the coordinator's service principal is registered "
                "for (set the Kerberos hostname override when connecting through an alias or "
                "a load balancer), and the service name must match the coordinator's."
            ) from e

    # ── driver hooks ───────────────────────────────────────────────────────

    def set_http_session(self, http_session):
        http_session.auth = _SpnegoPerRequest(self)
        return http_session

    def get_exceptions(self) -> tuple[Any, ...]:
        # Nothing here is worth the driver's blind retry: a refused password
        # must not be sent again, and a missing ticket will not appear.
        return ()


class _SpnegoPerRequest(AuthBase):
    """Signs each request with a fresh token for the session's identity."""

    def __init__(self, owner: TrinoKerberosAuthentication):
        self._owner = owner

    def __call__(self, request):
        host = urlsplit(request.url).hostname or ""
        request.headers["Authorization"] = self._owner.token_header(host)
        request.register_hook("response", self._on_response)
        return request

    def _on_response(self, response, **_kwargs):
        if response.status_code == 401:
            # The coordinator refused the token: do not keep presenting the
            # same credential from this pooled session.
            self._owner.forget()
        return response
