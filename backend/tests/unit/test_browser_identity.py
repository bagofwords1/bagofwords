"""A browser connection's identity: what its sites actually see.

Contract (docs/design/browser-tools.md, "Browser identity"):

* identity (user agent, locale, time zone, window size, stealth) is set by an
  admin on the connection and is what the site observes -- in the request
  headers and from page script alike;
* an unconfigured connection browses exactly as before;
* stealth removes the tells of an automated headless browser without claiming
  anything the browser is not;
* a URL is opened by the connection that allows it, so two connections on one
  report never share an identity or a browser;
* a stored value the form would refuse today is dropped, never sent.

The site-facing tests drive a real Chromium against a local page that records
the request it received and reports what its script can read.
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.ai.tools.implementations._browser_common import (
    BrowserConnection,
    BrowserSessionManager,
    browser_connections_for,
    chromium_executable,
    connection_for_url,
    identity_from_config,
)
from app.ai.tools.implementations.browser_extract import focus_on_query
from app.schemas.data_sources.configs import BrowserConfig

_PAGE = b"""<!doctype html><title>probe</title><body><script>
window.__probe = {
  webdriver: navigator.webdriver, userAgent: navigator.userAgent, language: navigator.language,
  languages: navigator.languages, plugins: navigator.plugins.length,
  timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  width: window.innerWidth, height: window.innerHeight,
  brands: navigator.userAgentData ? navigator.userAgentData.brands.map(b => b.brand) : [],
};
</script></body>"""


class _Site:
    """A local page that remembers the headers of the last request for it."""

    def __init__(self):
        site = self
        self.headers: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.startswith("/probe"):
                    site.headers = {k.lower(): v for k, v in self.headers.items()}
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(_PAGE)

            def log_message(self, *a):
                pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()


@pytest.fixture()
def site():
    s = _Site()
    yield s
    s.close()


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            kw = {"headless": True}
            if chromium_executable():
                kw["executable_path"] = chromium_executable()
            p.chromium.launch(**kw).close()
        return True
    except Exception:
        return False


needs_chromium = pytest.mark.skipif(not _chromium_available(), reason="Chromium is not available")


def _connection(site, config: dict, cid: str = "c1") -> BrowserConnection:
    return BrowserConnection(id=cid, patterns=(f"{site.base}/**",), identity=identity_from_config(config))


def _visit(site, config: dict, *, viewport=None) -> dict:
    """What the site observes when a connection with `config` opens it."""
    async def main():
        mgr = BrowserSessionManager()
        conn = _connection(site, config)
        s = await mgr.open("r1", list(conn.patterns), False, connection=conn, viewport=viewport)
        try:
            await s.page.goto(f"{site.base}/probe", wait_until="load")
            return await s.page.evaluate("window.__probe")
        finally:
            await mgr.close_session(s.session_id)

    js = asyncio.run(main())
    return {"js": js, "headers": dict(site.headers)}


# ---------------------------------------------------------------------------
# What the site sees
# ---------------------------------------------------------------------------
@needs_chromium
@pytest.mark.parametrize("config", [
    {"user_agent": "Mozilla/5.0 (compatible; AcmeAnalyticsBot/1.0; +https://acme.example/bot)",
     "locale": "de-DE", "timezone_id": "Europe/Berlin", "viewport_width": 1440, "viewport_height": 800},
    {"user_agent": "ReportingAgent/2 (ops@example.org)", "locale": "ja-JP", "timezone_id": "Asia/Tokyo",
     "viewport_width": 800, "viewport_height": 600},
], ids=["de", "ja"])
def test_site_sees_the_identity_configured_on_the_connection(site, config):
    got = _visit(site, config)
    assert got["headers"]["user-agent"] == config["user_agent"]
    assert got["js"]["userAgent"] == config["user_agent"]
    assert got["headers"]["accept-language"].startswith(config["locale"])
    assert got["js"]["language"] == config["locale"]
    assert got["js"]["timeZone"] == config["timezone_id"]
    assert (got["js"]["width"], got["js"]["height"]) == (config["viewport_width"], config["viewport_height"])


@needs_chromium
def test_unconfigured_connection_keeps_the_browsers_own_identity(site):
    """No identity configured: nothing about the browser is rewritten, so
    existing connections behave exactly as they did."""
    got = _visit(site, {})
    assert got["headers"]["user-agent"] == got["js"]["userAgent"]
    assert "Chrome" in got["js"]["userAgent"]
    assert (got["js"]["width"], got["js"]["height"]) == (1280, 900)
    # The default browser is an automated one and says so; stealth is opt-in.
    assert got["js"]["webdriver"] is True


@needs_chromium
@pytest.mark.parametrize("extra, languages", [
    ({}, ["en-US", "en"]),
    ({"locale": "fr-FR", "timezone_id": "Europe/Paris"}, ["fr-FR", "fr"]),
], ids=["defaults", "with-locale"])
def test_stealth_removes_the_automation_tells_and_stays_coherent(site, extra, languages):
    got = _visit(site, {"stealth": True, **extra})
    js, headers = got["js"], got["headers"]
    # The tells a bot check reads.
    assert js["webdriver"] is not True
    for value in (headers["user-agent"], js["userAgent"], headers.get("sec-ch-ua", ""), json.dumps(js["brands"])):
        assert "headless" not in value.lower()
    assert js["plugins"] > 0
    # Coherent: header and script tell the same story, in every channel.
    assert headers["user-agent"] == js["userAgent"]
    assert js["languages"] == languages
    assert [part.split(";")[0] for part in headers["accept-language"].split(",")] == languages
    if "timezone_id" in extra:
        assert js["timeZone"] == extra["timezone_id"]


@needs_chromium
def test_stealth_keeps_an_explicit_user_agent(site):
    """Stealth fills in what the admin left empty; it never overrides a
    user agent the admin chose."""
    ua = "Mozilla/5.0 (X11; Linux x86_64) AcmePortalClient/3"
    got = _visit(site, {"stealth": True, "user_agent": ua})
    assert got["headers"]["user-agent"] == ua == got["js"]["userAgent"]
    assert got["js"]["webdriver"] is not True


@needs_chromium
def test_a_per_call_viewport_wins_over_the_connections(site):
    got = _visit(site, {"viewport_width": 1440, "viewport_height": 800}, viewport={"width": 390, "height": 844})
    assert (got["js"]["width"], got["js"]["height"]) == (390, 844)


# ---------------------------------------------------------------------------
# One browser per connection
# ---------------------------------------------------------------------------
def _ctx(report_id="rep"):
    ns = lambda i: SimpleNamespace(id=i)  # noqa: E731
    return {"organization": ns("org"), "user": ns("user"), "report": ns(report_id), "agent_execution_id": "exec-1"}


@needs_chromium
def test_two_connections_on_one_report_get_separate_browsers_and_identities(site):
    """The reported gap: with two browser connections attached, only the
    first one's settings were ever used."""
    other = _Site()
    try:
        async def main():
            mgr = BrowserSessionManager()
            a = _connection(site, {"user_agent": "AgentA/1"}, "conn-a")
            b = _connection(other, {"user_agent": "AgentB/1"}, "conn-b")
            ctx = _ctx()
            try:
                sa = await mgr.open("rep", list(a.patterns), False, runtime_ctx=ctx, connection=a)
                sb = await mgr.open("rep", list(b.patterns), False, runtime_ctx=ctx, connection=b)
                again = await mgr.open("rep", list(a.patterns), False, runtime_ctx=ctx, connection=a)
                await sa.page.goto(f"{site.base}/probe")
                await sb.page.goto(f"{other.base}/probe")
                # Each browser is confined to its own connection's allowlist.
                crossed = True
                try:
                    await sa.page.goto(f"{other.base}/probe", timeout=5000)
                except Exception:
                    crossed = False
                return sa.session_id, sb.session_id, again.session_id, crossed
            finally:
                for sid in list(mgr._sessions):
                    await mgr.close_session(sid)

        sa, sb, again, crossed = asyncio.run(main())
        assert sa != sb
        assert again == sa  # a connection keeps its browser across calls
        assert site.headers["user-agent"] == "AgentA/1"
        assert other.headers["user-agent"] == "AgentB/1"
        assert crossed is False
    finally:
        other.close()


@needs_chromium
def test_editing_a_connections_identity_takes_effect_on_the_next_open(site):
    async def main():
        mgr = BrowserSessionManager()
        ctx = _ctx()
        seen = []
        try:
            for ua in ("Before/1", "After/2"):
                conn = _connection(site, {"user_agent": ua})
                s = await mgr.open("rep", list(conn.patterns), False, runtime_ctx=ctx, connection=conn)
                await s.page.goto(f"{site.base}/probe")
                seen.append(site.headers["user-agent"])
            return seen, len(mgr._sessions)
        finally:
            for sid in list(mgr._sessions):
                await mgr.close_session(sid)

    seen, open_sessions = asyncio.run(main())
    assert seen == ["Before/1", "After/2"]
    assert open_sessions == 1  # the old browser was retired, not leaked


# ---------------------------------------------------------------------------
# Which connection opens a URL
# ---------------------------------------------------------------------------
def _attached(*configs):
    """Data sources the way a report carries them: one connection each."""
    return [SimpleNamespace(connections=[SimpleNamespace(type="browser", id=f"id-{i}", config=cfg)])
            for i, cfg in enumerate(configs)]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)], ids=["portal-first", "wiki-first"])
def test_a_url_is_opened_by_the_connection_that_allows_it(order):
    configs = [
        {"url_patterns": ["https://portal.vendor.com/**"], "stealth": True},
        {"url_patterns": ["https://wiki.internal.corp/**"], "user_agent": "WikiBot/1"},
    ]
    conns = browser_connections_for(_attached(*[configs[i] for i in order]))
    portal = connection_for_url(conns, "https://portal.vendor.com/orders")
    wiki = connection_for_url(conns, "https://wiki.internal.corp/page")
    assert portal.identity.stealth is True and portal.identity.user_agent == ""
    assert wiki.identity.user_agent == "WikiBot/1" and wiki.identity.stealth is False
    assert connection_for_url(conns, "https://elsewhere.example/") is None


def test_a_connection_attached_through_two_agents_is_one_connection():
    conn = SimpleNamespace(type="browser", id="same", config={"url_patterns": ["https://x.example/**"]})
    sources = [SimpleNamespace(connections=[conn]), SimpleNamespace(connections=[conn])]
    assert len(browser_connections_for(sources)) == 1


@pytest.mark.parametrize("stored, kept, dropped", [
    ({"timezone_id": "Mars/Olympus", "user_agent": "Keep/1"}, {"user_agent": "Keep/1"}, ["timezone_id"]),
    ({"user_agent": "two\nlines", "locale": "de-DE"}, {"locale": "de-DE"}, ["user_agent"]),
    ({"locale": "not a locale", "timezone_id": "Asia/Tokyo"}, {"timezone_id": "Asia/Tokyo"}, ["locale"]),
    ({"viewport_width": 99999, "viewport_height": 800, "user_agent": "Keep/2"}, {"user_agent": "Keep/2"}, ["viewport"]),
    ({"viewport_width": 800, "locale": "en-GB"}, {"locale": "en-GB"}, ["viewport"]),
])
def test_a_stored_value_the_form_would_refuse_is_dropped_alone(stored, kept, dropped):
    """Configs saved before validation existed must not break the browser
    or reach a site; one bad value costs only itself."""
    identity = identity_from_config(stored)
    for key, value in kept.items():
        assert getattr(identity, key) == value
    for key in dropped:
        assert not getattr(identity, key)


def test_stealth_needs_an_explicit_true():
    for value in ("true", 1, "yes", None):
        assert identity_from_config({"stealth": value}).stealth is False
    assert identity_from_config({"stealth": True}).stealth is True


# ---------------------------------------------------------------------------
# What the connection form accepts
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bad", [
    {"timezone_id": "Mars/Olympus"},
    {"timezone_id": "Berlin"},
    {"user_agent": "line one\nX-Injected: 1"},
    {"user_agent": "caf\u00e9-bot"},
    {"user_agent": "x" * 600},
    {"locale": "english"},
    {"locale": "en_US"},
    {"viewport_width": 800},
    {"viewport_height": 600},
    {"viewport_width": 100, "viewport_height": 600},
    {"viewport_width": 1280, "viewport_height": 5000},
])
def test_form_refuses_an_identity_the_browser_could_not_honour(bad):
    with pytest.raises(ValidationError):
        BrowserConfig(url_patterns=["https://x.example/**"], **bad)


@pytest.mark.parametrize("ok", [
    {},
    {"user_agent": "", "locale": "", "timezone_id": "", "viewport_width": "", "viewport_height": ""},
    {"user_agent": None, "locale": None, "timezone_id": None, "viewport_width": None, "viewport_height": None},
    {"user_agent": "  Padded/1  ", "locale": "pt-BR", "timezone_id": "America/Sao_Paulo"},
    {"locale": "he", "viewport_width": 320, "viewport_height": 1920, "stealth": True},
])
def test_form_accepts_blank_and_well_formed_identities(ok):
    cfg = BrowserConfig(url_patterns=["https://x.example/**"], **ok)
    assert cfg.user_agent == (ok.get("user_agent") or "").strip()
    assert cfg.stealth is bool(ok.get("stealth"))


# ---------------------------------------------------------------------------
# browser_extract: query
# ---------------------------------------------------------------------------
def _long_page(fact: str, at: float, lines: int = 800) -> str:
    rows = [f"Item {i}: standard part, see the general terms." for i in range(lines)]
    rows.insert(int(lines * at), fact)
    return "\n\n".join(rows)


@pytest.mark.parametrize("fact, query, at", [
    ("The ZX-90 pump carries a 27 month warranty.", "ZX-90 pump warranty", 0.5),
    ("Net revenue for the quarter was 4.2M.", "quarter revenue", 0.9),
    ("Returns are accepted within 14 days.", "returns", 0.2),
])
@pytest.mark.parametrize("max_chars", [500, 4000])
def test_query_brings_back_the_passage_wherever_it_sits(fact, query, at, max_chars):
    page = _long_page(fact, at)
    assert fact not in page[:max_chars]  # the top of the page would have missed it
    out = focus_on_query(page, query, max_chars)
    assert fact in out
    assert len(out) <= max_chars + 200  # bounded like any inline text (separators aside)


def test_query_passages_come_back_in_page_order():
    page = "\n".join(["filler"] * 50 + ["alpha first"] + ["filler"] * 50 + ["alpha second"] + ["filler"] * 50)
    out = focus_on_query(page, "alpha", 400)
    assert out.index("alpha first") < out.index("alpha second")


def test_query_that_names_nothing_on_the_page_falls_back():
    assert focus_on_query(_long_page("x", 0.5), "zebra unicorn", 500) is None
    assert focus_on_query(_long_page("x", 0.5), "", 500) is None
    assert focus_on_query(_long_page("x", 0.5), None, 500) is None


def test_query_matches_whole_words():
    page = "\n".join(["part 190 in stock"] * 40 + ["--", "part 90 discontinued", "--"])
    out = focus_on_query(page, "90", 200)
    assert "part 90 discontinued" in out and "190" not in out


def test_query_handles_a_page_without_line_breaks():
    page = "x " * 3000 + "the warranty is 27 months " + "y " * 3000
    out = focus_on_query(page, "warranty", 300)
    assert "warranty is 27 months" in out and len(out) <= 320
