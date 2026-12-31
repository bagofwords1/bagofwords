#!/usr/bin/env python3
"""Mock Freshdesk REST API (v2): the test boundary for the freshdesk connector.

Shapes and limits follow https://developers.freshdesk.com/api/. Rules enforced on purpose:

  - Basic auth with the API key as user name. A bad key is a 401; an agent who is
    not an admin gets a 403 from /agents (only /agents/me is open to them).
  - The ticket list returns only tickets created in the last 30 days unless
    `updated_since` is sent, newest first, `stats` / `description` only when included.
  - Lists take per_page up to 100 (more is a 400) and announce the next page in
    the `link` header only.
  - A search returns 30 per page with `total`, 10 pages at most, query in double
    quotes, at most 512 characters, `:>` and `:<` inclusive.
  - Archived tickets are in no list; only /tickets/archived/{id} finds them.
  - A PUT with `tags` replaces the whole list. Invalid values are a 400 with `errors`.

Run it: `python tools/freshdesk/mock_server.py --port 8899`, then start the backend
with BOW_FRESHDESK_BASE_URL=http://127.0.0.1:8899. Keys are in KEYS.

Test-only switches (STATE, reset()): rate_limit_next / retry_after, fail_next
(status codes to answer next), drop_writes (do the write, then drop the connection),
new_csat. LOG records (method, path, query, key, body).
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

KEYS = {"adaKey1234567890abcd": 11, "bobKey1234567890abcd": 12}        # Ada is an admin, Bob is not
ADMINS = {11}
AGENT_NAMES = {11: "Ada Admin", 12: "Bob Agent", 13: "Cleo Agent"}
GROUPS = {21: "Billing", 22: "Technical"}
COMPANIES = {31: "Northwind", 32: "Contoso"}
CONTACTS = {41: ("Dana Fox", 31), 42: ("Eli Park", 32), 43: ("Fay Moss", None)}
STATUS_CHOICES = {"2": ["Open", "Being Processed"], "3": ["Pending", "Awaiting your Reply"],
                  "4": ["Resolved", "Resolved"], "5": ["Closed", "Closed"], "6": ["Waiting on Vendor", "In progress"]}
TYPES = ["Question", "Incident", "Refund"]
REGIONS = ["EU", "US"]
RECENT = 420            # tickets of the last 120 days
STATE: dict = {}
LOG: list = []
TICKETS: dict = {}
ARCHIVED: dict = {}
THREADS: dict = {}


def iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(value: str) -> datetime:
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _ticket(i: int, created: datetime, status: int, now: datetime) -> dict:
    done = created + timedelta(hours=4 + i % 40)
    done = min(done, now)
    contact = [41, 42, 43][i % 3]
    return {
        "id": i, "subject": f"Request {i}", "description": f"<div>Details of request {i}</div>",
        "description_text": f"Details of request {i}", "status": status, "priority": 1 + i % 4, "source": [1, 2, 3][i % 3],
        "type": TYPES[i % 3], "group_id": [21, 22, None][i % 3], "responder_id": [11, 12, 13, None][i % 4],
        "requester_id": contact, "company_id": CONTACTS[contact][1], "product_id": None,
        "tags": ["vip", "refund"] if i % 5 == 0 else [], "cc_emails": [], "fwd_emails": [], "reply_cc_emails": [],
        "to_emails": None, "spam": False, "email_config_id": None, "is_escalated": i % 7 == 0, "fr_escalated": False,
        "created_at": iso(created), "updated_at": iso(done if status in (4, 5) else created),
        "due_by": iso(created + timedelta(days=3)), "fr_due_by": iso(created + timedelta(days=1)),
        "custom_fields": {"cf_region": REGIONS[i % 2], "cf_seats": i % 10},
        "stats": {"first_responded_at": iso(min(created + timedelta(hours=1), now)) if status != 2 else None,
                  "resolved_at": iso(done) if status in (4, 5) else None,
                  "closed_at": iso(done) if status == 5 else None},
    }


def _message(mid, ticket_id, user, body, created, incoming=False, private=False, source=0, **extra) -> dict:
    return {"id": mid, "ticket_id": ticket_id, "body": f"<div>{body}</div>", "body_text": body, "incoming": incoming,
            "private": private, "user_id": user, "support_email": None, "source": source, "to_emails": [],
            "from_email": None, "attachments": [], "created_at": iso(created), "updated_at": iso(created), **extra}


def reset() -> None:
    STATE.clear()
    STATE.update(rate_limit_next=0, retry_after=1, fail_next=[], drop_writes=False, new_csat=False, next_id=9000)
    LOG.clear()
    for d in (TICKETS, ARCHIVED, THREADS):
        d.clear()
    now = STATE["now"] = datetime.now(timezone.utc).replace(microsecond=0)
    for i in range(1, RECENT + 1):          # ticket 420 is the newest
        created = now - timedelta(hours=(RECENT - i) * 24 * 120 / RECENT, minutes=5)
        TICKETS[i] = _ticket(i, created, [2, 3, 4, 5, 6][i % 5], now)
    TICKETS[500] = {**_ticket(500, now - timedelta(days=200), 2, now), "subject": "Old and still open",
                    "updated_at": iso(now - timedelta(days=2))}
    ARCHIVED[900] = {**_ticket(900, now - timedelta(days=300), 5, now), "archived": True, "subject": "Archived request"}
    for i in (1, 2, 420, 900):
        base = parse((TICKETS.get(i) or ARCHIVED[i])["created_at"])
        THREADS[i] = [
            _message(i * 10 + 1, i, 41, "It still fails", base + timedelta(minutes=10), incoming=True,
                     from_email="dana@example.com"),
            _message(i * 10 + 2, i, 12, "Customer is upset", base + timedelta(minutes=20), private=True, source=2),
            _message(i * 10 + 3, i, 12, "We are on it", base + timedelta(minutes=30), to_emails=["dana@example.com"])]


def _agent(i: int) -> dict:
    return {"id": i, "available": True, "occasional": False, "ticket_scope": 1, "type": "support_agent",
            "group_ids": [21, 22], "created_at": "2024-01-01T00:00:00Z", "updated_at": "2024-01-01T00:00:00Z",
            "contact": {"active": True, "email": f"{AGENT_NAMES[i].split()[0].lower()}@example.com",
                        "name": AGENT_NAMES[i], "job_title": None, "last_login_at": "2026-01-01T00:00:00Z",
                        "created_at": "2024-01-01T00:00:00Z", "updated_at": "2024-01-01T00:00:00Z"}}


STAMPS = {"created_at": "2024-02-01T00:00:00Z", "updated_at": "2024-02-02T00:00:00Z"}
ARTICLES = {71: ("Refund policy", "Refunds are paid within 14 days of the request."),
            72: ("Reset a password", "Use the reset link on the sign-in page.")}


def _article(i: int) -> dict:
    title, text = ARTICLES[i]
    return {"id": i, "type": 1, "title": title, "description": f"<p>{text}</p>", "description_text": text, "status": 2,
            "folder_id": 4, "category_id": 3, "agent_id": 11, "tags": [], "hits": 1, **STAMPS,
            "hierarchy": [{"level": 0, "type": "category", "data": {"id": 3, "name": "Help", "language": "en"}},
                          {"level": 1, "type": "folder", "data": {"id": 4, "name": "Policies", "language": "en"}}]}


FIELDS = [
    {"id": 1, "name": "status", "label": "Status", "type": "default_status", "default": True, "choices": STATUS_CHOICES},
    {"id": 2, "name": "ticket_type", "label": "Type", "type": "default_ticket_type", "default": True, "choices": TYPES},
    {"id": 3, "name": "cf_region", "label": "Region", "type": "custom_dropdown", "default": False, "choices": REGIONS},
    {"id": 4, "name": "cf_seats", "label": "Seats", "type": "custom_number", "default": False},
]


# ── The search language: field:value, :> :<, AND, OR, parentheses, null ─────

_TOKEN = re.compile(r"\s*(\(|\)|AND\b|OR\b|([a-z_]+):([<>]?)\s*('[^']*'|[^\s()]+))")


def _search(query: str) -> list:
    tokens, at = [], 0
    while at < len(query.rstrip()):
        m = _TOKEN.match(query, at)
        if not m:
            raise ValueError
        tokens.append(m)
        at = m.end()
    pos = 0

    def value_of(t, field):
        if field == "agent_id":
            return [t["responder_id"]]
        if field == "tag":
            return t["tags"] or [None]
        if field in ("due_by", "fr_due_by", "created_at", "updated_at"):
            return [t[field][:10]]
        if field in ("group_id", "priority", "status", "type"):
            return [t[field]]
        if field in t["custom_fields"]:
            return [t["custom_fields"][field]]
        raise ValueError

    def term():
        nonlocal pos
        m = tokens[pos]
        pos += 1
        if m[1] == "(":
            inner = expr()
            if tokens[pos][1] != ")":
                raise ValueError
            pos += 1
            return inner
        if not m[2]:
            raise ValueError
        field, op, raw = m[2], m[3], m[4].strip("'")

        def test(t):
            have = value_of(t, field)
            if raw == "null":
                return have == [None]
            if op:
                return any(v is not None and ((str(v) >= raw) if op == ">" else (str(v) <= raw)) for v in have)
            return any(str(v) == raw for v in have)
        return test

    def expr():
        nonlocal pos
        left = term()
        while pos < len(tokens) and tokens[pos][1] in ("AND", "OR"):
            op = tokens[pos][1]
            pos += 1
            right = term()
            left = (lambda a, b, o: (lambda t: (a(t) and b(t)) if o == "AND" else (a(t) or b(t))))(left, right, op)
        return left
    try:
        test = expr()
        if pos != len(tokens):
            raise ValueError
        return [t for t in sorted(TICKETS.values(), key=lambda t: t["created_at"], reverse=True) if test(t)]
    except IndexError:
        raise ValueError from None


class Refused(Exception):
    def __init__(self, status, code="", field=None, message=""):
        self.status = status
        self.body = {"description": "Validation failed", "errors": [{"field": field, "message": message, "code": code}]} \
            if status == 400 else {"code": code, "message": message}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _answer(self, status, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _handle(self):
        url = urlsplit(self.path)
        q = {k: v[-1] for k, v in parse_qs(url.query).items()}
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        body = json.loads(raw) if raw else None
        try:
            key = base64.b64decode((self.headers.get("Authorization") or "")[6:]).decode().split(":")[0]
        except ValueError:
            key = ""
        LOG.append((self.command, url.path, q, key, body))
        try:
            if STATE["rate_limit_next"] > 0:
                STATE["rate_limit_next"] -= 1
                return self._answer(429, {"message": "You have exceeded the limit of requests per minute"},
                                    {"Retry-After": str(STATE["retry_after"])})
            if STATE["fail_next"]:
                raise Refused(STATE["fail_next"].pop(0))
            me = KEYS.get(key)
            if me is None:
                raise Refused(401, "invalid_credentials", message="You have to be logged in to perform this action.")
            if not url.path.startswith("/api/v2/"):
                raise Refused(404)
            path = url.path[len("/api/v2"):]
            if self.command == "GET":
                result = self._read(path, q, me)
            else:
                result = self._write(self.command, path, body or {}, me)
                if STATE["drop_writes"]:
                    self.close_connection = True
                    return self.connection.close()
                return self._answer(200 if self.command == "PUT" else 201, result)
            if isinstance(result, list):
                return self._page(url.path, q, result)
            return self._answer(200, result)
        except Refused as r:
            return self._answer(r.status, r.body)

    do_GET = do_POST = do_PUT = do_DELETE = _handle

    def _page(self, path, q, rows):
        try:
            page, size = int(q.get("page", 1)), int(q.get("per_page", 30))
        except ValueError:
            raise Refused(400, "datatype_mismatch", "page", "Value set is of type String.It should be a/an Positive Integer")
        if not 1 <= size <= 100:
            raise Refused(400, "invalid_value", "per_page", "It should be a Positive Integer less than or equal to 100")
        part = rows[(page - 1) * size: page * size]
        headers = {}
        if page * size < len(rows):
            headers["link"] = f"<https://acme.freshdesk.com{path}?{urlencode({**q, 'page': page + 1})}>; rel=\"next\""
        self._answer(200, part, headers)

    def _read(self, path, q, me):
        if path == "/agents/me":
            return _agent(me)
        if path == "/agents":
            if me not in ADMINS:
                raise Refused(403, "access_denied", message="You are not authorized to perform this action.")
            return [_agent(i) for i in AGENT_NAMES]
        if path == "/groups":
            return [{"id": i, "name": n, "description": None, "escalate_to": None, "unassigned_for": "30m", **STAMPS}
                    for i, n in GROUPS.items()]
        if path == "/products":
            return []
        if path == "/companies":
            return [{"id": i, "name": n, "domains": [f"{n.lower()}.example"], "description": None, "note": None,
                     "health_score": "Happy", "account_tier": "Premium", "renewal_date": "2027-01-01T00:00:00Z",
                     "industry": None, "custom_fields": {"plan": "Gold"}, **STAMPS} for i, n in COMPANIES.items()]
        if path == "/contacts":
            rows = [{"id": i, "name": n, "email": f"{n.split()[0].lower()}@example.com", "phone": None, "mobile": None,
                     "company_id": c, "job_title": None, "active": True, "language": "en", "time_zone": "UTC", "tags": [],
                     "custom_fields": {}, **STAMPS} for i, (n, c) in CONTACTS.items()]
            return [r for r in rows if q.get("company_id") in (None, str(r["company_id"]))]
        if path == "/ticket_fields":
            return FIELDS
        if path == "/time_entries":
            rows = [{"id": i, "ticket_id": i, "agent_id": 11 + i % 2, "billable": i % 2 == 0, "note": None,
                     "timer_running": False, "time_spent": ["01:30", "00:45"][i % 2], "executed_at": TICKETS[i]["created_at"],
                     "start_time": TICKETS[i]["created_at"], "created_at": TICKETS[i]["created_at"],
                     "updated_at": TICKETS[i]["created_at"]} for i in range(400, 410)]
            if "billable" in q:
                rows = [r for r in rows if r["billable"] == (q["billable"] == "true")]
            return [r for r in rows if q.get("agent_id") in (None, str(r["agent_id"]))]
        if path == "/surveys/satisfaction_ratings":
            if STATE["new_csat"]:
                raise Refused(403, "require_feature", message="The Surveys feature is not supported in your plan.")
            rows = [{"id": 600 + n, "survey_id": 1, "user_id": 41, "agent_id": 12, "group_id": 21, "ticket_id": t,
                     "feedback": "ok", "ratings": {"default_question": r, "question_2": 100},
                     "created_at": TICKETS[t]["updated_at"], "updated_at": TICKETS[t]["updated_at"]}
                    for n, (t, r) in enumerate([(418, 103), (413, -101), (300, 103)])]
            return [r for r in rows if "created_since" not in q or parse(r["created_at"]) >= parse(q["created_since"])]
        if path == "/customer-satisfaction/surveys":
            if not STATE["new_csat"]:
                raise Refused(403, "require_feature", message="Not enabled")
            return {"data": [{"id": "e0de74e5-215c", "name": "CSAT"}], "paging": {"next": None, "previous": None}}
        if path == "/customer-satisfaction/surveys/e0de74e5-215c/responses":
            n = 1 if "next_token" in q else 0
            if n and q["next_token"] != "tok2":
                raise Refused(400, "invalid_value", "next_token", "bad token")
            answers = [{"question_id": "Q_1", "question_text": "Rate us", "value": 5 - n},
                       {"question_id": "Q_2", "question_text": "Why?", "value": "Quick"}]
            return {"data": [{"id": f"r{n}", "survey_id": "e0de74e5-215c", "user_id": "41", "agent_id": "12",
                              "group_id": None, "ticket_id": 418 - n, "status": "COMPLETE", "answers": answers,
                              "created_at": iso(STATE["now"]), "updated_at": iso(STATE["now"])}],
                    "paging": {"previous": None, "next": None if n else
                               "https://attacker.invalid/api/v2/x?per_page=100&next_token=tok2"}}
        if path == "/search/solutions":
            term = q.get("term", "").lower()
            return [_article(i) for i, (title, text) in ARTICLES.items() if term in (title + text).lower()]
        if m := re.fullmatch(r"/solutions/articles/(\d+)", path):
            if int(m[1]) not in ARTICLES:
                raise Refused(404)
            return _article(int(m[1]))
        if path == "/search/tickets":
            query, page = q.get("query", ""), int(q.get("page", 1))
            if not (query.startswith('"') and query.endswith('"') and 2 < len(query) <= 514) or not 1 <= page <= 10:
                raise Refused(400, "invalid_value", "query", "Invalid query")
            try:
                found = _search(query[1:-1])
            except ValueError:
                raise Refused(400, "invalid_value", "query", "Given query is invalid") from None
            return {"total": len(found), "results": [self._ticket(t, ()) for t in found[(page - 1) * 30: page * 30]]}
        if path == "/tickets":
            return self._tickets(q)
        if m := re.fullmatch(r"/tickets/(archived/)?(\d+)(/conversations)?", path):
            ticket_id, store = int(m[2]), ARCHIVED if m[1] else TICKETS
            if ticket_id not in store:
                raise Refused(404)
            if m[3]:
                return THREADS.get(ticket_id, [])
            t = store[ticket_id]
            include = q.get("include", "").split(",")
            out = self._ticket(t, (*include, "description"))
            name, company = CONTACTS[t["requester_id"]]
            if "requester" in include:
                out["requester"] = {"id": t["requester_id"], "name": name, "email": f"{name.split()[0].lower()}@example.com"}
            if "company" in include and company:
                out["company"] = {"id": company, "name": COMPANIES[company]}
            return out
        raise Refused(404)

    @staticmethod
    def _ticket(t, include):
        hidden = {"stats", "description", "description_text"} - set(include)
        if "description" in include:
            hidden.discard("description_text")
        return {k: v for k, v in t.items() if k not in hidden}

    def _tickets(self, q):
        include = [i for i in q.get("include", "").split(",") if i]
        if set(include) - {"stats", "requester", "description"}:
            raise Refused(400, "invalid_value", "include", "It should be one of these values: 'stats,requester,description'")
        rows = list(TICKETS.values())
        if "updated_since" in q:
            rows = [t for t in rows if parse(t["updated_at"]) >= parse(q["updated_since"])]
        else:
            rows = [t for t in rows if parse(t["created_at"]) >= STATE["now"] - timedelta(days=30)]
        for key in ("company_id", "requester_id"):
            if key in q:
                rows = [t for t in rows if str(t[key]) == q[key]]
        rows.sort(key=lambda t: t[q.get("order_by", "created_at")], reverse=q.get("order_type", "desc") == "desc")
        return [self._ticket(t, include) for t in rows]

    def _write(self, method, path, body, me):
        def valid(b):
            if "status" in b and str(b["status"]) not in STATUS_CHOICES:
                raise Refused(400, "invalid_value", "status", "It should be one of these values: '2,3,4,5,6'")
            if b.get("type") is not None and b["type"] not in TYPES:
                raise Refused(400, "invalid_value", "type", f"It should be one of these values: '{','.join(TYPES)}'")
        now = iso(datetime.now(timezone.utc))
        STATE["next_id"] += 1
        if method == "POST" and path == "/tickets":
            valid(body)
            for need in ("email", "subject", "description"):
                if not body.get(need):
                    raise Refused(400, "missing_field", need, "Mandatory attribute missing")
            t = {**_ticket(STATE["next_id"], datetime.now(timezone.utc), body.get("status", 2), datetime.now(timezone.utc)),
                 "tags": [], "group_id": None, "responder_id": None, "type": None,
                 **{k: v for k, v in body.items() if k != "email"}}
            TICKETS[t["id"]] = t
            return self._ticket(t, ("description",))
        m = re.fullmatch(r"/tickets/(\d+)(/notes|/reply)?", path)
        if not m or int(m[1]) not in TICKETS:
            raise Refused(404)
        t = TICKETS[int(m[1])]
        if method == "PUT" and not m[2]:
            valid(body)
            t.update(body, updated_at=now)
            return self._ticket(t, ("description",))
        if method != "POST" or not m[2]:
            raise Refused(405)
        if not body.get("body"):
            raise Refused(400, "missing_field", "body", "Mandatory attribute missing")
        note = m[2] == "/notes"
        msg = _message(STATE["next_id"], t["id"], me, body["body"], datetime.now(timezone.utc), source=2 if note else 0,
                       private=body.get("private", True) if note else False,
                       to_emails=[] if note else ["dana@example.com"], cc_emails=body.get("cc_emails", []))
        THREADS.setdefault(t["id"], []).append(msg)
        # A reply's answer names the recipients replied_to, unlike the conversation list.
        return msg if note else {**{k: v for k, v in msg.items() if k != "to_emails"}, "replied_to": msg["to_emails"]}


def serve(port: int = 0) -> ThreadingHTTPServer:
    reset()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8899)
    srv = serve(ap.parse_args().port)
    print(f"mock Freshdesk on http://127.0.0.1:{srv.server_port}", flush=True)
    shown = 0
    import time
    while True:
        time.sleep(0.5)
        for method, path, q, key, body in LOG[shown:]:
            print(method, path, q, KEYS.get(key), body or "", flush=True)
            shown += 1
