#!/usr/bin/env python3
"""Mock Workday tenant for the `workday` connector.

Workday has no public sandbox (implementation tenants belong to customers and
partners), so this stands in at the protocol level for the three surfaces the
connector speaks:

* **OAuth 2.0 token endpoint** — ``POST /ccx/oauth2/{tenant}/token`` with the
  ``refresh_token`` grant (an *API Client for Integrations* refresh token bound
  to an Integration System User), the ``jwt-bearer`` grant (RS256 assertion,
  ``aud`` = ``"wd"``) and the ``authorization_code`` grant behind
  ``GET /{tenant}/authorize`` (per-user sign-in). Client authentication is HTTP
  Basic ``client_id:client_secret``.
* **WQL** — ``/api/wql/v1/{tenant}/dataSources``, ``/dataSources/{id}/fields``
  and ``/data`` (GET with ``query=``, POST with a JSON body). Bearer only: an
  Integration System User's Basic credentials get a 401, exactly the failure a
  customer sees when they try WQL without an OAuth client. A token without the
  *System* scope gets a 403.
* **RaaS** — ``/ccx/service/customreport2/{tenant}/{owner}/{report}`` with
  ``format=json`` / ``format=csv`` and ``?xsds`` (the report's XML schema).
  Basic or Bearer.

Deliberately faithful to the details that shape the client:

* WQL ``limit`` is capped at 10,000 (larger is a 400); ``/dataSources`` and
  ``/fields`` cap ``limit`` at 100 and page with ``offset``.
* Instance fields come back as ``{"descriptor": ..., "id": ...}`` objects and
  multi-instance fields as lists of them; a ``WHERE`` on an instance field
  matches its **id** (WID), not its name.
* An unknown field or data source is a 400 whose body names it — the message
  a client must surface for the agent to fix its query.
* RaaS JSON carries every value as a **string** under ``Report_Entry``;
  references are descriptors; groups are lists of objects. Types live only in
  the XSD. A required prompt that is missing is a 400.
* A report not shared with the caller is a 403.
* Row-level security: the ISU sees every worker; a signed-in user
  (``lmcneil``) sees only her own organization, like a constrained security
  group.
* ``--rate-limit N`` answers 429 with ``Retry-After`` past N requests/second.

All data is synthetic and deterministic.

Run:  uv run python tools/workday/mock_server.py [--port 8911]
Then point a Workday connection at:
    host      = http://127.0.0.1:8911     tenant = acme
    OAuth     : client_id=bow-client  client_secret=bow-secret  refresh_token=RT-ISU-BOW
    ISU Basic : ISU_BOW / isu-password
    RaaS      : http://127.0.0.1:8911/ccx/service/customreport2/acme/lmcneil/Headcount_by_Org
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import random
import re
import secrets
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import jwt
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response

TENANT = "acme"
CLIENT_ID = "bow-client"
CLIENT_SECRET = "bow-secret"
ISU_USER = "ISU_BOW"
ISU_PASSWORD = "isu-password"
REFRESH_TOKENS: Dict[str, dict] = {
    # An API Client for Integrations refresh token, generated for the ISU.
    "RT-ISU-BOW": {"principal": ISU_USER, "scopes": {"System", "Staffing", "Financial Accounting"}},
    # Same ISU, but the API client was registered without the System scope.
    "RT-NO-SYSTEM": {"principal": ISU_USER, "scopes": {"Staffing"}},
}
# client_id -> PEM public key, for the jwt-bearer grant (tests register one).
JWT_PUBLIC_KEYS: Dict[str, str] = {}
ACCESS_TTL = 3600
ROTATE_REFRESH_TOKENS = False   # Workday's "Non-Expiring Refresh Tokens" unticked
RATE_LIMIT_PER_SEC = 0
FAULTS: List[str] = []          # "429" | "503" — injected once each, in order (tests)
SIGNED_IN_USER = "lmcneil"      # who /authorize signs in (per-user OAuth)

_tokens: Dict[str, dict] = {}   # access token -> {principal, scopes, exp}
_codes: Dict[str, dict] = {}
_calls: List[float] = []
REQUEST_LOG: List[Tuple[str, str]] = []   # (method, path?query)

app = FastAPI(title="Mock Workday")


def _wid(*parts: str) -> str:
    return hashlib.md5("/".join(parts).encode()).hexdigest()


def _ref(kind: str, name: str) -> dict:
    return {"descriptor": name, "id": _wid(kind, name)}


# ── synthetic tenant data ─────────────────────────────────────────────────

_rng = random.Random(42)

LOCATIONS = [
    ("LOC-SF", "San Francisco", "United States of America"),
    ("LOC-NY", "New York", "United States of America"),
    ("LOC-LON", "London", "United Kingdom"),
    ("LOC-TLV", "Tel Aviv", "Israel"),
]
ORGS = [
    ("SUP-100", "Executive Office", None, "LOC-SF"),
    ("SUP-200", "Global Support", "Executive Office", "LOC-NY"),
    ("SUP-300", "Engineering", "Executive Office", "LOC-TLV"),
    ("SUP-310", "Platform Engineering", "Engineering", "LOC-TLV"),
    ("SUP-400", "Sales EMEA", "Executive Office", "LOC-LON"),
    ("SUP-500", "Finance", "Executive Office", "LOC-SF"),
]
JOB_PROFILES = {
    "Executive Office": ["Chief Executive Officer", "Executive Assistant"],
    "Global Support": ["Support Manager", "Support Engineer"],
    "Engineering": ["VP Engineering", "Software Engineer"],
    "Platform Engineering": ["Engineering Manager", "Senior Software Engineer", "Site Reliability Engineer"],
    "Sales EMEA": ["Sales Director", "Account Executive"],
    "Finance": ["Controller", "Accountant"],
}
SALARY = {"Chief Executive Officer": 420000, "VP Engineering": 310000, "Controller": 190000,
          "Sales Director": 210000, "Support Manager": 140000, "Engineering Manager": 230000}
SKILLS = ["Python", "SQL", "Negotiation", "Kubernetes", "Accounting", "Customer Success", "Leadership"]
FIRST = ["Logan", "Maya", "Noa", "Oliver", "Priya", "Quinn", "Ravi", "Sara", "Tom", "Uma", "Victor",
         "Wen", "Yael", "Zoe", "Amir", "Beth", "Chen", "Dana", "Eli", "Fatima"]
LAST = ["McNeil", "Cohen", "Garcia", "Smith", "Patel", "Levi", "Okafor", "Kim", "Novak", "Rossi"]


def _build_workers() -> List[dict]:
    workers: List[dict] = []
    managers: Dict[str, dict] = {}
    n = 0
    for org_id, org, _parent, loc_id in ORGS:
        loc_name = next(l[1] for l in LOCATIONS if l[0] == loc_id)
        size = 8 if org in ("Engineering", "Platform Engineering", "Global Support") else 5
        for i in range(size):
            n += 1
            # Logan McNeil manages Global Support: the per-user sign-in in
            # this mock is her, and she sees only her own organization.
            if org == "Global Support" and i == 0:
                first, last = "Logan", "McNeil"
            else:
                first, last = FIRST[(n * 7) % len(FIRST)], LAST[(n * 3) % len(LAST)]
            name = f"{first} {last}"
            profile = JOB_PROFILES[org][0] if i == 0 else JOB_PROFILES[org][1 + (i % (len(JOB_PROFILES[org]) - 1))]
            base = SALARY.get(profile, 85000 + _rng.randint(0, 9) * 7500)
            hire = date(2015, 1, 5) + timedelta(days=_rng.randint(0, 3800))
            contingent = (i == size - 1 and org != "Executive Office")
            worker = {
                "employeeID": f"{21000 + n}",
                "fullName": name,
                "email": f"{first.lower()}.{last.lower()}{n}@acme.example",
                "hireDate": hire.isoformat(),
                "isActive": not (n % 11 == 0),
                "isManager": i == 0,
                "workerType": _ref("workerType", "Contingent Worker" if contingent else "Employee"),
                "timeType": _ref("timeType", "Part time" if n % 9 == 0 else "Full time"),
                "supervisoryOrganization": _ref("org", org),
                "location": _ref("location", loc_name),
                "jobProfile": _ref("jobProfile", profile),
                "annualBaseSalary": float(base),
                "fte": 0.5 if n % 9 == 0 else 1.0,
                "skills": [_ref("skill", s) for s in sorted(_rng.sample(SKILLS, 2))],
                "manager": None,
            }
            if i == 0:
                managers[org] = worker
            workers.append(worker)
    for w in workers:
        org = w["supervisoryOrganization"]["descriptor"]
        mgr = managers[org]
        if mgr is w:
            parent = next(o[2] for o in ORGS if o[1] == org)
            mgr = managers.get(parent) if parent else None
        w["manager"] = _ref("worker", mgr["fullName"]) if mgr else None
    return workers


WORKERS = _build_workers()


def _orgs() -> List[dict]:
    rows = []
    for org_id, org, parent, loc_id in ORGS:
        loc_name = next(l[1] for l in LOCATIONS if l[0] == loc_id)
        members = [w for w in WORKERS if w["supervisoryOrganization"]["descriptor"] == org]
        mgr = next(w for w in members if w["isManager"])
        rows.append({
            "organizationID": org_id,
            "organizationName": org,
            "manager": _ref("worker", mgr["fullName"]),
            "superiorOrganization": _ref("org", parent) if parent else None,
            "location": _ref("location", loc_name),
            "headcount": len(members),
        })
    return rows


def _locations() -> List[dict]:
    return [{"locationID": lid, "locationName": name, "city": name, "country": _ref("country", country)}
            for lid, name, country in LOCATIONS]


def _journal_lines() -> List[dict]:
    rng = random.Random(7)
    accounts = ["4000:Revenue", "5000:Cost of Goods Sold", "6100:Salaries", "6200:Rent", "6300:Software",
                "1000:Cash"]
    cost_centers = ["CC-ENG", "CC-SUP", "CC-SALES", "CC-G&A"]
    rows = []
    for i in range(1, 361):
        d = date(2026, 1, 1) + timedelta(days=(i * 3) % 340)
        account = accounts[i % len(accounts)]
        amount = round(rng.uniform(250, 25000), 2)
        debit = account.split(":")[0] >= "5000"
        rows.append({
            "journalNumber": f"JE-{2026}{i:05d}",
            "accountingDate": d.isoformat(),
            "company": _ref("company", "Acme Inc." if i % 5 else "Acme UK Ltd."),
            "ledgerAccount": _ref("ledgerAccount", account),
            "costCenter": _ref("costCenter", cost_centers[i % len(cost_centers)]),
            "debitAmount": amount if debit else 0.0,
            "creditAmount": 0.0 if debit else amount,
            "memo": f"Synthetic entry {i}",
            "journalStatus": _ref("journalStatus", "Draft" if i % 17 == 0 else "Posted"),
        })
    return rows


# alias -> (descriptor, [(alias, descriptor, type)], rows)
DATA_SOURCES: Dict[str, dict] = {
    "allWorkers": {
        "descriptor": "All Workers",
        "fields": [
            ("employeeID", "Employee ID", "Text"),
            ("fullName", "Full Name", "Text"),
            ("email", "Primary Work Email", "Text"),
            ("hireDate", "Hire Date", "Date"),
            ("isActive", "Active", "Boolean"),
            ("isManager", "Is Manager", "Boolean"),
            ("workerType", "Worker Type", "Single instance"),
            ("timeType", "Time Type", "Single instance"),
            ("supervisoryOrganization", "Supervisory Organization", "Single instance"),
            ("location", "Location", "Single instance"),
            ("jobProfile", "Job Profile", "Single instance"),
            ("manager", "Manager", "Single instance"),
            ("annualBaseSalary", "Annual Base Salary", "Currency"),
            ("fte", "FTE", "Numeric"),
            ("skills", "Skills", "Multi-instance"),
        ],
        "rows": lambda: WORKERS,
        "secured_by_org": "supervisoryOrganization",
    },
    "allSupervisoryOrganizations": {
        "descriptor": "All Supervisory Organizations",
        "fields": [
            ("organizationID", "Organization ID", "Text"),
            ("organizationName", "Organization Name", "Text"),
            ("manager", "Manager", "Single instance"),
            ("superiorOrganization", "Superior Organization", "Single instance"),
            ("location", "Location", "Single instance"),
            ("headcount", "Headcount", "Numeric"),
        ],
        "rows": _orgs,
    },
    "allLocations": {
        "descriptor": "All Locations",
        "fields": [
            ("locationID", "Location ID", "Text"),
            ("locationName", "Location Name", "Text"),
            ("city", "City", "Text"),
            ("country", "Country", "Single instance"),
        ],
        "rows": _locations,
    },
    "journalLines": {
        "descriptor": "Journal Lines",
        "fields": [
            ("journalNumber", "Journal Number", "Text"),
            ("accountingDate", "Accounting Date", "Date"),
            ("company", "Company", "Single instance"),
            ("ledgerAccount", "Ledger Account", "Single instance"),
            ("costCenter", "Cost Center", "Single instance"),
            ("debitAmount", "Debit Amount", "Currency"),
            ("creditAmount", "Credit Amount", "Currency"),
            ("memo", "Memo", "Text"),
            ("journalStatus", "Journal Status", "Single instance"),
        ],
        "rows": _journal_lines,
        "scope": "Financial Accounting",
    },
}
for _alias, _ds in DATA_SOURCES.items():
    _ds["id"] = _wid("dataSource", _alias)
_BY_ID = {ds["id"]: alias for alias, ds in DATA_SOURCES.items()}


# ── middleware: request log + rate limit ──────────────────────────────────

@app.middleware("http")
async def _log_and_throttle(request: Request, call_next):
    REQUEST_LOG.append((request.method, request.url.path + (f"?{request.url.query}" if request.url.query else "")))
    if FAULTS and request.url.path != "/health":
        fault = FAULTS.pop(0)
        if fault == "429":
            return JSONResponse({"error": "Too many requests"}, status_code=429, headers={"Retry-After": "0"})
        return PlainTextResponse("Service Unavailable", status_code=503)
    if RATE_LIMIT_PER_SEC and request.url.path != "/health":
        now = time.monotonic()
        while _calls and now - _calls[0] > 1.0:
            _calls.pop(0)
        if len(_calls) >= RATE_LIMIT_PER_SEC:
            return JSONResponse({"error": "Too many requests"}, status_code=429, headers={"Retry-After": "1"})
        _calls.append(now)
    return await call_next(request)


# ── auth ──────────────────────────────────────────────────────────────────

def _basic(request: Request) -> Optional[Tuple[str, str]]:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        return None
    try:
        user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:
        return None
    return user, pw


def _bearer(request: Request) -> Optional[dict]:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    tok = _tokens.get(header[7:].strip())
    if not tok or tok["exp"] < time.time():
        return {"invalid": True}
    return tok


def _issue(principal: str, scopes: set) -> dict:
    token = "AT-" + secrets.token_urlsafe(18)
    _tokens[token] = {"principal": principal, "scopes": set(scopes), "exp": time.time() + ACCESS_TTL}
    return {"access_token": token, "token_type": "Bearer", "expires_in": ACCESS_TTL}


def _oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": error, "error_description": description}, status_code=status)


@app.post("/ccx/oauth2/{tenant}/token")
async def token(tenant: str, request: Request):
    if tenant != TENANT:
        return _oauth_error("invalid_request", f"Unknown tenant {tenant}", 404)
    form = dict(await request.form())
    creds = _basic(request) or (form.get("client_id"), form.get("client_secret"))
    grant = form.get("grant_type")
    if grant == "urn:ietf:params:oauth:grant-type:jwt-bearer":
        assertion = form.get("assertion") or ""
        try:
            unverified = jwt.decode(assertion, options={"verify_signature": False})
        except Exception:
            return _oauth_error("invalid_grant", "Malformed assertion")
        client = unverified.get("iss")
        key = JWT_PUBLIC_KEYS.get(client)
        if not key:
            return _oauth_error("invalid_client", "No x509 certificate registered for this API client", 401)
        try:
            claims = jwt.decode(assertion, key, algorithms=["RS256"], audience="wd")
        except jwt.InvalidTokenError as exc:
            return _oauth_error("invalid_grant", f"Invalid assertion: {exc}")
        if claims.get("sub") != ISU_USER:
            return _oauth_error("invalid_grant", "Unknown integration system user")
        return _issue(claims["sub"], {"System", "Staffing", "Financial Accounting"})

    if creds != (CLIENT_ID, CLIENT_SECRET):
        return _oauth_error("invalid_client", "Invalid client credentials", 401)
    if grant == "refresh_token":
        rt = form.get("refresh_token") or ""
        info = REFRESH_TOKENS.get(rt)
        if not info:
            return _oauth_error("invalid_grant", "Invalid refresh token")
        body = _issue(info["principal"], info["scopes"])
        if ROTATE_REFRESH_TOKENS:
            new_rt = "RT-" + secrets.token_urlsafe(12)
            REFRESH_TOKENS[new_rt] = REFRESH_TOKENS.pop(rt)
            body["refresh_token"] = new_rt
        return body
    if grant == "authorization_code":
        code = _codes.pop(form.get("code") or "", None)
        if not code:
            return _oauth_error("invalid_grant", "Invalid authorization code")
        body = _issue(code["principal"], {"System", "Staffing"})
        rt = "RT-USER-" + secrets.token_urlsafe(10)
        REFRESH_TOKENS[rt] = {"principal": code["principal"], "scopes": {"System", "Staffing"}}
        body["refresh_token"] = rt
        return body
    return _oauth_error("unsupported_grant_type", f"Unsupported grant_type {grant!r}")


@app.get("/{tenant}/authorize")
def authorize(tenant: str, request: Request):
    """Per-user sign-in: auto-approves as SIGNED_IN_USER and redirects back."""
    params = request.query_params
    if tenant != TENANT or params.get("client_id") != CLIENT_ID:
        return PlainTextResponse("Unknown API client", status_code=400)
    code = "CODE-" + secrets.token_urlsafe(10)
    _codes[code] = {"principal": SIGNED_IN_USER}
    query = {"code": code}
    if params.get("state"):
        query["state"] = params["state"]
    return RedirectResponse(f"{params.get('redirect_uri')}?{urlencode(query)}", status_code=302)


def _wql_auth(request: Request) -> Tuple[Optional[dict], Optional[JSONResponse]]:
    tok = _bearer(request)
    if tok is None:
        if _basic(request):
            return None, JSONResponse({"error": "invalid request: WQL requires an OAuth 2.0 bearer token"},
                                      status_code=401)
        return None, JSONResponse({"error": "Unauthorized"}, status_code=401)
    if tok.get("invalid"):
        return None, JSONResponse({"error": "invalid_token", "message": "Access token is invalid or expired"},
                                  status_code=401)
    if "System" not in tok["scopes"]:
        return None, JSONResponse(
            {"error": "Forbidden", "message": "The API client is not authorized for the System functional area"},
            status_code=403)
    return tok, None


# ── WQL ───────────────────────────────────────────────────────────────────

def _page_params(request: Request, cap: int) -> Tuple[int, int, Optional[JSONResponse]]:
    try:
        limit = int(request.query_params.get("limit", "20"))
        offset = int(request.query_params.get("offset", "0"))
    except ValueError:
        return 0, 0, JSONResponse({"error": "invalid request: limit/offset must be integers"}, status_code=400)
    if limit < 0 or limit > cap:
        return 0, 0, JSONResponse({"error": f"invalid request: limit must be between 0 and {cap}"},
                                  status_code=400)
    return limit, offset, None


@app.get("/api/wql/v1/{tenant}/dataSources")
def data_sources(tenant: str, request: Request):
    tok, err = _wql_auth(request)
    if err:
        return err
    limit, offset, err = _page_params(request, 100)
    if err:
        return err
    search = (request.query_params.get("search") or "").lower()
    items = [
        {"id": ds["id"], "descriptor": ds["descriptor"], "alias": alias,
         "href": f"/api/wql/v1/{tenant}/dataSources/{ds['id']}"}
        for alias, ds in DATA_SOURCES.items()
        if (not ds.get("scope") or ds["scope"] in tok["scopes"])
        and (not search or search in alias.lower() or search in ds["descriptor"].lower())
    ]
    return {"total": len(items), "data": items[offset:offset + limit]}


@app.get("/api/wql/v1/{tenant}/dataSources/{ds_id}/fields")
def data_source_fields(tenant: str, ds_id: str, request: Request):
    tok, err = _wql_auth(request)
    if err:
        return err
    limit, offset, err = _page_params(request, 100)
    if err:
        return err
    alias = _BY_ID.get(ds_id)
    if not alias:
        return JSONResponse({"error": f"invalid request: data source {ds_id} not found"}, status_code=404)
    fields = [{"id": _wid("field", alias, a), "descriptor": d, "alias": a, "type": t}
              for a, d, t in DATA_SOURCES[alias]["fields"]]
    return {"total": len(fields), "data": fields[offset:offset + limit]}


class WqlError(Exception):
    pass


_TOKEN_RE = re.compile(r"""\s*(?:
    (?P<str>'(?:[^']|'')*')
  | (?P<num>-?\d+(?:\.\d+)?)
  | (?P<op><=|>=|!=|<>|=|<|>|\(|\)|,|\*)
  | (?P<word>[A-Za-z_][A-Za-z0-9_.]*)
)""", re.X)

_KEYWORDS = {"select", "from", "where", "and", "or", "not", "in", "is", "null", "empty", "order", "by",
             "asc", "desc", "limit", "group", "as", "true", "false", "like"}


def _tokenize(text: str) -> List[Tuple[str, Any]]:
    tokens, pos = [], 0
    text = text.strip().rstrip(";")
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip() == "":
                break
            raise WqlError(f"invalid query: unexpected character at position {pos}: {text[pos:pos + 12]!r}")
        pos = m.end()
        if m.group("str") is not None:
            tokens.append(("str", m.group("str")[1:-1].replace("''", "'")))
        elif m.group("num") is not None:
            tokens.append(("num", float(m.group("num"))))
        elif m.group("op") is not None:
            tokens.append(("op", m.group("op")))
        else:
            w = m.group("word")
            tokens.append(("kw", w.lower()) if w.lower() in _KEYWORDS else ("id", w))
    return tokens


class _Parser:
    AGGS = {"count", "sum", "avg", "min", "max"}

    def __init__(self, text: str):
        self.t = _tokenize(text)
        self.i = 0

    def peek(self, kind=None, value=None):
        if self.i >= len(self.t):
            return None
        tok = self.t[self.i]
        if kind and tok[0] != kind:
            return None
        if value is not None and tok[1] != value:
            return None
        return tok

    def take(self, kind=None, value=None):
        tok = self.peek(kind, value)
        if tok is None:
            got = self.t[self.i] if self.i < len(self.t) else ("end", "end of query")
            raise WqlError(f"invalid query: expected {value or kind}, found {got[1]!r}")
        self.i += 1
        return tok

    def parse(self) -> dict:
        self.take("kw", "select")
        items = [self.select_item()]
        while self.peek("op", ","):
            self.take()
            items.append(self.select_item())
        self.take("kw", "from")
        source = self.take("id")[1]
        params = {}
        if self.peek("op", "("):
            self.take()
            while not self.peek("op", ")"):
                key = self.take("id")[1]
                self.take("op", "=")
                params[key] = self.take()[1]
                if self.peek("op", ","):
                    self.take()
            self.take("op", ")")
        where = None
        if self.peek("kw", "where"):
            self.take()
            where = self.expr()
        group = []
        if self.peek("kw", "group"):
            self.take()
            self.take("kw", "by")
            group.append(self.take("id")[1])
            while self.peek("op", ","):
                self.take()
                group.append(self.take("id")[1])
        order = []
        if self.peek("kw", "order"):
            self.take()
            self.take("kw", "by")
            while True:
                name = self.take("id")[1]
                desc = False
                if self.peek("kw", "desc"):
                    self.take()
                    desc = True
                elif self.peek("kw", "asc"):
                    self.take()
                order.append((name, desc))
                if not self.peek("op", ","):
                    break
                self.take()
        limit = None
        if self.peek("kw", "limit"):
            self.take()
            limit = int(self.take("num")[1])
        if self.i != len(self.t):
            raise WqlError(f"invalid query: unexpected {self.t[self.i][1]!r}")
        return {"items": items, "source": source, "params": params, "where": where,
                "group": group, "order": order, "limit": limit}

    def select_item(self) -> dict:
        if self.peek("op", "*"):
            raise WqlError("invalid query: SELECT * is not supported; list the fields")
        name = self.take("id")[1]
        if name.lower() in self.AGGS and self.peek("op", "("):
            self.take()
            if self.peek("op", "*"):
                self.take()
                arg = "*"
            else:
                arg = self.take("id")[1]
            self.take("op", ")")
            alias = f"{name.lower()}_{arg}" if arg != "*" else "count"
            if self.peek("kw", "as"):
                self.take()
                alias = self.take("id")[1]
            return {"agg": name.lower(), "field": arg, "alias": alias}
        return {"field": name, "alias": name}

    def expr(self):
        node = self.term()
        while self.peek("kw", "or"):
            self.take()
            node = ("or", node, self.term())
        return node

    def term(self):
        node = self.factor()
        while self.peek("kw", "and"):
            self.take()
            node = ("and", node, self.factor())
        return node

    def factor(self):
        if self.peek("kw", "not"):
            self.take()
            return ("not", self.factor())
        if self.peek("op", "("):
            self.take()
            node = self.expr()
            self.take("op", ")")
            return node
        field = self.take("id")[1]
        if self.peek("kw", "is"):
            self.take()
            neg = bool(self.peek("kw", "not") and self.take())
            if not (self.peek("kw", "empty") or self.peek("kw", "null")):
                raise WqlError("invalid query: expected EMPTY after IS")
            self.take()
            return ("isempty", field, neg)
        if self.peek("kw", "not") or self.peek("kw", "in"):
            neg = bool(self.peek("kw", "not") and self.take())
            self.take("kw", "in")
            self.take("op", "(")
            values = [self.literal()]
            while self.peek("op", ","):
                self.take()
                values.append(self.literal())
            self.take("op", ")")
            return ("in", field, values, neg)
        op = self.take("op")[1]
        if op not in ("=", "!=", "<>", "<", ">", "<=", ">="):
            raise WqlError(f"invalid query: unsupported operator {op!r}")
        return ("cmp", field, op, self.literal())

    def literal(self):
        tok = self.take()
        if tok[0] in ("str", "num"):
            return tok[1]
        if tok == ("kw", "true"):
            return True
        if tok == ("kw", "false"):
            return False
        raise WqlError(f"invalid query: expected a literal, found {tok[1]!r}")


def _field_types(alias: str) -> Dict[str, str]:
    return {a: t for a, _d, t in DATA_SOURCES[alias]["fields"]}


def _check_field(alias: str, name: str):
    if name not in _field_types(alias):
        raise WqlError(f"invalid query: field '{name}' not found in data source {alias}")


def _scalar_for_compare(value: Any, ftype: str):
    if ftype in ("Single instance",):
        return value["id"] if isinstance(value, dict) else None
    return value


def _eval(node, row: dict, alias: str) -> bool:
    kind = node[0]
    if kind == "and":
        return _eval(node[1], row, alias) and _eval(node[2], row, alias)
    if kind == "or":
        return _eval(node[1], row, alias) or _eval(node[2], row, alias)
    if kind == "not":
        return not _eval(node[1], row, alias)
    field = node[1]
    _check_field(alias, field)
    ftype = _field_types(alias)[field]
    raw = row.get(field)
    if kind == "isempty":
        empty = raw in (None, "", [])
        return not empty if node[2] else empty
    if ftype == "Multi-instance":
        ids = {r["id"] for r in raw or []}
        if kind == "in":
            hit = bool(ids & set(node[2]))
            return not hit if node[3] else hit
        return (node[3] in ids) if node[2] == "=" else (node[3] not in ids)
    value = _scalar_for_compare(raw, ftype)
    if kind == "in":
        hit = value in node[2]
        return not hit if node[3] else hit
    op, lit = node[2], node[3]
    if value is None:
        return op in ("!=", "<>") and lit is not None
    if ftype in ("Numeric", "Currency") and isinstance(lit, str):
        try:
            lit = float(lit)
        except ValueError:
            raise WqlError(f"invalid query: {field} is {ftype}; cannot compare with {lit!r}")
    if ftype in ("Text", "Date", "Single instance") and isinstance(lit, float):
        raise WqlError(f"invalid query: {field} is {ftype}; compare it with a quoted value")
    try:
        return {"=": value == lit, "!=": value != lit, "<>": value != lit, "<": value < lit,
                ">": value > lit, "<=": value <= lit, ">=": value >= lit}[op]
    except TypeError:
        raise WqlError(f"invalid query: cannot compare {field} ({ftype}) with {lit!r}")


def _visible_rows(alias: str, principal: str) -> List[dict]:
    ds = DATA_SOURCES[alias]
    rows = ds["rows"]()
    org_field = ds.get("secured_by_org")
    if org_field and principal != ISU_USER:
        me = next(w for w in WORKERS if w["fullName"] == "Logan McNeil")
        mine = me["supervisoryOrganization"]["id"]
        rows = [r for r in rows if r[org_field]["id"] == mine]
    return rows


def run_wql(text: str, principal: str, scopes: set) -> List[dict]:
    q = _Parser(text).parse()
    alias = q["source"]
    if alias not in DATA_SOURCES:
        raise WqlError(f"invalid query: data source '{alias}' not found")
    scope = DATA_SOURCES[alias].get("scope")
    if scope and scope not in scopes:
        raise WqlError(f"invalid query: data source '{alias}' not found")
    for item in q["items"]:
        if item["field"] != "*":
            _check_field(alias, item["field"])
    rows = [r for r in _visible_rows(alias, principal) if q["where"] is None or _eval(q["where"], r, alias)]
    aggs = [i for i in q["items"] if "agg" in i]
    if aggs or q["group"]:
        plain = [i["field"] for i in q["items"] if "agg" not in i]
        if set(plain) - set(q["group"]):
            raise WqlError("invalid query: fields must be aggregated or listed in GROUP BY")
        groups: Dict[str, List[dict]] = {}
        keys: Dict[str, dict] = {}
        for r in rows:
            key = json.dumps([r.get(g) for g in q["group"]], sort_keys=True, default=str)
            groups.setdefault(key, []).append(r)
            keys[key] = {g: r.get(g) for g in q["group"]}
        out = []
        for key, members in groups.items():
            rec = dict(keys[key])
            for a in aggs:
                vals = [m.get(a["field"]) for m in members] if a["field"] != "*" else members
                nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
                rec[a["alias"]] = {
                    "count": len([v for v in vals if v is not None]),
                    "sum": round(sum(nums), 2), "avg": round(sum(nums) / len(nums), 2) if nums else None,
                    "min": min(nums) if nums else None, "max": max(nums) if nums else None,
                }[a["agg"]]
            out.append(rec)
        rows = out
    else:
        rows = [{i["alias"]: r.get(i["field"]) for i in q["items"]} for r in rows]
    for name, desc in reversed(q["order"]):
        def key(r, name=name):
            v = r.get(name)
            if isinstance(v, dict):
                v = v.get("descriptor")
            return (v is None, v if not isinstance(v, list) else len(v))
        rows.sort(key=key, reverse=desc)
    if q["limit"] is not None:
        rows = rows[:q["limit"]]
    elif len(rows) > 1_000_000:
        raise WqlError("invalid query: more than 1,000,000 rows; add a LIMIT clause")
    return rows


async def _wql_data(tenant: str, request: Request, query: Optional[str], limit: int, offset: int):
    tok, err = _wql_auth(request)
    if err:
        return err
    if not query:
        return JSONResponse({"error": "invalid request: query is required"}, status_code=400)
    try:
        rows = run_wql(query, tok["principal"], tok["scopes"])
    except WqlError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"total": len(rows), "data": rows[offset:offset + limit]}


@app.get("/api/wql/v1/{tenant}/data")
async def wql_get(tenant: str, request: Request):
    limit, offset, err = _page_params(request, 10000)
    if err:
        return err
    query = request.query_params.get("query")
    if query and len(query) > 2048:
        return JSONResponse({"error": "invalid request: query longer than 2,048 characters; use POST"},
                            status_code=400)
    return await _wql_data(tenant, request, query, limit, offset)


@app.post("/api/wql/v1/{tenant}/data")
async def wql_post(tenant: str, request: Request):
    limit, offset, err = _page_params(request, 10000)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid request: body must be JSON {\"query\": ...}"}, status_code=400)
    query = (body or {}).get("query")
    if query and len(query) > 16000:
        return JSONResponse({"error": "invalid request: query longer than 16,000 characters"}, status_code=400)
    return await _wql_data(tenant, request, query, limit, offset)


# ── RaaS ──────────────────────────────────────────────────────────────────

# report -> (owner, [(element, xsd type, label, kind)], required prompts, rows fn, shared with ISU)
# kind: "simple" | "ref" (descriptor reference) | "group" (list of sub-entries)

def _headcount_rows(params) -> List[dict]:
    rows = []
    for w in WORKERS:
        rows.append({
            "Worker": w["fullName"],
            "Employee_ID": w["employeeID"],
            "Supervisory_Organization": w["supervisoryOrganization"]["descriptor"],
            "Location": w["location"]["descriptor"],
            "Hire_Date": w["hireDate"],
            "FTE": f"{w['fte']:.1f}",
            "Active": "1" if w["isActive"] else "0",
            "Skills_group": [{"Skill": s["descriptor"]} for s in w["skills"]],
        })
    return rows


def _comp_rows(params) -> List[dict]:
    as_of = params.get("Effective_as_of_Date")
    org = params.get("Organization")
    rows = []
    for w in WORKERS:
        if as_of and w["hireDate"] > as_of[:10]:
            continue
        if org and w["supervisoryOrganization"]["descriptor"] != org:
            continue
        rows.append({
            "Worker": w["fullName"],
            "Job_Profile": w["jobProfile"]["descriptor"],
            "Annual_Base_Salary": f"{w['annualBaseSalary']:.2f}",
            "Currency": "USD",
            "Supervisory_Organization": w["supervisoryOrganization"]["descriptor"],
        })
    return rows


REPORTS: Dict[str, dict] = {
    "Headcount_by_Org": {
        "owner": "lmcneil",
        "fields": [
            ("Worker", "wd:Worker_ReferenceType", "Worker", "ref"),
            ("Employee_ID", "xsd:string", "Employee ID", "simple"),
            ("Supervisory_Organization", "wd:Organization_ReferenceType", "Supervisory Organization", "ref"),
            ("Location", "wd:Location_ReferenceType", "Location", "ref"),
            ("Hire_Date", "xsd:date", "Hire Date", "simple"),
            ("FTE", "xsd:decimal", "FTE", "simple"),
            ("Active", "xsd:boolean", "Active", "simple"),
            ("Skills_group", "wd:Skills_groupType", "Skills", "group"),
        ],
        "prompts": [],
        "rows": _headcount_rows,
        "shared": True,
    },
    "Compensation_Summary": {
        "owner": "lmcneil",
        "fields": [
            ("Worker", "wd:Worker_ReferenceType", "Worker", "ref"),
            ("Job_Profile", "wd:Job_Profile_ReferenceType", "Job Profile", "ref"),
            ("Annual_Base_Salary", "xsd:decimal", "Annual Base Salary", "simple"),
            ("Currency", "xsd:string", "Currency", "simple"),
            ("Supervisory_Organization", "wd:Organization_ReferenceType", "Supervisory Organization", "ref"),
        ],
        "prompts": ["Effective_as_of_Date"],
        "rows": _comp_rows,
        "shared": True,
    },
    "Payroll_Register": {
        "owner": "lmcneil",
        "fields": [("Worker", "xsd:string", "Worker", "simple")],
        "prompts": [],
        "rows": lambda params: [],
        "shared": False,
    },
}


def _xsd(name: str, report: dict) -> str:
    ns = f"urn:com.workday.report/{name}"
    elements, types = [], []
    for el, xtype, label, kind in report["fields"]:
        occurs = ' maxOccurs="unbounded"' if kind == "group" else ""
        elements.append(
            f'<xsd:element name="{el}" type="{xtype}" minOccurs="0"{occurs}>'
            f'<xsd:annotation><xsd:documentation>{label}</xsd:documentation></xsd:annotation></xsd:element>')
        if kind == "ref":
            types.append(
                f'<xsd:complexType name="{xtype.split(":", 1)[1]}"><xsd:sequence>'
                f'<xsd:element name="ID" type="wd:IDType" minOccurs="0" maxOccurs="unbounded"/>'
                f'</xsd:sequence><xsd:attribute ref="wd:Descriptor"/></xsd:complexType>')
        if kind == "group":
            types.append(
                f'<xsd:complexType name="{xtype.split(":", 1)[1]}"><xsd:sequence>'
                f'<xsd:element name="Skill" type="xsd:string" minOccurs="0"/></xsd:sequence></xsd:complexType>')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<xsd:schema xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:wd="{ns}" '
        f'targetNamespace="{ns}" elementFormDefault="qualified" attributeFormDefault="qualified">'
        '<xsd:attribute name="Descriptor" type="xsd:string"/>'
        '<xsd:complexType name="IDType"><xsd:simpleContent><xsd:extension base="xsd:string">'
        '<xsd:attribute name="type" type="xsd:string"/></xsd:extension></xsd:simpleContent></xsd:complexType>'
        '<xsd:element name="Report_Data" type="wd:Report_DataType"/>'
        '<xsd:complexType name="Report_DataType"><xsd:sequence>'
        '<xsd:element name="Report_Entry" type="wd:Report_EntryType" minOccurs="0" maxOccurs="unbounded"/>'
        '</xsd:sequence></xsd:complexType>'
        '<xsd:complexType name="Report_EntryType"><xsd:sequence>'
        + "".join(elements) +
        '</xsd:sequence></xsd:complexType>'
        + "".join(types) +
        '</xsd:schema>'
    )


@app.get("/ccx/service/customreport2/{tenant}/{owner}/{report_name}")
def raas(tenant: str, owner: str, report_name: str, request: Request):
    basic = _basic(request)
    tok = _bearer(request)
    if basic is not None:
        if basic != (ISU_USER, ISU_PASSWORD):
            return PlainTextResponse("Invalid username or password", status_code=401)
    elif tok is None or tok.get("invalid"):
        return PlainTextResponse("Unauthorized", status_code=401)
    report = REPORTS.get(report_name)
    if tenant != TENANT or not report or report["owner"] != owner:
        return PlainTextResponse(f"Report {owner}/{report_name} not found", status_code=404)
    if not report["shared"]:
        return PlainTextResponse("The report is not shared with this user", status_code=403)
    params = dict(request.query_params)
    if "xsds" in params:
        return Response(_xsd(report_name, report), media_type="application/xml")
    missing = [p for p in report["prompts"] if not params.get(p)]
    if missing:
        return PlainTextResponse(f"Validation error: prompt {missing[0]} is required", status_code=400)
    rows = report["rows"](params)
    fmt = params.get("format", "simplexml")
    if fmt == "json":
        return {"Report_Entry": rows}
    if fmt == "csv":
        buf = io.StringIO()
        simple = [f[0] for f in report["fields"] if f[3] != "group"]
        writer = csv.DictWriter(buf, fieldnames=simple, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        return PlainTextResponse(buf.getvalue(), media_type="text/csv")
    return PlainTextResponse("Only format=json and format=csv are served by this mock", status_code=400)


@app.get("/health")
def health():
    return {"ok": True, "tenant": TENANT, "dataSources": sorted(DATA_SOURCES), "reports": sorted(REPORTS)}


def reset():
    """Restore mutable mock state (tests call this between cases)."""
    _tokens.clear()
    _codes.clear()
    _calls.clear()
    FAULTS.clear()
    REQUEST_LOG.clear()
    for rt in [k for k in REFRESH_TOKENS if k.startswith("RT-") and k not in ("RT-ISU-BOW", "RT-NO-SYSTEM")]:
        REFRESH_TOKENS.pop(rt)
    REFRESH_TOKENS.setdefault("RT-ISU-BOW", {"principal": ISU_USER,
                                             "scopes": {"System", "Staffing", "Financial Accounting"}})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8911)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--rate-limit", type=int, default=0, help="requests per second before 429")
    ap.add_argument("--access-ttl", type=int, default=3600, help="access token lifetime in seconds")
    ap.add_argument("--rotate-refresh-tokens", action="store_true",
                    help="issue a new refresh token on every refresh (Non-Expiring Refresh Tokens unticked)")
    ap.add_argument("--jwt-public-key", help="PEM public key to accept for jwt-bearer from bow-client")
    args = ap.parse_args()
    RATE_LIMIT_PER_SEC = args.rate_limit
    ACCESS_TTL = args.access_ttl
    ROTATE_REFRESH_TOKENS = args.rotate_refresh_tokens
    if args.jwt_public_key:
        with open(args.jwt_public_key) as fh:
            JWT_PUBLIC_KEYS[CLIENT_ID] = fh.read()
    print(f"Workday mock: http://{args.host}:{args.port}  tenant={TENANT}  "
          f"client={CLIENT_ID}/{CLIENT_SECRET}  refresh_token=RT-ISU-BOW  ISU={ISU_USER}/{ISU_PASSWORD}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
