"""Trino / Starburst (Galaxy and Enterprise) client.

One client serves three registry entries — ``trino``, ``starburst`` and the
legacy ``presto`` — because Starburst Galaxy and Starburst Enterprise *are*
Trino: same wire protocol, same ``trino`` driver, same SQL. What differs
between deployments is only the connection shape, and every one of those
differences is a constructor argument here:

* **TLS.** The driver infers HTTPS from port 443 and nothing else, so an
  Enterprise coordinator on 8443 (its default TLS port) silently got plain
  HTTP — with basic-auth credentials in the clear — until ``http_scheme`` was
  passed explicitly. Since driver 0.339 that is a hard ``TrinoAuthError``.
* **Certificate trust.** On-prem Enterprise behind a private CA needs a CA
  bundle (``ca_certificate``) or, for a lab, verification off.
* **Role.** Galaxy and Enterprise built-in access control pick what a login
  can see by *role*; a service account whose default role is restricted sees
  no tables unless the session role is set (``roles={"system": role}``).
* **Token auth.** Galaxy and Enterprise issue JWTs / personal tokens for
  programmatic access; the driver takes them as ``access_token``.
* **Federation.** A Starburst cluster fronts many catalogs; discovery can
  index more than one (``additional_catalogs``) and the agent joins across
  them with three-part names.
* **Kerberos.** Enterprise coordinators in a Windows domain authenticate with
  SPNEGO. Three ways to hold the ticket, one way to present it (see
  ``_trino_kerberos.py``): a typed principal and password (shared or per
  person), the app's own keytab identity, or — as for SQL Server — the service
  account acting for the signed-in user through constrained delegation.
"""

from app.data_sources.clients.progress import (
    discovery_progress,
    discovery_items,
    discovery_heartbeat,
    discovery_phase,
    IndexingCancelled,
    NOT_FOUND_REASON,
)
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.schema_discovery import AdaptiveGate
import pandas as pd
import requests
import sqlalchemy

from app.data_sources.engine_pool import get_engine
from app.data_sources.query_cancellation import track
from sqlalchemy import text
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from typing import Any, Dict, Generator, List, Optional
from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter
from functools import cached_property
from urllib.parse import quote_plus
from app.data_sources.clients._sa_url import build_url, render
from app.data_sources.clients._trino_result_cache import RESULT_CACHE, identity_scope, is_cacheable
import hashlib
import logging
import os
import re
import tempfile
import threading
import time

logger = logging.getLogger(__name__)

# Sent as X-Trino-Source so Starburst's query history / audit attributes our
# traffic to us (the driver default, "trino-sqlalchemy", hides it among every
# other SQLAlchemy app).
QUERY_SOURCE = "bagofwords"

# BOW-side result cache lifetime (Starburst connections; see _trino_result_cache).
DEFAULT_CACHE_TTL_MINUTES = 15
MIN_CACHE_TTL_MINUTES = 1
MAX_CACHE_TTL_MINUTES = 1440

# Trino's per-catalog metadata schema; never a user table.
_SYSTEM_SCHEMAS = ("information_schema",)


def _split_list(value) -> List[str]:
    """Comma-separated config value -> ordered, de-duplicated list."""
    if not isinstance(value, str) or not value.strip():
        return []
    out: List[str] = []
    seen = set()
    for part in value.split(","):
        p = part.strip()
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return out


class _TrustPinnedSession(requests.Session):
    """An HTTP session whose TLS trust is the connection's own setting.

    ``requests`` lets ``REQUESTS_CA_BUNDLE`` / ``CURL_CA_BUNDLE`` override a
    session's ``verify``: on a deployment that sets either (a corporate proxy
    CA, typically) a CA pasted on the connection was never consulted and
    "Verify SSL" off still verified — against the wrong bundle. An explicit
    choice on the connection is passed per request instead, where the
    environment is not consulted.

    One per client: the driver sets the sign-in on the session it is given, so
    a session must never be shared between identities. (The engine pool keys
    on the identity, and on this object only by its trust setting.)
    """

    def __init__(self, verify):
        super().__init__()
        self.verify = verify

    def merge_environment_settings(self, url, proxies, stream, verify, cert):
        if verify is None:
            verify = self.verify
        return super().merge_environment_settings(url, proxies, stream, verify, cert)

    def __repr__(self) -> str:
        return f"TrinoSession(verify={self.verify!r})"


def _principal_forms(principal: str) -> set:
    """The session users a coordinator can derive from a Kerberos principal:
    the full name, the name without its realm, and the first component of a
    service-style name (svc/host@REALM) — case-insensitively, since user
    mapping may fold case."""
    full = (principal or "").strip().casefold()
    if not full:
        return set()
    short = full.rsplit("@", 1)[0] if "@" in full else full
    return {full, short, short.split("/", 1)[0]}


def _quote_ident(name: str) -> str:
    """Double-quote a Trino identifier (catalog / schema names come from the
    connection form, so they are quoted rather than trusted)."""
    return '"' + str(name).replace('"', '""') + '"'

# Sent as X-Trino-Client-Tags on catalog reads only.
DISCOVERY_CLIENT_TAG = "bow-indexing"


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


#: Schemas read at once. Each is one short statement on the coordinator and a
#: run of metastore calls behind it; raise it for a fast metastore, lower it
#: for one that struggles. 3 by default: at 6, a 30,000-table catalog ran a
#: 5 GiB coordinator out of memory several times in one run. A run that sees
#: the coordinator refuse or drop connections halves it (`AdaptiveGate`).
_DISCOVERY_WORKERS = _env_int("BOW_TRINO_DISCOVERY_WORKERS", 3, 1, 32)
#: How many more times a schema is read after a failure another try can fix.
_DISCOVERY_RETRIES = _env_int("BOW_TRINO_DISCOVERY_RETRIES", 2, 0, 5)
#: `query_max_execution_time` for one catalog statement ("" or "0" for none).
#: Kept under the indexing run's idle limit (15 minutes), so a schema that
#: cannot be listed fails as that schema rather than stalling the run.
_DISCOVERY_QUERY_LIMIT = (os.environ.get("BOW_TRINO_DISCOVERY_QUERY_LIMIT", "10m") or "").strip()
_RETRY_BACKOFF_SECONDS = _env_float("BOW_TRINO_DISCOVERY_BACKOFF_S", 1.0)
#: With nothing read yet, this many schemas refused for sign-in or network
#: reasons end the run: the connection is the problem, not the schemas.
_ABORT_AFTER_FAILURES = 3
_WAIT_TICK_SECONDS = 2.0
#: Notes one discovery may add to the run's log (retries, comment failures).
#: Skips and the summary are always written.
_NOTE_LIMIT = 40


def _quote_literal(value: str) -> str:
    """A SQL string literal. Schema and catalog names are data here, compared
    with `=`; `''` is the one escape Trino string literals have."""
    return "'" + str(value).replace("'", "''") + "'"


def _unit_key(catalog: str, schema: str) -> str:
    return f"schema:{catalog}.{schema}"


def _unit_label(catalog: str, schema: str) -> str:
    return f"{catalog}.{schema}"


def _limit_seconds(limit: str) -> Optional[float]:
    """Seconds in a Trino duration such as `10m` or `90s`; None if unreadable."""
    units = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}
    text_ = (limit or "").strip().lower()
    for suffix in ("ms", "s", "m", "h", "d"):
        if text_.endswith(suffix):
            try:
                return float(text_[: -len(suffix)]) * units[suffix]
            except ValueError:
                return None
    return None


def _is_missing_comment_column(exc: BaseException) -> bool:
    text_ = str(exc).casefold()
    return "comment" in text_ and (
        "cannot be resolved" in text_ or "column_not_found" in text_ or "does not exist" in text_
    )


def _classify(exc: BaseException) -> tuple:
    """`(kind, retry)` for a failed catalog read.

    kind: auth / connection / user / time_limit / source / other.
    retry: full (every allowed attempt), once, or no.
    """
    try:
        from trino import exceptions as trino_exc
    except Exception:  # pragma: no cover - the driver is a hard dependency
        trino_exc = None
    try:
        from app.data_sources import kerberos as bow_kerberos
    except Exception:  # pragma: no cover
        bow_kerberos = None
    from app.data_sources.clients._trino_kerberos import KerberosHandshakeError

    # A password the KDC refused, or Kerberos that is not set up: asking again
    # only costs the account another failed logon.
    if bow_kerberos is not None and isinstance(exc, (
        getattr(bow_kerberos, "KerberosCredentialRejected", ()),
        getattr(bow_kerberos, "KerberosConfigurationError", ()),
    )):
        return "auth", "no"
    if isinstance(exc, KerberosHandshakeError) or (
        bow_kerberos is not None and isinstance(exc, getattr(bow_kerberos, "KerberosDelegationError", ()))
    ):
        return "auth", "full"
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return "connection", "full"
    if trino_exc is not None:
        if isinstance(exc, trino_exc.TrinoAuthError):
            return "auth", "full"
        if isinstance(exc, trino_exc.TrinoQueryError):
            name = (getattr(exc, "error_name", None) or "").upper()
            if name in ("EXCEEDED_TIME_LIMIT", "EXCEEDED_CPU_LIMIT", "ABANDONED_QUERY"):
                return "time_limit", "once"
            if isinstance(exc, trino_exc.TrinoUserError):
                # The statement itself is refused (no access, no such schema).
                return "user", "no"
            return "source", "full"
        if isinstance(exc, trino_exc.HttpError):
            # Any status the protocol does not retry ends the statement.
            text_ = str(exc)
            if "error 401" in text_ or "error 403" in text_:
                return "auth", "full"
            return "connection", "full"
        if isinstance(exc, trino_exc.TrinoConnectionError):
            return "connection", "full"
    return "other", "full"


_HTTP_STATUS_NOTES = {
    401: "the coordinator refused the sign-in on this request",
    403: "the coordinator denied access on this request",
    407: "a proxy in front of the coordinator asked for its own sign-in",
}


def _explain_http(exc: BaseException, reason: str) -> str:
    """The driver reports a refused poll as a bare `error 401`. Say what
    answered and what it means: this line is all an admin sees of it."""
    try:
        from trino import exceptions as trino_exc
    except Exception:  # pragma: no cover
        return reason
    if not isinstance(exc, trino_exc.HttpError):
        return reason
    match = re.search(r"error (\d{3})", str(exc))
    if not match:
        return reason
    status = int(match.group(1))
    note = _HTTP_STATUS_NOTES.get(status) or (
        "the coordinator, or a gateway in front of it, failed this request" if status >= 500
        else "the coordinator rejected this request"
    )
    return f"HTTP {status} while reading the result ({note})"


class _Failure:
    """Why one unit of discovery could not be read."""

    __slots__ = ("label", "reason", "kind", "retry", "attempts", "query_id")

    def __init__(self, label, reason, kind, retry, attempts, query_id=None):
        self.label, self.reason, self.kind = label, reason, kind
        self.retry, self.attempts, self.query_id = retry, attempts, query_id

    def entry(self) -> dict:
        entry = {"name": self.label, "reason": self.reason, "attempts": self.attempts}
        if self.query_id:
            entry["query_id"] = self.query_id
        return entry


class _UnitFailed(Exception):
    def __init__(self, failure: _Failure):
        super().__init__(f"{failure.label}: {failure.reason}")
        self.failure = failure


class _DiscoveryRun:
    """What one `get_tables` call shares between its reader threads: the stop
    flag, the statements in flight (so a stop cancels them on the cluster),
    and the notes it writes to the run's log."""

    def __init__(self, event_sink=None):
        self._event_sink = event_sink
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._cursors: set = set()
        self._in_flight: Dict[tuple, float] = {}
        self._notes = 0
        self._suppressed = False
        self.retries = 0
        #: Limits the schema reads in flight; set by `get_tables`.
        self.gate = None

    # stop --------------------------------------------------------------
    def check(self) -> None:
        if self._stop.is_set():
            raise IndexingCancelled()

    def stop(self) -> None:
        """End the run: readers stop at their next step, and every statement
        still running is cancelled on the coordinator."""
        self._stop.set()
        with self._lock:
            cursors = list(self._cursors)
        for cur in cursors:
            try:
                cur.cancel()
            except Exception:
                pass

    def sleep(self, seconds: float) -> None:
        if seconds > 0 and self._stop.wait(seconds):
            raise IndexingCancelled()

    def track(self, cur) -> None:
        with self._lock:
            self._cursors.add(cur)

    def untrack(self, cur) -> None:
        with self._lock:
            self._cursors.discard(cur)

    # liveness ------------------------------------------------------------
    def begin(self, unit) -> float:
        started = time.monotonic()
        with self._lock:
            self._in_flight[unit] = started
        return started

    def end(self, unit, started: float) -> None:
        with self._lock:
            self._in_flight.pop(unit, None)

    def within_limit(self) -> bool:
        """True while no read in flight has outlived what its statements are
        allowed (the query limit, for each attempt, plus slack). Past that the
        reader is stuck somewhere no limit covers, and the run's own idle
        watchdog must be allowed to see silence."""
        per_statement = _limit_seconds(_DISCOVERY_QUERY_LIMIT) or 600.0
        budget = (per_statement * 3 + 60.0) * (1 + _DISCOVERY_RETRIES)
        now = time.monotonic()
        with self._lock:
            return all(now - started < budget for started in self._in_flight.values())

    # notes ---------------------------------------------------------------
    def retried(self) -> None:
        with self._lock:
            self.retries += 1

    def note(self, level: str, message: str, always: bool = False) -> None:
        if self._event_sink is None:
            return
        with self._lock:
            if not always:
                if self._notes >= _NOTE_LIMIT:
                    if self._suppressed:
                        return
                    self._suppressed = True
                    message = "Further retry and comment messages are left out of this log (see the server log)."
                    level = "info"
                self._notes += 1
        try:
            self._event_sink(level, message)
        except Exception:
            # The log must never fail the read.
            logger.debug("Trino discovery: could not write a run note", exc_info=True)


class TrinoClient(DataSourceClient):

    # Trino: '' only (sqlglot trino).
    sql_literal_style = "standard"

    # The custom-query extractor bounds rows with LIMIT and estimates cost with
    # EXPLAIN (TYPE IO) for this dialect (fast/sql_dialect.py).
    EXTRACTION_DIALECT = "trino"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = (
        "Relative dates (Trino): current_date, current_date - interval '7' day, "
        "date_trunc('month', current_date), date_add('day', -30, current_date); "
        "the clock follows the session timezone (the connection's Timezone "
        "setting, otherwise the cluster default)."
    )

    def __init__(
        self,
        host,
        port=443,
        catalog=None,
        schema=None,
        user=None,
        password=None,
        protocol="https",
        verify_ssl: bool = True,
        ca_certificate: Optional[str] = None,
        role: Optional[str] = None,
        additional_catalogs: Optional[str] = None,
        timezone: Optional[str] = None,
        access_token: Optional[str] = None,
        use_kerberos: bool = False,
        kerberos_principal: Optional[str] = None,
        kerberos_password: Optional[str] = None,
        kerberos_impersonate: Optional[str] = None,
        kerberos_expected_sid: Optional[str] = None,
        kerberos_service_name: Optional[str] = None,
        kerberos_hostname_override: Optional[str] = None,
        cache_results: bool = False,
        cache_ttl_minutes: Optional[int] = None,
        skip_server_results_cache: bool = False,
    ):
        self.host = host
        self.port = int(port) if port else (443 if str(protocol).lower() == "https" else 8080)
        self.catalog = (catalog or "").strip() or None
        # Optional schema or comma-separated list of schemas. Kept as the raw
        # string on `self.schema` for the legacy single-schema callers; the
        # parsed list drives discovery.
        self.schema = schema
        self._schemas = _split_list(schema)
        self.user = (user or "").strip() or None
        self.password = password or None
        self.protocol = (protocol or "https").strip().lower()
        if self.protocol not in ("http", "https"):
            raise ValueError("Protocol must be http or https")
        self.verify_ssl = bool(verify_ssl) if verify_ssl is not None else True
        self.ca_certificate = (ca_certificate or "").strip() or None
        self.role = (role or "").strip() or None
        self.additional_catalogs = [
            c for c in _split_list(additional_catalogs) if c != self.catalog
        ]
        self.timezone = (timezone or "").strip() or None
        self.access_token = (access_token or "").strip() or None
        # Kerberos (SPNEGO). Which ticket is presented:
        #   - kerberos_password: kerberos_principal signs in with it (a shared
        #     account, or a person's own saved login).
        #   - kerberos_impersonate: per-user constrained delegation (S4U) — set
        #     only by the server, from a verified directory identity.
        #   - neither: the app's own identity (kerberos_principal from the
        #     client keytab, or the default credential cache).
        self.kerberos_principal = (kerberos_principal or "").strip() or None
        self.kerberos_password = kerberos_password or None
        self.kerberos_impersonate = (kerberos_impersonate or "").strip() or None
        self.kerberos_expected_sid = kerberos_expected_sid
        self.kerberos_service_name = (kerberos_service_name or "").strip() or "HTTP"
        self.kerberos_hostname_override = (kerberos_hostname_override or "").strip() or None
        self.use_kerberos = bool(use_kerberos or self.kerberos_password or self.kerberos_impersonate)
        if not self.catalog:
            raise ValueError("Catalog is required")
        if self.use_kerberos:
            if self.protocol != "https":
                raise ValueError("Kerberos authentication requires HTTPS")
            if self.kerberos_impersonate and self.kerberos_password:
                raise ValueError("Kerberos delegation does not take a password")
            if self.kerberos_password and not (self.kerberos_principal and "@" in self.kerberos_principal):
                raise ValueError("Kerberos principal must be a full name, for example alice@CORP.EXAMPLE.COM")
            # One sign-in method per client. A login or token left behind in
            # the saved credentials by an earlier method is not sent, and no
            # session user is named: the coordinator derives it from the
            # Kerberos principal, so it cannot disagree with its user mapping.
            self.user = self.password = self.access_token = None
        if self.access_token and self.protocol != "https":
            raise ValueError("Token authentication requires HTTPS")
        # Result caching (Starburst): BOW's own TTL cache in front of the
        # cluster (_trino_result_cache), and the opt-out from Starburst
        # Enterprise's server-side results cache (session property
        # skip_results_cache, which plain Trino does not know, so it is only
        # sent when asked for).
        self.cache_results = bool(cache_results)
        try:
            ttl = int(cache_ttl_minutes) if cache_ttl_minutes is not None else DEFAULT_CACHE_TTL_MINUTES
        except (TypeError, ValueError):
            raise ValueError("Cache TTL must be a whole number of minutes")
        if not MIN_CACHE_TTL_MINUTES <= ttl <= MAX_CACHE_TTL_MINUTES:
            raise ValueError(
                f"Cache TTL must be between {MIN_CACHE_TTL_MINUTES} and {MAX_CACHE_TTL_MINUTES} minutes"
            )
        self.cache_ttl_minutes = ttl
        self.skip_server_results_cache = bool(skip_server_results_cache)
        # What discovery learns about the cluster as it reads (see get_tables).
        self._column_comments = True
        self._table_comments = True
        self._discovery_query_limit = (
            _DISCOVERY_QUERY_LIMIT if _limit_seconds(_DISCOVERY_QUERY_LIMIT) else None
        )
        self._unread_schemas: List[str] = []
        self._unreadable: List[dict] = []

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    @property
    def catalogs(self) -> List[str]:
        """Primary catalog first, then the extra ones discovery also indexes."""
        return [self.catalog] + list(self.additional_catalogs)

    @cached_property
    def trino_uri(self):
        """SQLAlchemy URL. Identity (user / password / token) lives here so the
        shared engine pool keys engines per identity; everything about *how*
        to connect (scheme, trust, role, source, timezone) goes through
        `connect_args`, which the pool keys on too."""
        return render(self._sa_url)

    @cached_property
    def _sa_url(self):
        """The URL object the engine is built from (see clients/_sa_url.py)."""
        password = None
        # A token may stand alone; `user` is then only an optional session
        # user the server may ignore.
        # Credentials only travel over TLS. Over plain HTTP the driver
        # (0.339+) refuses a password outright, and before that it sent it
        # in the clear; a bare user is what an unauthenticated coordinator
        # expects anyway.
        if not self.access_token and self.user and self.password and self.protocol == "https":
            password = self.password
        # The dialect url-decodes catalog and schema itself.
        path = quote_plus(self.catalog)
        if self._schemas:
            path += "/" + quote_plus(self._schemas[0])
        return build_url(
            "trino",
            username=self.user,
            password=password,
            host=self.host,
            port=self.port,
            database=path,
            query={"access_token": self.access_token} if self.access_token else None,
        )

    def _ca_bundle_path(self) -> Optional[str]:
        """Materialise the pasted CA PEM once per content hash. The driver
        (requests) wants a path; a deterministic name keeps the engine-pool key
        stable across client instances built from the same connection."""
        if not self.ca_certificate:
            return None
        digest = hashlib.sha256(self.ca_certificate.encode("utf-8")).hexdigest()[:16]
        path = os.path.join(tempfile.gettempdir(), f"bow-trino-ca-{digest}.pem")
        if not os.path.exists(path):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(self.ca_certificate.rstrip() + "\n")
        return path

    # ------------------------------------------------------------------
    # Kerberos
    # ------------------------------------------------------------------

    @property
    def kerberos_mode(self) -> Optional[str]:
        """"password", "delegated", "service", or None without Kerberos."""
        if not self.use_kerberos:
            return None
        if self.kerberos_impersonate:
            return "delegated"
        return "password" if self.kerberos_password else "service"

    def _kerberos_credentials(self):
        """The credential this client presents, from the shared ticket manager
        (the same one, and for delegation the same cache, SQL Server uses)."""
        from app.data_sources.kerberos import get_ticket_manager

        manager = get_ticket_manager()
        if self.kerberos_impersonate:
            if not self.kerberos_expected_sid:
                raise RuntimeError("Delegation requires a verified directory SID")
            return manager.initiator_credentials(impersonate=self.kerberos_impersonate)
        return manager.initiator_credentials(
            principal=self.kerberos_principal, password=self.kerberos_password)

    @cached_property
    def _kerberos_identity(self) -> str:
        """Names the identity, with no secret in it. The URL is the same for
        every Kerberos user of a coordinator (no user, no password in it), so
        this is what keeps one person's pooled sessions from another's: it is
        the auth object's repr (which the engine pool keys on) and the pool's
        explicit key. A changed password is a different identity."""
        mode = self.kerberos_mode
        who = self.kerberos_impersonate or self.kerberos_principal or "default"
        parts = [mode, who, self.kerberos_service_name, self.kerberos_hostname_override or ""]
        if mode == "password":
            from app.data_sources.kerberos import get_ticket_manager

            parts.append(get_ticket_manager().password_key(self.kerberos_principal, self.kerberos_password))
        return "|".join(parts)

    @cached_property
    def _kerberos_auth(self):
        from app.data_sources.clients._trino_kerberos import TrinoKerberosAuthentication

        return TrinoKerberosAuthentication(
            self._kerberos_credentials,
            identity=self._kerberos_identity,
            service_name=self.kerberos_service_name,
            hostname_override=self.kerberos_hostname_override,
        )

    def _kerberos_preflight(self) -> None:
        """Get the credential and a ticket for the coordinator before any
        request is sent, so a refused password, a missing keytab or an unknown
        service principal is reported as itself, not as a failed query."""
        self._kerberos_auth.token_header(self.host)

    def verify_kerberos_identity(self, conn) -> None:
        """Delegation only: the coordinator must report the user the delegated
        ticket is for. Checked once per pooled session (SQL Server's check
        compares the login SID; Trino has no SID, so this compares the session
        user with the ticket's own client principal, in either of the forms a
        coordinator's user mapping produces)."""
        if not self.kerberos_impersonate or conn.info.get("bow_kerberos_user"):
            return
        try:
            principal = self._kerberos_auth.principal() or ""
            reported = str(conn.execute(text("SELECT current_user")).scalar() or "")
            if not reported or reported.casefold() not in _principal_forms(principal):
                raise RuntimeError("Starburst authenticated identity mismatch")
        except IndexingCancelled:
            raise
        except Exception:
            conn.invalidate()
            raise
        conn.info["bow_kerberos_user"] = reported

    @cached_property
    def _http_session(self):
        """Only when the connection states its own TLS trust (a pasted CA, or
        verification off); otherwise the driver's default session is used."""
        return _TrustPinnedSession(False if not self.verify_ssl else self._ca_bundle_path())

    def _connect_args(self) -> Dict[str, Any]:
        """DBAPI kwargs the SQLAlchemy URL cannot carry (`http_scheme` and
        `timezone` are not URL parameters) or that are clearer here."""
        args: Dict[str, Any] = {
            "http_scheme": self.protocol,
            "source": QUERY_SOURCE,
        }
        if self.use_kerberos:
            args["auth"] = self._kerberos_auth
        if self.protocol == "https":
            if not self.verify_ssl:
                args["verify"] = False
            else:
                ca = self._ca_bundle_path()
                if ca:
                    args["verify"] = ca
            if "verify" in args:
                args["http_session"] = self._http_session
        if self.role:
            args["roles"] = {"system": self.role}
        if self.timezone:
            args["timezone"] = self.timezone
        if self.skip_server_results_cache:
            args["session_properties"] = {"skip_results_cache": "true"}
        return args

    @contextmanager
    def connect(self) -> Generator[sqlalchemy.engine.base.Connection, None, None]:
        conn = None
        try:
            if self.use_kerberos:
                self._kerberos_preflight()
                engine = get_engine(self._sa_url, connect_args=self._connect_args(),
                                    key_extra=self._kerberos_identity)
            else:
                engine = get_engine(self._sa_url, connect_args=self._connect_args())
            conn = engine.connect()
            if self.kerberos_impersonate:
                self.verify_kerberos_identity(conn)
        except IndexingCancelled:
            raise
        except Exception as e:
            logger.error(f"Error connecting to Trino: {e}")
            if conn is not None:
                conn.close()
            raise RuntimeError(f"{e}")
        # The yield is deliberately OUTSIDE the try/except above. With it
        # inside, this contextmanager caught whatever the *caller* raised in
        # its `with client.connect()` body and re-raised it as a bare
        # RuntimeError, erasing the type: an extraction abort came back
        # indistinguishable from a connection failure. The except clause is
        # meant to wrap connect-time errors, and now only does.
        try:
            with track(self, conn):
                yield conn
        finally:
            conn.close()
        # NB: no engine.dispose() — the engine is pooled and shared
        # (engine_pool). conn.close() above returns the connection.

    @contextmanager
    def extraction_connect(self) -> Generator[sqlalchemy.engine.base.Connection, None, None]:
        """`connect()` for the custom-table extractor, with its query cancellable.

        The extractor runs its statement through SQLAlchemy, not through
        `execute_query`, so nothing parked the driver cursor where
        `query_cancellation` looks for it and a Stop, a time limit or an early
        end to a preview left the query running on the cluster. A listener
        parks each cursor on the connection as it is used, exactly as
        `execute_query` does by hand, and takes it off when the extraction is
        done with the connection.
        """
        from sqlalchemy import event

        def park(_conn, cursor, *_args):
            _conn.info["bow_trino_cursor"] = cursor

        with self.connect() as conn:
            event.listen(conn, "before_cursor_execute", park)
            try:
                yield conn
            finally:
                for step in (lambda: event.remove(conn, "before_cursor_execute", park),
                             lambda: conn.info.pop("bow_trino_cursor", None)):
                    try:
                        step()
                    except Exception:
                        # An abandoned preview invalidates the connection.
                        pass

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def execute_query(self, sql: str) -> pd.DataFrame:
        """Run `sql` on a driver cursor we hold a handle to.

        The cursor is parked on the pooled connection's `info` for the
        duration of the statement so a timeout on another thread can
        `cancel()` it (see `query_cancellation`): the driver's cancel is a
        DELETE on the query's nextUri, safe to issue cross-thread, and the
        cluster then stops the query instead of running it to completion
        after we have stopped listening. Going through the raw cursor also
        means the SQL is sent verbatim — no SQLAlchemy `:name` parameter
        parsing, so `'12:30'` and `::` are never mistaken for bind markers.

        With `cache_results` on, a repeated read is answered from BOW's
        result cache for `cache_ttl_minutes` (see `_trino_result_cache` for
        what is cached and how entries are kept apart per identity).
        """
        key = None
        if self.cache_results and is_cacheable(sql):
            key = RESULT_CACHE.key(identity_scope(self), sql)
            cached = RESULT_CACHE.get(key)
            if cached is not None:
                logger.info("Trino result cache hit")
                return cached
        frame = self._run_query(sql)
        if key is not None:
            RESULT_CACHE.put(key, frame, self.cache_ttl_minutes * 60)
        return frame

    def _run_query(self, sql: str) -> pd.DataFrame:
        try:
            with self.connect() as conn:
                raw = conn.connection.dbapi_connection
                cur = raw.cursor()
                conn.info["bow_trino_cursor"] = cur
                try:
                    cur.execute(sql)
                    rows = cur.fetchall()
                    columns = [d[0] for d in (cur.description or [])]
                finally:
                    conn.info.pop("bow_trino_cursor", None)
                    try:
                        cur.close()
                    except Exception:
                        pass
                return pd.DataFrame(rows, columns=columns)
        except Exception as e:
            logger.error(f"Error executing SQL query: {e}")
            raise RuntimeError(f"{e}")

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    def _schema_filter(self, column: str, params: Dict[str, Any]) -> str:
        """WHERE fragment restricting to the configured schemas, or to every
        non-system schema when none is configured."""
        clauses = [f"{column} NOT IN ({', '.join(repr(s) for s in _SYSTEM_SCHEMAS)})"]
        if self._schemas:
            keys = []
            for idx, sch in enumerate(self._schemas):
                key = f"s{idx}"
                params[key] = sch
                keys.append(f":{key}")
            clauses.append(f"{column} IN ({', '.join(keys)})")
        return " AND ".join(clauses)

    def _table_name(self, catalog: str, schema: str, table: str) -> str:
        """`schema.table` in the primary catalog (the session catalog, so the
        name resolves as written); `catalog.schema.table` elsewhere."""
        if catalog == self.catalog:
            return f"{schema}.{table}"
        return f"{catalog}.{schema}.{table}"

    # Discovery reads the cluster one schema at a time.
    #
    # Trino stores no metadata of its own: `information_schema.columns` is
    # answered by asking the catalog's connector about every table, one after
    # another (a metastore round trip each on Hive / Iceberg). One query for a
    # whole catalog therefore ran for as long as the lake is big — 94 minutes
    # for 70,000 tables on one cluster — and, a statement being a few thousand
    # HTTP polls, was lost to the first poll the coordinator refused. Its
    # fallback then started the same read over.
    #
    # So the unit of work is `catalog.schema`:
    #   * `table_schema = '<name>'` is pushed down to the connector (a `NOT IN`
    #     is not), so a schema costs only its own tables;
    #   * schemas are read in parallel (`BOW_TRINO_DISCOVERY_WORKERS`);
    #   * a schema that fails is read again (`BOW_TRINO_DISCOVERY_RETRIES`),
    #     with a fresh Kerberos credential;
    #   * one that still fails is left out of this run and reported as an
    #     unread part, which keeps the tables an earlier run indexed for it
    #     (`unindexed_table_prefixes`), and named with its reason
    #     (`index_stats`);
    #   * each finished schema is staged (`unit_sink`), so a run that is
    #     interrupted continues from there.
    # The run as a whole fails only when nothing could be read, with the
    # coordinator's own error.

    unindexed_table_prefix_separator = "."

    def get_tables(self, unit_sink=None, prior_catalog: Optional[dict] = None,
                   event_sink=None) -> List[Table]:
        """Tables with columns, comments and view flags, read per schema.

        `unit_sink` stages each finished schema and returns the ones an
        interrupted attempt already read. `prior_catalog` (`{table name:
        metadata_json}` of the stored catalog) supplies a table's previous
        comment when this run could not read comments for its schema.
        `event_sink(level, message)` receives what happened along the way
        (retries, skipped schemas) for the run's log.
        """
        run = _DiscoveryRun(event_sink)
        self._discovery = run
        self._unread_schemas = []
        self._unreadable = []

        discovery_phase('listing_schemas')
        units = self._discovery_units(run)
        if not units:
            return []

        staged: Dict[tuple, dict] = {}
        if unit_sink is not None:
            for unit in units:
                payload = unit_sink.staged(_unit_key(*unit))
                if isinstance(payload, dict) and isinstance(payload.get("tables"), list):
                    staged[unit] = payload
        todo = [unit for unit in units if unit not in staged]
        workers = max(1, min(_DISCOVERY_WORKERS, len(todo) or 1))
        run.gate = AdaptiveGate(workers)
        run.note("info", (
            f"Reading {len(units):,} schema(s) in {len({c for c, _ in units})} catalog(s), "
            f"{workers} at a time"
            + (f"; {len(staged):,} already read by the interrupted attempt" if staged else "")
        ))

        payloads: Dict[tuple, dict] = dict(staged)
        failures: Dict[tuple, _Failure] = {}
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="trino-discovery")
        try:
            futures = {pool.submit(self._read_unit, run, unit): unit for unit in todo}

            def finished():
                # Units an earlier attempt read count as done at once.
                yield from staged
                pending = set(futures)
                while pending:
                    done, pending = wait(pending, timeout=_WAIT_TICK_SECONDS, return_when=FIRST_COMPLETED)
                    if not done:
                        # Nothing finished in this tick: let a stop request
                        # through, and keep the run's idle clock alive only
                        # while every read in flight is inside its time limit.
                        if run.within_limit():
                            discovery_heartbeat()
                        continue
                    for future in done:
                        unit = futures[future]
                        try:
                            payloads[unit] = future.result()
                        except _UnitFailed as failed:
                            failures[unit] = failed.failure
                            self._give_up_if_unreachable(run, failures, payloads)
                            # A skipped schema is still a finished one.
                        else:
                            if unit_sink is not None:
                                unit_sink.put(_unit_key(*unit), payloads[unit])
                                unit_sink.flush()
                        yield unit

            for _ in discovery_items(finished(), 'schemas', label=lambda u: _unit_label(*u), total=len(units)):
                pass
        except BaseException:
            run.stop()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown(wait=True)

        if failures and not payloads:
            first = failures[sorted(failures)[0]]
            raise RuntimeError(
                f"None of the {len(units):,} schema(s) could be read. {first.label}: {first.reason}"
            )

        tables: List[Table] = []
        comments_missing = 0
        for unit in units:
            payload = payloads.get(unit)
            if payload is None:
                continue
            if payload.get("comments") == "failed":
                comments_missing += 1
            tables.extend(self._tables_from_payload(payload, prior_catalog))

        for unit in sorted(failures):
            failure = failures[unit]
            self._unread_schemas.append(self._unit_prefix(*unit))
            self._unreadable.append(failure.entry())
            run.note("warning", (
                f"Skipped {failure.label} after {failure.attempts} attempt(s): {failure.reason}"
                + (f" [query {failure.query_id}]" if failure.query_id else "")
                + ". Tables indexed for it earlier are kept."
            ), always=True)
        run.note("info", (
            f"Read {len(payloads):,} of {len(units):,} schema(s): {len(tables):,} table(s)"
            + (f"; {len(failures):,} skipped" if failures else "")
            + (f"; table comments not refreshed for {comments_missing:,}" if comments_missing else "")
            + (f"; {run.retries:,} retried read(s)" if run.retries else "")
        ), always=True)
        return tables

    # -- which schemas ----------------------------------------------------

    def _discovery_units(self, run: "_DiscoveryRun") -> List[tuple]:
        """`(catalog, schema)` for every schema to read, in catalog order."""
        configured = {s.casefold(): s for s in self._schemas}
        seen: set = set()
        units: List[tuple] = []
        for catalog in self.catalogs:
            try:
                listed = self._attempts(run, catalog, lambda c=catalog: self._list_schemas(run, c))
            except _UnitFailed as failed:
                failure = failed.failure
                if configured:
                    # The schemas to read are named, so their existence does
                    # not have to be confirmed by a listing that failed.
                    listed = list(configured.values())
                elif catalog == self.catalog:
                    raise RuntimeError(
                        f"Could not list the schemas of catalog {catalog}: {failure.reason}"
                    ) from failed
                else:
                    self._unread_schemas.append(catalog)
                    self._unreadable.append(failure.entry())
                    run.note("warning", (
                        f"Skipped catalog {catalog}: {failure.reason}. "
                        "Tables indexed for it earlier are kept."
                    ), always=True)
                    continue
            for schema in sorted(listed):
                if schema.casefold() in _SYSTEM_SCHEMAS:
                    continue
                if configured and schema.casefold() not in configured:
                    continue
                seen.add(schema.casefold())
                units.append((catalog, schema))
        for key, name in sorted(configured.items()):
            if key not in seen:
                self._unreadable.append({"name": name, "reason": NOT_FOUND_REASON})
        return units

    def _list_schemas(self, run: "_DiscoveryRun", catalog: str) -> List[str]:
        with self._discovery_connection(run) as conn:
            rows = self._discovery_rows(run, conn, (
                f"SELECT schema_name FROM {_quote_ident(catalog)}.information_schema.schemata"
            ))
        return [str(r[0]) for r in rows if r and r[0]]

    def _unit_prefix(self, catalog: str, schema: str) -> str:
        """What the names of a schema's tables start with (see `_table_name`)."""
        return schema if catalog == self.catalog else f"{catalog}.{schema}"

    # -- reading one schema -----------------------------------------------

    def _read_unit(self, run: "_DiscoveryRun", unit: tuple) -> dict:
        catalog, schema = unit
        label = _unit_label(catalog, schema)

        def read():
            gate = run.gate
            if gate is None:
                return self._read_schema(run, catalog, schema)
            gate.acquire(run._stop)
            try:
                return self._read_schema(run, catalog, schema)
            except IndexingCancelled:
                raise
            except Exception as exc:
                # A coordinator that refuses or drops connections is usually
                # overloaded (out of memory, out of slots): ask it less at once.
                if _classify(exc)[0] == "connection" and gate.shrink():
                    run.note("warning", (
                        f"The coordinator refused or dropped a connection; reading "
                        f"{gate.limit} schema(s) at a time from now on"
                    ), always=True)
                raise
            finally:
                gate.release()

        started = run.begin(unit)
        try:
            return self._attempts(run, label, read)
        finally:
            run.end(unit, started)

    def _read_schema(self, run: "_DiscoveryRun", catalog: str, schema: str) -> dict:
        """One schema as a JSON-serializable payload (what `unit_sink` stages)."""
        cat, lit = _quote_ident(catalog), _quote_literal(schema)
        with self._discovery_connection(run) as conn:
            columns = self._schema_columns(run, conn, cat, lit)
            types = {
                str(table): table_type
                for _schema, table, table_type in self._discovery_rows(run, conn, (
                    f"SELECT table_schema, table_name, table_type "
                    f"FROM {cat}.information_schema.tables WHERE table_schema = {lit}"
                ))
            }
            comments, comments_state, comments_reason = self._schema_comments(run, conn, catalog, schema)

        tables: Dict[str, dict] = {}
        for row in columns:
            table, column, dtype = str(row[1]), row[2], row[3]
            entry = tables.get(table)
            if entry is None:
                entry = tables[table] = {
                    "name": table, "type": types.get(table),
                    "comment": comments.get(table), "columns": [],
                }
            entry["columns"].append([column, dtype, (row[4] if len(row) > 4 else None) or None])
        payload = {"catalog": catalog, "schema": schema, "tables": list(tables.values()),
                   "comments": comments_state}
        if comments_state == "failed":
            payload["comments_reason"] = comments_reason
            run.note("warning", (
                f"Table comments not refreshed for {_unit_label(catalog, schema)}: {comments_reason}. "
                "Columns were read; earlier comments are kept."
            ))
        return payload

    def _schema_columns(self, run: "_DiscoveryRun", conn, cat: str, lit: str) -> list:
        """Column rows of one schema, with column comments where the server has them."""
        def query(with_comment: bool) -> str:
            return (
                f"SELECT table_schema, table_name, column_name, data_type{', comment' if with_comment else ''} "
                f"FROM {cat}.information_schema.columns WHERE table_schema = {lit} "
                "ORDER BY table_name, ordinal_position"
            )

        if self._column_comments:
            try:
                return self._discovery_rows(run, conn, query(True))
            except IndexingCancelled:
                raise
            except Exception as exc:
                # Older Presto has no `comment` column. That is the one failure
                # a plain listing fixes; anything else is the schema's failure.
                if not _is_missing_comment_column(exc):
                    raise
                self._column_comments = False
                logger.info("Trino column comments unavailable (no `comment` column): %s", exc)
        return self._discovery_rows(run, conn, query(False))

    def _schema_comments(self, run: "_DiscoveryRun", conn, catalog: str, schema: str):
        """`({table: comment}, state, reason)`; state is ok / failed / unsupported.

        Comments are worth having but never worth the schema: a failure here
        is reported and the columns are still published.
        """
        if not self._table_comments:
            return {}, "unsupported", None
        sql = (
            "SELECT schema_name, table_name, comment FROM system.metadata.table_comments "
            f"WHERE catalog_name = {_quote_literal(catalog)} AND schema_name = {_quote_literal(schema)} "
            "AND comment IS NOT NULL"
        )
        reason = None
        for _ in range(2):
            try:
                rows = self._discovery_rows(run, conn, sql)
                return {str(r[1]): r[2] for r in rows if str(r[0]) == schema and r[2]}, "ok", None
            except IndexingCancelled:
                raise
            except Exception as exc:
                failure = self._failure("comments", exc)
                if failure.kind == "user":
                    # No such table, or no access to system.metadata: asking
                    # again for the next schema would fail the same way.
                    self._table_comments = False
                    logger.info("Trino table comments unavailable: %s", failure.reason)
                    run.note("info", f"Table comments are not available on this cluster: {failure.reason}")
                    return {}, "unsupported", None
                reason = failure.reason
        return {}, "failed", reason

    def _tables_from_payload(self, payload: dict, prior_catalog: Optional[dict]) -> List[Table]:
        catalog, schema = payload["catalog"], payload["schema"]
        keep_prior_comments = payload.get("comments") == "failed"
        out: List[Table] = []
        for entry in payload.get("tables") or []:
            name = self._table_name(catalog, schema, entry["name"])
            comment = entry.get("comment")
            if not comment and keep_prior_comments:
                comment = ((prior_catalog or {}).get(name) or {}).get("description")
            metadata = {"catalog": catalog, "schema": schema, "type": entry.get("type")}
            if comment:
                # The stored row keeps a table's description here (see
                # ConnectionTable.to_prompt_table); `Table.description` alone
                # is not persisted by the catalog refresh.
                metadata["description"] = comment
            out.append(Table(
                name=name,
                description=comment or None,
                columns=[
                    TableColumn(name=c[0], dtype=c[1], description=(c[2] if len(c) > 2 else None) or None)
                    for c in entry.get("columns") or []
                ],
                pks=None,
                fks=None,
                metadata_json=metadata,
            ))
        return out

    # -- attempts, failures -----------------------------------------------

    def _attempts(self, run: "_DiscoveryRun", label: str, read):
        """Run `read`, again after a failure that another try can fix."""
        attempt = 0
        while True:
            attempt += 1
            run.check()
            try:
                return read()
            except IndexingCancelled:
                raise
            except Exception as exc:
                run.check()
                if self._drop_query_limit_if_refused(exc):
                    attempt -= 1
                    continue
                failure = self._failure(label, exc, attempts=attempt)
                allowed = {"no": 1, "once": min(2, 1 + _DISCOVERY_RETRIES)}.get(
                    failure.retry, 1 + _DISCOVERY_RETRIES)
                logger.warning(
                    "Trino discovery: reading %s failed (attempt %d of %d): %s",
                    label, attempt, allowed, failure.reason, exc_info=True,
                )
                if attempt >= allowed:
                    raise _UnitFailed(failure) from exc
                run.retried()
                run.note("warning", f"Retrying {label} (attempt {attempt + 1} of {allowed}): {failure.reason}")
                if self.use_kerberos:
                    # Never present again the credential a request was refused with.
                    self._kerberos_auth.forget()
                run.sleep(_RETRY_BACKOFF_SECONDS * (3 ** (attempt - 1)))

    def _failure(self, label: str, exc: BaseException, attempts: int = 1) -> "_Failure":
        from app.errors.redact import user_facing_error

        kind, retry = _classify(exc)
        secrets = [s for s in (self.password, self.access_token, self.kerberos_password) if s]
        return _Failure(
            label=label,
            reason=_explain_http(exc, user_facing_error(exc, secrets, max_len=400)),
            kind=kind,
            retry=retry,
            attempts=attempts,
            query_id=getattr(exc, "bow_query_id", None) or getattr(exc, "query_id", None),
        )

    def _give_up_if_unreachable(self, run: "_DiscoveryRun", failures: dict, payloads: dict) -> None:
        """Stop instead of skipping schema after schema when the cluster itself
        cannot be reached or refuses the sign-in: that is one problem with the
        connection, not many unreadable schemas."""
        if payloads:
            return
        blocking = [f for f in failures.values() if f.kind in ("auth", "connection")]
        if len(blocking) >= _ABORT_AFTER_FAILURES:
            first = blocking[0]
            raise RuntimeError(
                f"Could not read the catalog: {first.reason} "
                f"({len(blocking)} schema(s) failed the same way, none could be read)"
            ) from None

    def _drop_query_limit_if_refused(self, exc: BaseException) -> bool:
        """A cluster that does not let this account set the per-query time
        limit is read without it."""
        if not self._discovery_query_limit:
            return False
        text_ = str(exc).casefold()
        if "query_max_execution_time" in text_ or "session property" in text_:
            logger.info("Trino discovery: per-query time limit refused, reading without it: %s", exc)
            self._discovery_query_limit = None
            return True
        return False

    # -- the connection discovery uses --------------------------------------

    def _discovery_connect_args(self) -> Dict[str, Any]:
        args = self._connect_args()
        # Lets an administrator route or limit catalog reads with a resource
        # group selector, apart from the queries agents run.
        args["client_tags"] = [DISCOVERY_CLIENT_TAG]
        # A statement is a few thousand polls; ride out a short blip here and
        # leave the rest to the per-schema retry.
        args["max_attempts"] = 5
        args["request_timeout"] = 60.0
        if self._discovery_query_limit:
            # A schema that cannot be listed in this long fails on its own,
            # well inside the run's idle limit, instead of holding a worker.
            args["session_properties"] = {
                **args.get("session_properties", {}),
                "query_max_execution_time": self._discovery_query_limit,
            }
        return args

    @contextmanager
    def _discovery_connection(self, run: "_DiscoveryRun"):
        """A pooled connection for catalog reads.

        Its own engine: the session limit and tag above must not ride on the
        connections agents query with. Errors are not rewrapped, so a refused
        sign-in stays distinguishable from a failed statement.
        """
        run.check()
        if self.use_kerberos:
            self._kerberos_preflight()
        key = "|".join([
            self._kerberos_identity if self.use_kerberos else "",
            "discovery", self._discovery_query_limit or "nolimit",
        ])
        engine = get_engine(
            self._sa_url, connect_args=self._discovery_connect_args(), key_extra=key,
            pool_size=_DISCOVERY_WORKERS, max_overflow=2,
        )
        conn = engine.connect()
        try:
            if self.kerberos_impersonate:
                self.verify_kerberos_identity(conn)
            with track(self, conn):
                yield conn
        except BaseException:
            # Whatever state the failure left the session in, do not hand it
            # to the next schema.
            try:
                conn.invalidate()
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _discovery_rows(self, run: "_DiscoveryRun", conn, sql: str) -> list:
        """Run one catalog statement on a driver cursor this run can cancel."""
        run.check()
        cur = conn.connection.dbapi_connection.cursor()
        run.track(cur)
        try:
            cur.execute(sql)
            return cur.fetchall()
        except Exception as exc:
            query_id = getattr(cur, "query_id", None)
            if query_id and not getattr(exc, "query_id", None):
                try:
                    exc.bow_query_id = query_id
                except Exception:
                    pass
            raise
        finally:
            run.untrack(cur)
            try:
                cur.close()
            except Exception:
                pass

    def unindexed_table_prefixes(self) -> List[str]:
        """Schemas (and whole extra catalogs) the last discovery could not
        read: the refresh keeps the tables an earlier run indexed for them
        (see `DataSourceClient.unindexed_table_prefixes`)."""
        return sorted(getattr(self, "_unread_schemas", None) or [])

    def index_stats(self) -> dict:
        """The schemas left out of the last discovery, each with its reason,
        for the indexing run's log and the connection test."""
        unreadable = list(getattr(self, "_unreadable", None) or [])
        if not unreadable:
            return {}
        return {"unreadable_datasets": unreadable, "unreadable_dataset_count": len(unreadable)}

    def count_tables(self) -> int:
        """Cheap table + view count for the connection test (one row per
        object from information_schema.tables, not every column of every
        table — a federated catalog can be large and slow to introspect)."""
        total = 0
        with self.connect() as conn:
            for catalog in self.catalogs:
                params: Dict[str, Any] = {}
                where_sql = self._schema_filter("table_schema", params)
                total += int(conn.execute(text(f"""
                    SELECT count(*) FROM {_quote_ident(catalog)}.information_schema.tables
                    WHERE {where_sql}
                """), params).scalar() or 0)
        return total

    def get_schema(self, table_id: str) -> Table:
        raise NotImplementedError("get_schema() is obsolete. Use get_tables() instead.")

    @discovery_progress
    def get_schemas(self, progress_callback=None, unit_sink=None, prior_catalog=None, event_sink=None):
        return self.get_tables(unit_sink=unit_sink, prior_catalog=prior_catalog, event_sink=event_sink)

    def prompt_schema(self):
        return TableFormatter(self.get_tables()).table_str

    def test_connection(self):
        try:
            with self.connect() as conn:
                conn.execute(text("SELECT 1"))
                return {"success": True, "message": "Successfully connected to Trino"}
        except Exception as e:
            logger.error(f"Error testing Trino connection: {e}")
            return {"success": False, "message": str(e)}

    # ------------------------------------------------------------------
    # Prompt
    # ------------------------------------------------------------------

    @property
    def description(self):
        catalogs = ", ".join(self.catalogs)
        system_prompt = f"""
        You can call the execute_query method to run SQL queries.

        ```python
        df = client.execute_query("SELECT * FROM {self._schemas[0] if self._schemas else 'schema'}.users LIMIT 100")
        ```

        Trino SQL rules (Starburst Galaxy / Enterprise speak the same dialect):
          - Table names in the schema listing are `schema.table` for the session
            catalog `{self.catalog}` and `catalog.schema.table` for the other
            indexed catalogs ({catalogs}). Use them exactly as listed; joins across
            catalogs are allowed and use the three-part names.
          - Quote identifiers with double quotes only (no backticks, no square
            brackets); identifiers are case-insensitive.
          - Integer division truncates: write CAST(x AS double) / y (or x * 1.0 / y)
            for a ratio.
          - Paginate with LIMIT n (or OFFSET n LIMIT m). There is no TOP.
          - Dates: date '2024-01-31', interval '7' day, date_trunc('month', d),
            date_add('day', -7, d), date_diff('day', d1, d2), date_format(ts, '%Y-%m').
          - approx_distinct(x) and approx_percentile(x, 0.5) are cheap on large tables.
          - There are no primary or foreign keys; infer joins from column names.
        """
        return (
            f"Trino database at {self.host}:{self.port}, catalog {self.catalog}"
            f"{', schemas ' + ', '.join(self._schemas) if self._schemas else ''}"
            f"{', also indexing catalogs ' + ', '.join(self.additional_catalogs) if self.additional_catalogs else ''}"
            f"\n\n{system_prompt}"
        )
