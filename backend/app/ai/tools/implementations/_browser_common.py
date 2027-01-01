"""Shared runtime for the browser tools.

One place for the things all five tools must agree on:

* the URL-pattern grammar and matching (so the connection's `test_connection`
  validation and the live `route()` interceptor enforce the same rule),
* the per-report browser session (a headless Chromium context that outlives a
  single tool call but is torn down at the end of the run),
* the request interceptor that confines every request to the allowlist and
  refuses non-public hosts that were not explicitly listed, and
* redaction — the AI snapshot and screenshots both expose input values, so
  secret-shaped fields are scrubbed before either leaves the process.

Chromium and Playwright ship with the backend already (thumbnail/PDF services);
this adds no new dependency.
"""
from __future__ import annotations

import asyncio
import glob
import ipaddress
import logging
import os
import re
import time
from dataclasses import dataclass, field
from uuid import uuid4
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from app.core.egress import Policy, check_host
from app.core.render_guard import RenderEgressProxy
from app.core.url_safety import UnsafeURLError

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------
NAV_TIMEOUT_MS = 30_000
ACTION_TIMEOUT_MS = 15_000
SESSION_TTL_S = 600           # idle eviction
MAX_CONCURRENT_SESSIONS = 3   # process-wide memory ceiling
DEFAULT_VIEWPORT = {"width": 1280, "height": 900}
DOWNLOAD_SETTLE_S = 1.5       # wait for a click to turn into a download
DOWNLOAD_SAVE_TIMEOUT_S = 30  # cap on saving one batch of downloads
PAGE_FETCH_WAIT_S = 45        # cap on waiting for a click's own API calls

# Fields whose values must never reach a snapshot, screenshot, or observation.
_SECRET_INPUT_SELECTOR = (
    "input[type=password], "
    "input[autocomplete*=password], input[autocomplete=one-time-code], "
    "input[name*=pass i], input[name*=secret i], input[name*=token i], "
    "input[name*=otp i], input[name*=cvv i], input[name*=cvc i], "
    "input[name*=card i], input[id*=pass i], input[id*=secret i]"
)

# Login/challenge detection — best-effort, drives the blocked_reason signal.
_AUTH_HINT_RE = re.compile(r"\b(sign in|log ?in|password|two-factor|2fa|verify your identity)\b", re.I)
_CAPTCHA_HINT_RE = re.compile(r"\b(captcha|are you a robot|verify you are human|cloudflare)\b", re.I)


# ---------------------------------------------------------------------------
# Chromium binary
# ---------------------------------------------------------------------------
def _proxy_from_env() -> Optional[Dict[str, str]]:
    """Honor HTTPS_PROXY / HTTP_PROXY so the browser works behind an egress
    proxy (the managed sandbox, and many corporate self-hosted deployments).
    NO_PROXY becomes the bypass list."""
    server = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") \
        or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if not server:
        return None
    proxy: Dict[str, str] = {"server": server}
    bypass = os.environ.get("NO_PROXY") or os.environ.get("no_proxy")
    if bypass:
        proxy["bypass"] = bypass
    return proxy


def _preview_cert_spki_pins() -> List[str]:
    """SPKI hashes (base64 SHA-256) whose certs the artifact-preview browser may
    trust even when the deployment uses a private/self-signed CA.

    A self-hosted install reaches its own preview origin over its network, often
    behind a private CA Chromium does not know, so page.goto fails
    ERR_CERT_AUTHORITY_INVALID and the agent can never watch its own app run. An
    operator opts in by pinning the deployment CA's SPKI in
    BOW_ARTIFACT_PREVIEW_CERT_SPKI (comma-separated for a chain/rotation). Only a
    cert whose public key hash matches is then trusted, so a MITM presenting any
    other cert -- or a redirect to another host -- still fails the handshake.
    Unset (the default) keeps strict verification for every deployment."""
    raw = os.environ.get("BOW_ARTIFACT_PREVIEW_CERT_SPKI", "")
    return [p.strip() for p in raw.split(",") if p.strip()]


def _ignore_https_errors_dev_flag() -> bool:
    """General web browsing may reach arbitrary external origins; an untrusted
    cert is accepted there only behind this explicit dev flag (a local MITM
    debugging proxy), never by default and never for a preview."""
    return os.environ.get("BOW_BROWSER_IGNORE_HTTPS_ERRORS", "").lower() in ("1", "true", "yes")


def chromium_executable(*, full: bool = False) -> Optional[str]:
    """Best-effort path to a pre-installed Chromium, or None to let Playwright
    resolve it. Honors PLAYWRIGHT_BROWSERS_PATH (set in the managed env).

    ``full=True`` returns only a full Chromium build, never the headless
    shell: the shell is a separate, more recognisable binary, so stealth
    mode asks for the build a person would run."""
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if not base or not os.path.isdir(base):
        return None
    full_builds = (
        os.path.join(base, "chromium-*/chrome-linux/chrome"),
        # Newer Playwright builds unpack into *-linux64 folders.
        os.path.join(base, "chromium-*/chrome-linux64/chrome"),
    )
    shells = (
        os.path.join(base, "chromium-*/chrome-linux/headless_shell"),
        os.path.join(base, "chromium_headless_shell-*/chrome-linux/headless_shell"),
        os.path.join(base, "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"),
    )
    ordered = full_builds if full else (full_builds[0], shells[0], shells[1], full_builds[1], shells[2])
    for pat in ordered:
        hits = sorted(glob.glob(pat))
        if hits:
            return hits[-1]
    return None


# ---------------------------------------------------------------------------
# URL pattern grammar
# ---------------------------------------------------------------------------
def _pattern_host(pattern: str) -> Optional[str]:
    p = urlparse(pattern)
    return (p.hostname or "").lower() or None


def validate_url_pattern(pattern: str) -> Optional[str]:
    """Return an error string if `pattern` is not an acceptable allowlist entry,
    else None. The host must NAME a host: a hostname, wildcarded subdomains
    (``*.vendor.com``), or a single literal IP. Network-spanning host wildcards
    (``10.*.*.*``, bare ``*``) are refused — that is a scan, not a target."""
    if not isinstance(pattern, str) or not pattern.strip():
        return "empty pattern"
    pattern = pattern.strip()
    parsed = urlparse(pattern)
    if parsed.scheme in ("blob", "data"):
        return (
            f"{parsed.scheme}: URLs are temporary in-page links, not addresses to allow; "
            "remove this entry. Files a page from an allowed URL hands over (blob: "
            "downloads and PDFs opened in a new tab included) are saved when "
            "'Allow downloads' is on"
        )
    if parsed.scheme not in ("http", "https"):
        return "must start with http:// or https://"
    host = parsed.hostname or ""
    if not host:
        return "missing host"
    # A leading '*.' wildcard for subdomains is allowed; strip it before checking.
    core = host[2:] if host.startswith("*.") else host
    if not core or core == "*":
        return "host wildcard is too broad; name a host"
    if "*" in core:
        # Any remaining wildcard in the host portion is a network-spanning glob.
        return "host wildcards other than a leading '*.' are not allowed"
    # If the remaining host is an IP, it must be a single literal address.
    try:
        ipaddress.ip_address(core)
    except ValueError:
        pass  # a hostname — fine
    return None


def _canonical(s: str) -> str:
    """Canonical form for matching, used for BOTH URLs and patterns so they
    compare on identical rules: lowercase scheme+host (case games and
    `user@evil.com` userinfo tricks can't slip past — urlparse drops userinfo),
    but PRESERVE path/query case (URL paths are case-sensitive, e.g. `/CARELINE`).
    A leading `*.` in a pattern host and `*` globs in the path survive intact."""
    try:
        p = urlparse(s)
    except Exception:
        return s
    scheme = (p.scheme or "").lower()
    host = (p.hostname or "").lower()
    port = f":{p.port}" if p.port else ""
    # Browsers request "/" for a bare HTTP(S) origin. Match patterns the same way.
    path = p.path or ("/" if scheme in ("http", "https") else "")
    query = f"?{p.query}" if p.query else ""
    return f"{scheme}://{host}{port}{path}{query}"


def _normalize_for_match(url: str) -> str:
    return _canonical(url)


def _host_glob_to_url_glob(pattern: str) -> str:
    return _canonical(pattern)


def _glob_match(text: str, pattern: str) -> bool:
    """Match with ONLY ``*`` as a wildcard (any run of characters). Every other
    character — including ``?``, ``.``, ``:`` — is literal. This matters for URL
    patterns: a user who pastes a real URL with a query string
    (``…/c/b_425?q=:brand:x``) means the ``?`` literally, not as fnmatch's
    single-char wildcard. ``**`` and ``*`` behave the same here."""
    parts = pattern.split("*")
    rx = ".*".join(re.escape(p) for p in parts)
    return re.fullmatch(rx, text) is not None


def url_matches_patterns(url: str, patterns: List[str]) -> bool:
    """True if `url` matches any allowlist pattern. `*.vendor.com` also matches
    the apex `vendor.com`."""
    norm = _normalize_for_match(url)
    host = urlparse(norm).hostname or ""
    for pat in patterns or []:
        gl = _host_glob_to_url_glob(pat)
        if _glob_match(norm, gl):
            return True
        # Let a leading-subdomain wildcard also cover the apex domain.
        ph = _pattern_host(pat) or ""
        if ph.startswith("*."):
            apex = ph[2:]
            if host == apex:
                # rebuild the pattern with the apex host and retest
                gl2 = gl.replace(ph, apex, 1)
                if _glob_match(norm, gl2):
                    return True
    return False


def host_allowlisted(hostname: str, patterns: List[str]) -> bool:
    """True if `hostname` is the host of an allowlist pattern (``*.vendor.com``
    also covers the apex). Host-level: the egress proxy only sees host:port."""
    host = (hostname or "").lower().rstrip(".")
    for pat in patterns or []:
        ph = _pattern_host(pat) or ""
        if not ph:
            continue
        if ph.startswith("*."):
            if host == ph[2:] or host.endswith(ph[1:]):
                return True
        elif host == ph:
            return True
    return False


def _host_policy(hostname: str, patterns: List[str]) -> Policy:
    """Admin tier for hosts the admin allowlisted (metadata / link-local
    always refused, private only with block_private_outbound); public tier
    for everything else (a page's public CDN assets)."""
    return Policy.ADMIN if host_allowlisted(hostname, patterns) else Policy.PUBLIC


def _host_ok(hostname: str, policy: Policy, cache: Dict[Any, bool]) -> bool:
    """Resolve `hostname` and validate every address under `policy`
    (app.core.egress); cached per session to bound DNS cost."""
    key = (hostname, policy)
    if key not in cache:
        try:
            check_host(hostname, policy)
            cache[key] = True
        except UnsafeURLError:
            cache[key] = False
    return cache[key]


def _host_is_public(hostname: str, cache: Dict[Any, bool]) -> bool:
    """Strict (public) tier; see _host_ok."""
    return _host_ok(hostname, Policy.PUBLIC, cache)


def browser_egress_decider(session: "BrowserSession"):
    """``decide(host, port)`` for the session's egress proxy: every connection
    Chromium opens — including redirect hops and service-worker fetches the
    route handler never sees — is validated and pinned here."""
    def decide(host: str, port: int):
        return check_host(host, _host_policy(host, session.patterns))
    return decide


def _is_top_level_document(request) -> bool:
    """True for a navigation of a page's main frame. Playwright also labels
    iframe loads as resource_type "document"; those are embedded content
    (e.g. a reCAPTCHA widget from www.google.com) and must not be treated as
    the agent leaving the allowlist. Fails closed: if the frame can't be
    read, treat it as top-level."""
    if request.resource_type != "document":
        return False
    try:
        return request.frame.parent_frame is None
    except Exception:
        return True


def _is_link_local_literal(hostname: str) -> bool:
    """169.254.0.0/16 (incl. cloud metadata 169.254.169.254) — always refused."""
    try:
        return ipaddress.ip_address(hostname).is_link_local
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Connection resolution
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class BrowserIdentity:
    """Who the browser says it is to a connection's sites. Set by an admin on
    the connection, fixed when the browser context is created, and never
    supplied by the model: a page the agent reads must not be able to change
    the identity it is read with."""
    user_agent: str = ""
    locale: str = ""
    timezone_id: str = ""
    viewport: Optional[Tuple[int, int]] = None  # (width, height)
    stealth: bool = False


@dataclass(frozen=True)
class BrowserConnection:
    """One attached browser connection: its allowlist and its identity."""
    id: str
    patterns: Tuple[str, ...]
    allow_downloads: bool = True
    identity: BrowserIdentity = field(default_factory=BrowserIdentity)


def _config_dict(cfg: Any) -> Dict[str, Any]:
    # Connection.config may be a dict, a JSON string, or (depending on the
    # create path) a JSON string that itself decodes to a JSON string.
    import json as _json
    for _ in range(2):
        if not isinstance(cfg, str):
            break
        try:
            cfg = _json.loads(cfg)
        except Exception:
            return {}
    return cfg if isinstance(cfg, dict) else {}


def identity_from_config(cfg: Dict[str, Any]) -> BrowserIdentity:
    """Read a stored config leniently: a value that would not pass the
    connection form today (saved before validation existed, or edited by
    hand) is dropped rather than sent to a site or allowed to break the
    launch. Each field stands alone, so one bad value costs only itself."""
    from pydantic import ValidationError
    from app.schemas.data_sources.configs import BrowserConfig

    def valid(**fields) -> Optional[BrowserConfig]:
        try:
            return BrowserConfig(**fields)
        except ValidationError:
            return None

    def text(key: str) -> str:
        v = cfg.get(key)
        parsed = valid(**{key: v}) if isinstance(v, str) else None
        return getattr(parsed, key) if parsed else ""

    size = valid(viewport_width=cfg.get("viewport_width"), viewport_height=cfg.get("viewport_height"))
    return BrowserIdentity(
        user_agent=text("user_agent"),
        locale=text("locale"),
        timezone_id=text("timezone_id"),
        viewport=(size.viewport_width, size.viewport_height) if size and size.viewport_width else None,
        stealth=cfg.get("stealth") is True,
    )


def browser_connections_for(data_sources) -> List[BrowserConnection]:
    """Every browser connection among `data_sources`, in attachment order.
    A connection attached through two agents is listed once."""
    found: Dict[str, BrowserConnection] = {}
    for ds in (data_sources or []):
        for conn in (getattr(ds, "connections", None) or []):
            if getattr(conn, "type", None) != "browser":
                continue
            cfg = _config_dict(getattr(conn, "config", None) or {})
            cid = str(getattr(conn, "id", "") or "")
            key = cid or f"#{len(found)}"
            if key in found:
                continue
            found[key] = BrowserConnection(
                id=cid,
                patterns=tuple(cfg.get("url_patterns") or []),
                allow_downloads=bool(cfg.get("allow_downloads", True)),
                identity=identity_from_config(cfg),
            )
    return list(found.values())


def browser_connections(runtime_ctx: Dict[str, Any]) -> List[BrowserConnection]:
    report = runtime_ctx.get("report")
    return browser_connections_for(getattr(report, "data_sources", None))


def connection_for_url(connections: List[BrowserConnection], url: str) -> Optional[BrowserConnection]:
    """The connection whose allowlist covers `url`: each connection is its
    own target with its own identity, so a URL is opened with the settings of
    the connection that allows it (the first, when several do)."""
    for conn in connections:
        if url_matches_patterns(url, list(conn.patterns)):
            return conn
    return None


def browser_connection_for(data_sources) -> Optional[Tuple[List[str], bool]]:
    """(url_patterns, allow_downloads) of the first browser connection among
    `data_sources`, or None. Callers that open a URL should resolve the
    connection for that URL instead (`connection_for_url`)."""
    conns = browser_connections_for(data_sources)
    return (list(conns[0].patterns), conns[0].allow_downloads) if conns else None


def get_browser_connection(runtime_ctx: Dict[str, Any]) -> Optional[Tuple[List[str], bool]]:
    """Return (url_patterns, allow_downloads) from the report's first browser
    connection, or None if the report has none attached."""
    report = runtime_ctx.get("report")
    return browser_connection_for(getattr(report, "data_sources", None))


# ---------------------------------------------------------------------------
# Browser identity (per connection)
# ---------------------------------------------------------------------------
def _desktop_chrome_user_agent(browser_version: str) -> str:
    """The user agent a regular desktop Chrome of this exact build sends.
    Chrome freezes everything after the major version to 0.0.0, and the
    platform stays Linux because that is what the browser really runs on: a
    claimed platform that fonts, GPU and client hints contradict is itself a
    bot signal."""
    major = (browser_version or "").split(".")[0]
    major = major if major.isdigit() else "131"
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


def _languages_for(locale: str) -> Tuple[str, ...]:
    """navigator.languages for a locale: 'de-DE' -> ('de-DE', 'de')."""
    base = locale.split("-")[0]
    return (locale, base) if base and base != locale else (locale,)


def _identity_viewport(identity: BrowserIdentity) -> Optional[Dict[str, int]]:
    return {"width": identity.viewport[0], "height": identity.viewport[1]} if identity.viewport else None


STEALTH_DEFAULT_LOCALE = "en-US"


def _identity_context_kwargs(identity: BrowserIdentity, browser_version: str) -> Dict[str, Any]:
    """Playwright context options for a connection's identity. Nothing is
    set for an unconfigured connection, so its browser is exactly what it
    was before identities existed."""
    kwargs: Dict[str, Any] = {}
    if identity.user_agent:
        kwargs["user_agent"] = identity.user_agent
    if identity.locale:
        kwargs["locale"] = identity.locale
    if identity.timezone_id:
        kwargs["timezone_id"] = identity.timezone_id
    if identity.stealth:
        # A headless build names itself in the user agent and has no
        # language; a stealth browser must claim neither.
        kwargs.setdefault("user_agent", _desktop_chrome_user_agent(browser_version))
        kwargs.setdefault("locale", STEALTH_DEFAULT_LOCALE)
    return kwargs


def _stealth_request_headers(locale: str) -> Dict[str, str]:
    """Chrome lists the base language after the regional one
    ('fr-FR,fr;q=0.9'); a Playwright locale alone sends just 'fr-FR', which
    disagrees with navigator.languages. Applied by the request guard, since
    the locale emulation overrides a context-level header."""
    langs = _languages_for(locale)
    return {"accept-language": ",".join(l if i == 0 else f"{l};q=0.{10 - i}" for i, l in enumerate(langs))}


async def _apply_stealth(context, locale: str) -> None:
    """Patch the automation tells a page script can read (navigator.webdriver,
    missing plugins, the headless WebGL vendor, ...), coherent with the
    context's language. The user agent is left to the browser context, which
    already sets it for headers and script alike: the library would otherwise
    try to parse a Chrome version out of whatever string the admin chose."""
    from playwright_stealth import Stealth

    await Stealth(
        navigator_user_agent=False,
        sec_ch_ua=False,
        navigator_languages_override=_languages_for(locale),
        navigator_platform_override="Linux x86_64",
    ).apply_stealth_async(context)


# ---------------------------------------------------------------------------
# Session manager
# ---------------------------------------------------------------------------
class BrowserSession:
    def __init__(self, session_id: str, patterns: List[str], allow_downloads: bool):
        self.session_id = session_id
        self.patterns = patterns
        self.allow_downloads = allow_downloads
        self.playwright = None
        self.browser = None
        self.context = None
        self.page = None
        self.last_used = time.monotonic()
        self._host_cache: Dict[Any, bool] = {}
        self.pending_downloads: List[dict] = []
        # Saves still in flight (a download is written to the report's file
        # store asynchronously); drained before a tool reports its result.
        self.download_tasks: set = set()
        self._downloads_wired = False
        self._download_ctx: Optional[Dict[str, Any]] = None
        # The page's own API calls in flight (fetch/XHR to an allowlisted
        # URL): a portal that builds a file from an API response hands it
        # over only once that call returns.
        self.inflight_fetches: set = set()
        # Files received and not yet written to the report: (name, bytes, mime).
        self.received_files: List[tuple] = []
        self.scope = None
        self.preview = None
        self.frame = None
        self.action_lock = asyncio.Lock()
        # Keep connector pages across turns, but reclaim them only after all
        # executions using them have finished (including exceptional exits).
        self.active_execution_ids = set()
        self.egress = None  # RenderEgressProxy when no environment proxy applies
        # The connection this browser belongs to and the identity it was
        # launched with. Each connection gets its own browser: cookies and
        # identity never cross from one target to another.
        self.connection_id: str = ""
        self.identity: BrowserIdentity = BrowserIdentity()
        # Headers the request guard sets on every request it lets through.
        self.request_headers: Dict[str, str] = {}

    def touch(self):
        self.last_used = time.monotonic()


class BrowserSessionManager:
    """Process-wide registry of report browser sessions. One context per report;
    idle sessions are evicted and there is a hard concurrency cap."""

    def __init__(self):
        self._sessions: Dict[str, BrowserSession] = {}
        # Ids of sessions that were closed (idle, revoked, report done). They
        # stay dead: never re-pointed at another browser by the fallback below.
        self._retired: set = set()
        self._lock = asyncio.Lock()

    async def _evict_idle(self):
        now = time.monotonic()
        stale = [sid for sid, s in self._sessions.items()
                 if not s.preview and not s.active_execution_ids and now - s.last_used > SESSION_TTL_S]
        for sid in stale:
            await self._close(sid)

    async def _close(self, session_id: str):
        s = self._sessions.pop(session_id, None)
        if not s:
            return
        self._retired.add(session_id)
        if s.preview:
            try:
                await s.preview.close()
            except Exception:
                pass
        for closer in (getattr(s, "context", None), getattr(s, "browser", None)):
            try:
                if closer:
                    await closer.close()
            except Exception:
                pass
        try:
            if s.playwright:
                await s.playwright.stop()
        except Exception:
            pass
        if getattr(s, "egress", None) is not None:
            try:
                await s.egress.__aexit__(None, None, None)
            except Exception:
                pass

    async def close_session(self, session_id: str):
        """Close one session by id (the sandbox's per-run browser)."""
        async with self._lock:
            await self._close(session_id)

    async def close_report(self, report_id: str):
        for sid, s in list(self._sessions.items()):
            if sid == str(report_id) or (s.scope and s.scope[2] == str(report_id)):
                await self._close(sid)

    async def close_preview(self, runtime_ctx):
        for sid, s in list(self._sessions.items()):
            if s.preview and s.scope == self.scope_for(runtime_ctx):
                await self._close(sid)

    def get(self, session_id: str, runtime_ctx=None, *, strict=False) -> Optional[BrowserSession]:
        s = self._sessions.get(session_id)
        if s is None and runtime_ctx is not None and session_id not in self._retired:
            # A model that names a session id it made up (or one from before a
            # restart) means the browser it has open: when this scope has
            # exactly one connector session, that is the one. A closed
            # session's id is not made up: it stays closed.
            scope = self.scope_for(runtime_ctx, internal=False)
            own = [x for x in self._sessions.values() if not x.preview and x.scope is not None and x.scope == scope]
            if len(own) == 1:
                s = own[0]
        if s and s.scope is not None and (runtime_ctx is None or s.scope != self.scope_for(runtime_ctx, internal=s.preview is not None)):
            if strict:
                raise PermissionError("This session cannot be used in the current scope")
            return None
        if s:
            s.touch()
            self._track_execution(s, runtime_ctx)
        return s

    @staticmethod
    def _track_execution(session, runtime_ctx):
        execution_id = (runtime_ctx or {}).get("agent_execution_id")
        if not session.preview and execution_id:
            session.active_execution_ids.add(str(execution_id))

    @staticmethod
    def scope_for(ctx, *, internal=True):
        # Connector browsers keep their authorized report session across turns;
        # an internal preview belongs only to the execution that opened it.
        # A sub-agent gets its own connector browser, kept across its own turns:
        # parallel children (and the parent) never drive the same page.
        execution = str(ctx.get("agent_execution_id") or "") if internal else ""
        sub_agent = "" if internal else str(ctx.get("sub_agent_id") or "")
        return tuple(str(getattr(ctx.get(k), "id", "")) for k in ("organization", "user", "report")) + (
            execution or (f"sub_agent:{sub_agent}" if sub_agent else ""),)

    async def close_execution(self, execution_id):
        for sid, s in list(self._sessions.items()):
            if s.preview and s.scope and s.scope[-1] == str(execution_id):
                await self._close(sid)
            elif str(execution_id) in s.active_execution_ids:
                s.active_execution_ids.discard(str(execution_id))
                s.touch()

    async def open(self, report_id: str, patterns: List[str], allow_downloads: bool, *, runtime_ctx=None,
                   preview=None, viewport=None, connection: Optional[BrowserConnection] = None) -> BrowserSession:
        """Open (or reuse) a browser session.

        `connection` carries the allowlisted target this session browses and
        the identity it presents; a scope keeps one session per connection.
        `viewport` is the caller's per-call window size and wins over the
        connection's own."""
        from playwright.async_api import async_playwright

        identity = connection.identity if connection is not None and not preview else BrowserIdentity()
        connection_id = connection.id if connection is not None else ""
        scope = self.scope_for(runtime_ctx, internal=preview is not None) if runtime_ctx else None
        session_id = str(uuid4()) if scope else str(report_id)
        async with self._lock:
            await self._evict_idle()
            existing = next((s for s in self._sessions.values()
                             if scope and s.scope == scope and not s.preview
                             and s.connection_id == connection_id), None) if not preview else None
            if not scope:
                existing = self._sessions.get(session_id)
            if existing and existing.identity != identity:
                # The admin changed how this connection presents itself. An
                # identity is fixed when a browser context is created, so the
                # old browser is retired rather than patched half-way.
                await self._close(existing.session_id)
                existing = None
            if existing:
                existing.touch()
                self._track_execution(existing, runtime_ctx)
                existing.patterns = patterns  # pick up config edits
                existing.allow_downloads = allow_downloads
                if viewport and existing.page is not None:
                    await existing.page.set_viewport_size(viewport)
                return existing
            if len(self._sessions) >= MAX_CONCURRENT_SESSIONS:
                idle = [s for s in self._sessions.values() if not s.preview and not s.active_execution_ids]
                if not idle:
                    raise RuntimeError("Browser capacity is busy with active sessions; retry when a session is available")
                await self._close(min(idle, key=lambda s: s.last_used).session_id)

            s = BrowserSession(session_id, patterns, allow_downloads)
            s.scope = scope
            s.preview = preview
            s.connection_id = connection_id
            s.identity = identity
            self._track_execution(s, runtime_ctx)
            self._sessions[session_id] = s
            try:
                s.playwright = await async_playwright().start()
                launch_kwargs: Dict[str, Any] = {"headless": True}
                exe = (chromium_executable(full=True) if identity.stealth else None) or chromium_executable()
                if exe:
                    launch_kwargs["executable_path"] = exe
                if identity.stealth:
                    # Without this Chromium itself sets navigator.webdriver.
                    launch_kwargs.setdefault("args", []).append("--disable-blink-features=AutomationControlled")
                # An artifact preview reaches only the deployment's own origin.
                # On a self-hosted install with a private CA, an operator may pin
                # that CA's SPKI so Chromium trusts exactly that cert -- not any
                # cert, which would let a MITM forge the page the agent verifies,
                # and unlike a blanket bypass it is off unless explicitly set.
                if preview:
                    pins = _preview_cert_spki_pins()
                    if pins:
                        launch_kwargs.setdefault("args", []).append(
                            "--ignore-certificate-errors-spki-list=" + ",".join(pins)
                        )
                proxy = _proxy_from_env()
                if proxy:
                    # The deployment's egress proxy resolves names and is the
                    # control point; the route guard below still applies.
                    launch_kwargs["proxy"] = proxy
                elif not preview:
                    # Route handlers never see redirect hops; this local proxy
                    # does, and pins each connection to a validated address.
                    # (An internal artifact preview only ever reaches the
                    # app's own origin — its route handler fulfils or aborts
                    # everything else — so it needs no proxy.)
                    s.egress = RenderEgressProxy(browser_egress_decider(s), label="browser tool")
                    await s.egress.__aenter__()
                    launch_kwargs.update(s.egress.launch_kwargs())
                s.browser = await s.playwright.chromium.launch(**launch_kwargs)
                ctx_kwargs: Dict[str, Any] = {
                    "viewport": viewport or _identity_viewport(identity) or DEFAULT_VIEWPORT,
                    "accept_downloads": allow_downloads,
                    "service_workers": "block" if preview else "allow",
                }
                ctx_kwargs.update(_identity_context_kwargs(identity, getattr(s.browser, "version", "") or ""))
                # General browsing may reach arbitrary external origins; trust an
                # untrusted cert there only behind the dev flag, never for a
                # preview (which pins its own CA above instead). See the helpers.
                if not preview and _ignore_https_errors_dev_flag():
                    ctx_kwargs["ignore_https_errors"] = True
                s.context = await s.browser.new_context(**ctx_kwargs)
                if identity.stealth:
                    await _apply_stealth(s.context, ctx_kwargs["locale"])
                    s.request_headers = _stealth_request_headers(ctx_kwargs["locale"])
                await self._install_guard(s)
                if preview:
                    await s.context.route("**/*", preview.route)
                    await s.context.route_web_socket("**/*", lambda ws: ws.close())
                s.page = await s.context.new_page()
                return s
            except BaseException:
                await self._close(session_id)
                raise

    async def _install_guard(self, s: BrowserSession):
        """Confine every request to the allowlist; refuse link-local always and
        non-public hosts that were not explicitly allowlisted."""
        async def proceed(route, request):
            if s.request_headers:
                await route.continue_(headers={**request.headers, **s.request_headers})
            else:
                await route.continue_()

        async def handler(route, request):
            url = request.url
            host = urlparse(url).hostname or ""
            try:
                if _is_link_local_literal(host):
                    await route.abort()
                    return
                allowed = url_matches_patterns(url, s.patterns)
                if allowed:
                    # Allowlisted is not a pass for metadata: admin tier.
                    if await asyncio.to_thread(_host_ok, host, Policy.ADMIN, s._host_cache):
                        await proceed(route, request)
                    else:
                        await route.abort()
                    return
                # Not allowlisted: permit only if it is a public host (lets a
                # page pull public CDN assets and embed public iframes such
                # as reCAPTCHA) and never for a top-level page.
                if _is_top_level_document(request):
                    await route.abort()
                    return
                if await asyncio.to_thread(_host_is_public, host, s._host_cache):
                    await proceed(route, request)
                else:
                    await route.abort()
            except Exception:
                try:
                    await route.abort()
                except Exception:
                    pass

        await s.context.route("**/*", handler)

    async def track_downloads(self, s: BrowserSession, runtime_ctx: Dict[str, Any]):
        """Capture every file the session's browser receives. Wired on the
        CONTEXT, not just the main page: sites commonly deliver a PDF by
        opening it in a new tab (``window.open`` of a ``blob:`` URL or a
        ``target=_blank`` link), and headless Chromium turns that tab into a
        download that a main-page listener never sees.

        The listener only keeps the bytes. Writing them to the report happens
        in collect_downloads, called by the browser tool that is running: a
        portal can take half a minute to hand a file over, and a save that
        lands after the tool returned must not share the agent's database
        session with whatever runs next."""
        if not s.allow_downloads or s.context is None:
            return
        # Saves go to the current turn's report and completion.
        s._download_ctx = runtime_ctx
        if s._downloads_wired:
            return
        s._downloads_wired = True

        async def on_download(download):
            try:
                path = await download.path()
                if not path:
                    return
                with open(path, "rb") as fh:
                    raw = fh.read()
                fname = download.suggested_filename or "download"
                s.received_files.append((fname, raw, _guess_content_type(fname)))
            except Exception as e:
                logger.warning("browser download capture failed: %s", e)

        def on_download_event(download):
            task = asyncio.create_task(on_download(download))
            s.download_tasks.add(task)
            task.add_done_callback(s.download_tasks.discard)

        def wire(page):
            page.on("download", on_download_event)

        for page in s.context.pages:
            wire(page)
        s.context.on("page", wire)

        def on_request(request):
            try:
                if request.resource_type in ("fetch", "xhr") and url_matches_patterns(request.url, s.patterns):
                    s.inflight_fetches.add(request)
            except Exception:
                pass

        def on_request_done(request):
            s.inflight_fetches.discard(request)

        s.context.on("request", on_request)
        s.context.on("requestfinished", on_request_done)
        s.context.on("requestfailed", on_request_done)


# Module singleton.
session_manager = BrowserSessionManager()


def mark_action(s: "BrowserSession") -> set:
    """Requests already in flight before an action; settle_downloads waits
    only for the ones the action itself starts."""
    return set(getattr(s, "inflight_fetches", None) or ())


async def settle_downloads(s: "BrowserSession", wait_s: float = DOWNLOAD_SETTLE_S,
                           before: Optional[set] = None) -> None:
    """Let an action's file arrive before the tool reports. A click on
    "download" commonly calls the site's API first and hands the file over
    when that call returns -- seconds, or tens of seconds for a large PDF --
    so wait (capped) for the requests the action started, then briefly for a
    download to begin, then for its bytes."""
    if not getattr(s, "allow_downloads", False):
        return
    start = time.monotonic()
    hard_deadline = start + (PAGE_FETCH_WAIT_S if (wait_s > 0 and before is not None) else wait_s)
    while time.monotonic() < hard_deadline:
        if s.download_tasks or s.received_files:
            break
        # The site may first fetch a token (e.g. reCAPTCHA) and only then
        # request the file, so keep watching for the whole short window and
        # extend it while a request this action started is still loading.
        loading = before is not None and bool(s.inflight_fetches - before)
        if not loading and time.monotonic() - start >= wait_s:
            break
        await asyncio.sleep(0.1)
    tasks = list(s.download_tasks)
    if tasks:
        await asyncio.wait(tasks, timeout=DOWNLOAD_SAVE_TIMEOUT_S)


async def collect_downloads(s: "BrowserSession", runtime_ctx: Dict[str, Any]) -> List[dict]:
    """Save the files received since the last browser tool reported (late
    arrivals included) into the report, in this tool's own context, and add
    them to s.pending_downloads. Returns the full list to report."""
    while getattr(s, "received_files", None):
        fname, raw, ctype = s.received_files.pop(0)
        file_id = await save_download(runtime_ctx, raw, fname, ctype)
        if file_id:
            s.pending_downloads.append({"file_id": file_id, "filename": fname})
    return s.pending_downloads


def pending_file_request(s: "BrowserSession", before: Optional[set] = None) -> Optional[str]:
    """URL of a request the action started that is still loading, if any."""
    live = (getattr(s, "inflight_fetches", None) or set()) - (before or set())
    for req in live:
        try:
            return req.url
        except Exception:
            continue
    return None


async def follow_new_tab(s: "BrowserSession", pages_before: List[Any]) -> Optional[str]:
    """If the last action opened a new tab that holds a page, make it the
    session's page (the agent otherwise keeps reading the old tab and never
    sees what it opened) and return its URL. Tabs that only carried a download
    are left blank by Chromium; close them."""
    if s.context is None:
        return None
    opened = [p for p in s.context.pages if p not in pages_before]
    followed = None
    for page in opened:
        url = page.url or ""
        if url.startswith("blob:"):
            # A full Chromium renders a blob PDF in a viewer tab instead of
            # downloading it; the bytes are only readable from inside that tab.
            await _save_blob_tab(s, page)
            continue
        if url.startswith(("http://", "https://")):
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=ACTION_TIMEOUT_MS)
            except Exception:
                pass
            if await capture_displayed_file(s, page):
                try:
                    await page.close()
                except Exception:
                    pass
                continue
            s.page = page
            followed = page.url
        elif url in ("", "about:blank"):
            try:
                await page.close()
            except Exception:
                pass
    return followed


_BLOB_READ_JS = """async (url) => {
  const r = await fetch(url);
  const b = await r.blob();
  const buf = new Uint8Array(await b.arrayBuffer());
  let bin = "";
  for (let i = 0; i < buf.length; i += 0x8000) {
    bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  }
  return {type: b.type || "", data: btoa(bin)};
}"""


async def _save_page_document(s: "BrowserSession", page) -> bool:
    """Save the file a tab is displaying (re-fetched from inside the tab, so a
    blob: URL and the page's cookies both work). True if a file was saved."""
    if not s.allow_downloads or s._download_ctx is None:
        return False
    try:
        import base64
        got = await page.evaluate(_BLOB_READ_JS, page.url)
        raw = base64.b64decode(got.get("data") or "")
        if not raw:
            return False
        ctype = (got.get("type") or "").split(";")[0].strip() or "application/octet-stream"
        name = urlparse(page.url).path.rsplit("/", 1)[-1] or "download"
        if page.url.startswith("blob:"):
            name = name[:36]
        ext = mimetypes.guess_extension(ctype) or ""
        fname = name if (not ext or name.lower().endswith(ext)) else name + ext
        s.received_files.append((fname, raw, ctype))
        return True
    except Exception as e:
        logger.warning("browser: capture of displayed file failed: %s", e)
        return False


async def _save_blob_tab(s: "BrowserSession", page) -> None:
    try:
        await _save_page_document(s, page)
    finally:
        try:
            await page.close()
        except Exception:
            pass


async def capture_displayed_file(s: "BrowserSession", page) -> bool:
    """A full (non-headless-shell) Chromium shows a PDF in its built-in viewer
    instead of downloading it, and the viewer has no accessibility tree for
    the agent to read. When the tab holds a PDF, save it as a report file."""
    try:
        ctype = await page.evaluate("document.contentType")
    except Exception:
        return False
    if (ctype or "").lower() != "application/pdf":
        return False
    return await _save_page_document(s, page)


def is_download_navigation_error(exc: BaseException) -> bool:
    """``page.goto`` raises this when the URL is a file (e.g. a PDF in headless
    Chromium) rather than a page: the navigation became a download."""
    return "Download is starting" in str(exc)





# ---------------------------------------------------------------------------
# File persistence helpers
# ---------------------------------------------------------------------------
import mimetypes


def _guess_content_type(filename: str) -> str:
    ct, _ = mimetypes.guess_type(filename)
    return ct or "application/octet-stream"


async def save_bytes(runtime_ctx: Dict[str, Any], data: bytes, filename: str, content_type: str):
    """Persist bytes as a report File, tagged to the current completion (so a
    screenshot shows inline in chat rather than in the composer tray)."""
    try:
        from app.services.file_service import FileService
        report = runtime_ctx.get("report")
        system = runtime_ctx.get("system_completion")
        return await FileService().save_bytes_as_file(
            db=runtime_ctx.get("db"),
            content=data,
            filename=filename,
            content_type=content_type,
            current_user=runtime_ctx.get("user"),
            organization=runtime_ctx.get("organization"),
            report_id=str(report.id) if report else None,
            completion_id=str(system.id) if system is not None else None,
        )
    except Exception as e:
        logger.warning("browser: save file failed: %s", e)
        return None


def screenshot_answer_hint(file_id: Optional[str], runtime_ctx: Dict[str, Any]) -> str:
    """How the answer shows or cites a screenshot (app/ai/citations.py), told
    where the model reads the result: the tool step is folded away in a finished
    run, so without this the model says "here is the page" and shows nothing."""
    if not file_id:
        return ""
    platform = (runtime_ctx.get("platform") or "").lower()
    if platform == "whatsapp":
        return (
            f". The user has NOT received this screenshot (file_id {file_id}). If they asked to see the page, "
            "call attach_file with that file_id (no connection_id)."
        )
    cite = f"cite a finding you read off it with {{{{cite:{file_id[:8]}}}}}"
    if platform:  # a chat channel lists sources as footnotes and draws no figure
        return f". The user does not see this screenshot. In your final answer, {cite}."
    return (
        ". The user does not see this screenshot. In your final chat answer (never in a doc or app), "
        f"if they asked to see the page, show it with a line holding only {{{{show:{file_id[:8]}}}}}; {cite}. "
        "Do not show a screenshot you took only for your own checks."
    )


_TABULAR_EXTS = {"csv", "tsv", "xlsx", "xls", "json"}


async def save_download(runtime_ctx: Dict[str, Any], data: bytes, filename: str, content_type: str) -> Optional[str]:
    """Persist a file the browser received as a report session file -- the
    same kind a SharePoint / Drive read_file materializes: linked to the
    report (so read_file, grep_files and attach_file resolve it in this very
    turn) but agent-owned, so it stays out of the user's attachment tray until
    the agent attaches it with attach_file. Returns the file id, or None."""
    from app.ai.tools.implementations._file_tool_common import attach_drive_file_to_session

    # The browser access check swaps ctx["report"] for a verified stub; the
    # link has to land on the agent's own report object, which is what
    # read_file and the tool catalog look at for the rest of the turn.
    ctx = dict(runtime_ctx)
    agent_report = runtime_ctx.get("agent_report")
    report = runtime_ctx.get("report")
    if agent_report is not None and str(getattr(agent_report, "id", "")) == str(getattr(report, "id", "")):
        ctx["report"] = agent_report
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    try:
        return await attach_drive_file_to_session(
            ctx, filename=filename, content_bytes=data, mime_type=content_type,
            source_kind="connector",
            # Spreadsheets join the inspect_data roster; documents (PDF,
            # Word...) are read with read_file, as SharePoint originals are.
            analysis=ext in _TABULAR_EXTS,
        )
    except Exception as e:
        logger.warning("browser: save download failed: %s", e)
        return None


def downloads_hint(downloads: Optional[List[dict]]) -> str:
    """One line telling the model what it now holds and how to use it."""
    if not downloads:
        return ""
    ids = ", ".join(f"{d['filename']} (file_id {d['file_id']})" for d in downloads)
    return (f" Received and saved as a working file of this conversation (NOT yet attached "
            f"to the report): {ids}. Read it with read_file(file_id=...), leaving "
            f"connection_id empty. To attach it to the report for the user, call "
            f"attach_file(file_ids=[...]) with no connection_id.")


# ---------------------------------------------------------------------------
# Snapshot + redaction
# ---------------------------------------------------------------------------
async def _blank_secret_inputs(page) -> Any:
    """Temporarily blank secret-shaped inputs; returns a token to restore them.
    Runs entirely in-page so there is no window where a value is exposed to us."""
    js = """
    (sel) => {
      const nodes = Array.from(document.querySelectorAll(sel));
      const saved = nodes.map((n, i) => { const v = n.value; n.value = ''; n.setAttribute('data-bow-redacted','1'); return v; });
      window.__bowSecretNodes = nodes;
      return saved.length;
    }
    """
    try:
        return await page.evaluate(js, _SECRET_INPUT_SELECTOR)
    except Exception:
        return 0


async def _restore_secret_inputs(page, saved_values):
    js = """
    (vals) => {
      const nodes = window.__bowSecretNodes || [];
      nodes.forEach((n, i) => { if (vals && vals[i] !== undefined) n.value = vals[i]; n.removeAttribute('data-bow-redacted'); });
      window.__bowSecretNodes = null;
    }
    """
    try:
        await page.evaluate(js, saved_values)
    except Exception:
        pass


_INTERACTIVE_RE = re.compile(r"^\s*-\s+(button|checkbox|textbox|link|combobox|radio)\b")
# The badge's own footer links are not something to act on.
_BADGE_LINK_RE = re.compile(r'^\s*-\s+link\s+"(privacy|terms)"', re.I)


def _collapse_passive_captcha_badges(snap: str) -> str:
    """An invisible reCAPTCHA (v3 / invisible v2) embeds a 'protected by
    reCAPTCHA' badge iframe on pages that are fully usable. In the raw tree it
    reads like a wall, and agents stop at it instead of clicking the page's own
    controls. Collapse an iframe whose whole subtree is that badge text (no
    checkbox, button or link to act on) into one line that says what it is. A
    real challenge has controls and is left untouched; detect_block still
    reports a challenge page."""
    lines = snap.splitlines()
    out: List[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        m = re.match(r"^(\s*)-\s+iframe\b", ln)
        if not m:
            out.append(ln)
            i += 1
            continue
        indent = len(m.group(1))
        j = i + 1
        while j < len(lines) and (len(lines[j]) - len(lines[j].lstrip(" "))) > indent:
            j += 1
        sub = lines[i + 1:j]
        text = " ".join(sub)
        if sub and re.search(r"protected by", text, re.I) and re.search(r"recaptcha", text, re.I) \
                and not any(_INTERACTIVE_RE.match(x) and not _BADGE_LINK_RE.match(x) for x in sub):
            ref = re.search(r"\[ref=[^\]]+\]", ln)
            out.append(" " * indent + f"- iframe {ref.group(0) if ref else ''}: "
                       "reCAPTCHA badge (passive; not a challenge, the page's controls work)")
        else:
            out.extend(lines[i:j])
        i = j
    return "\n".join(out)


async def build_snapshot(page, *, full: bool = False, max_chars: int = 8000, root=None) -> Tuple[str, bool]:
    """Return (snapshot_text, truncated). Secret-shaped input values are blanked
    for the duration of the snapshot so they never appear in the tree."""
    saved = None
    try:
        saved = await page.evaluate(
            """(sel) => { const ns=[...document.querySelectorAll(sel)]; window.__bowS=ns; return ns.map(n=>{const v=n.value; n.value=''; return v;}); }""",
            _SECRET_INPUT_SELECTOR,
        )
    except Exception:
        saved = None
    try:
        snap = await (root if root is not None else page.locator("body")).aria_snapshot(mode="ai")
    except Exception:
        try:
            snap = await (root if root is not None else page.locator("body")).aria_snapshot()
        except Exception:
            snap = ""
    finally:
        if saved is not None:
            try:
                await page.evaluate(
                    """(vals) => { const ns=window.__bowS||[]; ns.forEach((n,i)=>{ if(vals&&vals[i]!==undefined) n.value=vals[i]; }); window.__bowS=null; }""",
                    saved,
                )
            except Exception:
                pass

    snap = _collapse_passive_captcha_badges(snap)

    if not full:
        # Drop pure structural containers with no accessible name to shrink the tree.
        # Their children move up one level per dropped ancestor, so the filtered
        # tree keeps the real nesting (a dropped list after an alert must not put
        # its items under that alert).
        lines = []
        dropped = []  # indents of the dropped containers enclosing the current line
        for ln in snap.splitlines():
            stripped = ln.strip()
            indent = len(ln) - len(ln.lstrip(" "))
            while dropped and indent <= dropped[-1]:
                dropped.pop()
            if re.fullmatch(r'-\s+(generic|group|paragraph|list|listitem)\s+\[ref=[^\]]+\]:?', stripped):
                dropped.append(indent)
                continue
            lines.append(ln[min(indent, 2 * len(dropped)):] if stripped else ln)
        snap = "\n".join(lines)

    truncated = False
    if len(snap) > max_chars:
        snap = snap[:max_chars] + "\n… (snapshot truncated)"
        truncated = True
    return snap, truncated


async def mask_secrets_style(page):
    """Apply visual masking to secret inputs before a screenshot."""
    try:
        await page.add_style_tag(content=(
            _SECRET_INPUT_SELECTOR
            + " { -webkit-text-security: disc !important; text-security: disc !important; }"
        ))
    except Exception:
        pass


async def detect_block(page) -> Optional[str]:
    """Best-effort: is the current page an auth/captcha wall?"""
    try:
        text = (await page.locator("body").inner_text(timeout=2000))[:4000]
    except Exception:
        return None
    if _CAPTCHA_HINT_RE.search(text):
        return "captcha"
    # Require both a password-ish field AND login language to avoid false positives
    try:
        has_pwd = await page.locator("input[type=password]").count() > 0
    except Exception:
        has_pwd = False
    if has_pwd and _AUTH_HINT_RE.search(text):
        return "authentication"
    return None
