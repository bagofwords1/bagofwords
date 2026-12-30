"""SAP Business One connector: reads through the Service Layer (OData).

Every request is a read made as one Business One user, so the company's own
authorizations decide what comes back. Nothing here talks to the company
database directly.

Design notes
------------
* **Sign-in.** Two ways. A Business One user signs in
  with `POST /Login` (company database, user name, password) and the server
  answers with the cookies `B1SESSION` and, behind a load balancer, `ROUTEID`;
  the session idles out after `SessionTimeout` minutes and an expired one
  answers 401. With an identity provider, a request carries
  `Authorization: Bearer <access token>` and `x-b1-companyid: <company id>`;
  the company id comes from the System Landscape Directory (SLD), which lists
  the companies the token's user is bound to.

* **Sessions are shared, not per query.** A login costs seconds, so one
  session per (server, company, user) is kept for the process and renewed when
  the server stops accepting it.

* **Entity sets are tables.** `$metadata` describes every business object,
  user-defined fields and tables included. A collection inside an object (the
  lines of an order) is a complex-type collection, not an entity set, so it is
  presented as a table of its own named `<EntitySet>/<Collection>`.

* **Work is pushed to the server.** `$filter`, `$select`, `$orderby`, `$top`,
  `$apply` (aggregation and grouping) and `$crossjoin` (joins) all run in
  Business One. A line table is answered with a cross-join of the object and
  its collection through the row-level query service, so header and line
  conditions are both applied by the server; when a server has no such
  service the lines are read through their parent object instead.

* **Pages.** The server pages at 20 rows unless asked otherwise; the client
  asks for large pages (`Prefer: odata.maxpagesize`) and follows the next
  link until the query's `$top`, a row cap or its time budget stops it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Generator, List, Optional, Tuple
from urllib.parse import quote, unquote, urlsplit

import pandas as pd
import requests

from app.ai.prompt_formatters import ForeignKey, ServiceFormatter, Table, TableColumn
from app.core.egress import pinned_session
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.priority_odata_query import (
    QueryError,
    parse_query_string,
    split_and,
    split_top_level,
    tokenize,
)
from app.data_sources.clients.progress import discovery_items, discovery_progress

logger = logging.getLogger(__name__)

NAMESPACE = "sap_business_one"

# The business objects nearly every company uses. A company exposes several
# hundred entity sets, most of them setup tables, so an unfiltered catalog
# buries these. Everything else stays reachable with `discover_all` or by name.
_DEFAULT_ENTITY_SETS = (
    "BusinessPartners", "BusinessPartnerGroups", "Items", "ItemGroups", "Warehouses", "PriceLists",
    "Quotations", "Orders", "DeliveryNotes", "Invoices", "CreditNotes", "Returns", "DownPayments",
    "PurchaseQuotations", "PurchaseOrders", "PurchaseDeliveryNotes", "PurchaseInvoices",
    "PurchaseCreditNotes", "IncomingPayments", "VendorPayments", "JournalEntries",
    "ChartOfAccounts", "ProfitCenters", "Projects", "Currencies", "SalesPersons",
    "EmployeesInfo", "Activities", "SalesOpportunities", "ServiceCalls", "ProductionOrders",
    "StockTransfers", "InventoryGenEntries", "InventoryGenExits",
)

# The collections worth a table of their own on a curated catalog. A marketing
# document alone carries some twenty collections; listing each for every
# document type would bury the lines under tax and instalment tables.
_DEFAULT_COLLECTIONS = (
    "DocumentLines", "JournalEntryLines", "ContactEmployees", "BPAddresses",
    "ItemWarehouseInfoCollection", "ItemPrices", "PaymentInvoices", "StockTransferLines",
    "ProductionOrderLines", "SalesOpportunitiesLines",
)

_METADATA_TIMEOUT = 180
_LOGIN_TIMEOUT = 60
_DEFAULT_QUERY_BUDGET = 90.0
_DEFAULT_PAGE_SIZE = 500
_MAX_PAGE_SIZE = 5000
# Rows read by a query that sets no $top and gets no row limit from its caller.
_DEFAULT_ROW_CAP = 50_000
# A read this large is usually the input of a total or a join the server
# could have computed; the result carries a note saying so.
_LARGE_READ = 300
_METADATA_TTL = 1800.0
_COMPANY_ID_TTL = 600.0

_ALLOWED_OPTIONS = frozenset({
    "$filter", "$select", "$orderby", "$top", "$skip", "$apply", "$expand", "$inlinecount", "$count",
})

_SQL_PREFIX_RE = re.compile(r"^\s*(select|with|insert|update|delete)\b", re.IGNORECASE)
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CROSSJOIN_RE = re.compile(r"^\$crossjoin\((?P<members>.*)\)$", re.IGNORECASE | re.DOTALL)
_SKIP_RE = re.compile(r"[?&]\$skip=(\d+)")
_QUERY_SERVICE = "QueryService_PostQuery"
# Characters left as written in a URL: OData's own punctuation.
_VALUE_SAFE = "$'(),/:*="
_PATH_SAFE = "$'(),/="

# OData words that never name a column.
_KEYWORDS = frozenset({
    "and", "or", "not", "eq", "ne", "gt", "ge", "lt", "le", "add", "sub", "mul", "div", "mod",
    "null", "true", "false", "asc", "desc", "with", "as", "sum", "avg", "average", "min", "max",
    "count", "countdistinct", "datetime",
})


def _clock() -> float:
    """Seconds on a clock that never goes back; one place, so a test can move it."""
    return time.monotonic()


def _flag(value: Any, default: bool = True) -> bool:
    """A form boolean, which can arrive as the string "false" or "0"."""
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return default if value is None else bool(value)


def _digest(secret: Optional[str]) -> str:
    return hashlib.sha256((secret or "").encode()).hexdigest()[:24]


class SapBusinessOneError(RuntimeError):
    """The Service Layer refused a request. `status` is the HTTP status and
    `code` the Service Layer's own error code, when it sent one."""

    def __init__(self, message: str, status: Optional[int] = None, code: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.code = code


class _SessionExpired(Exception):
    """The server no longer accepts the sign-in the request carried."""


class _BudgetExceeded(Exception):
    """The query's time budget ran out."""


# ── shared sign-in state ────────────────────────────────────────────────────

@dataclass
class _Session:
    cookies: Dict[str, str]
    timeout_minutes: float
    last_used: float
    version: str = ""

    def fresh(self) -> bool:
        # A minute inside the server's idle timeout, so a request is not sent
        # on a session the server is about to drop.
        return _clock() - self.last_used < max(60.0, self.timeout_minutes * 60.0 - 60.0)


class _Shared:
    """Sign-in state shared by the clients of one process: Business One
    sessions, technical-user tokens, company ids and parsed metadata. A client
    is built for every query, so none of this may live on the instance."""

    def __init__(self):
        self.lock = threading.Lock()
        self.sessions: Dict[tuple, _Session] = {}
        self.login_locks: Dict[tuple, threading.Lock] = {}
        self.tokens: Dict[tuple, Tuple[str, float]] = {}
        self.company_ids: Dict[tuple, Tuple[str, float]] = {}
        self.oidc: Dict[tuple, Tuple[dict, float]] = {}
        self.models: Dict[tuple, Tuple["_Model", float]] = {}
        self.no_query_service: Dict[str, bool] = {}

    def login_lock(self, key: tuple) -> threading.Lock:
        with self.lock:
            return self.login_locks.setdefault(key, threading.Lock())

    def clear(self) -> None:
        with self.lock:
            self.sessions.clear()
            self.tokens.clear()
            self.company_ids.clear()
            self.oidc.clear()
            self.models.clear()
            self.no_query_service.clear()


_SHARED = _Shared()


def reset_shared_state() -> None:
    """Forget every cached session, token and metadata document."""
    _SHARED.clear()


# ── metadata model ──────────────────────────────────────────────────────────

@dataclass
class _Property:
    name: str
    type: str
    label: Optional[str] = None
    db_column: Optional[str] = None


@dataclass
class _Type:
    name: str
    keys: List[str] = field(default_factory=list)
    properties: List[_Property] = field(default_factory=list)
    # navigation property name -> (target type, [(property, referenced property)])
    navigations: Dict[str, Tuple[str, List[Tuple[str, str]]]] = field(default_factory=dict)

    def names(self) -> List[str]:
        return [p.name for p in self.properties]


@dataclass
class _Model:
    entity_sets: Dict[str, str] = field(default_factory=dict)      # set -> entity type
    set_labels: Dict[str, str] = field(default_factory=dict)
    set_tables: Dict[str, str] = field(default_factory=dict)       # set -> database table
    types: Dict[str, _Type] = field(default_factory=dict)          # entity and complex types
    enums: Dict[str, List[Tuple[str, Optional[str]]]] = field(default_factory=dict)

    def collections(self, entity_set: str) -> Dict[str, _Type]:
        """The complex-type collections of an entity set: name -> line type."""
        etype = self.types.get(self.entity_sets.get(entity_set, ""))
        out: Dict[str, _Type] = {}
        for prop in (etype.properties if etype else []):
            inner = _collection_of(prop.type)
            if inner and inner in self.types:
                out[prop.name] = self.types[inner]
        return out


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _short(type_name: str) -> str:
    """`SAPB1.Document` -> `Document`; an `Edm.` type is kept whole."""
    type_name = (type_name or "").strip()
    return type_name if type_name.startswith("Edm.") else type_name.rsplit(".", 1)[-1]


def _collection_of(type_name: str) -> Optional[str]:
    m = re.fullmatch(r"Collection\((.+)\)", (type_name or "").strip())
    return _short(m.group(1)) if m else None


def _annotations(node: ET.Element) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for child in node:
        if _local(child.tag) == "Annotation" and child.get("Term") and child.get("String") is not None:
            out[child.get("Term").rsplit(".", 1)[-1]] = child.get("String")
    return out


def parse_metadata(xml_text: str) -> _Model:
    """Read a Service Layer `$metadata` document (OData v3 or v4 CSDL).

    Elements are matched by local name: the two protocol versions use different
    XML namespaces for the same structure. Labels and database names are read
    from annotations when the server sends them (10.0 FP 2608 and later).
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise SapBusinessOneError(f"The Service Layer's $metadata document could not be read: {e}")
    model = _Model()
    for node in root.iter():
        kind = _local(node.tag)
        if kind == "EnumType" and node.get("Name"):
            members = []
            for member in node:
                if _local(member.tag) == "Member" and member.get("Name"):
                    stored = _annotations(member).get("ValidValue")
                    members.append((member.get("Name"), stored if stored is not None else member.get("Value")))
            model.enums[node.get("Name")] = members
        elif kind in ("EntityType", "ComplexType") and node.get("Name"):
            entry = _Type(name=node.get("Name"))
            for child in node:
                child_kind = _local(child.tag)
                if child_kind == "Key":
                    entry.keys = [ref.get("Name") for ref in child if ref.get("Name")]
                elif child_kind == "Property" and child.get("Name"):
                    ann = _annotations(child)
                    entry.properties.append(_Property(
                        name=child.get("Name"), type=child.get("Type") or "Edm.String",
                        label=ann.get("Label"), db_column=ann.get("ColumnName"),
                    ))
                elif child_kind == "NavigationProperty" and child.get("Name") and child.get("Type"):
                    target = _collection_of(child.get("Type")) or _short(child.get("Type"))
                    pairs = [(ref.get("Property"), ref.get("ReferencedProperty")) for ref in child
                             if _local(ref.tag) == "ReferentialConstraint"
                             and ref.get("Property") and ref.get("ReferencedProperty")]
                    entry.navigations[child.get("Name")] = (target, pairs)
            model.types[entry.name] = entry
        elif kind == "EntitySet" and node.get("Name") and node.get("EntityType"):
            name = node.get("Name")
            model.entity_sets[name] = _short(node.get("EntityType"))
            ann = _annotations(node)
            if ann.get("Label"):
                model.set_labels[name] = ann["Label"]
            if ann.get("TableName"):
                model.set_tables[name] = ann["TableName"]
    return model


# ── query text helpers ──────────────────────────────────────────────────────

def _paths(text: str) -> List[Tuple[int, int, List[str]]]:
    """The property paths in OData expression text, as (start, end, segments)
    character spans: `Orders/DocumentLines/ItemCode` is one path of three
    segments. Keywords, function names, literals and aliases are left out."""
    toks = tokenize(text)
    spans: List[Tuple[int, int]] = []
    pos = 0
    for tok in toks:
        spans.append((pos, pos + len(tok.text)))
        pos += len(tok.text)
    out: List[Tuple[int, int, List[str]]] = []
    i = 0
    after_as = False
    while i < len(toks):
        tok = toks[i]
        if tok.kind != "word":
            i += 1
            continue
        segments = [tok.text]
        j = i
        while j + 2 < len(toks) and toks[j + 1].text == "/" and toks[j + 2].kind == "word":
            segments.append(toks[j + 2].text)
            j += 2
        nxt = next((t for t in toks[j + 1:] if t.kind != "ws"), None)
        lowered = tok.text.lower()
        is_alias, after_as = after_as, False
        if len(segments) == 1 and lowered in _KEYWORDS:
            after_as = lowered == "as"
        elif is_alias:
            pass  # the name an aggregate or a computed column is given
        elif j + 1 < len(toks) and toks[j + 1].kind == "str":
            pass  # a typed literal: datetime'2026-01-01'
        elif len(segments) == 1 and nxt is not None and nxt.text == "(":
            pass  # a function: startswith(, contains(, filter(, groupby(
        else:
            out.append((spans[i][0], spans[j][1], segments))
        i = j + 1
    return out


def _rewrite(text: str, resolve) -> str:
    """`text` with every property path replaced by `resolve(segments)`."""
    out, last = [], 0
    for start, end, segments in _paths(text):
        out.append(text[last:start])
        out.append(resolve(segments))
        last = end
    out.append(text[last:])
    return "".join(out)


def _encode_options(options: Dict[str, str]) -> str:
    """Query options as URL text. OData's own punctuation is left readable;
    anything a URL would read as structure ('&', '#', '+', '%') is encoded."""
    return "&".join(f"{name}={quote(str(value), safe=_VALUE_SAFE)}" for name, value in options.items())


def _same_endpoint(a: str, b: str) -> bool:
    """Whether two URLs name the same endpoint: scheme, host, effective port
    and decoded path. The query is not compared."""
    def endpoint(url: str):
        try:
            parts = urlsplit(url or "")
            port = parts.port or {"http": 80, "https": 443}.get(parts.scheme.lower())
            return (parts.scheme.lower(), (parts.hostname or "").lower(), port,
                    unquote(parts.path or "/").rstrip("/") or "/")
        except ValueError:
            return None
    left, right = endpoint(a), endpoint(b)
    return left is not None and left == right


def _clean_row(row: dict) -> dict:
    """A row without the protocol's own annotations (odata.id, @odata.etag)."""
    return {k: v for k, v in row.items() if not (k.startswith("odata.") or k.startswith("@odata.") or "@odata." in k)}


class SapBusinessOneClient(DataSourceClient):
    """Query SAP Business One business objects through the Service Layer."""

    def __init__(
        self,
        server_url: str,
        company_db: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        access_token: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        sld_url: Optional[str] = None,
        api_version: str = "v2",
        entities: Optional[str] = None,
        discover_all: bool = False,
        verify_ssl: bool = True,
        page_size: int = _DEFAULT_PAGE_SIZE,
    ):
        self.origin, self.service_root = self._service_root(server_url, api_version)
        self.company_db = (company_db or "").strip()
        self.username = (username or "").strip() or None
        self.password = password or None
        # A member's own token from "Sign in with SAP Business One".
        self.access_token = access_token or None
        # A technical user (a daemon service registered in the Extension
        # Single Sign-On Manager), for connections with no stored password.
        self.client_id = (client_id or "").strip() or None
        self.client_secret = client_secret or None
        self.sld_root = self._sld_root(sld_url)
        self.entities = [e.strip() for e in entities.split(",") if e.strip()] if entities else None
        self.discover_all = _flag(discover_all, False)
        self.verify_ssl = _flag(verify_ssl, True)
        try:
            size = int(page_size)
        except (TypeError, ValueError):
            size = _DEFAULT_PAGE_SIZE
        self.page_size = min(max(size, 1), _MAX_PAGE_SIZE)
        self._query_budget = _DEFAULT_QUERY_BUDGET
        self._schemas_cache: Optional[List[Table]] = None
        # Line tables by lower-cased name -> their catalog metadata, from the
        # indexed catalog (`attach_table_metadata`) or from `$metadata`.
        self._lines: Dict[str, dict] = {}

    # ── addresses ───────────────────────────────────────────────────────────

    @staticmethod
    def _service_root(server_url: str, api_version: str) -> Tuple[str, str]:
        """(origin, service root). A URL that already names /b1s/v1 or /b1s/v2
        keeps that version; a path before /b1s (a reverse proxy) is kept."""
        raw = (server_url or "").strip().rstrip("/")
        if not raw:
            return "", ""
        if "://" not in raw:
            raw = "https://" + raw
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return "", ""
        origin = f"{parts.scheme}://{parts.netloc}"
        path = parts.path.rstrip("/")
        version = (api_version or "v2").strip().lower()
        m = re.search(r"/b1s/(v[12])$", path, re.IGNORECASE)
        if m:
            version = m.group(1).lower()
            path = path[:m.start()]
        elif path.lower().endswith("/b1s"):
            path = path[:-4]
        if version not in ("v1", "v2"):
            version = "v2"
        return origin, f"{origin}{path}/b1s/{version}"

    @staticmethod
    def _sld_root(sld_url: Optional[str]) -> Optional[str]:
        raw = (sld_url or "").strip().rstrip("/")
        if not raw:
            return None
        if "://" not in raw:
            raw = "https://" + raw
        raw = re.sub(r"/sld/sld0100\.svc$", "", raw, flags=re.IGNORECASE)
        return raw + "/sld/sld0100.svc"

    @property
    def uses_token(self) -> bool:
        """Whether requests carry a bearer token instead of a session cookie."""
        return bool(self.access_token or (self.client_id and self.client_secret and not self.password))

    @property
    def _login_url(self) -> str:
        return f"{self.service_root}/Login"

    def is_auth_request(self, method: str, url: str) -> bool:
        """Whether a request is part of signing in (the login, the token grant,
        the SLD lookups) and so reads no business rows. The query wrapper's
        row-restriction check skips such requests."""
        method = (method or "").upper()
        if method == "POST" and any(_same_endpoint(url, f"{self.service_root}/{name}")
                                    for name in ("Login", "Logout")):
            return True
        if self.sld_root and method == "GET" and any(
                _same_endpoint(url, f"{self.sld_root}/{name}")
                for name in ("GetOpenIDConnectProvider", "CurrentUserInfo")):
            return True
        with _SHARED.lock:
            known = _SHARED.oidc.get((self.sld_root, self.verify_ssl))
        if known:
            meta = known[0]
            if method == "POST" and meta.get("token_endpoint") and _same_endpoint(url, meta["token_endpoint"]):
                return True
            if method == "GET" and meta.get("discovery_uri") and _same_endpoint(url, meta["discovery_uri"]):
                return True
        return False

    def apply_query_timeout(self, seconds: int) -> None:
        """Adopt the connection's query timeout as this client's budget, a
        little under it, so a long read ends here with a message the agent can
        act on instead of a bare executor timeout."""
        if isinstance(seconds, (int, float)) and seconds > 0:
            self._query_budget = float(max(5.0, seconds - max(3.0, seconds * 0.1)))

    # ── HTTP ────────────────────────────────────────────────────────────────

    @contextmanager
    def connect(self) -> Generator[requests.Session, None, None]:
        if not self.service_root:
            raise SapBusinessOneError(
                "A Service Layer URL is required, for example https://b1server:50000.")
        if not self.company_db:
            raise SapBusinessOneError("The company database name is required.")
        session = pinned_session()
        # The switch is passed with every request (see `_send`): with
        # `trust_env` on, a CA bundle variable would override `session.verify`.
        session.headers.update({"Accept": "application/json"})
        try:
            yield session
        finally:
            session.close()

    def _send(self, session: requests.Session, method: str, url: str, **kwargs) -> requests.Response:
        try:
            return session.request(method, url, verify=self.verify_ssl, **kwargs)
        except requests.exceptions.SSLError as e:
            raise SapBusinessOneError(
                f"The server's TLS certificate could not be verified ({e.__class__.__name__}). "
                "Add its certificate authority to this deployment's trust store, or turn off "
                "Verify SSL on the connection if the server uses an internal certificate."
            )
        except requests.exceptions.Timeout:
            raise _BudgetExceeded()
        except requests.exceptions.ConnectionError as e:
            raise SapBusinessOneError(f"Could not reach {urlsplit(url).netloc}: {e.__class__.__name__}.")

    @staticmethod
    def _error(resp: requests.Response) -> Tuple[Optional[str], str]:
        """(Service Layer error code, message) from an error response. The
        message is `{"lang": ..., "value": ...}` on OData v3 and a string on v4."""
        try:
            err = (resp.json() or {}).get("error") or {}
            message = err.get("message")
            if isinstance(message, dict):
                message = message.get("value")
            code = err.get("code")
            if message:
                return (str(code) if code is not None else None), str(message).strip()
        except (ValueError, AttributeError):
            pass
        text = " ".join((resp.text or "").split())
        return None, text[:400] or (resp.reason or "no details returned")

    # ── sign-in: Business One user ──────────────────────────────────────────

    def _session_key(self) -> tuple:
        return (self.service_root, self.company_db.lower(), (self.username or "").lower(),
                _digest(self.password), self.verify_ssl)

    def _login(self, session: requests.Session) -> _Session:
        if not self.username or not self.password:
            raise SapBusinessOneError(
                "No sign-in is configured: enter a SAP Business One user name and password, "
                "a technical user, or sign in with SAP Business One.")
        resp = self._send(session, "POST", self._login_url, timeout=_LOGIN_TIMEOUT, json={
            "CompanyDB": self.company_db, "UserName": self.username, "Password": self.password,
        })
        if resp.status_code != 200:
            code, message = self._error(resp)
            raise SapBusinessOneError(
                f"SAP Business One refused the sign-in (HTTP {resp.status_code}): {message}. "
                "Check the user name, the password and the company database name.",
                status=resp.status_code, code=code)
        try:
            body = resp.json() or {}
        except ValueError:
            body = {}
        cookies = {name: value for name, value in resp.cookies.items() if name in ("B1SESSION", "ROUTEID")}
        if "B1SESSION" not in cookies and body.get("SessionId"):
            cookies["B1SESSION"] = str(body["SessionId"])
        if "B1SESSION" not in cookies:
            raise SapBusinessOneError(
                "The Service Layer accepted the sign-in but returned no session. "
                "Check that the URL points at the Service Layer (port 50000 by default).")
        try:
            timeout = float(body.get("SessionTimeout") or 30)
        except (TypeError, ValueError):
            timeout = 30.0
        return _Session(cookies=cookies, timeout_minutes=timeout, last_used=_clock(),
                        version=str(body.get("Version") or ""))

    def _b1_session(self, session: requests.Session, renew: bool = False) -> _Session:
        key = self._session_key()
        with _SHARED.login_lock(key):
            with _SHARED.lock:
                current = _SHARED.sessions.get(key)
            if current is not None and current.fresh() and not renew:
                return current
            created = self._login(session)
            with _SHARED.lock:
                _SHARED.sessions[key] = created
            return created

    def _drop_session(self, stale: Optional[_Session]) -> None:
        key = self._session_key()
        with _SHARED.lock:
            if stale is None or _SHARED.sessions.get(key) is stale:
                _SHARED.sessions.pop(key, None)

    def _logout(self, session: requests.Session, held: _Session) -> None:
        try:
            self._send(session, "POST", f"{self.service_root}/Logout", timeout=15,
                       headers={"Cookie": self._cookie_header(held)})
        except Exception:
            logger.debug("sap_business_one: logout failed", exc_info=True)

    @staticmethod
    def _cookie_header(held: _Session) -> str:
        return "; ".join(f"{name}={value}" for name, value in held.cookies.items())

    # ── sign-in: identity provider ──────────────────────────────────────────

    def _require_sld(self) -> str:
        if not self.sld_root:
            raise SapBusinessOneError(
                "Signing in with an identity provider needs the System Landscape Directory URL "
                "(for example https://b1server:40000) on the connection.")
        return self.sld_root

    def _oidc(self, session: requests.Session) -> dict:
        """The authentication server's OpenID Connect metadata, found through
        the SLD: `GetOpenIDConnectProvider` names the discovery document."""
        sld = self._require_sld()
        key = (sld, self.verify_ssl)
        with _SHARED.lock:
            known = _SHARED.oidc.get(key)
        if known and known[1] > _clock():
            return known[0]
        meta = discover_oidc(sld, verify_ssl=self.verify_ssl, session=session, send=self._send)
        with _SHARED.lock:
            _SHARED.oidc[key] = (meta, _clock() + _METADATA_TTL)
        return meta

    def _technical_token(self, session: requests.Session, renew: bool = False) -> str:
        key = (self.sld_root, self.client_id, _digest(self.client_secret), self.verify_ssl)
        with _SHARED.lock:
            known = _SHARED.tokens.get(key)
        if known and known[1] > _clock() and not renew:
            return known[0]
        token_url = self._oidc(session).get("token_endpoint")
        if not token_url:
            raise SapBusinessOneError("The authentication server's metadata names no token endpoint.")
        resp = self._send(session, "POST", token_url, timeout=_LOGIN_TIMEOUT, data={
            "grant_type": "client_credentials", "scope": "openid",
            "client_id": self.client_id, "client_secret": self.client_secret,
        }, headers={"Accept": "application/json"})
        if resp.status_code != 200:
            _, message = self._error(resp)
            raise SapBusinessOneError(
                f"The authentication server refused the technical user (HTTP {resp.status_code}): "
                f"{message}. Check the client ID and secret from the Extension Single Sign-On Manager.",
                status=resp.status_code)
        body = resp.json() or {}
        token = body.get("access_token")
        if not token:
            raise SapBusinessOneError("The authentication server returned no access token.")
        try:
            lifetime = float(body.get("expires_in") or 300)
        except (TypeError, ValueError):
            lifetime = 300.0
        with _SHARED.lock:
            _SHARED.tokens[key] = (token, _clock() + max(30.0, lifetime - 60.0))
        return token

    def _bearer(self, session: requests.Session, renew: bool = False) -> str:
        if self.access_token:
            return self.access_token
        return self._technical_token(session, renew=renew)

    def _company_id(self, session: requests.Session, token: str) -> str:
        """The SLD's id for the configured company, from the list of companies
        the token's user is bound to."""
        sld = self._require_sld()
        key = (sld, self.company_db.lower(), _digest(token))
        with _SHARED.lock:
            known = _SHARED.company_ids.get(key)
        if known and known[1] > _clock():
            return known[0]
        resp = self._send(session, "GET", f"{sld}/CurrentUserInfo", timeout=_LOGIN_TIMEOUT,
                          params={"IncludeB1UserBinding": "true"},
                          headers={"Accept": "application/json", "Authorization": f"Bearer {token}"})
        if resp.status_code == 401:
            raise _SessionExpired()
        if resp.status_code != 200:
            _, message = self._error(resp)
            raise SapBusinessOneError(
                f"The System Landscape Directory did not list this user's companies "
                f"(HTTP {resp.status_code}): {message}.", status=resp.status_code)
        try:
            info = ((resp.json() or {}).get("d") or {}).get("CurrentUserInfo") or {}
        except ValueError:
            info = {}
        bindings = info.get("B1UserBindings") or {}
        rows = bindings.get("results") if isinstance(bindings, dict) else bindings
        names = []
        for row in rows or []:
            schema = str((row or {}).get("CompanySchemaName") or "")
            names.append(schema)
            if schema.lower() == self.company_db.lower() and row.get("CompanyID") is not None:
                company_id = str(row["CompanyID"])
                with _SHARED.lock:
                    _SHARED.company_ids[key] = (company_id, _clock() + _COMPANY_ID_TTL)
                return company_id
        listed = ", ".join(sorted(n for n in names if n)) or "none"
        raise SapBusinessOneError(
            f"This user is not bound to the company '{self.company_db}' in SAP Business One "
            f"(companies the user can open: {listed}). Ask an administrator to bind the user "
            "to the company, or check the company database name.", status=403)

    # ── requests ────────────────────────────────────────────────────────────

    def _request(self, session: requests.Session, method: str, path_and_query: str, *,
                 timeout: float, accept: str = "application/json", headers: Optional[dict] = None,
                 json_body: Optional[dict] = None, absolute: bool = False) -> requests.Response:
        """One signed-in request. A sign-in the server no longer accepts is
        renewed once and the request sent again; only reads go through here."""
        url = path_and_query if absolute else f"{self.service_root}/{path_and_query.lstrip('/')}"
        for attempt in (0, 1):
            extra = {"Accept": accept, **(headers or {})}
            held: Optional[_Session] = None
            try:
                if self.uses_token:
                    token = self._bearer(session, renew=bool(attempt))
                    extra["Authorization"] = f"Bearer {token}"
                    extra["x-b1-companyid"] = self._company_id(session, token)
                else:
                    held = self._b1_session(session, renew=bool(attempt))
                    extra["Cookie"] = self._cookie_header(held)
                resp = self._send(session, method, url, timeout=timeout, headers=extra, json=json_body)
                if resp.status_code == 401:
                    raise _SessionExpired()
            except _SessionExpired:
                if held is not None:
                    self._drop_session(held)
                if attempt or (self.uses_token and self.access_token):
                    # A member's own token is renewed by the platform before
                    # the client is built; one the server refuses is spent.
                    raise SapBusinessOneError(
                        "SAP Business One no longer accepts this sign-in (HTTP 401). "
                        + ("Sign in with SAP Business One again." if self.access_token
                           else "Check the saved credentials."), status=401)
                continue
            if held is not None:
                held.last_used = _clock()
            return resp
        raise SapBusinessOneError("SAP Business One sign-in failed.", status=401)

    def _raise_for(self, resp: requests.Response, what: str) -> None:
        if resp.status_code < 400:
            return
        code, message = self._error(resp)
        if resp.status_code == 403:
            raise SapBusinessOneError(
                f"SAP Business One denied access to {what} (HTTP 403): {message}. The signed-in "
                "user has no authorization for this object in SAP Business One; this is the "
                "company's own permission setting, not something a different query changes.",
                status=403, code=code)
        if resp.status_code == 404:
            raise SapBusinessOneError(
                f"SAP Business One has no resource '{what}' (HTTP 404): {message}. Entity set names "
                "are case-sensitive; use a table name from the schema exactly as written.",
                status=404, code=code)
        raise SapBusinessOneError(
            f"SAP Business One returned HTTP {resp.status_code} for {what}: {message}",
            status=resp.status_code, code=code)

    # ── metadata and catalog ────────────────────────────────────────────────

    def _model(self, force: bool = False) -> _Model:
        key = (self.service_root, self.company_db.lower())
        with _SHARED.lock:
            known = _SHARED.models.get(key)
        if known and known[1] > _clock() and not force:
            return known[0]
        with self.connect() as session:
            resp = self._request(session, "GET", "$metadata", timeout=_METADATA_TIMEOUT,
                                 accept="application/xml")
            self._raise_for(resp, "$metadata")
            model = parse_metadata(resp.text or "")
        if not model.entity_sets:
            raise SapBusinessOneError(
                "The Service Layer's $metadata lists no entity sets. Check the URL and the API version.")
        with _SHARED.lock:
            _SHARED.models[key] = (model, _clock() + _METADATA_TTL)
        return model

    def _selected(self, model: _Model) -> List[Tuple[str, Optional[str]]]:
        """The (entity set, collection or None) pairs the catalog lists."""
        sets = {name.lower(): name for name in model.entity_sets}

        def lines(entity_set: str, every: bool) -> List[Tuple[str, Optional[str]]]:
            names = model.collections(entity_set)
            wanted = names if every else [c for c in names if c in _DEFAULT_COLLECTIONS]
            return [(entity_set, c) for c in wanted]

        out: List[Tuple[str, Optional[str]]] = []
        if self.entities:
            for entry in self.entities:
                head, _, tail = entry.partition("/")
                name = sets.get(head.strip().lower())
                if not name:
                    continue
                if tail.strip():
                    match = next((c for c in model.collections(name) if c.lower() == tail.strip().lower()), None)
                    if match:
                        out.append((name, match))
                else:
                    out.append((name, None))
                    out.extend(lines(name, every=False))
        elif self.discover_all:
            for name in model.entity_sets:
                out.append((name, None))
                out.extend(lines(name, every=True))
        else:
            curated = [sets[n.lower()] for n in _DEFAULT_ENTITY_SETS if n.lower() in sets]
            # A company's own tables and objects are what it added on purpose.
            custom = [name for name in model.entity_sets if name.startswith("U_") and name not in curated]
            for name in (curated + custom) or list(model.entity_sets):
                out.append((name, None))
                out.extend(lines(name, every=False))
        seen, unique = set(), []
        for pair in out:
            if pair not in seen:
                seen.add(pair)
                unique.append(pair)
        return unique

    def _column(self, model: _Model, prop: _Property) -> TableColumn:
        short = _short(prop.type)
        description = prop.label
        dtype = prop.type
        meta: Dict[str, Any] = {}
        if prop.label:
            meta["title"] = prop.label
        if short in model.enums:
            members = model.enums[short]
            shown = ", ".join(f"{name} ({value})" if value not in (None, "") else name
                              for name, value in members[:12])
            more = f", and {len(members) - 12} more" if len(members) > 12 else ""
            note = f"One of: {shown}{more}. Filter with the name or the value in quotes."
            description = f"{prop.label}. {note}" if prop.label else note
            dtype = f"Enum({short})"
        elif _collection_of(prop.type):
            dtype = f"Collection({_collection_of(prop.type)})"
            note = "A list of nested rows; query it as its own table where one is listed."
            description = f"{prop.label}. {note}" if prop.label else note
        elif short in model.types:
            dtype = f"Complex({short})"
            note = "A nested object; its fields come back as <column>.<field>."
            description = f"{prop.label}. {note}" if prop.label else note
        return TableColumn(name=prop.name, dtype=dtype, description=description, metadata=meta or None)

    def _denied_sets(self, model: _Model, entity_sets: List[str]) -> set:
        """The entity sets the signed-in user has no authorization for.

        `$metadata` describes the whole company whoever asks, so the catalog
        is checked against what this user may open: one single-row read per
        entity set. Only a clear refusal (HTTP 403) hides a table; any other
        answer, an error included, keeps it, since an empty or oddly-shaped
        object is still one the user may query.
        """
        denied: set = set()
        if not entity_sets:
            return denied
        with self.connect() as session:
            for name in discovery_items(entity_sets, "access", label=str):
                keys = model.types[model.entity_sets[name]].keys
                options = {"$top": "1", **({"$select": keys[0]} if keys else {})}
                try:
                    resp = self._request(session, "GET", f"{name}?{_encode_options(options)}",
                                         timeout=_LOGIN_TIMEOUT, headers={"Prefer": "odata.maxpagesize=1"})
                except (SapBusinessOneError, _BudgetExceeded) as e:
                    if isinstance(e, SapBusinessOneError) and e.status == 401:
                        raise  # no sign-in at all: nothing here can be trusted
                    continue
                if resp.status_code == 403:
                    denied.add(name)
        return denied

    def _tables(self, model: _Model) -> List[Table]:
        tables: List[Table] = []
        selected = self._selected(model)
        denied = self._denied_sets(model, [name for name, collection in selected if collection is None])
        selected = [pair for pair in selected if pair[0] not in denied]
        type_sets: Dict[str, List[str]] = {}
        for name, type_name in model.entity_sets.items():
            type_sets.setdefault(type_name, []).append(name)

        for entity_set, collection in discovery_items(
                selected, "tables",
                label=lambda pair: pair[0] if pair[1] is None else f"{pair[0]}/{pair[1]}"):
            etype = model.types.get(model.entity_sets[entity_set])
            if etype is None:
                continue
            if collection is None:
                columns = [self._column(model, p) for p in etype.properties]
                by_name = {c.name: c for c in columns}
                fks: List[ForeignKey] = []
                for target_type, pairs in etype.navigations.values():
                    targets = type_sets.get(target_type) or []
                    if len(targets) != 1 or not pairs:
                        continue  # a type several sets share has no single target
                    target = model.types.get(target_type)
                    for prop, ref in pairs:
                        if prop in by_name and target and ref in target.names():
                            fks.append(ForeignKey(
                                column=by_name[prop], references_name=targets[0],
                                references_column=TableColumn(name=ref, dtype=None)))
                info: Dict[str, Any] = {"entity_type": etype.name}
                if model.set_labels.get(entity_set):
                    info["label"] = model.set_labels[entity_set]
                if model.set_tables.get(entity_set):
                    info["db_table"] = model.set_tables[entity_set]
                tables.append(Table(
                    name=entity_set, description=model.set_labels.get(entity_set),
                    columns=columns, pks=[by_name[k] for k in etype.keys if k in by_name],
                    fks=fks, metadata_json={NAMESPACE: info},
                ))
            else:
                line_type = model.collections(entity_set).get(collection)
                if line_type is None:
                    continue
                columns = [self._column(model, p) for p in line_type.properties]
                names = [c.name for c in columns]
                joinable = bool(etype.keys) and all(k in names for k in etype.keys)
                info = {
                    "lines_of": entity_set, "collection": collection,
                    "parent_keys": list(etype.keys), "line_columns": names, "joinable": joinable,
                }
                tables.append(Table(
                    name=f"{entity_set}/{collection}",
                    description=f"{collection} of {entity_set}: one row per entry.",
                    columns=columns, pks=[], fks=[], metadata_json={NAMESPACE: info},
                ))
        return tables

    @discovery_progress
    def get_schemas(self, force_refresh: bool = False, progress_callback=None) -> List[Table]:
        """One `Table` per selected entity set, and one per line collection."""
        if self._schemas_cache is not None and not force_refresh:
            return self._schemas_cache
        tables = self._tables(self._model(force=force_refresh))
        self._remember_lines([{"name": t.name, "metadata_json": t.metadata_json} for t in tables])
        self._schemas_cache = tables
        return tables

    def get_schema(self, table_name: str) -> Table:
        wanted = (table_name or "").strip().lower()
        for table in self.get_schemas():
            if table.name.lower() == wanted:
                return table
        # Outside the selected catalog: build just this table from the model.
        model = self._model()
        head, _, tail = (table_name or "").strip().partition("/")
        match = next((n for n in model.entity_sets if n.lower() == head.lower()), None)
        if match:
            probe = SapBusinessOneClient.__new__(SapBusinessOneClient)
            probe.__dict__.update(self.__dict__)
            probe.entities = [f"{match}/{tail}" if tail else match]
            probe.discover_all = False
            for table in probe._tables(model):
                if table.name.lower() == wanted:
                    return table
        raise ValueError(f"Unknown SAP Business One table: {table_name}")

    def prompt_schema(self) -> str:
        return ServiceFormatter(self.get_schemas()).table_str

    def attach_table_metadata(self, tables: List[Dict]) -> None:
        """Receive the indexed catalog (`{"name", "metadata_json"}` rows) when
        the client is built, so a line-table query is translated without
        reading `$metadata` again, a document of several megabytes."""
        self._remember_lines(tables)

    def _remember_lines(self, tables: List[Dict]) -> None:
        for row in tables or []:
            meta = ((row or {}).get("metadata_json") or {}).get(NAMESPACE) or {}
            name = (row or {}).get("name")
            if name and meta.get("lines_of") and meta.get("collection"):
                self._lines.setdefault(str(name).lower(), meta)

    def _line_table(self, path: str) -> Optional[dict]:
        """The catalog entry of a line table named by `path`, or None."""
        known = self._lines.get(path.lower())
        if known:
            return known
        head, sep, tail = path.partition("/")
        if not sep or not _NAME_RE.match(head) or not _NAME_RE.match(tail):
            return None
        # No catalog attached (an ad hoc client): ask the model once.
        try:
            model = self._model()
        except Exception:
            return None
        entity_set = next((n for n in model.entity_sets if n.lower() == head.lower()), None)
        if not entity_set:
            return None
        collection = next((c for c in model.collections(entity_set) if c.lower() == tail.lower()), None)
        if not collection:
            return None
        line_type = model.collections(entity_set)[collection]
        keys = model.types[model.entity_sets[entity_set]].keys
        meta = {
            "lines_of": entity_set, "collection": collection, "parent_keys": list(keys),
            "line_columns": line_type.names(),
            "joinable": bool(keys) and all(k in line_type.names() for k in keys),
        }
        self._lines[path.lower()] = meta
        return meta

    # ── test ────────────────────────────────────────────────────────────────

    def test_connection(self) -> dict:
        """Sign in and read the service document. The sign-in is new each
        time: a test answers "do these credentials work now", which a session
        kept from an earlier request would not."""
        if not self.service_root:
            return {"success": False, "message": "Enter the Service Layer URL, for example https://b1server:50000."}
        if not self.company_db:
            return {"success": False, "message": "Enter the company database name."}
        try:
            with self.connect() as session:
                if self.uses_token:
                    token = self._bearer(session, renew=not self.access_token)
                    company_id = self._company_id(session, token)
                    resp = self._send(session, "GET", f"{self.service_root}/", timeout=_LOGIN_TIMEOUT, headers={
                        "Authorization": f"Bearer {token}", "x-b1-companyid": company_id,
                    })
                    if resp.status_code == 401:
                        return {"success": False, "message":
                                "SAP Business One did not accept the token (HTTP 401). Sign in again, "
                                "or check the technical user."}
                    self._raise_for(resp, "the service document")
                    who = "the signed-in user" if self.access_token else "the technical user"
                else:
                    held = self._login(session)
                    try:
                        resp = self._send(session, "GET", f"{self.service_root}/", timeout=_LOGIN_TIMEOUT,
                                          headers={"Cookie": self._cookie_header(held)})
                        self._raise_for(resp, "the service document")
                    finally:
                        self._logout(session, held)
                    who = f"user {self.username}"
                try:
                    count = len((resp.json() or {}).get("value") or [])
                except ValueError:
                    count = 0
                objects = f" {count} business objects are available." if count else ""
                return {"success": True, "message":
                        f"Connected to SAP Business One company {self.company_db} as {who}.{objects}"}
        except _BudgetExceeded:
            return {"success": False, "message": "The Service Layer did not answer in time."}
        except Exception as e:
            return {"success": False, "message": f"Connection failed: {e}"}

    # ── queries ─────────────────────────────────────────────────────────────

    def execute_query(self, query: str, table_name: Optional[str] = None,
                      max_rows: Optional[int] = None) -> pd.DataFrame:
        """Run one read against the Service Layer and return a DataFrame.

        `query` is an entity set with OData query options
        ("Orders?$filter=DocTotal gt 1000&$select=DocEntry,CardCode&$top=50"),
        an aggregation ("Orders?$apply=groupby((CardCode),aggregate(DocTotal
        with sum as Total))"), a line table ("Orders/DocumentLines?$filter=...")
        or a cross-join ("$crossjoin(Orders,BusinessPartners)?$expand=...").
        """
        target = (query or table_name or "").strip()
        if not target:
            raise QueryError("An entity set name (optionally with OData query options) is required.")
        if _SQL_PREFIX_RE.match(target):
            raise QueryError(
                "SAP Business One is queried with OData, not SQL. Pass an entity set with query "
                "options, e.g. \"Orders?$filter=DocTotal gt 1000&$select=DocEntry,CardCode,DocTotal"
                "&$top=50\", or aggregate on the server with "
                "\"Orders?$apply=groupby((CardCode),aggregate(DocTotal with sum as Total))\".")
        target = re.sub(r"^https?://[^/]+", "", target)
        target = re.sub(r"^/?(?:[^?]*/)?b1s/v[12]/", "", target, flags=re.IGNORECASE).lstrip("/")
        path, _, query_string = target.partition("?")
        path = unquote(path).strip().rstrip("/")
        options = parse_query_string(query_string)
        unknown = [name for name in options if name not in _ALLOWED_OPTIONS]
        if unknown:
            raise QueryError(
                f"Unsupported query option {', '.join(unknown)}. Supported: "
                f"{', '.join(sorted(_ALLOWED_OPTIONS))}.")
        started = _clock()
        deadline = started + self._query_budget
        try:
            with self.connect() as session:
                crossjoin = _CROSSJOIN_RE.match(path)
                if crossjoin:
                    return self._query_crossjoin(session, crossjoin.group("members"), options, max_rows, deadline)
                if path.lower().endswith("/$count"):
                    return self._query_count(session, path, options, deadline)
                lines = self._line_table(path)
                if lines:
                    return self._query_lines(session, path, lines, options, max_rows, deadline)
                return self._query_entities(session, path, options, max_rows, deadline)
        except _BudgetExceeded:
            raise QueryError(
                f"SAP Business One did not finish {path} within {int(_clock() - started)}s. "
                "Do not retry it unchanged: narrow it with $filter (for example a date range), "
                "$select only the columns needed, add $top, or aggregate on the server with $apply.")

    def _remaining(self, deadline: float) -> float:
        left = deadline - _clock()
        if left <= 0:
            raise _BudgetExceeded()
        return left

    @staticmethod
    def _limit(options: Dict[str, str], max_rows: Optional[int]) -> Optional[int]:
        limits = []
        if options.get("$top") is not None:
            try:
                limits.append(max(0, int(options["$top"])))
            except ValueError:
                raise QueryError(f"$top must be a whole number, not '{options['$top']}'.")
        if max_rows:
            limits.append(int(max_rows))
        return min(limits) if limits else None

    def _next_url(self, link: str) -> Optional[str]:
        """A next-page link as an absolute URL on this server, or None for a
        link that leads anywhere else."""
        link = (link or "").strip()
        if not link:
            return None
        if link.startswith("http://") or link.startswith("https://"):
            return link if link.startswith(self.origin + "/") else None
        if link.startswith("/"):
            return self.origin + link
        return f"{self.service_root}/{link}"

    def _read_pages(self, session: requests.Session, path: str, options: Dict[str, str],
                    limit: Optional[int], deadline: float) -> Tuple[List[dict], Optional[str], bool]:
        """Rows of a collection read page by page: (rows, total count the
        server reported if asked, whether more rows were left unread)."""
        cap = limit if limit is not None else _DEFAULT_ROW_CAP
        page = max(1, min(self.page_size, cap)) if cap else self.page_size
        headers = {"Prefer": f"odata.maxpagesize={page}"}
        url = f"{self.service_root}/{quote(path, safe=_PATH_SAFE)}"
        if options:
            url += "?" + _encode_options(options)
        rows: List[dict] = []
        total: Optional[str] = None
        while True:
            resp = self._request(session, "GET", url, timeout=self._remaining(deadline),
                                 headers=headers, absolute=True)
            self._raise_for(resp, path)
            try:
                payload = resp.json()
            except ValueError:
                raise SapBusinessOneError(f"SAP Business One returned a response for {path} that is not JSON.")
            if not isinstance(payload, dict):
                raise SapBusinessOneError(f"SAP Business One returned an unexpected response for {path}.")
            if total is None:
                count = payload.get("odata.count", payload.get("@odata.count"))
                total = str(count) if count is not None else None
            value = payload.get("value")
            if value is None:
                # A single entity (Orders(12)) comes back as the entity itself.
                return [_clean_row(payload)], total, False
            rows.extend(_clean_row(r) for r in value if isinstance(r, dict))
            link = self._next_url(payload.get("odata.nextLink") or payload.get("@odata.nextLink") or "")
            if cap and len(rows) >= cap:
                return rows[:cap], total, bool(link) or len(rows) > cap
            if not link or not value:
                return rows, total, False
            url = link

    def _query_entities(self, session, path: str, options: Dict[str, str],
                        max_rows: Optional[int], deadline: float) -> pd.DataFrame:
        limit = self._limit(options, max_rows)
        sent = dict(options)
        if max_rows and "$top" not in sent and "$apply" not in sent:
            sent["$top"] = str(int(max_rows))
        rows, total, more = self._read_pages(session, path, sent, limit, deadline)
        selected = [c.strip() for c in split_top_level(options.get("$select") or "", ",")]
        df, notes = self._frame(rows, selected)
        if total is not None:
            notes.append(f"{total} rows match in total.")
        if more and limit is None:
            notes.append(
                f"Stopped at {len(rows)} rows and more exist: these are not all the rows. Narrow the "
                "query with $filter, or aggregate on the server with $apply, before computing totals.")
        elif len(rows) >= _LARGE_READ and "$apply" not in options:
            notes.append(
                f"Read {len(rows)} rows of {path}. If they are being totalled, counted or joined, "
                "$apply (and $crossjoin for a join) returns that answer in one request instead.")
        if notes:
            df.attrs["bow_notice"] = " ".join(notes)
        return df

    def _query_count(self, session, path: str, options: Dict[str, str], deadline: float) -> pd.DataFrame:
        url = f"{self.service_root}/{quote(path, safe=_PATH_SAFE)}"
        if options:
            url += "?" + _encode_options(options)
        resp = self._request(session, "GET", url, timeout=self._remaining(deadline),
                             accept="text/plain, application/json", absolute=True)
        self._raise_for(resp, path)
        text = (resp.text or "").strip().strip('"')
        try:
            return pd.DataFrame({"count": [int(text)]})
        except ValueError:
            raise SapBusinessOneError(f"SAP Business One returned '{text[:60]}' for {path}, not a count.")

    @staticmethod
    def _frame(rows: List[dict], selected: Optional[List[str]] = None) -> Tuple[pd.DataFrame, List[str]]:
        """Rows as a flat frame. A nested object becomes `<column>.<field>`
        columns. A nested list is shown as its length, so a read stays one row
        per object, unless `$select` named exactly one list: then the result
        is one row per entry of it, which is what asking for it means."""
        notes: List[str] = []
        if not rows:
            return pd.DataFrame(), notes
        lists = sorted({k for r in rows for k, v in r.items() if isinstance(v, list)})
        asked = [name for name in (selected or []) if name in lists]
        explode = asked[0] if len(asked) == 1 and len(lists) == 1 else None
        flat: List[dict] = []
        for row in rows:
            base: Dict[str, Any] = {}
            for key, value in row.items():
                if isinstance(value, dict):
                    for inner, inner_value in _clean_row(value).items():
                        base[f"{key}.{inner}"] = (inner_value if not isinstance(inner_value, (dict, list))
                                                  else json.dumps(inner_value, default=str))
                elif isinstance(value, list):
                    if key != explode:
                        base[key] = len(value)
                else:
                    base[key] = value
            if explode:
                for entry in (e for e in (row.get(explode) or []) if isinstance(e, dict)):
                    line = dict(base)
                    for inner, inner_value in _clean_row(entry).items():
                        name = inner if inner not in base else f"{explode}.{inner}"
                        line[name] = (inner_value if not isinstance(inner_value, (dict, list))
                                      else json.dumps(inner_value, default=str))
                    flat.append(line)
            else:
                flat.append(base)
        if explode:
            notes.append(f"Already flattened: one row per {explode} entry, no nested column.")
        elif lists:
            notes.append(f"{', '.join(lists)} {'is a nested list' if len(lists) == 1 else 'are nested lists'}, "
                         "shown as the number of entries; query the line table for the rows.")
        return pd.DataFrame(flat), notes

    # ── cross-joins ─────────────────────────────────────────────────────────

    def _post_query(self, session, members: List[str], options: Dict[str, str],
                    limit: Optional[int], deadline: float) -> Tuple[List[dict], bool]:
        """A cross-join that names a collection, through the row-level query
        service: the path and the options travel in the body of a POST that
        only reads. Its answer is JSON text served as text/plain."""
        cap = limit if limit is not None else _DEFAULT_ROW_CAP
        page = max(1, min(self.page_size, cap)) if cap else self.page_size
        sent = dict(options)
        rows: List[dict] = []
        while True:
            body = {"QueryPath": f"$crossjoin({','.join(members)})",
                    "QueryOption": "&".join(f"{k}={v}" for k, v in sent.items())}
            resp = self._request(session, "POST", _QUERY_SERVICE, timeout=self._remaining(deadline),
                                 accept="application/json, text/plain",
                                 headers={"Prefer": f"odata.maxpagesize={page}"}, json_body=body)
            self._raise_for(resp, f"$crossjoin({','.join(members)})")
            try:
                payload = json.loads(resp.text or "")
            except ValueError:
                raise SapBusinessOneError("The query service returned a response that is not JSON.")
            if isinstance(payload, str):
                payload = json.loads(payload)
            value = (payload or {}).get("value") or []
            rows.extend(r for r in value if isinstance(r, dict))
            link = payload.get("odata.nextLink") or payload.get("@odata.nextLink") or ""
            skip = _SKIP_RE.search(link)
            if cap and len(rows) >= cap:
                return rows[:cap], bool(skip) or len(rows) > cap
            if not skip or not value:
                return rows, False
            sent["$skip"] = skip.group(1)

    @staticmethod
    def _members(text: str) -> List[str]:
        members = [m.strip() for m in split_top_level(text, ",")]
        if len(members) < 2 or any(not re.fullmatch(r"[A-Za-z_]\w*(/[A-Za-z_]\w*)?", m) for m in members):
            raise QueryError(
                "$crossjoin takes two or more entity sets, e.g. $crossjoin(Orders,BusinessPartners) "
                "or, for document lines, $crossjoin(Orders,Orders/DocumentLines).")
        return members

    @staticmethod
    def _wrap_aggregates(apply: str, members: List[str]) -> str:
        """A cross-join's `$apply` with each aggregate in the documented form.
        The Service Layer documents `Orders(DocTotal with sum as Total)`; the
        path form `Orders/DocTotal with sum as Total` reads the same and is
        rewritten to it, so either spelling reaches the server as the first."""
        by_length = sorted(members, key=len, reverse=True)

        def item(text: str) -> str:
            m = re.fullmatch(r"\s*([\w/]+)/(\w+)\s+with\s+(\w+)\s+as\s+(\w+)\s*", text, re.IGNORECASE)
            if m and m.group(1) in by_length:
                return f"{m.group(1)}({m.group(2)} with {m.group(3)} as {m.group(4)})"
            return text.strip()

        def step(text: str) -> str:
            m = re.fullmatch(r"\s*(\w+)\((.*)\)\s*", text, re.DOTALL)
            if not m:
                return text
            name, inner = m.group(1), m.group(2)
            if name.lower() == "aggregate":
                return "aggregate(" + ",".join(item(i) for i in split_top_level(inner, ",")) + ")"
            if name.lower() == "groupby":
                parts = split_top_level(inner, ",")
                return "groupby(" + ",".join([parts[0]] + [step(p) for p in parts[1:]]) + ")" if parts else text
            return text

        return "/".join(step(part) for part in split_top_level(apply, "/"))

    def _query_crossjoin(self, session, members_text: str, options: Dict[str, str],
                         max_rows: Optional[int], deadline: float) -> pd.DataFrame:
        members = self._members(members_text)
        if "$expand" not in options and "$apply" not in options:
            raise QueryError(
                "A $crossjoin needs $expand (the columns of each entity set) or $apply (an "
                "aggregation), and a join condition, e.g. $crossjoin(Orders,BusinessPartners)?"
                "$expand=Orders($select=DocEntry,DocTotal),BusinessPartners($select=CardName)"
                "&$filter=Orders/CardCode eq BusinessPartners/CardCode.")
        limit = self._limit(options, max_rows)
        if "$apply" in options:
            options = {**options, "$apply": self._wrap_aggregates(options["$apply"], members)}
        if any("/" in m for m in members):
            rows, more = self._post_query(session, members, options, limit, deadline)
        else:
            path = f"$crossjoin({','.join(members)})"
            rows, _, more = self._read_pages(session, path, options, limit, deadline)
        records = []
        for row in rows:
            record: Dict[str, Any] = {}
            for member, values in row.items():
                if isinstance(values, dict):
                    prefix = member.rsplit("/", 1)[-1]
                    for name, value in _clean_row(values).items():
                        record[f"{prefix}.{name}"] = value
                elif not (member.startswith("odata.") or member.startswith("@odata.")):
                    record[member] = values
            records.append(record)
        df = pd.DataFrame(records)
        notes = [f"Cross-join columns are named <entity set>.<column>: {', '.join(map(str, list(df.columns)[:20]))}."
                 ] if len(df.columns) else []
        if more and limit is None:
            notes.append(f"Stopped at {len(df)} rows and more exist: these are not all the rows.")
        if notes:
            df.attrs["bow_notice"] = " ".join(notes)
        return df

    # ── line tables ─────────────────────────────────────────────────────────

    def _resolver(self, meta: dict):
        """Maps a name written in a line-table query to its place in the
        cross-join: a line column, or a column of the object the lines belong
        to. A bare name is a line column when the line has one by that name."""
        parent, collection = meta["lines_of"], meta["collection"]
        line_path = f"{parent}/{collection}"
        line_columns = {c.lower(): c for c in meta.get("line_columns") or []}

        def resolve(segments: List[str]) -> Tuple[str, str]:
            """('line' | 'parent', column name)."""
            lowered = [s.lower() for s in segments]
            if len(segments) == 1:
                if lowered[0] in line_columns:
                    return "line", line_columns[lowered[0]]
                return "parent", segments[0]
            if len(segments) == 2 and lowered[0] == parent.lower():
                return "parent", segments[1]
            if len(segments) == 2 and lowered[0] == collection.lower():
                return "line", segments[1]
            if len(segments) == 3 and lowered[0] == parent.lower() and lowered[1] == collection.lower():
                return "line", segments[2]
            raise QueryError(
                f"'{'/'.join(segments)}' is not a column of {line_path}. Write a line column by its "
                f"name, and a column of the {parent} it belongs to as {parent}/<column>.")

        def qualified(segments: List[str]) -> str:
            side, name = resolve(segments)
            return f"{line_path}/{name}" if side == "line" else f"{parent}/{name}"

        return resolve, qualified

    def _query_lines(self, session, path: str, meta: dict, options: Dict[str, str],
                     max_rows: Optional[int], deadline: float) -> pd.DataFrame:
        if "$expand" in options:
            raise QueryError(f"{path} is already one row per line; remove $expand.")
        use_service = bool(meta.get("joinable")) and not _SHARED.no_query_service.get(self.service_root)
        if use_service:
            try:
                return self._lines_by_crossjoin(session, meta, options, max_rows, deadline)
            except SapBusinessOneError as e:
                if not self._service_missing(e):
                    raise
                logger.info("sap_business_one: no row-level query service at %s (%s); reading lines "
                            "through their parent", self.service_root, e)
                _SHARED.no_query_service[self.service_root] = True
        return self._lines_by_parent(session, meta, options, max_rows, deadline)

    @staticmethod
    def _service_missing(error: SapBusinessOneError) -> bool:
        """Whether a refusal says the server has no row-level query service
        (it exists on SAP HANA installations), not that the query is wrong."""
        if error.status in (404, 405, 501):
            return True
        text = str(error).lower()
        return error.status == 400 and any(marker in text for marker in (
            "queryservice", "unrecognized resource path", "not supported", "not implemented"))

    def _lines_by_crossjoin(self, session, meta: dict, options: Dict[str, str],
                            max_rows: Optional[int], deadline: float) -> pd.DataFrame:
        parent, collection = meta["lines_of"], meta["collection"]
        line_path = f"{parent}/{collection}"
        keys = list(meta.get("parent_keys") or [])
        resolve, qualified = self._resolver(meta)
        join = " and ".join(f"{parent}/{k} eq {line_path}/{k}" for k in keys)
        sent: Dict[str, str] = {}

        if "$apply" in options:
            sent["$apply"] = self._lines_apply(options["$apply"], meta, join, options.get("$filter"))
        else:
            parent_cols: List[str] = list(keys)
            line_cols: List[str] = []
            if options.get("$select") and options["$select"].strip() != "*":
                for item in split_top_level(options["$select"], ","):
                    side, name = resolve([s for s in item.strip().split("/") if s])
                    target = line_cols if side == "line" else parent_cols
                    if name not in target:
                        target.append(name)
            else:
                line_cols = list(meta.get("line_columns") or [])
            if not line_cols:
                line_cols = [k for k in keys]
            sent["$expand"] = (f"{parent}($select={','.join(parent_cols)}),"
                               f"{line_path}($select={','.join(line_cols)})")
            user = _rewrite(options["$filter"], qualified) if options.get("$filter") else ""
            sent["$filter"] = f"{join} and ({user})" if user else join
            if options.get("$orderby"):
                sent["$orderby"] = _rewrite(options["$orderby"], qualified)
            for name in ("$top", "$skip"):
                if options.get(name) is not None:
                    sent[name] = options[name]
            if max_rows and "$top" not in sent:
                sent["$top"] = str(int(max_rows))

        limit = self._limit(options, max_rows)
        rows, more = self._post_query(session, [parent, line_path], sent, limit, deadline)
        records = []
        for row in rows:
            line = _clean_row(row.get(line_path) or {}) if isinstance(row.get(line_path), dict) else {}
            head = _clean_row(row.get(parent) or {}) if isinstance(row.get(parent), dict) else {}
            record = dict(line)
            for name, value in head.items():
                if name in line:
                    if name in keys:
                        continue  # the join key: the same value on both sides
                    record[f"{parent}_{name}"] = value
                else:
                    record[name] = value
            records.append(record)
        df = pd.DataFrame(records)
        notes = []
        if more and limit is None:
            notes.append(
                f"Stopped at {len(df)} rows and more exist: these are not all the rows. Narrow the "
                "query with $filter, or aggregate on the server with $apply, before computing totals.")
        df.attrs["bow_sent_request"] = (
            f"POST {_QUERY_SERVICE} $crossjoin({parent},{line_path})?"
            + "&".join(f"{k}={v}" for k, v in sent.items()))[:1000]
        if notes:
            df.attrs["bow_notice"] = " ".join(notes)
        return df

    def _lines_apply(self, apply: str, meta: dict, join: str, user_filter: Optional[str]) -> str:
        """A line table's `$apply` in cross-join form: every name qualified,
        each aggregate wrapped in the entity it reads, the join condition (and
        any `$filter`) applied first."""
        parent, collection = meta["lines_of"], meta["collection"]
        line_path = f"{parent}/{collection}"
        resolve, qualified = self._resolver(meta)
        conditions = [join]
        if user_filter:
            conditions.append(f"({_rewrite(user_filter, qualified)})")
        steps: List[str] = []
        for step in split_top_level(apply, "/"):
            m = re.fullmatch(r"(\w+)\((.*)\)", step.strip(), re.DOTALL)
            if not m:
                raise QueryError(f"Cannot read the $apply step '{step.strip()}'.")
            name, inner = m.group(1).lower(), m.group(2)
            if name == "filter":
                conditions.append(f"({_rewrite(inner, qualified)})")
            elif name == "groupby":
                parts = split_top_level(inner, ",")
                if not parts or not (parts[0].startswith("(") and parts[0].endswith(")")):
                    raise QueryError("groupby takes its columns in parentheses: groupby((ItemCode), ...).")
                group = ",".join(qualified([s for s in c.strip().split("/") if s])
                                 for c in split_top_level(parts[0][1:-1], ","))
                rest = [self._lines_aggregate(p, meta) for p in parts[1:]]
                steps.append("groupby((" + group + ")" + "".join("," + r for r in rest) + ")")
            elif name == "aggregate":
                steps.append(self._lines_aggregate(step.strip(), meta))
            else:
                raise QueryError(f"$apply supports filter, groupby and aggregate, not '{name}'.")
        if not steps:
            raise QueryError("$apply needs a groupby or an aggregate step.")
        return "filter(" + " and ".join(conditions) + ")/" + "/".join(steps)

    def _lines_aggregate(self, text: str, meta: dict) -> str:
        m = re.fullmatch(r"aggregate\((.*)\)", text.strip(), re.DOTALL | re.IGNORECASE)
        if not m:
            raise QueryError(f"Cannot read '{text.strip()}': expected aggregate(<column> with <method> as <name>).")
        parent, collection = meta["lines_of"], meta["collection"]
        line_path = f"{parent}/{collection}"
        resolve, _ = self._resolver(meta)
        out = []
        for item in split_top_level(m.group(1), ","):
            count = re.fullmatch(r"(?:(.+)/)?\$count\s+as\s+(\w+)", item.strip(), re.IGNORECASE)
            if count:
                owner = (count.group(1) or "").strip().lower()
                entity = parent if owner == parent.lower() else line_path
                out.append(f"{entity}/$count as {count.group(2)}")
                continue
            plain = re.fullmatch(r"(.+?)\s+with\s+(\w+)\s+as\s+(\w+)", item.strip(), re.IGNORECASE | re.DOTALL)
            if not plain:
                raise QueryError(
                    f"Cannot read the aggregate '{item.strip()}': write <column> with "
                    "sum|average|min|max|countdistinct as <name>, or $count as <name>.")
            side, name = resolve([s for s in plain.group(1).strip().split("/") if s])
            entity = line_path if side == "line" else parent
            out.append(f"{entity}({name} with {plain.group(2)} as {plain.group(3)})")
        return "aggregate(" + ",".join(out) + ")"

    def _lines_by_parent(self, session, meta: dict, options: Dict[str, str],
                         max_rows: Optional[int], deadline: float) -> pd.DataFrame:
        """Lines read inside their parent object and flattened: the route for
        a server with no row-level query service. Only conditions on the
        parent can be applied by the server this way."""
        parent, collection = meta["lines_of"], meta["collection"]
        path = f"{parent}/{collection}"
        resolve, _ = self._resolver(meta)
        if "$apply" in options:
            raise QueryError(
                f"This SAP Business One server cannot aggregate {path} on the server. Read the lines "
                f"with a $filter on {parent} columns (for example a date range) and aggregate in pandas.")
        keys = list(meta.get("parent_keys") or [])
        parent_cols, line_cols = list(keys), []
        if options.get("$select") and options["$select"].strip() != "*":
            for item in split_top_level(options["$select"], ","):
                side, name = resolve([s for s in item.strip().split("/") if s])
                target = line_cols if side == "line" else parent_cols
                if name not in target:
                    target.append(name)
        sent: Dict[str, str] = {"$select": ",".join(parent_cols + [collection])}
        if options.get("$filter"):
            clauses = []
            for clause in split_and(tokenize(options["$filter"])):
                text = "".join(t.text for t in clause)
                sides = {resolve(segments)[0] for _, _, segments in _paths(text)}
                if "line" in sides:
                    raise QueryError(
                        f"This SAP Business One server cannot filter {path} on line columns "
                        f"('{text.strip()}'). Filter on {parent} columns only, written as "
                        f"{parent}/<column>, and apply the line condition in pandas.")
                clauses.append(_rewrite(text, lambda segments: resolve(segments)[1]))
            sent["$filter"] = " and ".join(f"({c.strip()})" for c in clauses)
        try:
            top = int(options["$top"]) if options.get("$top") is not None else None
            skip = int(options.get("$skip") or 0)
        except ValueError:
            raise QueryError("$top and $skip must be whole numbers.")
        wanted = None if top is None and not max_rows else skip + min(
            v for v in (top, max_rows) if v is not None and v)
        records: List[dict] = []
        more = False
        page = max(1, min(self.page_size, 200))
        url = f"{self.service_root}/{parent}?" + _encode_options(sent)
        ordered = bool(options.get("$orderby"))
        while True:
            resp = self._request(session, "GET", url, timeout=self._remaining(deadline),
                                 headers={"Prefer": f"odata.maxpagesize={page}"}, absolute=True)
            self._raise_for(resp, parent)
            payload = resp.json()
            value = payload.get("value") or []
            for row in value:
                head = {k: v for k, v in _clean_row(row).items() if k != collection}
                for entry in row.get(collection) or []:
                    line = _clean_row(entry)
                    record = dict(line)
                    for name, cell in head.items():
                        if name in line:
                            if name not in keys:
                                record[f"{parent}_{name}"] = cell
                        else:
                            record[name] = cell
                    records.append(record)
            link = self._next_url(payload.get("odata.nextLink") or payload.get("@odata.nextLink") or "")
            if len(records) >= _DEFAULT_ROW_CAP:
                more = bool(link)
                break
            if not link or not value:
                break
            if wanted is not None and not ordered and len(records) >= wanted:
                break
            url = link
        df = pd.DataFrame(records)
        if ordered and len(df):
            by, ascending = [], []
            for item in split_top_level(options["$orderby"], ","):
                words = item.split()
                side, name = resolve([s for s in words[0].split("/") if s])
                column = name if name in df.columns else f"{parent}_{name}"
                if column in df.columns:
                    by.append(column)
                    ascending.append(not (len(words) > 1 and words[1].lower() == "desc"))
            if by:
                df = df.sort_values(by=by, ascending=ascending, kind="stable")
        if skip:
            df = df.iloc[skip:]
        if top is not None:
            df = df.head(top)
        if max_rows:
            df = df.head(int(max_rows))
        if line_cols:
            keep = [c for c in df.columns if c in line_cols or c in parent_cols
                    or (c.startswith(f"{parent}_") and c[len(parent) + 1:] in parent_cols)]
            df = df[keep]
        df = df.reset_index(drop=True)
        notes = [f"Read through {parent} and flattened: one row per {collection} entry."]
        if more:
            notes.append(f"Stopped at {len(records)} lines and more exist: these are not all the rows.")
        df.attrs["bow_notice"] = " ".join(notes)
        df.attrs["bow_sent_request"] = f"GET {parent}?{'&'.join(f'{k}={v}' for k, v in sent.items())}"[:1000]
        return df

    # ── guidance for the code writer ────────────────────────────────────────

    @property
    def description(self) -> str:
        # `description` is the only channel that carries per-connector query
        # guidance into the code-generation prompt.
        return (f"SAP Business One (Service Layer, OData) - company '{self.company_db}' at "
                f"{self.service_root}\n\n" + self.system_prompt())

    def system_prompt(self) -> str:
        return _QUERY_GUIDE


def discover_oidc(sld_root: str, *, verify_ssl: bool = True, session: Optional[requests.Session] = None,
                  send=None) -> dict:
    """The OpenID Connect metadata of a Business One landscape.

    The SLD's `GetOpenIDConnectProvider` names the authentication server's
    discovery document, which lists the authorization and token endpoints.
    `sld_root` ends in /sld/sld0100.svc.
    """
    own = session is None
    session = session or pinned_session()

    def get(url: str) -> requests.Response:
        if send is not None:
            return send(session, "GET", url, timeout=_LOGIN_TIMEOUT, headers={"Accept": "application/json"})
        return session.get(url, timeout=_LOGIN_TIMEOUT, verify=verify_ssl, headers={"Accept": "application/json"})

    try:
        resp = get(f"{sld_root}/GetOpenIDConnectProvider")
        if resp.status_code != 200:
            raise SapBusinessOneError(
                f"The System Landscape Directory did not name an identity provider "
                f"(HTTP {resp.status_code}). Check the SLD URL, and that an identity provider is "
                "activated for this landscape.", status=resp.status_code)
        try:
            provider = ((resp.json() or {}).get("d") or {}).get("GetOpenIDConnectProvider") or {}
        except ValueError:
            provider = {}
        discovery_uri = provider.get("DiscoveryUri")
        if not discovery_uri or not str(discovery_uri).startswith(("http://", "https://")):
            raise SapBusinessOneError("The System Landscape Directory returned no discovery address.")
        resp = get(discovery_uri)
        if resp.status_code != 200:
            raise SapBusinessOneError(
                f"The authentication server's discovery document could not be read "
                f"(HTTP {resp.status_code}).", status=resp.status_code)
        try:
            document = resp.json() or {}
        except ValueError:
            document = {}
        if not document.get("authorization_endpoint") or not document.get("token_endpoint"):
            raise SapBusinessOneError("The authentication server's discovery document names no endpoints.")
        return {
            "discovery_uri": discovery_uri,
            "issuer": document.get("issuer"),
            "authorization_endpoint": document["authorization_endpoint"],
            "token_endpoint": document["token_endpoint"],
        }
    finally:
        if own:
            session.close()


def oidc_endpoints(sld_url: Optional[str], verify_ssl: bool = True, discover: bool = False) -> Optional[dict]:
    """The landscape's OpenID Connect endpoints, from this process's cache.
    With `discover`, a cold cache is filled by asking the SLD (two requests);
    without it, None means "not known yet" and nothing is sent."""
    sld_root = SapBusinessOneClient._sld_root(sld_url)
    if not sld_root:
        return None
    key = (sld_root, _flag(verify_ssl, True))
    with _SHARED.lock:
        known = _SHARED.oidc.get(key)
    if known and known[1] > _clock():
        return known[0]
    if not discover:
        return None
    meta = discover_oidc(sld_root, verify_ssl=key[1])
    with _SHARED.lock:
        _SHARED.oidc[key] = (meta, _clock() + _METADATA_TTL)
    return meta


_QUERY_GUIDE = """
## SAP Business One Query Guide

Each schema table is a Business One **entity set** (Orders, Invoices,
BusinessPartners, Items) read through the Service Layer's OData API. Every
query runs as the signed-in Business One user: an object that user has no
authorization for answers "denied access", which no rewrite of the query fixes.

**This is NOT a SQL data source.** `execute_query(query)` takes one string: an
entity set plus OData query options. It takes no bind parameters.

```
Orders?$select=DocEntry,DocNum,CardCode,DocDate,DocTotal&$filter=DocDate ge '2026-01-01'&$orderby=DocDate desc&$top=50
BusinessPartners?$filter=CardType eq 'cCustomer' and startswith(CardName,'A')&$select=CardCode,CardName
Items('A00001')?$select=ItemCode,ItemName
Orders/$count?$filter=DocumentStatus eq 'bost_Open'
```

### Let the server do the work: pick the query by the question

Rows cross the network in pages, so ask Business One for the answer, not for
the table. **Never read rows in order to add them up, count them or join them
in pandas when one of these fits:**

| The question | The query |
|---|---|
| A total, count or average of one object | `Orders?$apply=aggregate(DocTotal with sum as Total,$count as N)` |
| ... grouped by its own column | `Orders?$apply=groupby((CardCode),aggregate(DocTotal with sum as Total))` |
| ... grouped by a column of **another** object (customer country, item group) | `$crossjoin` with `$apply` (see "Joins") |
| ... over lines (quantity or revenue by item) | the line table with `$apply` (see "Lines") |
| A list of rows | `$select` the columns, `$filter`, `$orderby`, `$top` |

```
Orders?$apply=aggregate(DocTotal with sum as Total)
Orders?$apply=groupby((CardCode),aggregate(DocTotal with sum as Total,$count as Orders))
Orders?$apply=filter(DocDate ge '2026-01-01' and Cancelled eq 'tNO')/groupby((CardCode,DocumentStatus),aggregate(DocTotal with sum as Total))
```

- Methods: `sum`, `average`, `min`, `max`, `countdistinct`, and `$count`.
  Every aggregate needs `as <name>`.
- Conditions go in a leading `filter(...)` step. `$apply` results cannot be
  sorted or cut with `$top` on the server: they are small, so sort and take the
  top rows in pandas.
- **Always `$select`** when you do list rows: a marketing document has
  several hundred columns.
- With no `$top`, a query reads up to 50,000 rows and says so when it stopped
  short. A total computed from a stopped read is wrong. Writing `$top=50000` to
  fetch everything is the same mistake: aggregate with `$apply` instead.
- If the server answers that it does not support aggregation or cross-joins
  (older and non-HANA installations), then, and only then, read the rows with a
  tight `$select` and `$filter` and aggregate in pandas.

### Filters

- Operators: `eq ne gt ge lt le and or not`, with parentheses.
- Functions: `startswith(Col,'x')`, `endswith(Col,'x')`, `contains(Col,'x')`.
  No arithmetic and no other functions in `$filter`.
- Text in single quotes; a quote inside a value is doubled (`'O''Brien'`).
- Dates as quoted text: `DocDate ge '2026-01-01'`. The time part is ignored.
- **Enum columns** (dtype `Enum(...)`) take the member name or its value in
  quotes: `CardType eq 'cCustomer'` or `CardType eq 'C'`; the column's
  description lists the members. Yes/no columns use `'tYES'` / `'tNO'`.
- Names are case-sensitive: `DocTotal`, not `doctotal`.

### Lines (order lines, invoice lines, journal lines)

A table named `<EntitySet>/<Collection>`, such as `Orders/DocumentLines`, is
one row per line. Query it by that name like any table:

```
Orders/DocumentLines?$select=ItemCode,Quantity,LineTotal,Orders/DocDate,Orders/CardCode&$filter=Orders/DocDate ge '2026-01-01' and Quantity gt 10&$top=100
Orders/DocumentLines?$apply=groupby((ItemCode),aggregate(Quantity with sum as Qty,LineTotal with sum as Revenue))&$filter=Orders/DocDate ge '2026-01-01'
```

- A bare name is a line column. A column of the document the line belongs to
  is written `<EntitySet>/<Column>` (`Orders/DocDate`, `Orders/CardCode`), in
  `$select`, `$filter`, `$orderby` and `$apply` alike.
- The document's key (`DocEntry`) is always returned. A document column that
  shares its name with a line column comes back as `<EntitySet>_<Column>`.
- For a count or total of whole documents, query the document table itself
  (`Orders`), not its lines.

### Joins across entity sets

One query reads one entity set. To combine two **on the server**, use
`$crossjoin`: every column is qualified with its entity set, and the join
condition is always stated.

Grouped totals by a column of another object, in one request:

```
$crossjoin(Orders,BusinessPartners)?$apply=filter(Orders/CardCode eq BusinessPartners/CardCode and Orders/Cancelled eq 'tNO')/groupby((BusinessPartners/Country),aggregate(Orders(DocTotal with sum as Total),Orders/$count as OrderCount))
```

Joined rows:

```
$crossjoin(Orders,BusinessPartners)?$expand=Orders($select=DocEntry,DocTotal),BusinessPartners($select=CardName,GroupCode)&$filter=Orders/CardCode eq BusinessPartners/CardCode and Orders/DocTotal gt 1000&$top=100
```

- In `$apply`, an aggregate is wrapped in the entity set it reads:
  `Orders(DocTotal with sum as Total)`; a count is `Orders/$count as N`.
- Result columns are named `<EntitySet>.<Column>` (`Orders.Total`,
  `BusinessPartners.Country`).
- A `$crossjoin` always needs the join condition, and `$expand` or `$apply`.
- Three entity sets work the same way: list them all and state each join.
- Merging two reads in pandas is for small lookups only (a few hundred rows
  on each side), never for a table of documents.

### When a query is refused

The message says why. "Denied access" is a Business One permission: tell the
user, do not retry. An unknown property means a column name is wrong or
belongs to the other side of a line table: check the schema and qualify it.
If a line table reports that this server cannot filter or aggregate lines,
filter on the document's columns only and finish in pandas.
"""
