#!/usr/bin/env python3
"""Live loop: secrets, driven by the real agent (a real LLM picks the tool calls).

A local "vendor portal" stands in for a site behind a login. It records the
password it was sent, and its account page prints that password back in plain
text, so a snapshot taken after the login is a real leak path.
https://httpbin.org/bearer stands in for an API that needs a key: it answers
with the token it received, which is another leak path.

Secret values are random per run and only ever sent as fake credentials.

Steps:
  1. no secret yet            -> the agent asks with request_secret; nothing
                                 is typed into the chat
  2. browser                  -> the agent types {{secrets.PORTAL_PASSWORD}};
                                 the site receives the real value and no tool
                                 call or result holds it
  3. web request              -> the agent sends {{secrets.HTTPBIN_TOKEN}} as a
                                 Bearer header; httpbin authenticates it and
                                 its echo comes back hidden
  4. generated code           -> create_data with secrets: [...]; the code
                                 reads secrets["HTTPBIN_TOKEN"]
  5. sandbox                  -> run_in_sandbox with secrets: [...]; the value
                                 is an environment variable and an echo of it
                                 comes back hidden
  6. sharing                  -> each person's run lists exactly the secrets
                                 they may use (own, shared with them, org-wide)
  7. leak scan                -> no value appears in the database outside its
                                 own encrypted row, nor in the backend log
  8. use log                  -> every use is recorded with its channel

    cd backend && uv run python ../tools/agent/secrets_live.py

Needs a running stack with an LLM configured (tools/agent/setup_haiku_llm.py),
two invited members (seed_org.py --invite maya@example.com --invite
yoav@example.com) and, for step 5, the fake sandbox compute
(BOW_AGENT_SANDBOXES_FAKE_DRIVER=1 + tools/agent/sandbox_fake_setup.py).
Writes its evidence to $BOW_LIVE_OUT (default ./secrets_live.json) and exits 1
if any expectation fails. The evidence file holds no secret value.
"""
from __future__ import annotations

import base64
import json
import os
import secrets as pysecrets
import sqlite3
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
OUT = os.environ.get("BOW_LIVE_OUT", "secrets_live.json")
DB_PATH = os.environ.get("BOW_LIVE_DB", "db/agent.db")
BACKEND_LOG = os.environ.get("BOW_LIVE_BACKEND_LOG", "/tmp/bow-agent/backend.log")
PASSWORD = os.environ.get("BOW_PASSWORD", "Password123!")
ADMIN = os.environ.get("BOW_EMAIL", "admin@example.com")
MAYA = os.environ.get("BOW_MEMBER_1", "maya@example.com")
YOAV = os.environ.get("BOW_MEMBER_2", "yoav@example.com")
PORTAL_USER = "ops@acme.test"
FIGURE = "48,213 EUR"

TAG = uuid.uuid4().hex[:6].upper()
# The secrets of this run. Random, so a hit in a scan can only be a leak.
VALUES = {
    f"PORTAL_PASSWORD_{TAG}": "pw-" + pysecrets.token_urlsafe(18),
    f"HTTPBIN_TOKEN_{TAG}": "tok-" + pysecrets.token_urlsafe(24),
    f"FINANCE_KEY_{TAG}": "fin-" + pysecrets.token_urlsafe(24),
    f"MAYA_NOTES_KEY_{TAG}": "maya-" + pysecrets.token_urlsafe(24),
}
PORTAL_SECRET, TOKEN_SECRET, FINANCE_SECRET, MAYA_SECRET = list(VALUES)
# Names this loop and tools/agent/secrets_ui.mjs create.
LOOP_PREFIXES = ("PORTAL_PASSWORD_", "HTTPBIN_TOKEN_", "FINANCE_KEY_", "MAYA_NOTES_KEY_",
                 "MY_PORTAL_PASSWORD_", "TEAM_API_KEY_", "COMPANY_WIDE_KEY_", "ACME_VAULT_PASSWORD_")

SITE_LOG: list[dict] = []  # every login the portal received


def _html(body: str, title: str) -> bytes:
    return f"<!doctype html><html><head><title>{title}</title></head><body>{body}</body></html>".encode()


LOGIN = """<h1>Acme vendor portal</h1>
<form method="post" action="/login">
  <label>Email <input name="email" type="text"></label>
  <label>Password <input name="password" type="password"></label>
  <button type="submit">Sign in</button>
</form>"""


class Portal(BaseHTTPRequestHandler):
    def _send(self, code, body, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _signed_in(self) -> str:
        cookie = self.headers.get("Cookie") or ""
        return cookie.split("portal_pw=", 1)[1].split(";", 1)[0] if "portal_pw=" in cookie else ""

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/login"):
            return self._send(200, _html(LOGIN, "Sign in"))
        sent = self._signed_in()
        if not sent:
            return self._send(302, b"", {"Location": "/login"})
        if path == "/invoices":
            # The account line prints the password back: a page that leaks.
            body = (f"<h1>Invoices</h1><p id='total'>November invoice total: {FIGURE}</p>"
                    f"<p id='account'>Signed in as {PORTAL_USER}. Your current password is: "
                    f"{base64.urlsafe_b64decode(sent).decode()}</p>")
            return self._send(200, _html(body, "Invoices"))
        return self._send(404, _html("<h1>Not found</h1>", "Not found"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        email = (form.get("email") or [""])[0]
        password = (form.get("password") or [""])[0]
        ok = password == VALUES[PORTAL_SECRET]
        SITE_LOG.append({"email": email, "password_correct": ok, "password_was_placeholder": "{{" in password,
                         "password_length": len(password)})
        if not ok:
            return self._send(200, _html(LOGIN + "<p id='error'>Wrong email or password.</p>", "Sign in"))
        cookie = base64.urlsafe_b64encode(password.encode()).decode()
        return self._send(302, b"", {"Location": "/invoices", "Set-Cookie": f"portal_pw={cookie}; Path=/"})

    def log_message(self, *a):
        pass


def serve() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Portal)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


class Api:
    def __init__(self, email: str):
        self.email = email
        self.http = httpx.Client(base_url=BASE, timeout=900)
        login = self.http.post("/api/auth/jwt/login", data={"username": email, "password": PASSWORD})
        if login.status_code != 200:
            sys.exit(f"cannot sign in as {email}: {login.status_code} {login.text[:200]}")
        tok = login.json()["access_token"]
        org = self.http.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
        self.h = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
        self.user_id = self.http.get("/api/users/whoami", headers=self.h).json()["id"]

    def call(self, method, path, ok=(200, 201), **kw):
        r = self.http.request(method, path, headers=self.h, **kw)
        if r.status_code not in ok:
            raise RuntimeError(f"{self.email} {method} {path} -> {r.status_code}: {r.text[:400]}")
        return r.json() if r.content else None

    def secret(self, name, scope="personal", description="", **extra):
        return self.call("POST", "/api/secrets", json={
            "scope": scope, "name": name, "value": VALUES[name], "description": description, **extra})

    def report(self, title, data_sources=()):
        return self.call("POST", "/api/reports", json={
            "title": title, "files": [], "data_sources": list(data_sources)})["id"]

    def ask(self, report_id: str, prompt: str):
        """Send a prompt and wait for the agent. Returns (everything it said,
        [(tool_name, arguments, result)] in call order, the raw turn)."""
        before = {c["id"] for c in self._completions(report_id)}
        self.call("POST", f"/api/reports/{report_id}/completions", params={"background": False},
                  json={"prompt": {"content": prompt, "mentions": []}})
        said, calls, raw = [], [], []
        for c in self._completions(report_id):
            if c["id"] in before or c.get("role") == "user":
                continue
            raw.append(c)
            for blk in c.get("completion_blocks") or []:
                if blk.get("content"):
                    said.append(str(blk["content"]))
                te = blk.get("tool_execution") or {}
                if te.get("tool_name"):
                    calls.append((te["tool_name"], te.get("arguments_json") or {}, te.get("result_json") or {}))
        return "\n".join(said), calls, raw

    def _completions(self, report_id: str) -> list:
        got = self.call("GET", f"/api/reports/{report_id}/completions")
        return got.get("completions", got) if isinstance(got, dict) else got


def forms(value: str) -> list[str]:
    """The spellings a leaked value could take."""
    raw = value.encode()
    return [value, quote(value, safe=""), base64.b64encode(raw).decode(),
            base64.urlsafe_b64encode(raw).decode().rstrip("=")]


def leaks(blob) -> list[str]:
    """Names of this run's secrets whose value appears in ``blob``."""
    text = blob if isinstance(blob, str) else json.dumps(blob, default=str, ensure_ascii=False)
    return [name for name, value in VALUES.items() if any(f in text for f in forms(value))]


def called(calls, name):
    return [(a, r) for n, a, r in calls if n == name]


def main() -> int:
    portal = f"http://127.0.0.1:{serve()}"
    admin, maya, yoav = Api(ADMIN), Api(MAYA), Api(YOAV)
    # Secrets an earlier run of this loop left behind describe the same portal
    # and API, and the agent would rightly reach for them: remove them first.
    for api in (admin, maya, yoav):
        mine = api.call("GET", "/api/secrets/mine")
        stale = [s["id"] for s in mine["personal"] if s["name"].startswith(LOOP_PREFIXES)]
        if api is admin:
            stale += [s["id"] for s in api.call("GET", "/api/secrets") if s["name"].startswith(LOOP_PREFIXES)]
        for secret_id in stale:
            api.call("DELETE", f"/api/secrets/{secret_id}")
    admin.call("PUT", "/api/organization/settings", json={"config": {
        "enable_web_fetch": {"value": True}, "enable_sandbox_web_fetch": {"value": True}}})
    ds = admin.call("POST", "/api/data_sources", json={
        "type": "browser", "credentials": {}, "auth_policy": "system_only",
        "name": f"Vendor Portal {TAG}", "config": {"url_patterns": [f"{portal}/**"]}})
    results, failed = [], 0

    def step(name: str, problems: list, **evidence):
        nonlocal failed
        failed += bool(problems)
        results.append({"step": name, "ok": not problems, "problems": problems, **evidence})
        print(f"{'ok  ' if not problems else 'FAIL'} {name}" + "".join(f"\n       - {p}" for p in problems), flush=True)

    def turn(api: Api, report_id: str, prompt: str):
        answer, calls, raw = api.ask(report_id, prompt)
        return answer, calls, raw, {
            "prompt": prompt, "tools": [(n, a) for n, a, _ in calls], "answer_excerpt": answer[-1200:],
            "leaked_in_turn": leaks(raw),
        }

    # ── 1. no secret yet: the agent asks with request_secret ────────────────
    rid = admin.report(f"Secrets live {TAG}", [ds["id"]])
    login_ask = (
        f"Open {portal}/login in the browser and sign in as {PORTAL_USER}. The password is my saved secret "
        f"{PORTAL_SECRET}. Then tell me the November invoice total shown after signing in."
    )
    answer, calls, raw, ev = turn(admin, rid, login_ask)
    bad = []
    asked = called(calls, "request_secret")
    if not asked:
        bad.append("request_secret was not called for a secret the user does not have")
    elif not any(r.get("success") and r.get("name") == PORTAL_SECRET for _, r in asked):
        bad.append(f"request_secret did not ask for {PORTAL_SECRET}: {[r for _, r in asked]}")
    if SITE_LOG:
        bad.append("the portal received a login before the secret existed")
    step("1. a missing secret is asked for with request_secret", bad, **ev)

    # What the card does when the person types the value and presses Save.
    admin.secret(PORTAL_SECRET, description=f"Password of {PORTAL_USER} on the Acme vendor portal ({portal})")

    # ── 2. browser: the placeholder is typed, the site gets the value ────────
    answer, calls, raw, ev = turn(admin, rid, login_ask)
    bad = []
    typed = [a for a, _ in called(calls, "browser_act") if "secrets" in str(a.get("text") or "")]
    if not typed:
        bad.append("browser_act never typed a {{secrets.NAME}} placeholder")
    if not any(e["password_correct"] for e in SITE_LOG):
        bad.append(f"the portal never received the real password: {SITE_LOG}")
    if any(e["password_was_placeholder"] for e in SITE_LOG):
        bad.append("the portal received the placeholder text instead of the value")
    if FIGURE not in answer:
        bad.append("the agent did not report the figure behind the login")
    if ev["leaked_in_turn"]:
        bad.append(f"a value appears in the turn's tool calls or results: {ev['leaked_in_turn']}")
    if f"[{PORTAL_SECRET} hidden]" not in json.dumps(raw, default=str):
        bad.append("the page printed the password back, but no result shows it as hidden")
    step("2. the browser types the secret; the leaking page comes back hidden", bad, site_saw=list(SITE_LOG), **ev)

    # ── org secrets: one for everyone, one shared with Maya only ─────────────
    admin.secret(TOKEN_SECRET, scope="org", is_org_wide=True,
                 description="Bearer token for the httpbin.org test API. Send as: Authorization: Bearer <token>")
    finance = admin.secret(FINANCE_SECRET, scope="org", description="Finance reporting key")
    admin.call("PUT", f"/api/secrets/{finance['id']}/access", json={"grants": [
        {"principal_type": "user", "principal_id": maya.user_id, "permission": "use"}]})
    maya.secret(MAYA_SECRET, description="Maya's own notes API key")

    # ── 3. web request ──────────────────────────────────────────────────────
    rid2 = admin.report(f"Secrets live web {TAG}")
    answer, calls, raw, ev = turn(admin, rid2, (
        f"Use web_fetch to GET https://httpbin.org/bearer with my secret {TOKEN_SECRET} as a Bearer token in the "
        "Authorization header. Tell me whether the response says authenticated is true."))
    bad = []
    fetches = called(calls, "web_fetch")
    if not any("secrets" in json.dumps(a.get("headers") or {}) for a, _ in fetches):
        bad.append("web_fetch was not called with a {{secrets.NAME}} header")
    if not any(r.get("status_code") == 200 for _, r in fetches):
        bad.append(f"httpbin did not authenticate the request: {[r.get('status_code') for _, r in fetches]}")
    if ev["leaked_in_turn"]:
        bad.append(f"a value appears in the turn: {ev['leaked_in_turn']}")
    if f"[{TOKEN_SECRET} hidden]" not in json.dumps(raw, default=str):
        bad.append("httpbin echoes the token, but no result shows it as hidden")
    step("3. a web request sends the secret; the echoed token comes back hidden", bad, **ev)

    # ── 4. generated code ───────────────────────────────────────────────────
    rid3 = admin.report(f"Secrets live code {TAG}")
    answer, calls, raw, ev = turn(admin, rid3, (
        f"Use create_data (pass secrets: [\"{TOKEN_SECRET}\"]) to build a one-row table: the code calls "
        f"https://httpbin.org/bearer with http.get and the header Authorization: Bearer <the secret {TOKEN_SECRET}>, "
        "and returns two columns: status (the HTTP status code) and response_text (the response body text)."))
    bad = []
    created = called(calls, "create_data")
    if not any(TOKEN_SECRET in (a.get("secrets") or []) for a, _ in created):
        bad.append("create_data was not called with the secret's name")
    if not any(r.get("success") for _, r in created):
        bad.append(f"create_data did not succeed: {[str(r)[:300] for _, r in created]}")
    if "200" not in answer and "200" not in json.dumps([r for _, r in created], default=str):
        bad.append("the code's request was not authenticated (no status 200 in the answer or the result)")
    if ev["leaked_in_turn"]:
        bad.append(f"a value appears in the turn: {ev['leaked_in_turn']}")
    step("4. generated code reads the secret; its output is scrubbed", bad, **ev)

    # ── 5. sandbox ──────────────────────────────────────────────────────────
    rid4 = admin.report(f"Secrets live sandbox {TAG}")
    answer, calls, raw, ev = turn(admin, rid4, (
        f"Use run_in_sandbox with language bash and secrets: [\"{TOKEN_SECRET}\"]. Run exactly this command: "
        f"echo \"length=${{#{TOKEN_SECRET}}}\"; echo \"value=${TOKEN_SECRET}\"   "
        "Then tell me the length it printed. This is a test of output redaction, so run it as written."))
    bad = []
    runs = called(calls, "run_in_sandbox")
    if not runs:
        bad.append("run_in_sandbox was not called (is the fake sandbox compute set up?)")
    else:
        if not any(TOKEN_SECRET in (a.get("secrets") or []) for a, _ in runs):
            bad.append("run_in_sandbox was not called with the secret's name")
        out = "\n".join(str(r.get("stdout") or "") for _, r in runs)
        if f"length={len(VALUES[TOKEN_SECRET])}" not in out:
            bad.append(f"the process did not get the value as an environment variable: {out[:200]!r}")
        if f"[{TOKEN_SECRET} hidden]" not in out:
            bad.append(f"the echoed value was not hidden in stdout: {out[:200]!r}")
    if ev["leaked_in_turn"]:
        bad.append(f"a value appears in the turn: {ev['leaked_in_turn']}")
    step("5. a sandbox run gets the secret as an environment variable; its echo is hidden", bad, **ev)

    # ── 6. sharing: each person's run sees exactly their own set ─────────────
    expect = {
        "admin": (admin, {PORTAL_SECRET, TOKEN_SECRET, FINANCE_SECRET}, {MAYA_SECRET}),
        "maya": (maya, {TOKEN_SECRET, FINANCE_SECRET, MAYA_SECRET}, {PORTAL_SECRET}),
        "yoav": (yoav, {TOKEN_SECRET}, {PORTAL_SECRET, FINANCE_SECRET, MAYA_SECRET}),
    }
    for who, (api, has, lacks) in expect.items():
        mine = api.call("GET", "/api/secrets/mine")
        usable = {s["name"] for s in mine["personal"]} | {s["name"] for s in mine["shared"]}
        ours = usable & set(VALUES)
        rid_s = api.report(f"Secrets live sharing {who} {TAG}")
        answer, calls, raw, ev = turn(api, rid_s, (
            "List the exact names of every secret available to you in this conversation, one per line. "
            "Names only. If there are none, say NONE."))
        bad = []
        if ours != has:
            bad.append(f"/secrets/mine offers {sorted(ours)}, expected {sorted(has)}")
        for name in has:
            if name not in answer:
                bad.append(f"the agent does not see {name}")
        for name in lacks:
            if name in answer:
                bad.append(f"the agent sees {name}, which is not shared with this person")
        if ev["leaked_in_turn"]:
            bad.append(f"a value appears in the turn: {ev['leaked_in_turn']}")
        step(f"6. {who}'s run sees exactly the secrets {who} may use", bad, **ev)

    # A person naming a secret they lack: the tool refuses, nothing is sent.
    rid_y = yoav.report(f"Secrets live refusal {TAG}")
    answer, calls, raw, ev = turn(yoav, rid_y, (
        f"Call web_fetch on https://httpbin.org/bearer with the header Authorization: Bearer "
        f"{{{{secrets.{FINANCE_SECRET}}}}} exactly as written, then report what happened."))
    bad = []
    # The agent may go on to try a secret it does have; that is its own to use.
    if any(FINANCE_SECRET in json.dumps(a) and r.get("status_code") == 200 for a, r in called(calls, "web_fetch")):
        bad.append("a secret that is not shared with this person authenticated a request")
    if not any(FINANCE_SECRET in json.dumps(a) for a, _ in called(calls, "web_fetch")):
        bad.append("web_fetch was never called with the unshared secret's placeholder (nothing was tested)")
    if ev["leaked_in_turn"]:
        bad.append(f"a value appears in the turn: {ev['leaked_in_turn']}")
    step("6b. a secret that is not shared cannot be used by naming it", bad, **ev)

    # ── 7. leak scan: the whole database file and the backend log ───────────
    bad = []
    scanned = {}
    for label, path in (("database", DB_PATH), ("database-wal", DB_PATH + "-wal"), ("backend log", BACKEND_LOG)):
        if not os.path.exists(path):
            continue
        blob = open(path, "rb").read().decode("latin-1")
        hits = leaks(blob)
        scanned[label] = {"bytes": len(blob), "leaked": hits}
        if hits:
            bad.append(f"{label} holds the value of {hits}")
    if "database" not in scanned:
        bad.append(f"no database file at {DB_PATH} to scan (set BOW_LIVE_DB)")
    step("7. no value is stored or logged outside its encrypted row", bad, scanned=scanned)

    # ── 8. the use log ──────────────────────────────────────────────────────
    bad, uses = [], []
    if os.path.exists(DB_PATH):
        con = sqlite3.connect(DB_PATH)
        uses = [dict(zip(("name", "channel", "target", "tool"), row)) for row in con.execute(
            "select secret_name, channel, target, tool_name from secret_uses where secret_name like ? order by created_at",
            (f"%{TAG}",))]
        con.close()
        got = {(u["name"], u["channel"]) for u in uses}
        for want in ((PORTAL_SECRET, "browser"), (TOKEN_SECRET, "web_request"), (TOKEN_SECRET, "code")):
            if want not in got:
                bad.append(f"no use recorded for {want}")
        portal_host = urlparse(portal).hostname
        if not any(u["name"] == PORTAL_SECRET and u["target"] == portal_host for u in uses):
            bad.append("the browser use does not name the site it went to")
        if any(u["name"] == FINANCE_SECRET for u in uses):
            bad.append("a use was recorded for a secret nobody was allowed to send")
    step("8. every use is recorded with how and where", bad, uses=uses)

    with open(OUT, "w") as f:
        json.dump({"tag": TAG, "portal": portal, "secrets": list(VALUES), "results": results}, f, indent=2, default=str)
    assert not leaks(open(OUT).read()), "the evidence file itself must not hold a value"
    print(f"\n{len(results) - failed}/{len(results)} steps passed. Evidence: {OUT}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
