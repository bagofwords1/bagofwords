"""Sage Intacct connector: REST query service, with the XML gateway as a fallback.

One JSON query spec, two transports:

* **REST** (``https://api.intacct.com/ia/api/v1``) — OAuth 2.0. System access
  uses the client-credentials grant with ``username = <user>@<company>``
  (a Web Services user); per-user sign-in passes a delegated access token.
  Catalog from ``GET /services/core/models`` (objects) and
  ``GET /services/core/model?name=<object>`` (fields, groups, references);
  queries through ``POST /services/core/query``. Object names look like
  ``accounts-payable/bill``; related fields are dotted (``vendor.name``).
* **XML gateway** (``https://api.intacct.com/ia/xml/xmlgw.phtml``) — the
  Web Services sender ID (our developer licence, authorised by the customer)
  plus a Web Services user's company credentials, exchanged for a session
  with ``getAPISession``. Catalog from ``inspect`` / ``lookup``; queries
  through ``query``. Object names look like ``APBILL``.

The query spec mirrors the REST query service on both:

    {"object": "accounts-payable/bill",
     "fields": ["id", "vendor.name", "postingDate", "totalTxnAmount", "state"],
     "filters": [{"$gte": {"postingDate": "2026-01-01"}}, {"$eq": {"state": "posted"}}],
     "filterExpression": "1 and 2",
     "orderBy": [{"postingDate": "desc"}],
     "limit": 500}

On the XML transport the client translates filters into the ``query``
function's filter tree, dates into ``MM/DD/YYYY``, and back.

Intacct caps concurrent requests per company (by performance tier), so every
request goes through a per-company semaphore; 429s and Cloudflare challenge
pages are retried with backoff.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Any, Dict, Generator, List, Optional, Tuple
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

import pandas as pd
import requests
from defusedxml import ElementTree as SafeET

from app.ai.prompt_formatters import ForeignKey, Table, TableColumn, TableFormatter
from app.core.egress import pinned_session
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import IndexingCancelled, discovery_items, discovery_progress

logger = logging.getLogger(__name__)

DEFAULT_API_URL = "https://api.intacct.com/ia/api/v1"
DEFAULT_XML_URL = "https://api.intacct.com/ia/xml/xmlgw.phtml"
DEFAULT_MAX_ROWS = 100_000
REST_PAGE_SIZE = 2000      # the query service accepts up to 4,000; 2,000 keeps responses well-sized
XML_PAGE_SIZE = 1000       # the XML query allows 2,000; Sage recommends ~1,000 per page
DEFAULT_MAX_CONCURRENT = 4

# Objects indexed when no explicit list is configured. A company exposes
# hundreds of objects; indexing every one is opt-in (`discover_all`). If none
# of these exist (heavily customised or an older API), everything is indexed.
DEFAULT_REST_OBJECTS = (
    "general-ledger/account", "general-ledger/journal-entry", "general-ledger/journal-entry-line",
    "accounts-payable/vendor", "accounts-payable/bill", "accounts-payable/payment",
    "accounts-receivable/customer", "accounts-receivable/invoice", "accounts-receivable/payment",
    "company-config/department", "company-config/location", "company-config/entity",
    "company-config/class", "projects/project",
)
DEFAULT_XML_OBJECTS = (
    "GLACCOUNT", "GLBATCH", "GLENTRY", "VENDOR", "APBILL", "APPYMT", "CUSTOMER", "ARINVOICE", "ARPYMT",
    "DEPARTMENT", "LOCATION", "LOCATIONENTITY", "CLASS", "PROJECT",
)
# General-ledger detail is the biggest object in every company: an unfiltered
# read pages through millions of lines. Queries on these must filter.
FILTER_REQUIRED_OBJECTS = {"general-ledger/journal-entry-line", "GLENTRY", "GLDETAIL"}

OPERATORS = ("$eq", "$ne", "$lt", "$lte", "$gt", "$gte", "$in", "$notIn", "$between", "$contains",
             "$startsWith", "$endsWith", "$isNull", "$isNotNull")
_XML_OPS = {"$eq": "equalto", "$ne": "notequalto", "$lt": "lessthan", "$lte": "lessthanorequalto",
            "$gt": "greaterthan", "$gte": "greaterthanorequalto", "$in": "in", "$notIn": "notin",
            "$between": "between", "$isNull": "isnull", "$isNotNull": "isnotnull"}
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_US_DATE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_RETRYABLE = (429, 502, 503, 504)

# Per-company concurrency gates, shared by every client in the process. The
# size is part of the key, so a connection whose Max Concurrent Requests
# changed gets a gate of the new size rather than the first one created.
_GATES: Dict[Tuple[str, str, int], threading.BoundedSemaphore] = {}
_GATES_LOCK = threading.Lock()


class SageIntacctError(RuntimeError):
    """A Sage Intacct request failed; the message is written for the agent/admin."""


def _flag(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off")
    return bool(value)


def _split_list(value: Any) -> List[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in re.split(r"[\n,]", str(value)) if p.strip()]


def _gate(key: Tuple[str, str], size: int) -> threading.BoundedSemaphore:
    size = max(1, size)
    with _GATES_LOCK:
        gate = _GATES.get((*key, size))
        if gate is None:
            gate = _GATES[(*key, size)] = threading.BoundedSemaphore(size)
        return gate


class SageIntacctClient(DataSourceClient):

    def __init__(
        self,
        company_id: str,
        entity_id: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        user_id: Optional[str] = None,
        sender_id: Optional[str] = None,
        sender_password: Optional[str] = None,
        user_password: Optional[str] = None,
        access_token: Optional[str] = None,
        objects: Optional[str] = None,
        discover_all: bool = False,
        api_url: Optional[str] = None,
        xml_gateway_url: Optional[str] = None,
        max_rows: int = DEFAULT_MAX_ROWS,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
        verify_ssl: bool = True,
        page_size: Optional[int] = None,
    ):
        self.company_id = (company_id or "").strip()
        if not self.company_id:
            raise ValueError("Sage Intacct company ID is required.")
        self.entity_id = (entity_id or "").strip() or None
        self.client_id = (client_id or "").strip() or None
        self.client_secret = client_secret or None
        self.user_id = (user_id or "").strip() or None
        self.sender_id = (sender_id or "").strip() or None
        self.sender_password = sender_password or None
        self.user_password = user_password or None
        self.access_token = access_token or None
        self.object_filter = _split_list(objects)
        self.discover_all = _flag(discover_all, False)
        self.api_url = self._https_url(api_url or DEFAULT_API_URL, "API URL")
        self.xml_gateway_url = self._https_url(xml_gateway_url or DEFAULT_XML_URL, "XML gateway URL")
        self.max_rows = max(1, int(max_rows or DEFAULT_MAX_ROWS))
        self.max_concurrent = max(1, int(max_concurrent or DEFAULT_MAX_CONCURRENT))
        self.verify_ssl = _flag(verify_ssl, True)
        self._page_size = int(page_size) if page_size else None
        self._token: Optional[str] = None
        self._token_exp = 0.0
        self._session_id: Optional[str] = None
        self._xml_endpoint: Optional[str] = None
        self._types: Dict[str, Dict[str, str]] = {}

    @staticmethod
    def _https_url(url: str, label: str) -> str:
        url = (url or "").strip().rstrip("/")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"Sage Intacct {label} must be an http(s) URL, got {url!r}")
        return url

    @property
    def transport(self) -> str:
        if self.access_token or (self.client_id and self.client_secret and self.user_id):
            return "rest"
        if self.sender_id and self.sender_password and self.user_id and self.user_password:
            return "xml"
        return "none"

    @property
    def page_size(self) -> int:
        if self._page_size:
            return max(1, min(self._page_size, REST_PAGE_SIZE if self.transport == "rest" else 2000))
        return REST_PAGE_SIZE if self.transport == "rest" else XML_PAGE_SIZE

    # ── HTTP plumbing ──────────────────────────────────────────────────────

    @contextmanager
    def connect(self) -> Generator[requests.Session, None, None]:
        if self.transport == "none":
            raise SageIntacctError(
                "Sage Intacct connection has no credentials: configure an OAuth client (client ID, secret "
                "and Web Services user) or Web Services sender credentials.")
        session = pinned_session()
        session.headers.update({"User-Agent": "bagofwords-sage-intacct"})
        try:
            yield session
        finally:
            session.close()

    def _send(self, session: requests.Session, method: str, url: str, **kwargs) -> requests.Response:
        """One request through the company's concurrency gate, retrying
        throttling (429), Cloudflare challenges and gateway errors."""
        gate = _gate((urlsplit(url).netloc, self.company_id), self.max_concurrent)
        attempt = 0
        while True:
            with gate:
                try:
                    resp = session.request(method, url, timeout=(30, 900), verify=self.verify_ssl, **kwargs)
                except requests.exceptions.SSLError as exc:
                    raise SageIntacctError(
                        f"TLS verification failed for {url}: {exc}. Add the CA to the deployment trust store, "
                        "or turn off Verify SSL.") from exc
                except requests.exceptions.Timeout as exc:
                    raise SageIntacctError(f"Sage Intacct did not answer in time ({url}).") from exc
                except requests.exceptions.RequestException as exc:
                    raise SageIntacctError(f"Could not reach Sage Intacct at {url}: {exc}") from exc
            cloudflare = "cf-error-details" in (resp.text[:4000] if resp.status_code >= 400 else "")
            if (resp.status_code in _RETRYABLE or cloudflare) and attempt < 4:
                attempt += 1
                try:
                    wait = float(resp.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0.0
                time.sleep(min(max(wait, 0.5 * (2 ** (attempt - 1))), 30))
                continue
            if resp.status_code in _RETRYABLE or cloudflare:
                reason = "a Cloudflare challenge" if cloudflare else f"HTTP {resp.status_code}"
                raise SageIntacctError(
                    f"Sage Intacct is throttling requests ({reason}) after {attempt} retries — the company's "
                    "concurrent-request limit is reached; retry later or lower the connection's concurrency.")
            return resp

    # ── REST transport ─────────────────────────────────────────────────────

    def _rest_token(self, session: requests.Session, force: bool = False) -> str:
        if self.access_token:
            return self.access_token
        if self._token and not force and time.time() < self._token_exp - 60:
            return self._token
        username = f"{self.user_id}@{self.company_id}"
        resp = self._send(session, "POST", f"{self.api_url}/oauth2/token", data={
            "grant_type": "client_credentials", "client_id": self.client_id,
            "client_secret": self.client_secret, "username": username})
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code != 200 or not body.get("access_token"):
            detail = body.get("error_description") or body.get("error") or resp.text[:300]
            hint = ""
            if body.get("error") == "invalid_client":
                hint = " Check the client ID and secret from the Sage developer console."
            elif body.get("error") == "invalid_grant":
                hint = (f" Check that Web Services user {self.user_id!r} exists in company {self.company_id!r} "
                        "and that the company has authorised this client.")
            raise SageIntacctError(f"Sage Intacct token request failed ({resp.status_code}): {detail}.{hint}")
        self._token = body["access_token"]
        self._token_exp = time.time() + float(body.get("expires_in") or 3600)
        return self._token

    def _rest(self, session: requests.Session, method: str, path: str, *, params=None, body=None) -> Any:
        retried = False
        while True:
            headers = {"Authorization": f"Bearer {self._rest_token(session)}", "Accept": "application/json"}
            if self.entity_id:
                headers["X-IA-API-Param-Entity"] = self.entity_id
            resp = self._send(session, method, f"{self.api_url}{path}", params=params, json=body, headers=headers)
            if resp.status_code == 401 and not retried and not self.access_token:
                retried = True
                self._rest_token(session, force=True)
                continue
            break
        try:
            payload = resp.json()
        except ValueError:
            payload = {}
        if resp.status_code >= 400:
            err = None
            if isinstance(payload, dict):
                result = payload.get("ia::result")
                if isinstance(result, dict):
                    err = result.get("ia::error")
            message = (err or {}).get("message") or (payload.get("error_description") if isinstance(payload, dict)
                                                     else None) or resp.text[:500]
            details = (err or {}).get("details")
            if details:
                message = f"{message} ({'; '.join(str(d.get('message', d)) for d in details)})"
            if resp.status_code == 401:
                if self.access_token:
                    raise SageIntacctError("Sage Intacct rejected the sign-in token (401) — sign in again.")
                raise SageIntacctError(f"Sage Intacct authentication failed (401): {message}")
            if resp.status_code == 403:
                raise SageIntacctError(f"Sage Intacct denied access (403): {message}. The user's role does "
                                       "not grant this object.")
            raise SageIntacctError(f"Sage Intacct rejected the request ({resp.status_code}): {message}")
        return payload

    # ── XML transport ──────────────────────────────────────────────────────

    def _xml_envelope(self, functions: str, with_login: bool) -> str:
        control_id = uuid.uuid4().hex
        if with_login:
            location = f"<locationid>{escape(self.entity_id)}</locationid>" if self.entity_id else ""
            auth = (f"<login><userid>{escape(self.user_id)}</userid><companyid>{escape(self.company_id)}"
                    f"</companyid><password>{escape(self.user_password)}</password>{location}</login>")
        else:
            auth = f"<sessionid>{escape(self._session_id or '')}</sessionid>"
        return ('<?xml version="1.0" encoding="UTF-8"?><request><control>'
                f"<senderid>{escape(self.sender_id)}</senderid><password>{escape(self.sender_password)}</password>"
                f"<controlid>{control_id}</controlid><uniqueid>false</uniqueid><dtdversion>3.0</dtdversion>"
                "<includewhitespace>false</includewhitespace></control><operation>"
                f"<authentication>{auth}</authentication><content>{functions}</content></operation></request>")

    @staticmethod
    def _xml_errors(node) -> str:
        msgs = []
        for err in (node.iter("error") if node is not None else []):
            parts = [err.findtext("errorno"), err.findtext("description"), err.findtext("description2"),
                     err.findtext("correction")]
            msgs.append(" — ".join(p.strip() for p in parts if p and p.strip()))
        return "; ".join(m for m in msgs if m) or "unknown error"

    def _xml_post(self, session: requests.Session, url: str, xml: str):
        resp = self._send(session, "POST", url, data=xml.encode("utf-8"),
                          headers={"Content-Type": "application/xml"})
        if resp.status_code >= 400:
            raise SageIntacctError(f"Sage Intacct XML gateway error ({resp.status_code}): {resp.text[:300]}")
        try:
            return SafeET.fromstring(resp.content)
        except Exception as exc:
            raise SageIntacctError(f"Sage Intacct returned unreadable XML: {exc}") from exc

    def _xml_login(self, session: requests.Session) -> None:
        fn = '<function controlid="session"><getAPISession/></function>'
        root = self._xml_post(session, self.xml_gateway_url, self._xml_envelope(fn, with_login=True))
        self._check_xml_envelope(root)
        result = root.find("operation/result")
        if result is None or result.findtext("status") != "success":
            raise SageIntacctError(f"Sage Intacct getAPISession failed: {self._xml_errors(result)}")
        self._session_id = result.findtext("data/api/sessionid")
        self._xml_endpoint = (result.findtext("data/api/endpoint") or "").strip() or self.xml_gateway_url
        if not self._session_id:
            raise SageIntacctError("Sage Intacct did not return a session ID.")

    def _check_xml_envelope(self, root) -> None:
        if root.findtext("control/status") != "success":
            raise SageIntacctError(
                f"Sage Intacct refused the sender credentials: {self._xml_errors(root.find('errormessage'))}. "
                "Check the Web Services sender ID/password and that the company authorised this sender ID "
                "(Company > Setup > Company > Security > Web Services authorizations).")
        auth = root.find("operation/authentication")
        if auth is not None and auth.findtext("status") == "failure":
            raise SageIntacctError(
                f"Sage Intacct sign-in failed: {self._xml_errors(root.find('operation/errormessage'))}. Check the "
                "Web Services user ID, password and company ID.")

    def _xml_call(self, session: requests.Session, function: str):
        """Run one XML function on the API session; returns its <result>."""
        for attempt in range(2):
            if not self._session_id:
                self._xml_login(session)
            fn = f'<function controlid="{uuid.uuid4().hex[:12]}">{function}</function>'
            root = self._xml_post(session, self._xml_endpoint or self.xml_gateway_url,
                                  self._xml_envelope(fn, with_login=False))
            try:
                self._check_xml_envelope(root)
            except SageIntacctError:
                if attempt == 0:
                    # The session expired; sign in again once.
                    self._session_id = None
                    continue
                raise
            result = root.find("operation/result")
            if result is None:
                raise SageIntacctError("Sage Intacct returned no result.")
            if result.findtext("status") != "success":
                raise SageIntacctError(f"Sage Intacct rejected the request: {self._xml_errors(result)}")
            return result
        raise SageIntacctError("Sage Intacct session could not be established.")

    # ── catalog ────────────────────────────────────────────────────────────

    def _list_objects(self, session) -> List[Tuple[str, Optional[str]]]:
        if self.transport == "rest":
            try:
                payload = self._rest(session, "GET", "/services/core/models")
                items = payload.get("ia::result") or []
                found = [(i.get("apiObject") or i.get("name"), i.get("label")) for i in items
                         if isinstance(i, dict) and (i.get("type") in (None, "object"))]
                found = [(n, l) for n, l in found if n]
                if found:
                    return found
            except SageIntacctError as exc:
                logger.info("Sage Intacct: object listing unavailable (%s); using the default object set", exc)
            return [(name, None) for name in DEFAULT_REST_OBJECTS]
        result = self._xml_call(session, "<inspect><object>*</object></inspect>")
        return [(t.get("typename"), (t.text or "").strip() or None) for t in result.iter("type") if t.get("typename")]

    def _select_objects(self, available: List[Tuple[str, Optional[str]]]) -> List[Tuple[str, Optional[str]]]:
        if self.object_filter:
            wanted = {w.lower() for w in self.object_filter}
            listed = {n.lower() for n, _ in available}
            chosen = [(n, l) for n, l in available if n.lower() in wanted]
            # An explicitly configured object the listing did not include is still tried.
            chosen += [(w, None) for w in self.object_filter if w.lower() not in listed]
            return chosen
        if self.discover_all:
            return available
        defaults = DEFAULT_REST_OBJECTS if self.transport == "rest" else DEFAULT_XML_OBJECTS
        wanted = {d.lower() for d in defaults}
        picked = [(n, l) for n, l in available if n.lower() in wanted]
        return picked or available

    @staticmethod
    def _rest_dtype(desc: dict) -> str:
        if desc.get("enum"):
            return "enum"
        fmt = str(desc.get("format") or "")
        if fmt in ("date", "date-time"):
            return fmt
        if fmt.startswith("decimal"):
            return "decimal"
        return str(desc.get("type") or "string")

    def _rest_columns(self, model: dict) -> Tuple[List[TableColumn], Dict[str, str]]:
        columns: List[TableColumn] = []
        refs: Dict[str, str] = {}

        def add(prefix: str, fields: dict):
            for name, desc in (fields or {}).items():
                if not isinstance(desc, dict):
                    continue
                path = f"{prefix}{name}"
                label = desc.get("label") or desc.get("description")
                enum = desc.get("enum")
                text = label
                if enum:
                    text = f"{label or path} (values: {', '.join(map(str, enum))})"
                columns.append(TableColumn(name=path, dtype=self._rest_dtype(desc), description=text,
                                           metadata={"sage_intacct": {"enum": enum}} if enum else None))

        def walk(prefix: str, node: dict):
            add(prefix, node.get("fields"))
            for gname, group in (node.get("groups") or {}).items():
                if isinstance(group, dict):
                    walk(f"{prefix}{gname}.", group)
            for rname, ref in (node.get("refs") or {}).items():
                if isinstance(ref, dict):
                    if ref.get("apiObject"):
                        refs[f"{prefix}{rname}"] = ref["apiObject"]
                    walk(f"{prefix}{rname}.", ref)

        walk("", model)
        return columns, refs

    def _rest_table(self, session, name: str, label: Optional[str]) -> Table:
        payload = self._rest(session, "GET", "/services/core/model", params={"name": name})
        model = payload.get("ia::result") or {}
        if isinstance(model, list):
            model = model[0] if model else {}
        columns, refs = self._rest_columns(model)
        by_name = {c.name: c for c in columns}
        self._types[name] = {c.name: c.dtype or "" for c in columns}
        fks = []
        for prefix, target in refs.items():
            col = by_name.get(f"{prefix}.key") or by_name.get(f"{prefix}.id")
            if col is not None:
                ref_col = TableColumn(name=col.name.rsplit(".", 1)[1], dtype=col.dtype)
                fks.append(ForeignKey(column=col, references_name=target, references_column=ref_col))
        title = label or model.get("label") or name.split("/")[-1].replace("-", " ")
        return Table(
            name=name, description=title, columns=columns,
            pks=[by_name["key"]] if "key" in by_name else [], fks=fks,
            metadata_json={"sage_intacct": {"title": title, "api": "rest"}},
        )

    def _xml_table(self, session, name: str, label: Optional[str]) -> Table:
        result = self._xml_call(session, f"<lookup><object>{escape(name)}</object></lookup>")
        type_el = next(iter(result.iter("Type")), None)
        if type_el is None:
            raise SageIntacctError(f"Sage Intacct lookup returned no definition for {name}.")
        columns = []
        for f in type_el.iter("Field"):
            fid = (f.findtext("ID") or "").strip()
            if not fid:
                continue
            label_text = (f.findtext("LABEL") or "").strip() or None
            values = [v.text for v in f.iter("VALIDVALUE") if v.text]
            if values:
                label_text = f"{label_text or fid} (values: {', '.join(values)})"
            columns.append(TableColumn(name=fid, dtype=(f.findtext("DATATYPE") or "").strip().lower() or None,
                                       description=label_text))
        by_name = {c.name: c for c in columns}
        self._types[name] = {c.name: c.dtype or "" for c in columns}
        fks = []
        for rel in type_el.iter("Relationship"):
            related_by = (rel.findtext("RELATEDBY") or "").strip()
            target = (rel.findtext("OBJECTNAME") or "").strip()
            if related_by in by_name and target:
                # A *KEY field holds the related record number; an ID field
                # (VENDORID, ACCOUNTNO) is the same-named field on the target.
                ref_name = "RECORDNO" if related_by.endswith("KEY") else related_by
                fks.append(ForeignKey(column=by_name[related_by], references_name=target,
                                      references_column=TableColumn(name=ref_name, dtype=by_name[related_by].dtype)))
        title = label or name
        return Table(
            name=name, description=title, columns=columns,
            pks=[by_name["RECORDNO"]] if "RECORDNO" in by_name else [], fks=fks,
            metadata_json={"sage_intacct": {"title": title, "api": "xml"}},
        )

    def _table(self, session, name: str, label: Optional[str]) -> Table:
        return self._rest_table(session, name, label) if self.transport == "rest" \
            else self._xml_table(session, name, label)

    # ── DataSourceClient contract ──────────────────────────────────────────

    def test_connection(self):
        try:
            with self.connect() as session:
                if self.transport == "rest":
                    self._rest_token(session)
                    objects = self._list_objects(session)
                    probe = next((n for n, _ in objects if n == "company-config/entity"), objects[0][0])
                    self._rest(session, "POST", "/services/core/query",
                               body={"object": probe, "fields": ["key"], "size": 1, "start": 1})
                    api = "REST API"
                else:
                    self._xml_login(session)
                    objects = self._list_objects(session)
                    api = "XML API"
                entity = f", entity {self.entity_id}" if self.entity_id else ""
                return {"success": True, "message": f"Connected to Sage Intacct company {self.company_id}{entity} "
                                                    f"({api}, {len(objects)} object(s) available)."}
        except IndexingCancelled:
            raise
        except Exception as exc:
            return {"success": False, "message": str(exc)}

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> List[Table]:
        tables: List[Table] = []
        with self.connect() as session:
            chosen = self._select_objects(self._list_objects(session))
            for name, label in discovery_items(chosen, "objects", label=lambda o: o[0]):
                try:
                    tables.append(self._table(session, name, label))
                except SageIntacctError as exc:
                    # One object the user's role cannot read must not sink the catalog.
                    logger.warning("Sage Intacct: skipping object %s: %s", name, exc)
        return tables

    def get_schema(self, table_name: str) -> Table:
        with self.connect() as session:
            return self._table(session, table_name, None)

    def prompt_schema(self) -> str:
        return TableFormatter(self.get_schemas()).table_str

    # ── query ──────────────────────────────────────────────────────────────

    def _parse_spec(self, query: Any) -> dict:
        if isinstance(query, dict):
            spec = dict(query)
        else:
            try:
                spec = json.loads(query)
            except (TypeError, json.JSONDecodeError):
                raise SageIntacctError(
                    'Sage Intacct queries are JSON specs like {"object": "accounts-payable/bill", '
                    '"fields": ["id", "vendor.name"], "filters": [{"$eq": {"state": "posted"}}], "limit": 100} '
                    f"— got: {str(query)[:200]}")
        if not isinstance(spec, dict) or not spec.get("object"):
            raise SageIntacctError('The query spec needs an "object".')
        fields = spec.get("fields")
        if not fields or not isinstance(fields, list) or not all(isinstance(f, str) and f for f in fields):
            raise SageIntacctError('The query spec needs "fields": a list of field names.')
        filters = spec.get("filters") or []
        if not isinstance(filters, list):
            raise SageIntacctError('"filters" must be a list of {"$op": {"field": value}} objects.')
        for flt in filters:
            if not isinstance(flt, dict) or len(flt) != 1 or next(iter(flt)) not in OPERATORS:
                raise SageIntacctError(f"Unsupported filter {flt!r}; operators: {', '.join(OPERATORS)}.")
        order = spec.get("orderBy") or []
        if not isinstance(order, list) or not all(isinstance(o, dict) and len(o) == 1 for o in order):
            raise SageIntacctError('"orderBy" must be a list like [{"postingDate": "desc"}].')
        if spec["object"] in FILTER_REQUIRED_OBJECTS and not filters:
            raise SageIntacctError(
                f"{spec['object']} holds every general-ledger line: add a filter (e.g. a postingDate range or "
                "an account) instead of reading all of it.")
        limit = spec.get("limit", spec.get("size"))
        spec["limit"] = min(int(limit), self.max_rows) if limit else self.max_rows
        return spec

    def _rest_query(self, session, spec: dict) -> Tuple[List[dict], Optional[int]]:
        rows: List[dict] = []
        total: Optional[int] = None
        start = 1
        while len(rows) < spec["limit"]:
            size = min(self.page_size, spec["limit"] - len(rows))
            body = {"object": spec["object"], "fields": spec["fields"], "start": start, "size": size}
            if spec.get("filters"):
                body["filters"] = spec["filters"]
                body["filterExpression"] = spec.get("filterExpression") or "and"
            if spec.get("orderBy"):
                body["orderBy"] = spec["orderBy"]
            payload = self._rest(session, "POST", "/services/core/query", body=body)
            page = payload.get("ia::result") or []
            meta = payload.get("ia::meta") or {}
            if isinstance(meta.get("totalCount"), int):
                total = meta["totalCount"]
            rows.extend(self._flatten(r) for r in page)
            nxt = meta.get("next")
            if not page or not nxt:
                break
            start = int(nxt)
        return rows, total

    @classmethod
    def _flatten(cls, record: dict, prefix: str = "") -> dict:
        out: Dict[str, Any] = {}
        for k, v in (record or {}).items():
            if k == "href" or k.startswith("ia::"):
                continue
            key = f"{prefix}{k}"
            if isinstance(v, dict):
                out.update(cls._flatten(v, f"{key}."))
            else:
                out[key] = v
        return out

    @staticmethod
    def _xml_value(value: Any) -> str:
        text = "" if value is None else (str(value).lower() if isinstance(value, bool) else str(value))
        m = _ISO_DATE.match(text)
        return f"{m.group(2)}/{m.group(3)}/{m.group(1)}" if m else text

    def _xml_leaf(self, flt: dict) -> str:
        op, arg = next(iter(flt.items()))
        if op in ("$isNull", "$isNotNull"):
            field = arg if isinstance(arg, str) else next(iter(arg))
            return f"<{_XML_OPS[op]}><field>{escape(field)}</field></{_XML_OPS[op]}>"
        if not isinstance(arg, dict) or len(arg) != 1:
            raise SageIntacctError(f"Filter {flt!r} must look like {{\"{op}\": {{\"field\": value}}}}.")
        field, value = next(iter(arg.items()))
        if op in ("$contains", "$startsWith", "$endsWith"):
            v = str(value)
            pattern = {"$contains": f"%{v}%", "$startsWith": f"{v}%", "$endsWith": f"%{v}"}[op]
            return f"<like><field>{escape(field)}</field><value>{escape(pattern)}</value></like>"
        values = value if isinstance(value, list) else [value]
        if op == "$between" and len(values) != 2:
            raise SageIntacctError("$between takes two values: [low, high].")
        tag = _XML_OPS[op]
        vals = "".join(f"<value>{escape(self._xml_value(v))}</value>" for v in values)
        return f"<{tag}><field>{escape(field)}</field>{vals}</{tag}>"

    def _xml_filter(self, filters: List[dict], expression: str) -> str:
        leaves = [self._xml_leaf(f) for f in filters]
        expr = (expression or "and").strip().lower()
        if expr in ("and", "or"):
            return leaves[0] if len(leaves) == 1 else f"<{expr}>{''.join(leaves)}</{expr}>"
        tokens = re.findall(r"\d+|and|or|\(|\)", expr)
        if "".join(tokens) != re.sub(r"\s+", "", expr):
            raise SageIntacctError(f"Invalid filterExpression {expression!r}; use numbers, and, or, parentheses.")
        pos = 0

        def parse(level: str) -> str:
            nonlocal pos
            parts = [parse("and") if level == "or" else atom()]
            while pos < len(tokens) and tokens[pos] == level:
                pos += 1
                parts.append(parse("and") if level == "or" else atom())
            return parts[0] if len(parts) == 1 else f"<{level}>{''.join(parts)}</{level}>"

        def atom() -> str:
            nonlocal pos
            if pos >= len(tokens):
                raise SageIntacctError(f"Incomplete filterExpression {expression!r}.")
            tok = tokens[pos]
            pos += 1
            if tok == "(":
                inner = parse("or")
                if pos >= len(tokens) or tokens[pos] != ")":
                    raise SageIntacctError(f"Unbalanced parentheses in filterExpression {expression!r}.")
                pos += 1
                return inner
            if tok.isdigit() and 1 <= int(tok) <= len(leaves):
                return leaves[int(tok) - 1]
            raise SageIntacctError(f"filterExpression {expression!r} refers to filter {tok}, "
                                   f"but {len(leaves)} filter(s) were given.")

        tree = parse("or")
        if pos != len(tokens):
            raise SageIntacctError(f"Invalid filterExpression {expression!r}.")
        return tree

    def _xml_query(self, session, spec: dict) -> Tuple[List[dict], Optional[int]]:
        obj = spec["object"]
        select = "".join(f"<field>{escape(f)}</field>" for f in spec["fields"])
        filt = f"<filter>{self._xml_filter(spec['filters'], spec.get('filterExpression'))}</filter>" \
            if spec.get("filters") else ""
        order = ""
        if spec.get("orderBy"):
            order = "<orderby>" + "".join(
                f"<order><field>{escape(f)}</field>{'<descending/>' if str(d).lower() == 'desc' else '<ascending/>'}</order>"
                for o in spec["orderBy"] for f, d in o.items()) + "</orderby>"
        rows: List[dict] = []
        total: Optional[int] = None
        offset = 0
        while len(rows) < spec["limit"]:
            size = min(self.page_size, spec["limit"] - len(rows))
            result = self._xml_call(session, (
                f"<query><object>{escape(obj)}</object><select>{select}</select>{filt}{order}"
                f"<options><caseinsensitive>true</caseinsensitive></options>"
                f"<pagesize>{size}</pagesize><offset>{offset}</offset></query>"))
            data = result.find("data")
            if data is None:
                break
            if data.get("totalcount", "").isdigit():
                total = int(data.get("totalcount"))
            # One record comes back as a single element, many as siblings —
            # iterate children either way.
            page = [{child.tag: (child.text if child.text is not None else None) for child in rec} for rec in data]
            rows.extend(page)
            offset += len(page)
            remaining = data.get("numremaining")
            if not page or (remaining is not None and remaining.isdigit() and int(remaining) == 0):
                break
        return rows, total

    def _column_types(self, session, obj: str) -> Dict[str, str]:
        if obj not in self._types:
            try:
                self._table(session, obj, None)
            except SageIntacctError:
                self._types[obj] = {}
        return self._types.get(obj, {})

    @staticmethod
    def _to_frame(rows: List[dict], fields: List[str], types: Dict[str, str]) -> pd.DataFrame:
        df = pd.DataFrame(rows, columns=fields if rows else fields)
        for col in df.columns:
            t = (types.get(col) or "").lower()
            series = df[col]
            if t in ("decimal", "currency", "number", "integer", "percent"):
                df[col] = pd.to_numeric(series, errors="coerce")
            elif t in ("date", "date-time", "timestamp"):
                as_text = series.map(lambda v: (f"{m.group(3)}-{m.group(1)}-{m.group(2)}"
                                                if isinstance(v, str) and (m := _US_DATE.match(v)) else v))
                df[col] = pd.to_datetime(as_text, errors="coerce", utc=t != "date")
                if t != "date":
                    df[col] = df[col].dt.tz_localize(None)
            elif t == "boolean":
                df[col] = series.map(lambda v: None if v is None else
                                     (v if isinstance(v, bool) else str(v).strip().lower() == "true"))
        return df

    def execute_query(self, query: Any = None, **kwargs) -> pd.DataFrame:
        """Run a query spec — see the module docstring — and return a DataFrame."""
        if query is None:
            query = kwargs.pop("spec", None)
        spec = self._parse_spec(query)
        with self.connect() as session:
            if self.transport == "rest":
                rows, total = self._rest_query(session, spec)
            else:
                rows, total = self._xml_query(session, spec)
            types = self._column_types(session, spec["object"])
        df = self._to_frame(rows, spec["fields"], types)
        if total is not None and total > len(rows):
            df.attrs["bow_notice"] = (f"Sage Intacct matched {total} {spec['object']} records; returned "
                                      f"{len(rows)} (limit {spec['limit']}). Narrow the filters to see the rest.")
        return df

    def system_prompt(self) -> str:
        if self.transport == "xml":
            example = """{"object": "APBILL",
     "fields": ["RECORDID", "VENDORNAME", "WHENPOSTED", "TOTALENTERED", "STATE"],
     "filters": [{"$gte": {"WHENPOSTED": "2026-01-01"}}, {"$eq": {"STATE": "Posted"}}],
     "filterExpression": "1 and 2",
     "orderBy": [{"WHENPOSTED": "desc"}],
     "limit": 500}"""
            naming = ("Objects and fields use the XML API's UPPERCASE names (APBILL, VENDORNAME). Dates are "
                      "given as YYYY-MM-DD and returned as dates.")
        else:
            example = """{"object": "accounts-payable/bill",
     "fields": ["id", "vendor.name", "postingDate", "totalTxnAmount", "state"],
     "filters": [{"$gte": {"postingDate": "2026-01-01"}}, {"$eq": {"state": "posted"}}],
     "filterExpression": "1 and 2",
     "orderBy": [{"postingDate": "desc"}],
     "limit": 500}"""
            naming = ("Objects are paths like accounts-payable/bill; related fields are dotted (vendor.name, "
                      "glAccount.id). Enum values are the ones listed in the column description.")
        return f"""
## Sage Intacct
Read-only access to the company's ledger, payables, receivables and dimensions. Every query is a JSON spec
(not SQL); one object per query — join objects in pandas.
```python
df = client.execute_query({example})
```
- {naming}
- "fields" is required: list only the columns you need.
- Filter operators: {", ".join(OPERATORS)}. Form: {{"$eq": {{"field": value}}}}; $in/$notIn take a list;
  $between takes [low, high]; $isNull/$isNotNull take {{"field": true}}.
- "filterExpression": "and" (default), "or", or numbered like "1 and (2 or 3)" (1 = first filter).
- No server-side aggregation: fetch the rows you need (filtered) and aggregate in pandas.
- General-ledger lines (journal-entry-line / GLENTRY) must be filtered, e.g. by posting date range.
- Results are paged automatically; "limit" caps the rows returned.
"""

    @property
    def description(self) -> str:
        entity = f", entity {self.entity_id}" if self.entity_id else ""
        return (f"Sage Intacct company '{self.company_id}'{entity} "
                f"({'REST' if self.transport == 'rest' else 'XML'} API).\n\n" + self.system_prompt())
