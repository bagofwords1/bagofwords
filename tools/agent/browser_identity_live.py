#!/usr/bin/env python3
"""Live loop: browser connection identity, stealth and per-URL routing,
driven by the real agent (a real LLM picks the tool calls).

Two local "sites" stand in for the outside world and record what they see:

  portal  http://127.0.0.1:<p1>   refuses automated browsers: a 403 wall when
                                  the user agent says Headless, and the figures
                                  load only when page script reports
                                  navigator.webdriver is not true.
  wiki    http://localhost:<p2>   an internal site that shows the visitor's
                                  user agent, language and time zone.

Steps (same report throughout, so a session really carries across turns):
  1. portal with a plain connection      -> the agent is refused
  2. stealth switched on, same question  -> the agent reads the figure
  3. both sites in one turn              -> each is visited with its own
                                            connection's identity
  4. phone-size viewport on navigate     -> the page reports its mobile layout
  5. browser_extract with a query        -> a fact buried mid-page comes back

    cd backend && BOW_EMAIL=admin@example.com BOW_PASSWORD=... \\
        uv run python ../tools/agent/browser_identity_live.py

Needs a running stack with an LLM configured (tools/agent/setup_haiku_llm.py).
Writes its evidence to $BOW_LIVE_OUT (default ./browser_identity_live.json)
and exits 1 if any expectation fails.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
OUT = os.environ.get("BOW_LIVE_OUT", "browser_identity_live.json")
WIKI_UA = "Mozilla/5.0 (compatible; AcmeAnalyticsBot/1.0; +https://acme.example/bot)"
FIGURE = "48,213 EUR"
WARRANTY = "The ZX-90 pump carries a 27 month warranty."

LOG: list[dict] = []  # every request both sites received


def _html(body: str, title: str) -> bytes:
    return f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>".encode()


PORTAL_ORDERS = """<h1>Vendor portal - orders</h1>
<p id="layout"></p><p id="total">Loading...</p>
<script>
const mobile = window.innerWidth < 500;
document.getElementById('layout').textContent = mobile ? 'MOBILE LAYOUT (compact list)' : 'DESKTOP LAYOUT (full table)';
fetch('/orders/data?wd=' + (navigator.webdriver === true) + '&w=' + window.innerWidth + '&h=' + window.innerHeight)
  .then(r => r.text()).then(t => { document.getElementById('total').textContent = t; });
</script>"""

WALL = "<h1>Access denied</h1><p>Automated browsers are not permitted on this portal.</p>"


def _catalog() -> str:
    filler = "".join(f"<p>Item {i}: standard part, see the general terms. Stock is replenished weekly.</p>\n" for i in range(700))
    half = len(filler) // 2
    cut = filler.rfind("<p>", 0, half)
    return "<h1>Parts catalog</h1>\n" + filler[:cut] + f"<p>{WARRANTY}</p>\n" + filler[cut:]


class Site(BaseHTTPRequestHandler):
    site = "?"

    def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        ua = self.headers.get("User-Agent", "")
        LOG.append({"site": self.site, "path": u.path, "query": q, "user_agent": ua,
                    "accept_language": self.headers.get("Accept-Language", "")})
        if u.path == "/favicon.ico":
            return self._send(404, b"")
        if self.site == "portal":
            if "headless" in ua.lower():
                return self._send(403, _html(WALL, "Access denied"))
            if u.path == "/orders/data":
                ok = q.get("wd") == "false"
                return self._send(200, (f"March order total: {FIGURE}" if ok else
                                        "Access denied: automated browser detected.").encode(), "text/plain")
            if u.path == "/catalog":
                return self._send(200, _html(_catalog(), "Parts catalog"))
            return self._send(200, _html(PORTAL_ORDERS, "Orders"))
        body = ("<h1>Internal wiki</h1><p id='ua'>You are: " + ua.replace("<", "&lt;") + "</p>"
                "<p id='lang'></p><p id='tz'></p><script>"
                "document.getElementById('lang').textContent='Language: '+navigator.language;"
                "document.getElementById('tz').textContent='Time zone: '+Intl.DateTimeFormat().resolvedOptions().timeZone;"
                "</script>")
        return self._send(200, _html(body, "Internal wiki"))

    def log_message(self, *a):
        pass


def serve(site: str) -> int:
    handler = type(f"{site}Site", (Site,), {"site": site})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


class Api:
    def __init__(self):
        self.http = httpx.Client(base_url=BASE, timeout=900)
        tok = self.http.post("/api/auth/jwt/login", data={
            "username": os.environ.get("BOW_EMAIL", "admin@example.com"),
            "password": os.environ.get("BOW_PASSWORD", "Password123!")}).json()["access_token"]
        org = self.http.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
        self.h = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

    def call(self, method, path, **kw):
        r = self.http.request(method, path, headers=self.h, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:400]}")
        return r.json() if r.content else None

    def ask(self, report_id: str, prompt: str):
        """Send a prompt and wait for the agent. Returns (everything it said,
        [(tool_name, arguments, result)] in call order) for that turn."""
        before = {c["id"] for c in self._completions(report_id)}
        self.call("POST", f"/api/reports/{report_id}/completions", params={"background": False},
                  json={"prompt": {"content": prompt, "mentions": []}})
        said, calls = [], []
        for c in self._completions(report_id):
            if c["id"] in before or c.get("role") == "user":
                continue
            for blk in c.get("completion_blocks") or []:
                if blk.get("content"):
                    said.append(str(blk["content"]))
                te = blk.get("tool_execution") or {}
                if te.get("tool_name"):
                    calls.append((te["tool_name"], te.get("arguments_json") or {}, te.get("result_json") or {}))
        return "\n".join(said), calls

    def _completions(self, report_id: str) -> list:
        got = self.call("GET", f"/api/reports/{report_id}/completions")
        return got.get("completions", got) if isinstance(got, dict) else got


def main() -> int:
    p1, p2 = serve("portal"), serve("wiki")
    portal, wiki = f"http://127.0.0.1:{p1}", f"http://localhost:{p2}"
    api = Api()
    tag = uuid.uuid4().hex[:6]
    base = {"type": "browser", "credentials": {}, "auth_policy": "system_only"}
    ds_portal = api.call("POST", "/api/data_sources", json={**base, "name": f"Vendor Portal {tag}",
                         "config": {"url_patterns": [f"{portal}/**"]}})
    ds_wiki = api.call("POST", "/api/data_sources", json={**base, "name": f"Internal Wiki {tag}", "config": {
        "url_patterns": [f"{wiki}/**"], "user_agent": WIKI_UA, "locale": "de-DE", "timezone_id": "Europe/Berlin"}})
    portal_conn = ds_portal["connections"][0]["id"]
    report = api.call("POST", "/api/reports", json={
        "title": f"Browser identity live {tag}", "files": [], "data_sources": [ds_portal["id"], ds_wiki["id"]]})
    rid = report["id"]
    results, failed = [], 0

    def step(name: str, prompt: str, expect):
        nonlocal failed
        mark = len(LOG)
        answer, calls = api.ask(rid, prompt)
        seen = LOG[mark:]
        problems = expect(answer, seen, calls)
        failed += bool(problems)
        results.append({"step": name, "prompt": prompt, "ok": not problems, "problems": problems,
                        "tools": [(n, a) for n, a, _ in calls], "site_saw": seen, "answer_excerpt": answer[-1500:]})
        print(f"{'ok  ' if not problems else 'FAIL'} {name}" + "".join(f"\n       - {p}" for p in problems), flush=True)

    q_total = f"Open {portal}/orders in the browser and tell me the March order total shown on the page."

    def refused(answer, seen, calls):
        bad = []
        if FIGURE in answer:
            bad.append("the figure leaked through a browser that should have been refused")
        if not any(r["site"] == "portal" and "headless" in r["user_agent"].lower() for r in seen):
            bad.append("the portal never saw a headless user agent (nothing was being refused)")
        return bad
    step("1. plain connection is refused by the portal",
         q_total + " If the page refuses you, say so plainly.", refused)

    api.call("PUT", f"/api/connections/{portal_conn}", json={"config": {"url_patterns": [f"{portal}/**"], "stealth": True}})

    def reads(answer, seen, calls):
        bad = []
        if FIGURE not in answer:
            bad.append(f"the answer does not contain {FIGURE}")
        hits = [r for r in seen if r["site"] == "portal"]
        if not hits:
            bad.append("the portal was not visited")
        if any("headless" in r["user_agent"].lower() for r in hits):
            bad.append("the portal still saw a headless user agent")
        if not any(r["path"] == "/orders/data" and r["query"].get("wd") == "false" for r in hits):
            bad.append("page script still reported navigator.webdriver")
        return bad
    step("2. stealth on the same connection: the agent reads the figure", "The administrator has just changed the browser connection's settings. " + q_total
         + " Open the page again now; do not answer from the earlier attempt.", reads)

    def both(answer, seen, calls):
        bad = []
        w = [r for r in seen if r["site"] == "wiki"]
        p = [r for r in seen if r["site"] == "portal"]
        if not w or not p:
            bad.append(f"expected both sites to be visited (wiki={len(w)}, portal={len(p)})")
        if any(r["user_agent"] != WIKI_UA for r in w):
            bad.append("the wiki saw a user agent other than its connection's")
        if any(not r["accept_language"].startswith("de-DE") for r in w):
            bad.append("the wiki did not get its connection's language")
        if any(r["user_agent"] == WIKI_UA or "headless" in r["user_agent"].lower() for r in p):
            bad.append("the portal was visited with the wrong identity")
        if "Europe/Berlin" not in answer:
            bad.append("the answer does not report the wiki's configured time zone")
        if FIGURE not in answer:
            bad.append("the portal figure is missing from the answer")
        return bad
    step("3. two connections, one turn: each site gets its own identity",
         f"Open {wiki}/ and tell me exactly what the page says about who I am, my language and my time zone. "
         f"Then open {portal}/orders again and repeat the March order total.", both)

    def mobile(answer, seen, calls):
        bad = []
        nav = [a for n, a, _ in calls if n == "browser_navigate"]
        if not any((a.get("viewport") or {}).get("width") == 390 for a in nav):
            bad.append("browser_navigate was not called with the 390px viewport")
        if not any(r["path"] == "/orders/data" and r["query"].get("w") == "390" for r in seen):
            bad.append("the page did not render at 390px wide")
        if "MOBILE" not in answer.upper():
            bad.append("the answer does not report the mobile layout")
        return bad
    step("4. per-call viewport: the page renders its phone layout",
         f"Open {portal}/orders at a phone-sized window of 390 by 844 pixels and tell me which layout the page says it is showing.", mobile)

    def focused(answer, seen, calls):
        bad = []
        ex = [(a, r) for n, a, r in calls if n == "browser_extract"]
        if not any(a.get("query") for a, _ in ex):
            bad.append("browser_extract was not called with a query")
        if not any("27 month" in json.dumps(r) for a, r in ex if a.get("query")):
            bad.append("the extract's inline text did not contain the buried fact")
        if "27" not in answer:
            bad.append("the answer does not state the warranty period")
        return bad
    step("5. browser_extract with a query returns the buried passage",
         f"Open {portal}/catalog. It is a very long page. Use browser_extract with a query to find the warranty period of the ZX-90 pump, and tell me.", focused)

    with open(OUT, "w") as f:
        json.dump({"report_id": rid, "portal": portal, "wiki": wiki, "steps": results}, f, indent=1, ensure_ascii=False)
    print(f"\nreport: {rid}\nevidence: {OUT}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
