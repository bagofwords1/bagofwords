#!/usr/bin/env python3
"""Mock Sage Intacct company for the `sage_intacct` connector.

Sage Intacct sandboxes need a Sage developer licence, so this stands in at the
protocol level for both API generations the connector speaks:

* **REST** (``/ia/api/v1``) — OAuth 2.0 (``/oauth2/token``: client
  credentials with a ``username`` of ``user@company``, authorization code
  behind ``/oauth2/authorize``, refresh token), ``GET /services/core/models``,
  ``GET /services/core/model?name=<object>`` and ``POST /services/core/query``
  (``object, fields, filters, filterExpression, orderBy, start, size``;
  ``start`` is 1-based, ``size`` at most 4,000; ``ia::meta.next`` is null on
  the last page). The ``X-IA-API-Param-Entity`` header narrows rows to one
  entity of a multi-entity company.
* **XML gateway** (``POST /ia/xml/xmlgw.phtml``) — sender credentials in
  ``<control>``, ``<login>`` or ``<sessionid>`` in ``<authentication>``, and the
  ``getAPISession``, ``inspect``, ``lookup`` and ``query`` functions
  (``pagesize`` at most 2,000, ``offset``, ``totalcount``/``numremaining``).

Deliberately faithful to the details that shape the client:

* REST decimals come back as **strings**; dates as ``YYYY-MM-DD``; related
  fields as dotted keys (``vendor.id``).
* Unknown objects/fields are 400s whose ``ia::error`` names them (REST), or a
  ``failure`` result with an ``errormessage`` (XML).
* An unauthorised sender ID fails at ``<control>``, before authentication.
* A single-record XML result is one element — clients that expect a list break.
* ``--concurrency N`` answers 429 past N in-flight requests per company, and
  ``FAULTS`` (tests) injects a Cloudflare 503 HTML page or a 429 once.

All data is synthetic and deterministic.

Run:  uv run python tools/sage_intacct/mock_server.py [--port 8921]
Then point a Sage Intacct connection at:
    api_url         = http://127.0.0.1:8921/ia/api/v1
    xml_gateway_url = http://127.0.0.1:8921/ia/xml/xmlgw.phtml
    company_id      = ACME-DEMO
    OAuth client    : bow-intacct / intacct-secret, user_id = bow_ws
    XML sender      : bow_sender / sender-pw, user bow_ws / ws-password
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import random
import re
import secrets
import time
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import uvicorn
from defusedxml import ElementTree as SafeET
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response

COMPANY_ID = "ACME-DEMO"
CLIENT_ID = "bow-intacct"
CLIENT_SECRET = "intacct-secret"
WS_USER = "bow_ws"
WS_PASSWORD = "ws-password"
SENDER_ID = "bow_sender"
SENDER_PASSWORD = "sender-pw"
SIGNED_IN_USER = "jsmith"          # who /oauth2/authorize signs in
ENTITIES = ("US", "UK")
ACCESS_TTL = 3600
MAX_CONCURRENT = 0                 # 0 = unlimited
FAULTS: List[str] = []             # "cf503" | "429" — injected once each, in order
THROTTLED = 0                      # 429s answered for exceeding MAX_CONCURRENT

_tokens: Dict[str, dict] = {}
_sessions: Dict[str, dict] = {}
_codes: Dict[str, dict] = {}
_refresh: Dict[str, dict] = {}
_inflight = 0
REQUEST_LOG: List[Tuple[str, str]] = []

app = FastAPI(title="Mock Sage Intacct")

# ── object model ──────────────────────────────────────────────────────────
# fields: (rest path, xml name, rest type, xml type, label); refs: rest prefix -> object

OBJECTS: Dict[str, dict] = {
    "general-ledger/account": {
        "xml": "GLACCOUNT", "label": "GL account",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "ACCOUNTNO", "string", "TEXT", "Account number"),
            ("name", "TITLE", "string", "TEXT", "Title"),
            ("accountType", "ACCOUNTTYPE", "enum:balanceSheet,incomeStatement", "ENUM", "Account type"),
            ("normalBalance", "NORMALBALANCE", "enum:debit,credit", "ENUM", "Normal balance"),
            ("status", "STATUS", "enum:active,inactive", "ENUM", "Status"),
        ],
        "refs": {},
    },
    "general-ledger/journal-entry": {
        "xml": "GLBATCH", "label": "Journal entry",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "BATCHNO", "string", "TEXT", "Transaction number"),
            ("description", "BATCH_TITLE", "string", "TEXT", "Description"),
            ("postingDate", "BATCH_DATE", "date", "DATE", "Posting date"),
            ("state", "STATE", "enum:posted,draft,reversed", "ENUM", "State"),
            ("journal.id", "JOURNAL", "string", "TEXT", "Journal"),
            ("entity.id", "MEGAENTITYID", "string", "TEXT", "Entity"),
            ("audit.createdDateTime", "WHENCREATED", "date-time", "TIMESTAMP", "Created"),
        ],
        "refs": {"entity": "company-config/entity"},
    },
    "general-ledger/journal-entry-line": {
        "xml": "GLENTRY", "label": "Journal entry line",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("journalEntry.key", "BATCHNO", "integer", "INTEGER", "Journal entry"),
            ("glAccount.id", "ACCOUNTNO", "string", "TEXT", "Account number"),
            ("glAccount.name", "ACCOUNTTITLE", "string", "TEXT", "Account title"),
            ("txnType", "TR_TYPE", "enum:debit,credit", "ENUM", "Debit / credit"),
            ("txnAmount", "TRX_AMOUNT", "decimal", "CURRENCY", "Transaction amount"),
            ("postingDate", "ENTRY_DATE", "date", "DATE", "Posting date"),
            ("dimensions.department.id", "DEPARTMENTID", "string", "TEXT", "Department"),
            ("dimensions.location.id", "LOCATIONID", "string", "TEXT", "Location"),
            ("entity.id", "MEGAENTITYID", "string", "TEXT", "Entity"),
        ],
        "refs": {"glAccount": "general-ledger/account", "journalEntry": "general-ledger/journal-entry",
                 "entity": "company-config/entity"},
    },
    "accounts-payable/vendor": {
        "xml": "VENDOR", "label": "Vendor",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "VENDORID", "string", "TEXT", "Vendor ID"),
            ("name", "NAME", "string", "TEXT", "Vendor name"),
            ("vendorType.id", "VENDTYPE", "string", "TEXT", "Vendor type"),
            ("status", "STATUS", "enum:active,inactive", "ENUM", "Status"),
            ("totalDue", "TOTALDUE", "decimal", "CURRENCY", "Total due"),
            ("creditLimit", "CREDITLIMIT", "decimal", "CURRENCY", "Credit limit"),
        ],
        "refs": {},
    },
    "accounts-payable/bill": {
        "xml": "APBILL", "label": "AP bill",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "RECORDID", "string", "TEXT", "Bill number"),
            ("vendor.key", "VENDORKEY", "integer", "INTEGER", "Vendor record number"),
            ("vendor.id", "VENDORID", "string", "TEXT", "Vendor ID"),
            ("vendor.name", "VENDORNAME", "string", "TEXT", "Vendor name"),
            ("postingDate", "WHENPOSTED", "date", "DATE", "Posting date"),
            ("dueDate", "WHENDUE", "date", "DATE", "Due date"),
            ("totalTxnAmount", "TOTALENTERED", "decimal", "CURRENCY", "Total amount"),
            ("totalTxnAmountPaid", "TOTALPAID", "decimal", "CURRENCY", "Total paid"),
            ("totalTxnAmountDue", "TOTALDUE", "decimal", "CURRENCY", "Total due"),
            ("state", "STATE", "enum:posted,partiallyPaid,paid,draft", "ENUM", "State"),
            ("currency.txnCurrency", "CURRENCY", "string", "TEXT", "Currency"),
            ("entity.id", "MEGAENTITYID", "string", "TEXT", "Entity"),
        ],
        "refs": {"vendor": "accounts-payable/vendor", "entity": "company-config/entity"},
    },
    "accounts-receivable/customer": {
        "xml": "CUSTOMER", "label": "Customer",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "CUSTOMERID", "string", "TEXT", "Customer ID"),
            ("name", "NAME", "string", "TEXT", "Customer name"),
            ("status", "STATUS", "enum:active,inactive", "ENUM", "Status"),
            ("totalDue", "TOTALDUE", "decimal", "CURRENCY", "Total due"),
        ],
        "refs": {},
    },
    "accounts-receivable/invoice": {
        "xml": "ARINVOICE", "label": "AR invoice",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "RECORDID", "string", "TEXT", "Invoice number"),
            ("customer.key", "CUSTOMERKEY", "integer", "INTEGER", "Customer record number"),
            ("customer.id", "CUSTOMERID", "string", "TEXT", "Customer ID"),
            ("customer.name", "CUSTOMERNAME", "string", "TEXT", "Customer name"),
            ("invoiceDate", "WHENCREATED", "date", "DATE", "Invoice date"),
            ("dueDate", "WHENDUE", "date", "DATE", "Due date"),
            ("totalTxnAmount", "TOTALENTERED", "decimal", "CURRENCY", "Total amount"),
            ("totalTxnAmountDue", "TOTALDUE", "decimal", "CURRENCY", "Total due"),
            ("state", "STATE", "enum:posted,partiallyPaid,paid,draft", "ENUM", "State"),
            ("entity.id", "MEGAENTITYID", "string", "TEXT", "Entity"),
        ],
        "refs": {"customer": "accounts-receivable/customer", "entity": "company-config/entity"},
    },
    "company-config/department": {
        "xml": "DEPARTMENT", "label": "Department",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "DEPARTMENTID", "string", "TEXT", "Department ID"),
            ("name", "TITLE", "string", "TEXT", "Department name"),
            ("status", "STATUS", "enum:active,inactive", "ENUM", "Status"),
        ],
        "refs": {},
    },
    "company-config/entity": {
        "xml": "LOCATIONENTITY", "label": "Entity",
        "fields": [
            ("key", "RECORDNO", "integer", "INTEGER", "Record number"),
            ("id", "LOCATIONID", "string", "TEXT", "Entity ID"),
            ("name", "NAME", "string", "TEXT", "Entity name"),
            ("currency", "CURRENCY", "string", "TEXT", "Base currency"),
        ],
        "refs": {},
    },
}
_BY_XML = {o["xml"]: name for name, o in OBJECTS.items()}

_rng = random.Random(11)


def _money(x: float) -> str:
    return f"{x:.2f}"


def _seed() -> Dict[str, List[dict]]:
    data: Dict[str, List[dict]] = {k: [] for k in OBJECTS}
    data["company-config/entity"] = [
        {"key": 1, "id": "US", "name": "Acme US Inc.", "currency": "USD"},
        {"key": 2, "id": "UK", "name": "Acme UK Ltd.", "currency": "GBP"},
    ]
    accounts = [("1000", "Cash", "balanceSheet", "debit"), ("1200", "Accounts Receivable", "balanceSheet", "debit"),
                ("2000", "Accounts Payable", "balanceSheet", "credit"), ("4000", "Revenue", "incomeStatement", "credit"),
                ("5000", "Cost of Sales", "incomeStatement", "debit"), ("6100", "Salaries", "incomeStatement", "debit"),
                ("6200", "Rent", "incomeStatement", "debit"), ("6300", "Software", "incomeStatement", "debit")]
    for i, (acct, title, kind, normal) in enumerate(accounts, 1):
        data["general-ledger/account"].append({"key": i, "id": acct, "name": title, "accountType": kind,
                                               "normalBalance": normal, "status": "active"})
    for i, dept in enumerate(["Engineering", "Sales", "Support", "Finance", "Marketing"], 1):
        data["company-config/department"].append({"key": i, "id": f"D{i:02d}", "name": dept,
                                                  "status": "active" if i != 5 else "inactive"})
    vendors = ["Northwind Supplies", "Contoso Cloud", "Fabrikam Office", "Globex Logistics", "Initech Software",
               "Umbrella Facilities", "Stark Hardware", "Wayne Consulting"]
    for i, v in enumerate(vendors, 1):
        data["accounts-payable/vendor"].append({"key": i, "id": f"V{100 + i}", "name": v,
                                                "vendorType.id": "Services" if i % 2 else "Goods",
                                                "status": "active" if i != 8 else "inactive",
                                                "totalDue": 0.0, "creditLimit": float(10000 * (1 + i % 3))})
    customers = ["Blue Yonder", "Cyberdyne", "Hooli", "Massive Dynamic", "Pied Piper", "Soylent", "Vandelay"]
    for i, c in enumerate(customers, 1):
        data["accounts-receivable/customer"].append({"key": i, "id": f"C{200 + i}", "name": c,
                                                     "status": "active", "totalDue": 0.0})
    for i in range(1, 121):
        vendor = data["accounts-payable/vendor"][i % len(vendors)]
        posted = date(2026, 1, 3) + timedelta(days=(i * 5) % 330)
        amount = round(_rng.uniform(300, 18000), 2)
        state = ["posted", "partiallyPaid", "paid", "paid"][i % 4] if i % 23 else "draft"
        paid = amount if state == "paid" else (round(amount / 2, 2) if state == "partiallyPaid" else 0.0)
        data["accounts-payable/bill"].append({
            "key": i, "id": f"BILL-{i:04d}", "vendor.key": vendor["key"], "vendor.id": vendor["id"],
            "vendor.name": vendor["name"], "postingDate": posted.isoformat(),
            "dueDate": (posted + timedelta(days=30)).isoformat(), "totalTxnAmount": amount,
            "totalTxnAmountPaid": paid, "totalTxnAmountDue": round(amount - paid, 2), "state": state,
            "currency.txnCurrency": "USD" if i % 3 else "GBP", "entity.id": "US" if i % 3 else "UK"})
        vendor["totalDue"] = round(vendor["totalDue"] + amount - paid, 2)
    for i in range(1, 91):
        cust = data["accounts-receivable/customer"][i % len(customers)]
        d = date(2026, 1, 2) + timedelta(days=(i * 7) % 335)
        amount = round(_rng.uniform(1000, 40000), 2)
        state = ["posted", "paid", "partiallyPaid"][i % 3]
        due = amount if state == "posted" else (round(amount / 3, 2) if state == "partiallyPaid" else 0.0)
        data["accounts-receivable/invoice"].append({
            "key": i, "id": f"INV-{i:04d}", "customer.key": cust["key"], "customer.id": cust["id"],
            "customer.name": cust["name"], "invoiceDate": d.isoformat(),
            "dueDate": (d + timedelta(days=45)).isoformat(), "totalTxnAmount": amount,
            "totalTxnAmountDue": due, "state": state, "entity.id": "US" if i % 4 else "UK"})
        cust["totalDue"] = round(cust["totalDue"] + due, 2)
    line = 0
    for b in range(1, 61):
        d = date(2026, 1, 5) + timedelta(days=(b * 6) % 340)
        entity = "US" if b % 4 else "UK"
        data["general-ledger/journal-entry"].append({
            "key": b, "id": f"GJ-{b:04d}", "description": f"Monthly accrual {b}", "postingDate": d.isoformat(),
            "state": "posted" if b % 13 else "draft", "journal.id": "GJ", "entity.id": entity,
            "audit.createdDateTime": f"{d.isoformat()}T09:00:00Z"})
        debit_acct = accounts[4 + b % 4]
        for side, acct in (("debit", debit_acct), ("credit", accounts[0])):
            line += 1
            amount = round(_rng.uniform(500, 9000), 2) if side == "debit" else data["general-ledger/journal-entry-line"][-1]["txnAmount"]
            data["general-ledger/journal-entry-line"].append({
                "key": line, "journalEntry.key": b, "glAccount.id": acct[0], "glAccount.name": acct[1],
                "txnType": side, "txnAmount": amount, "postingDate": d.isoformat(),
                "dimensions.department.id": f"D{1 + b % 5:02d}", "dimensions.location.id": entity,
                "entity.id": entity})
    return data


DATA = _seed()


def _ftype(obj: str, path: str) -> Optional[str]:
    for f in OBJECTS[obj]["fields"]:
        if f[0] == path:
            return f[2]
    return None


def _rest_value(obj: str, path: str, value: Any) -> Any:
    if value is None:
        return None
    t = _ftype(obj, path) or "string"
    if t == "decimal":
        return _money(float(value))
    if t == "integer":
        return str(value) if path.endswith("key") or path == "key" else value
    return value


# ── middleware ────────────────────────────────────────────────────────────

@app.middleware("http")
async def _log_faults_concurrency(request: Request, call_next):
    global _inflight, THROTTLED
    REQUEST_LOG.append((request.method, request.url.path + (f"?{request.url.query}" if request.url.query else "")))
    if request.url.path != "/health" and FAULTS:
        fault = FAULTS.pop(0)
        if fault == "cf503":
            return HTMLResponse('<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>'
                                '<div id="cf-error-details">Error 503 Service Temporarily Unavailable</div>'
                                '</body></html>', status_code=503)
        if fault == "429":
            return JSONResponse({"ia::result": {"ia::error": {"code": "tooManyRequests",
                                                              "message": "Too many concurrent requests"}}},
                                status_code=429, headers={"Retry-After": "1"})
    if MAX_CONCURRENT and _inflight >= MAX_CONCURRENT:
        THROTTLED += 1
        return JSONResponse({"ia::result": {"ia::error": {"code": "tooManyRequests",
                                                          "message": "Concurrent request limit reached"}}},
                            status_code=429, headers={"Retry-After": "1"})
    _inflight += 1
    try:
        await asyncio.sleep(0.01)
        return await call_next(request)
    finally:
        _inflight -= 1


# ── REST: OAuth ───────────────────────────────────────────────────────────

def _client_creds(request: Request, form: dict) -> Tuple[Optional[str], Optional[str]]:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("basic "):
        user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
        return user, pw
    return form.get("client_id"), form.get("client_secret")


def _issue(user: str, company: str) -> dict:
    token = secrets.token_urlsafe(24)
    _tokens[token] = {"user": user, "company": company, "exp": time.time() + ACCESS_TTL}
    return {"access_token": token, "token_type": "Bearer", "expires_in": ACCESS_TTL}


def _rest_error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"ia::result": {"ia::error": {"code": code, "message": message,
                                                      "supportId": secrets.token_hex(4)}},
                         "ia::meta": {"totalCount": 1, "totalSuccess": 0, "totalError": 1}},
                        status_code=status)


@app.post("/ia/api/v1/oauth2/token")
async def oauth_token(request: Request):
    form = dict(await request.form())
    cid, secret = _client_creds(request, form)
    if (cid, secret) != (CLIENT_ID, CLIENT_SECRET):
        return JSONResponse({"error": "invalid_client", "error_description": "Invalid client credentials"},
                            status_code=401)
    grant = form.get("grant_type")
    if grant == "client_credentials":
        username = form.get("username") or ""
        user, _, company = username.partition("@")
        company = company.split("|")[0]
        if user != WS_USER or company != COMPANY_ID:
            return JSONResponse({"error": "invalid_grant",
                                 "error_description": f"User {username!r} is not authorized for this client"},
                                status_code=400)
        return _issue(user, company)
    if grant == "authorization_code":
        info = _codes.pop(form.get("code") or "", None)
        if not info:
            return JSONResponse({"error": "invalid_grant", "error_description": "Invalid code"}, status_code=400)
        body = _issue(info["user"], COMPANY_ID)
        rt = secrets.token_urlsafe(16)
        _refresh[rt] = info
        body["refresh_token"] = rt
        return body
    if grant == "refresh_token":
        info = _refresh.pop(form.get("refresh_token") or "", None)
        if not info:
            return JSONResponse({"error": "invalid_grant", "error_description": "Invalid refresh token"},
                                status_code=400)
        body = _issue(info["user"], COMPANY_ID)
        rt = secrets.token_urlsafe(16)       # Intacct rotates refresh tokens
        _refresh[rt] = info
        body["refresh_token"] = rt
        return body
    return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)


@app.get("/ia/api/v1/oauth2/authorize")
def oauth_authorize(request: Request):
    p = request.query_params
    if p.get("client_id") != CLIENT_ID:
        return PlainTextResponse("Unknown client", status_code=400)
    code = secrets.token_urlsafe(10)
    _codes[code] = {"user": SIGNED_IN_USER}
    q = {"code": code, **({"state": p["state"]} if p.get("state") else {})}
    return RedirectResponse(f"{p.get('redirect_uri')}?{urlencode(q)}", status_code=302)


def _rest_auth(request: Request) -> Tuple[Optional[dict], Optional[JSONResponse]]:
    header = request.headers.get("authorization", "")
    tok = _tokens.get(header[7:].strip()) if header.lower().startswith("bearer ") else None
    if not tok or tok["exp"] < time.time():
        return None, _rest_error(401, "invalidToken", "Access token is missing, invalid or expired")
    entity = request.headers.get("x-ia-api-param-entity")
    if entity and entity not in ENTITIES:
        return None, _rest_error(400, "invalidEntity", f"Entity '{entity}' does not exist")
    return {**tok, "entity": entity}, None


# ── REST: model + query ───────────────────────────────────────────────────

def _rest_model(obj: str) -> dict:
    spec = OBJECTS[obj]
    fields: Dict[str, dict] = {}
    groups: Dict[str, dict] = {}
    refs: Dict[str, dict] = {}
    for path, _xml, rtype, _xt, label in spec["fields"]:
        desc: Dict[str, Any] = {"label": label, "readOnly": path == "key"}
        if rtype.startswith("enum:"):
            desc.update({"type": "string", "enum": rtype[5:].split(",")})
        elif rtype in ("date", "date-time"):
            desc.update({"type": "string", "format": rtype})
        elif rtype == "decimal":
            desc.update({"type": "string", "format": "decimal-precision-2"})
        else:
            desc["type"] = rtype
        if "." not in path:
            fields[path] = desc
            continue
        head, rest = path.split(".", 1)
        if head in spec["refs"]:
            refs.setdefault(head, {"apiObject": spec["refs"][head], "fields": {}})["fields"][rest] = desc
        else:
            # nested group (audit.*, dimensions.department.*)
            node = groups.setdefault(head, {"fields": {}})
            if "." in rest:
                sub, leaf = rest.split(".", 1)
                node.setdefault("refs", {}).setdefault(sub, {"fields": {}})["fields"][leaf] = desc
            else:
                node["fields"][rest] = desc
    return {"fields": fields, "groups": groups, "refs": refs,
            "httpMethods": "GET", "label": spec["label"]}


@app.get("/ia/api/v1/services/core/models")
def rest_models(request: Request):
    _tok, err = _rest_auth(request)
    if err:
        return err
    items = [{"apiObject": name, "type": "object", "label": o["label"],
              "href": f"/services/core/model?name={name}"} for name, o in OBJECTS.items()]
    return {"ia::result": items, "ia::meta": {"totalCount": len(items)}}


@app.get("/ia/api/v1/services/core/model")
def rest_model(request: Request, name: str = ""):
    _tok, err = _rest_auth(request)
    if err:
        return err
    if name not in OBJECTS:
        return _rest_error(400, "invalidRequest", f"Object '{name}' is not a valid resource")
    return {"ia::result": _rest_model(name), "ia::meta": {"totalCount": 1}}


class FilterError(Exception):
    pass


_OPS = {"$eq", "$ne", "$lt", "$lte", "$gt", "$gte", "$in", "$notIn", "$between", "$contains",
        "$startsWith", "$endsWith", "$isNull", "$isNotNull"}


def _coerce(obj: str, field: str, value: Any):
    t = _ftype(obj, field) or "string"
    if value is None:
        return None
    if t in ("decimal",):
        return float(value)
    if t == "integer":
        return int(value)
    return str(value)


def _match_one(obj: str, row: dict, flt: dict) -> bool:
    if not isinstance(flt, dict) or len(flt) != 1:
        raise FilterError("Each filter must be an object with exactly one operator")
    op, arg = next(iter(flt.items()))
    if op not in _OPS:
        raise FilterError(f"Filter operator '{op}' is not supported")
    if op in ("$isNull", "$isNotNull"):
        field = arg if isinstance(arg, str) else next(iter(arg))
        if _ftype(obj, field) is None:
            raise FilterError(f"Field '{field}' is not valid for '{obj}'")
        return (row.get(field) is None) == (op == "$isNull")
    if not isinstance(arg, dict) or len(arg) != 1:
        raise FilterError(f"Operator '{op}' needs one field: value pair")
    field, value = next(iter(arg.items()))
    if _ftype(obj, field) is None:
        raise FilterError(f"Field '{field}' is not valid for '{obj}'")
    actual = row.get(field)
    try:
        if op in ("$in", "$notIn"):
            vals = [_coerce(obj, field, v) for v in (value if isinstance(value, list) else [value])]
            return (actual in vals) == (op == "$in")
        if op == "$between":
            lo, hi = (_coerce(obj, field, v) for v in value)
            return actual is not None and lo <= actual <= hi
        v = _coerce(obj, field, value)
        if op in ("$contains", "$startsWith", "$endsWith"):
            a, v = str(actual or "").lower(), str(v).lower()
            return {"$contains": v in a, "$startsWith": a.startswith(v), "$endsWith": a.endswith(v)}[op]
        if actual is None:
            return op == "$ne"
        return {"$eq": actual == v, "$ne": actual != v, "$lt": actual < v, "$lte": actual <= v,
                "$gt": actual > v, "$gte": actual >= v}[op]
    except (TypeError, ValueError):
        raise FilterError(f"Value {value!r} is not valid for field '{field}'")


def _expr_matches(expr: str, results: List[bool]) -> bool:
    expr = (expr or "and").strip().lower()
    if expr in ("and", "or"):
        return all(results) if expr == "and" else any(results)
    tokens = re.findall(r"\d+|and|or|\(|\)", expr)
    if "".join(tokens) != re.sub(r"\s+", "", expr):
        raise FilterError(f"Invalid filterExpression '{expr}'")
    pos = 0

    def parse_or():
        nonlocal pos
        val = parse_and()
        while pos < len(tokens) and tokens[pos] == "or":
            pos += 1
            rhs = parse_and()
            val = val or rhs
        return val

    def parse_and():
        nonlocal pos
        val = parse_atom()
        while pos < len(tokens) and tokens[pos] == "and":
            pos += 1
            rhs = parse_atom()
            val = val and rhs
        return val

    def parse_atom():
        nonlocal pos
        if pos >= len(tokens):
            raise FilterError("Incomplete filterExpression")
        tok = tokens[pos]
        pos += 1
        if tok == "(":
            val = parse_or()
            if pos >= len(tokens) or tokens[pos] != ")":
                raise FilterError("Unbalanced parentheses in filterExpression")
            pos += 1
            return val
        if tok.isdigit():
            i = int(tok)
            if not 1 <= i <= len(results):
                raise FilterError(f"filterExpression references filter {i}, but only {len(results)} given")
            return results[i - 1]
        raise FilterError(f"Unexpected '{tok}' in filterExpression")

    out = parse_or()
    if pos != len(tokens):
        raise FilterError("Invalid filterExpression")
    return out


def _visible(obj: str, entity: Optional[str]) -> List[dict]:
    rows = DATA[obj]
    if entity and _ftype(obj, "entity.id"):
        rows = [r for r in rows if r.get("entity.id") == entity]
    return rows


def run_query(obj: str, fields: List[str], filters: List[dict], expr: str,
              order: List[dict], entity: Optional[str]) -> List[dict]:
    for f in fields:
        if _ftype(obj, f) is None:
            raise FilterError(f"Field '{f}' is not valid for '{obj}'")
    rows = [r for r in _visible(obj, entity)
            if not filters or _expr_matches(expr, [_match_one(obj, r, flt) for flt in filters])]
    for spec in reversed(order or []):
        if not isinstance(spec, dict) or len(spec) != 1:
            raise FilterError("orderBy entries look like {\"field\": \"asc\"}")
        field, direction = next(iter(spec.items()))
        if _ftype(obj, field) is None:
            raise FilterError(f"Field '{field}' is not valid for '{obj}'")
        rows = sorted(rows, key=lambda r: (r.get(field) is None, r.get(field)),
                      reverse=str(direction).lower() == "desc")
    return [{f: r.get(f) for f in fields} for r in rows]


@app.post("/ia/api/v1/services/core/query")
async def rest_query(request: Request):
    tok, err = _rest_auth(request)
    if err:
        return err
    try:
        body = await request.json()
    except Exception:
        return _rest_error(400, "invalidRequest", "Request body must be JSON")
    obj = body.get("object")
    if obj not in OBJECTS:
        return _rest_error(400, "invalidRequest", f"Object '{obj}' is not a valid resource")
    fields = body.get("fields") or ["key", "id"]
    start = int(body.get("start") or 1)
    size = int(body.get("size") or 100)
    if size > 4000 or size < 1:
        return _rest_error(400, "invalidRequest", "size must be between 1 and 4000")
    try:
        rows = run_query(obj, fields, body.get("filters") or [], body.get("filterExpression") or "and",
                         body.get("orderBy") or [], tok["entity"])
    except FilterError as exc:
        return _rest_error(400, "invalidRequest", str(exc))
    page = rows[start - 1:start - 1 + size]
    nxt = start + size if start - 1 + size < len(rows) else None
    return {"ia::result": [{k: _rest_value(obj, k, v) for k, v in r.items()} for r in page],
            "ia::meta": {"totalCount": len(rows), "start": start, "pageSize": size, "next": nxt,
                         "previous": max(1, start - size) if start > 1 else None}}


# ── XML gateway ───────────────────────────────────────────────────────────

def _xml_error(errno: str, desc: str, where: str = "control") -> Response:
    err = (f"<errormessage><error><errorno>{errno}</errorno><description></description>"
           f"<description2>{escape(desc)}</description2><correction></correction></error></errormessage>")
    if where == "control":
        body = f"<response><control><status>failure</status></control>{err}</response>"
    else:
        body = (f"<response><control><status>success</status></control><operation><authentication>"
                f"<status>failure</status></authentication>{err}</operation></response>")
    return Response('<?xml version="1.0" encoding="UTF-8"?>' + body, media_type="application/xml")


def _xml_value(obj: str, path: str, value: Any) -> str:
    if value is None:
        return ""
    t = _ftype(obj, path)
    if t == "decimal":
        return _money(float(value))
    if t in ("date",):
        y, m, d = str(value).split("-")
        return f"{m}/{d}/{y}"   # the XML API renders dates as MM/DD/YYYY
    return str(value)


def _xml_filter(node, obj: str) -> Tuple[List[dict], str]:
    """Translate an XML <filter> into REST-style filters + expression."""
    filters: List[dict] = []

    def walk(el) -> str:
        tag = el.tag
        if tag in ("and", "or"):
            parts = [walk(c) for c in el]
            return "(" + f" {tag} ".join(parts) + ")" if parts else "1"
        fields = {"equalto": "$eq", "notequalto": "$ne", "lessthan": "$lt", "lessthanorequalto": "$lte",
                  "greaterthan": "$gt", "greaterthanorequalto": "$gte", "in": "$in", "notin": "$notIn",
                  "between": "$between", "like": "like", "isnull": "$isNull", "isnotnull": "$isNotNull"}
        if tag not in fields:
            raise FilterError(f"Unknown filter operator <{tag}>")
        xml_field = (el.findtext("field") or "").strip()
        rest = next((f[0] for f in OBJECTS[obj]["fields"] if f[1] == xml_field), None)
        if rest is None:
            raise FilterError(f"Invalid field {xml_field} for object {OBJECTS[obj]['xml']}")
        values = [v.text or "" for v in el.findall("value")]
        rest_values = [_from_xml(obj, rest, v) for v in values]
        op = fields[tag]
        if op in ("$isNull", "$isNotNull"):
            filters.append({op: rest})
        elif op == "like":
            pat = values[0] if values else ""
            if pat.startswith("%") and pat.endswith("%"):
                filters.append({"$contains": {rest: pat.strip("%")}})
            elif pat.endswith("%"):
                filters.append({"$startsWith": {rest: pat.rstrip("%")}})
            elif pat.startswith("%"):
                filters.append({"$endsWith": {rest: pat.lstrip("%")}})
            else:
                filters.append({"$eq": {rest: pat}})
        elif op in ("$in", "$notIn", "$between"):
            filters.append({op: {rest: rest_values}})
        else:
            filters.append({op: {rest: rest_values[0] if rest_values else None}})
        return str(len(filters))

    children = list(node)
    expr = walk(children[0]) if children else "and"
    return filters, expr


def _from_xml(obj: str, rest: str, value: str):
    t = _ftype(obj, rest)
    if t == "date" and re.match(r"^\d{2}/\d{2}/\d{4}$", value):
        m, d, y = value.split("/")
        return f"{y}-{m}-{d}"
    return value


def _ok_result(function: str, control: str, data: str) -> str:
    return (f"<result><status>success</status><function>{function}</function>"
            f"<controlid>{escape(control)}</controlid>{data}</result>")


def _fail_result(function: str, control: str, errno: str, desc: str) -> str:
    return (f"<result><status>failure</status><function>{function}</function>"
            f"<controlid>{escape(control)}</controlid><errormessage><error><errorno>{errno}</errorno>"
            f"<description></description><description2>{escape(desc)}</description2>"
            f"<correction></correction></error></errormessage></result>")


@app.post("/ia/xml/xmlgw.phtml")
async def xml_gateway(request: Request):
    raw = await request.body()
    try:
        root = SafeET.fromstring(raw)
    except Exception:
        return _xml_error("XL03000003", "XML could not be parsed")
    control = root.find("control")
    if control is None or control.findtext("senderid") != SENDER_ID \
            or control.findtext("password") != SENDER_PASSWORD:
        return _xml_error("XL03000006", "Sender ID is not authorized, or the password is wrong")
    op = root.find("operation")
    auth = op.find("authentication") if op is not None else None
    sessionid = auth.findtext("sessionid") if auth is not None else None
    login = auth.find("login") if auth is not None else None
    if sessionid:
        sess = _sessions.get(sessionid)
        if not sess:
            return _xml_error("XL03000006", "Invalid session", where="auth")
    elif login is not None:
        if (login.findtext("userid"), login.findtext("companyid"), login.findtext("password")) != \
                (WS_USER, COMPANY_ID, WS_PASSWORD):
            return _xml_error("XL03000006", "Sign-in information is incorrect", where="auth")
        loc = (login.findtext("locationid") or "").strip() or None
        if loc and loc not in ENTITIES:
            return _xml_error("XL03000006", f"Entity {loc} does not exist", where="auth")
        sess = {"user": WS_USER, "entity": loc}
    else:
        return _xml_error("XL03000006", "Authentication is required", where="auth")

    results: List[str] = []
    content = op.find("content")
    for fn in (content if content is not None else []):
        control_id = fn.get("controlid") or ""
        children = list(fn)
        if not children:
            continue
        call = children[0]
        name = call.tag
        if name == "getAPISession":
            sid = secrets.token_urlsafe(18)
            _sessions[sid] = dict(sess)
            endpoint = str(request.url).split("?")[0]
            results.append(_ok_result(name, control_id,
                                      f"<data><api><sessionid>{sid}</sessionid><endpoint>{escape(endpoint)}"
                                      f"</endpoint><locationid>{sess.get('entity') or ''}</locationid></api></data>"))
        elif name == "inspect":
            target = call.findtext("object") or ""
            if target == "*":
                items = "".join(f'<type typename="{o["xml"]}">{escape(o["label"])}</type>' for o in OBJECTS.values())
                results.append(_ok_result(name, control_id,
                                          f'<data listtype="All" count="{len(OBJECTS)}">{items}</data>'))
            else:
                results.append(_fail_result(name, control_id, "BL01001973", "Use lookup for object details"))
        elif name == "lookup":
            xml_obj = call.findtext("object") or ""
            obj = _BY_XML.get(xml_obj)
            if not obj:
                results.append(_fail_result(name, control_id, "BL01001973", f"Invalid object {xml_obj}"))
                continue
            spec = OBJECTS[obj]
            fields = "".join(
                f"<Field><ID>{x}</ID><LABEL>{escape(label)}</LABEL><DESCRIPTION>{escape(label)}</DESCRIPTION>"
                f"<REQUIRED>false</REQUIRED><READONLY>{'true' if x == 'RECORDNO' else 'false'}</READONLY>"
                f"<DATATYPE>{xt}</DATATYPE><ISCUSTOM>false</ISCUSTOM>"
                + ("".join(f"<VALIDVALUES><VALIDVALUE>{v}</VALIDVALUE></VALIDVALUES>" for v in [])
                   if not rt.startswith("enum:") else
                   "<VALIDVALUES>" + "".join(f"<VALIDVALUE>{v}</VALIDVALUE>" for v in rt[5:].split(","))
                   + "</VALIDVALUES>")
                + "</Field>"
                for _p, x, rt, xt, label in spec["fields"])
            rels = ""
            for head, target in spec["refs"].items():
                related_by = next((f[1] for f in spec["fields"] if f[0] in (f"{head}.key", f"{head}.id")), None)
                if related_by:
                    rels += (f"<Relationship><OBJECTPATH>{head.upper()}</OBJECTPATH>"
                             f"<OBJECTNAME>{OBJECTS[target]['xml']}</OBJECTNAME><LABEL>{escape(head)}</LABEL>"
                             f"<RELATIONSHIPTYPE>MANY2ONE</RELATIONSHIPTYPE><RELATEDBY>{related_by}</RELATEDBY>"
                             f"</Relationship>")
            results.append(_ok_result(name, control_id,
                                      f'<data listtype="All" count="1"><Type Name="{xml_obj}" DocumentType="">'
                                      f"<Fields>{fields}</Fields><Relationships>{rels}</Relationships></Type></data>"))
        elif name == "query":
            xml_obj = call.findtext("object") or ""
            obj = _BY_XML.get(xml_obj)
            if not obj:
                results.append(_fail_result(name, control_id, "BL01001973", f"Invalid object {xml_obj}"))
                continue
            try:
                select = call.find("select")
                xml_fields = [f.text or "" for f in (select.findall("field") if select is not None else [])]
                if not xml_fields:
                    raise FilterError("query requires <select> with at least one <field>")
                rest_fields = []
                for xf in xml_fields:
                    rf = next((f[0] for f in OBJECTS[obj]["fields"] if f[1] == xf), None)
                    if rf is None:
                        raise FilterError(f"Invalid field {xf} for object {xml_obj}")
                    rest_fields.append(rf)
                flt = call.find("filter")
                filters, expr = _xml_filter(flt, obj) if flt is not None else ([], "and")
                order = []
                ob = call.find("orderby")
                for o in (ob.findall("order") if ob is not None else []):
                    xf = o.findtext("field") or ""
                    rf = next((f[0] for f in OBJECTS[obj]["fields"] if f[1] == xf), None)
                    if rf is None:
                        raise FilterError(f"Invalid orderby field {xf}")
                    order.append({rf: "desc" if o.find("descending") is not None else "asc"})
                pagesize = int(call.findtext("pagesize") or 100)
                offset = int(call.findtext("offset") or 0)
                if pagesize > 2000:
                    raise FilterError("pagesize cannot exceed 2000")
                rows = run_query(obj, rest_fields, filters, expr, order, sess.get("entity"))
            except (FilterError, ValueError) as exc:
                results.append(_fail_result(name, control_id, "DL02000001", str(exc)))
                continue
            page = rows[offset:offset + pagesize]
            body = "".join(
                f"<{xml_obj}>" + "".join(f"<{xf}>{escape(_xml_value(obj, rf, r.get(rf)))}</{xf}>"
                                         for xf, rf in zip(xml_fields, rest_fields)) + f"</{xml_obj}>"
                for r in page)
            remaining = max(0, len(rows) - offset - len(page))
            results.append(_ok_result(name, control_id,
                                      f'<data listtype="{xml_obj}" totalcount="{len(rows)}" offset="{offset}" '
                                      f'count="{len(page)}" numremaining="{remaining}">{body}</data>'))
        else:
            results.append(_fail_result(name, control_id, "XL03000009", f"Function {name} is not supported"))
    xml = ('<?xml version="1.0" encoding="UTF-8"?><response><control><status>success</status>'
           f"<senderid>{SENDER_ID}</senderid><controlid>{escape(control.findtext('controlid') or '')}</controlid>"
           "<uniqueid>false</uniqueid><dtdversion>3.0</dtdversion></control><operation><authentication>"
           f"<status>success</status><userid>{WS_USER}</userid><companyid>{COMPANY_ID}</companyid>"
           "</authentication>" + "".join(results) + "</operation></response>")
    return Response(xml, media_type="application/xml")


@app.get("/health")
def health():
    return {"ok": True, "company": COMPANY_ID, "objects": sorted(OBJECTS)}


def reset():
    """Restore mutable mock state (tests call this between cases)."""
    global _inflight, THROTTLED
    _tokens.clear()
    _sessions.clear()
    _codes.clear()
    _refresh.clear()
    FAULTS.clear()
    REQUEST_LOG.clear()
    _inflight = 0
    THROTTLED = 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8921)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--concurrency", type=int, default=0, help="max in-flight requests before 429")
    ap.add_argument("--access-ttl", type=int, default=3600)
    args = ap.parse_args()
    MAX_CONCURRENT = args.concurrency
    ACCESS_TTL = args.access_ttl
    print(f"Sage Intacct mock: REST http://{args.host}:{args.port}/ia/api/v1  "
          f"XML http://{args.host}:{args.port}/ia/xml/xmlgw.phtml  company={COMPANY_ID}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
