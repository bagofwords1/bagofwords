#!/usr/bin/env python3
"""What does a site see when the BOW browser tool visits it?

Starts a local page that records the request headers it receives and reports
the signals a bot check reads from page script (navigator.webdriver, user
agent, languages, plugins, time zone, window size), then opens it through the
real browser session manager once per identity and prints what was observed.

    cd backend && uv run python ../tools/agent/browser_identity_probe.py

No LLM and no external network: the loop is deterministic. Exit code is 1
when an observed signal contradicts the configured identity.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = b"""<!doctype html><html><head><title>probe</title></head><body><h1>Identity probe</h1>
<pre id="out"></pre><script>
const gl = (() => { try { const c = document.createElement('canvas').getContext('webgl');
  const e = c.getExtension('WEBGL_debug_renderer_info'); return c.getParameter(e.UNMASKED_VENDOR_WEBGL); } catch (e) { return null; } })();
window.__probe = {
  webdriver: navigator.webdriver, userAgent: navigator.userAgent, platform: navigator.platform,
  languages: navigator.languages, language: navigator.language, plugins: navigator.plugins.length,
  hasChrome: typeof window.chrome === 'object', timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  number: (1234567.891).toLocaleString(), width: window.innerWidth, height: window.innerHeight,
  uaDataBrands: navigator.userAgentData ? navigator.userAgentData.brands.map(b => b.brand) : null, webglVendor: gl,
};
document.getElementById('out').textContent = JSON.stringify(window.__probe, null, 1);
</script></body></html>"""

SEEN: dict = {}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/probe"):
            SEEN["headers"] = {k.lower(): v for k, v in self.headers.items()}
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *a):
        pass


def serve() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


async def observe(port: int, config: dict, *, viewport=None) -> dict:
    from app.ai.tools.implementations._browser_common import (
        BrowserConnection,
        BrowserSessionManager,
        identity_from_config,
    )

    pattern = f"http://127.0.0.1:{port}/**"
    conn = BrowserConnection(id="probe", patterns=(pattern,), identity=identity_from_config(config))
    mgr = BrowserSessionManager()
    SEEN.clear()
    s = await mgr.open("probe", [pattern], False, connection=conn, viewport=viewport)
    try:
        await s.page.goto(f"http://127.0.0.1:{port}/probe", wait_until="load")
        js = await s.page.evaluate("window.__probe")
    finally:
        await mgr.close_session(s.session_id)
    h = SEEN.get("headers", {})
    return {"js": js, "headers": {k: h.get(k) for k in ("user-agent", "accept-language", "sec-ch-ua")}}


CASES = [
    ("default (nothing configured)", {}, None),
    ("configured identity", {"user_agent": "Mozilla/5.0 (compatible; AcmeAnalyticsBot/1.0; +https://acme.example/bot)",
                             "locale": "de-DE", "timezone_id": "Europe/Berlin",
                             "viewport_width": 1440, "viewport_height": 800}, None),
    ("stealth", {"stealth": True}, None),
    ("stealth + locale/time zone", {"stealth": True, "locale": "fr-FR", "timezone_id": "Europe/Paris"}, None),
    ("per-call viewport over the connection's", {"viewport_width": 1440, "viewport_height": 800},
     {"width": 390, "height": 844}),
]


def check(name: str, config: dict, viewport, got: dict) -> list[str]:
    js, hd = got["js"], got["headers"]
    bad = []

    def expect(what, cond):
        if not cond:
            bad.append(what)

    if config.get("user_agent"):
        expect("header user-agent == configured", hd["user-agent"] == config["user_agent"])
        expect("navigator.userAgent == configured", js["userAgent"] == config["user_agent"])
    if config.get("locale"):
        expect("accept-language starts with locale", (hd["accept-language"] or "").startswith(config["locale"]))
        expect("navigator.language == locale", js["language"] == config["locale"])
    if config.get("timezone_id"):
        expect("page time zone == configured", js["timeZone"] == config["timezone_id"])
    w, h = (viewport or {}).get("width") or config.get("viewport_width") or 1280, \
        (viewport or {}).get("height") or config.get("viewport_height") or 900
    expect(f"window is {w}x{h}", (js["width"], js["height"]) == (w, h))
    if config.get("stealth"):
        expect("navigator.webdriver is not true", js["webdriver"] is not True)
        expect("no 'Headless' in user-agent header", "headless" not in (hd["user-agent"] or "").lower())
        expect("no 'Headless' in navigator.userAgent", "headless" not in js["userAgent"].lower())
        expect("no 'Headless' in sec-ch-ua", "headless" not in (hd["sec-ch-ua"] or "").lower())
        expect("no 'Headless' in userAgentData brands", "headless" not in json.dumps(js["uaDataBrands"]).lower())
        expect("header and script agree on the user agent", hd["user-agent"] == js["userAgent"])
        expect("has plugins", js["plugins"] > 0)
        expect("has window.chrome", js["hasChrome"])
        expect("languages non-empty", bool(js["languages"]))
        expect("accept-language is what navigator.languages says",
               [p.split(";")[0] for p in (hd["accept-language"] or "").split(",")] == js["languages"])
    return bad


async def main() -> int:
    port = serve()
    failed = 0
    for name, config, viewport in CASES:
        got = await observe(port, config, viewport=viewport)
        bad = check(name, config, viewport, got)
        failed += bool(bad)
        print(f"\n=== {name} === {'FAIL' if bad else 'ok'}")
        print(json.dumps(got, indent=1))
        for b in bad:
            print("  CONTRADICTS:", b)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
