"""Workday connector: WQL (Workday Query Language) and RaaS custom reports.

Two read surfaces, one connection:

* **WQL** — ``{host}/api/wql/v1/{tenant}``. Workday's SQL-like query language
  over *data sources* (``allWorkers``, …). Each data source becomes a table,
  its fields the columns. Needs an OAuth bearer token whose API client has the
  *System* functional area; Basic auth never reaches it.
* **RaaS** (Reports-as-a-Service) — ``{host}/ccx/service/customreport2/{tenant}/{owner}/{report}``.
  Advanced custom reports the customer enabled as web services and shared with
  the integration user. Each configured report becomes a table
  (``report/<Report_Name>``) whose columns come from the report's XSD
  (``?xsds``). Basic (Integration System User) or bearer.

Authentication (token endpoint ``{host}/ccx/oauth2/{tenant}/token``, client
authenticated with HTTP Basic ``client_id:client_secret``):

* ``refresh_token`` grant — an *API Client for Integrations* with a refresh
  token generated for an Integration System User (ISU). The token must be
  created with *Non-Expiring Refresh Tokens*: nothing here can store a rotated
  one. If Workday does return a new refresh token it is used for this
  client's lifetime and ``test_connection`` warns.
* ``jwt-bearer`` grant — an API client with an x509 certificate; the client
  signs an RS256 assertion ``{iss: client_id, sub: isu, aud: "wd"}``.
* Basic — ISU username/password: RaaS only.
* A delegated ``access_token`` (per-user sign-in) wins over all of them, so
  queries run under the signed-in user's Workday security.

Everything a caller sees is filtered by the identity's Workday security
groups — the same domains that decide what the ISU can read.
"""
from __future__ import annotations

import json
import logging
import re
import time
from contextlib import contextmanager
from typing import Any, Dict, Generator, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import pandas as pd
import requests
from defusedxml import ElementTree as SafeET

from app.ai.prompt_formatters import Table, TableColumn, TableFormatter
from app.core.egress import pinned_session
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import IndexingCancelled, discovery_items, discovery_progress

logger = logging.getLogger(__name__)

# WQL: 10,000 rows per page is the documented maximum.
WQL_PAGE_SIZE = 10_000
# The catalog endpoints (/dataSources, /fields) page at most 100.
CATALOG_PAGE_SIZE = 100
# Longest query sent as a GET parameter; longer ones go in a POST body
# (documented ceiling 16,000 characters).
WQL_GET_MAX_CHARS = 2048
WQL_POST_MAX_CHARS = 16_000
DEFAULT_MAX_ROWS = 100_000
REPORT_TABLE_PREFIX = "report/"

# Data sources indexed when no explicit list is configured: the common HCM
# and Financials sources. A tenant can expose hundreds of data sources with
# hundreds of fields each; indexing every one is opt-in (`discover_all`).
# If a tenant shares none of these aliases the client indexes everything
# rather than producing an empty catalog.
DEFAULT_DATA_SOURCES = (
    "allWorkers", "allActiveAndTerminatedWorkers", "allActiveEmployees", "allSupervisoryOrganizations",
    "allOrganizations", "allLocations", "allPositions", "allJobProfiles", "allJobRequisitions",
    "allCandidates", "allTimeOffEntries", "allAbsenceEvents", "allCompanies", "allCostCenters",
    "allLedgerAccounts", "journalLines", "allSuppliers", "allSupplierInvoices", "allCustomers",
    "allCustomerInvoices",
)

_XSD_NS = "http://www.w3.org/2001/XMLSchema"
_XSD_TYPES = {
    "string": "Text", "normalizedString": "Text", "token": "Text", "anyURI": "Text",
    "date": "Date", "dateTime": "DateTime", "time": "Time",
    "decimal": "Numeric", "integer": "Numeric", "int": "Numeric", "long": "Numeric", "short": "Numeric",
    "double": "Numeric", "float": "Numeric", "nonNegativeInteger": "Numeric", "positiveInteger": "Numeric",
    "boolean": "Boolean",
}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?$")
_RETRYABLE = (429, 502, 503, 504)


class WorkdayError(RuntimeError):
    """A Workday request failed; the message is written for the agent/admin."""


def _flag(value: Any, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off")
    return bool(value)


def _split_list(value: Optional[str]) -> List[str]:
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in re.split(r"[\n,]", str(value)) if p.strip()]


def _instance_text(value: Any) -> Any:
    if isinstance(value, dict):
        return value.get("descriptor", value.get("Descriptor", value.get("id")))
    return value


def _flatten_cell(value: Any) -> Tuple[Any, Optional[str]]:
    """(display value, WID(s)) for one WQL/RaaS cell.

    Instance fields are ``{"descriptor", "id"}``; multi-instance fields are
    lists of them; RaaS groups are lists of plain objects. Scalars pass
    through. The second element is the Workday ID(s), or None.
    """
    if isinstance(value, dict):
        if "descriptor" in value or "id" in value:
            return value.get("descriptor"), value.get("id")
        return "; ".join(str(_instance_text(v)) for v in value.values() if v is not None), None
    if isinstance(value, list):
        texts, ids = [], []
        for item in value:
            if isinstance(item, dict):
                if "descriptor" in item or "id" in item:
                    texts.append(str(item.get("descriptor", "")))
                    if item.get("id"):
                        ids.append(str(item["id"]))
                else:
                    texts.append(", ".join(str(_instance_text(v)) for v in item.values() if v is not None))
            elif item is not None:
                texts.append(str(item))
        return "; ".join(texts), ("; ".join(ids) if ids else None)
    return value, None


class WorkdayClient(DataSourceClient):
    # WQL string literals are single-quoted with '' as the escape.
    sql_literal_style = "standard"

    def __init__(
        self,
        host: str,
        tenant: Optional[str] = None,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        refresh_token: Optional[str] = None,
        isu_username: Optional[str] = None,
        private_key: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        access_token: Optional[str] = None,
        raas_reports: Optional[str] = None,
        data_sources: Optional[str] = None,
        discover_all: bool = False,
        verify_ssl: bool = True,
        max_rows: int = DEFAULT_MAX_ROWS,
        page_size: int = WQL_PAGE_SIZE,
        timeout: int = 300,
    ):
        self.base_url, derived_tenant = self._normalize_host(host)
        self.tenant = (tenant or derived_tenant or "").strip().strip("/")
        if not self.tenant:
            raise ValueError("Workday tenant is required (the tenant name in your Workday URLs, e.g. acme_impl1).")
        self.client_id = (client_id or "").strip() or None
        self.client_secret = client_secret or None
        self.refresh_token = (refresh_token or "").strip() or None
        self.isu_username = (isu_username or "").strip() or None
        self.private_key = private_key or None
        self.username = (username or "").strip() or None
        self.password = password or None
        self.access_token = access_token or None
        self.report_specs = [self._parse_report(r) for r in _split_list(raas_reports)]
        self.data_source_filter = _split_list(data_sources)
        self.discover_all = _flag(discover_all, False)
        self.verify_ssl = _flag(verify_ssl, True)
        self.max_rows = max(1, int(max_rows or DEFAULT_MAX_ROWS))
        self.page_size = max(1, min(int(page_size or WQL_PAGE_SIZE), WQL_PAGE_SIZE))
        self.timeout = int(timeout or 300)
        self._token: Optional[str] = None
        self._token_exp = 0.0
        self.refresh_token_rotated = False
        self._xsd_cache: Dict[str, List[TableColumn]] = {}
        self._wql_types: Dict[str, Dict[str, str]] = {}

    # ── configuration helpers ──────────────────────────────────────────────

    @staticmethod
    def _normalize_host(host: str) -> Tuple[str, Optional[str]]:
        """Origin of the Workday API host, plus a tenant if the admin pasted a
        full endpoint (REST/WQL/RaaS/token URL) instead of the bare host."""
        raw = (host or "").strip()
        if not raw:
            raise ValueError("Workday host is required, e.g. wd2-impl-services1.workday.com")
        if "://" not in raw:
            raw = "https://" + raw
        parts = urlsplit(raw)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"Not a Workday host: {host!r}")
        segs = [s for s in parts.path.split("/") if s]
        tenant = None
        patterns = (
            (("ccx", "api", "v1"), 3), (("api", "wql", "v1"), 3), (("ccx", "api", "wql", "v1"), 4),
            (("ccx", "oauth2"), 2), (("ccx", "service", "customreport2"), 3), (("ccx", "service"), 2),
        )
        for prefix, idx in patterns:
            if tuple(segs[:len(prefix)]) == prefix and len(segs) > idx:
                tenant = segs[idx]
                break
        return f"{parts.scheme}://{parts.netloc}", tenant

    def _parse_report(self, entry: str) -> dict:
        """A report as configured: full RaaS URL, or ``owner/Report_Name``.
        Query parameters other than ``format`` are kept as default prompts."""
        entry = entry.strip()
        if "://" in entry:
            parts = urlsplit(entry)
            segs = [s for s in parts.path.split("/") if s]
            try:
                i = segs.index("customreport2")
                owner, name = segs[i + 2], segs[i + 3]
            except (ValueError, IndexError):
                raise ValueError(
                    f"Not a Workday RaaS URL: {entry!r} — expected "
                    ".../ccx/service/customreport2/<tenant>/<owner>/<Report_Name>")
            query = parts.query
        else:
            path, _, query = entry.partition("?")
            segs = [s for s in path.split("/") if s]
            if len(segs) != 2:
                raise ValueError(f"RaaS report {entry!r}: use a full URL or <owner>/<Report_Name>")
            owner, name = segs
        prompts = {k: v for k, v in parse_qsl(query, keep_blank_values=False) if k.lower() not in ("format", "xsds")}
        return {"owner": owner, "name": name, "prompts": prompts}

    @property
    def wql_base(self) -> str:
        return f"{self.base_url}/api/wql/v1/{quote(self.tenant)}"

    @property
    def token_url(self) -> str:
        return f"{self.base_url}/ccx/oauth2/{quote(self.tenant)}/token"

    def _report_url(self, spec: dict) -> str:
        return (f"{self.base_url}/ccx/service/customreport2/{quote(self.tenant)}/"
                f"{quote(spec['owner'])}/{quote(spec['name'])}")

    @property
    def auth_mode(self) -> str:
        if self.access_token:
            return "delegated"
        if self.client_id and self.refresh_token:
            return "refresh_token"
        if self.client_id and self.isu_username and self.private_key:
            return "jwt_bearer"
        if self.username and self.password:
            return "basic"
        return "none"

    @property
    def wql_enabled(self) -> bool:
        return self.auth_mode in ("delegated", "refresh_token", "jwt_bearer")

    # ── auth ───────────────────────────────────────────────────────────────

    def _session(self) -> requests.Session:
        session = pinned_session()
        session.headers.update({"Accept": "application/json", "User-Agent": "bagofwords-workday"})
        return session

    def _fetch_token(self, session: requests.Session) -> None:
        mode = self.auth_mode
        if mode == "refresh_token":
            data = {"grant_type": "refresh_token", "refresh_token": self.refresh_token}
        elif mode == "jwt_bearer":
            import jwt  # PyJWT
            now = int(time.time())
            assertion = jwt.encode(
                {"iss": self.client_id, "sub": self.isu_username, "aud": "wd", "iat": now, "exp": now + 300},
                self.private_key.strip(), algorithm="RS256")
            data = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}
        else:
            raise WorkdayError("No OAuth credentials configured for Workday.")
        auth = (self.client_id, self.client_secret or "") if mode == "refresh_token" else None
        if mode == "jwt_bearer":
            data["client_id"] = self.client_id
        try:
            resp = session.post(self.token_url, data=data, auth=auth, timeout=60, verify=self.verify_ssl)
        except requests.exceptions.SSLError as exc:
            raise WorkdayError(self._ssl_message(exc)) from exc
        except requests.exceptions.RequestException as exc:
            raise WorkdayError(f"Could not reach the Workday token endpoint {self.token_url}: {exc}") from exc
        body = self._json(resp)
        if resp.status_code != 200 or not body.get("access_token"):
            detail = body.get("error_description") or body.get("error") or resp.text[:300]
            hint = ""
            if resp.status_code == 404:
                hint = (" Check the host and tenant: the host must be the API host "
                        "(e.g. wd2-impl-services1.workday.com) shown under View API Clients.")
            elif body.get("error") == "invalid_client":
                hint = " Check the client ID and secret of the API client."
            elif body.get("error") == "invalid_grant":
                hint = (" The refresh token was rejected — generate a new one under "
                        "Manage Refresh Tokens for Integrations." if mode == "refresh_token"
                        else " Check the Integration System User and that the API client's x509 "
                             "certificate matches the private key.")
            raise WorkdayError(f"Workday token request failed ({resp.status_code}): {detail}.{hint}")
        self._token = body["access_token"]
        self._token_exp = time.time() + float(body.get("expires_in") or 3600)
        new_rt = body.get("refresh_token")
        if mode == "refresh_token" and new_rt and new_rt != self.refresh_token:
            # Workday rotated the refresh token. The stored credential is now
            # spent; keep the new one for this client's lifetime and say so.
            self.refresh_token = new_rt
            self.refresh_token_rotated = True
            logger.warning("Workday rotated the refresh token for tenant %s; enable Non-Expiring "
                           "Refresh Tokens on the API client.", self.tenant)

    def _auth_headers(self, session: requests.Session, force_refresh: bool = False) -> Dict[str, str]:
        mode = self.auth_mode
        if mode == "delegated":
            return {"Authorization": f"Bearer {self.access_token}"}
        if mode == "basic":
            return {}
        if mode == "none":
            raise WorkdayError("Workday connection has no credentials: configure an API client "
                               "(OAuth), or an Integration System User for RaaS.")
        if force_refresh or not self._token or time.time() > self._token_exp - 60:
            self._fetch_token(session)
        return {"Authorization": f"Bearer {self._token}"}

    @contextmanager
    def connect(self) -> Generator[requests.Session, None, None]:
        session = self._session()
        if self.auth_mode == "basic":
            session.auth = (self.username, self.password or "")
        try:
            yield session
        finally:
            session.close()

    # ── HTTP ───────────────────────────────────────────────────────────────

    @staticmethod
    def _json(resp: requests.Response) -> dict:
        try:
            body = resp.json()
            return body if isinstance(body, dict) else {"data": body}
        except ValueError:
            return {}

    def _ssl_message(self, exc: Exception) -> str:
        return (f"TLS verification failed for {self.base_url}: {exc}. Add the CA to the deployment "
                "trust store, or turn off Verify SSL for this connection.")

    def _request(self, session: requests.Session, method: str, url: str, *, params=None, json_body=None,
                 accept: str = "application/json", stream: bool = False) -> requests.Response:
        refreshed = False
        attempt = 0
        while True:
            headers = {"Accept": accept, **self._auth_headers(session)}
            try:
                resp = session.request(method, url, params=params, json=json_body, headers=headers,
                                       timeout=(30, self.timeout), verify=self.verify_ssl, stream=stream)
            except requests.exceptions.SSLError as exc:
                raise WorkdayError(self._ssl_message(exc)) from exc
            except requests.exceptions.Timeout as exc:
                raise WorkdayError(f"Workday did not answer within {self.timeout}s ({url}).") from exc
            except requests.exceptions.RequestException as exc:
                raise WorkdayError(f"Could not reach Workday at {self.base_url}: {exc}") from exc
            if resp.status_code == 401 and not refreshed and self.auth_mode in ("refresh_token", "jwt_bearer"):
                refreshed = True
                self._auth_headers(session, force_refresh=True)
                continue
            if resp.status_code in _RETRYABLE and attempt < 3:
                attempt += 1
                try:
                    wait = float(resp.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0.0
                time.sleep(min(max(wait, 0.5 * (2 ** (attempt - 1))), 20))
                continue
            return resp

    def _raise_for(self, resp: requests.Response, what: str) -> None:
        if resp.status_code < 400:
            return
        body = self._json(resp)
        detail = body.get("error") or body.get("message") or body.get("error_description")
        if isinstance(detail, dict):
            detail = detail.get("message") or json.dumps(detail)
        detail = detail or (resp.text or "").strip()[:500]
        message = body.get("message")
        if message and message != detail:
            detail = f"{detail}: {message}"
        code = resp.status_code
        if code == 401:
            if self.auth_mode == "delegated":
                raise WorkdayError("Workday rejected the sign-in token (401) — it expired or was revoked; sign in again.")
            if self.auth_mode == "basic" and "wql" in what.lower():
                raise WorkdayError("WQL needs an OAuth API client; Basic (Integration System User) "
                                   "credentials only reach RaaS reports.")
            raise WorkdayError(f"Workday authentication failed (401) for {what}: {detail}")
        if code == 403:
            raise WorkdayError(
                f"Workday denied access (403) to {what}: {detail}. The integration user's security groups "
                "(or the API client's functional areas) do not grant this.")
        if code == 404:
            raise WorkdayError(f"Not found (404): {what}. {detail}")
        if code == 429:
            raise WorkdayError("Workday rate limit hit (429) — retry later or narrow the query.")
        raise WorkdayError(f"Workday error ({code}) for {what}: {detail}")

    # ── WQL ────────────────────────────────────────────────────────────────

    def _require_wql(self) -> None:
        if not self.wql_enabled:
            raise WorkdayError(
                "WQL needs an OAuth API client (refresh token, JWT, or per-user sign-in); this connection "
                "uses Integration System User Basic auth, which only reaches RaaS reports. Query a "
                f"report table ({REPORT_TABLE_PREFIX}<name>) with a JSON spec instead.")

    def _paged_catalog(self, session, path: str, params: Optional[dict] = None) -> List[dict]:
        items: List[dict] = []
        offset = 0
        while True:
            resp = self._request(session, "GET", f"{self.wql_base}{path}",
                                 params={**(params or {}), "limit": CATALOG_PAGE_SIZE, "offset": offset})
            self._raise_for(resp, f"WQL {path}")
            body = self._json(resp)
            page = body.get("data") or []
            items.extend(page)
            total = body.get("total")
            offset += len(page)
            if not page or (isinstance(total, int) and offset >= total):
                return items

    def list_data_sources(self, session=None) -> List[dict]:
        self._require_wql()
        if session is None:
            with self.connect() as s:
                return self._paged_catalog(s, "/dataSources")
        return self._paged_catalog(session, "/dataSources")

    def _data_source_fields(self, session, ds: dict) -> List[dict]:
        return self._paged_catalog(session, f"/dataSources/{quote(str(ds['id']))}/fields")

    def _select_data_sources(self, available: List[dict]) -> List[dict]:
        if self.data_source_filter:
            wanted = {w.lower() for w in self.data_source_filter}
            return [d for d in available
                    if str(d.get("alias", "")).lower() in wanted or str(d.get("descriptor", "")).lower() in wanted]
        if self.discover_all:
            return available
        curated = {a.lower() for a in DEFAULT_DATA_SOURCES}
        picked = [d for d in available if str(d.get("alias", "")).lower() in curated]
        return picked or available

    def _wql_table(self, ds: dict, fields: List[dict]) -> Table:
        alias = ds.get("alias") or ds.get("descriptor")
        columns = [TableColumn(name=f.get("alias") or f.get("descriptor"), dtype=f.get("type"),
                               description=f.get("descriptor"),
                               metadata={"workday": {"id": f.get("id"), "type": f.get("type")}})
                   for f in fields if f.get("alias") or f.get("descriptor")]
        self._wql_types[alias] = {c.name: (c.dtype or "") for c in columns}
        return Table(
            name=alias,
            description=ds.get("descriptor"),
            columns=columns,
            pks=[],
            fks=[],
            metadata_json={"workday": {"kind": "wql", "title": ds.get("descriptor"), "id": ds.get("id")}},
        )

    def _send_wql(self, session, query: str, limit: int, offset: int) -> dict:
        params = {"limit": limit, "offset": offset}
        if len(query) <= WQL_GET_MAX_CHARS:
            resp = self._request(session, "GET", f"{self.wql_base}/data", params={**params, "query": query})
        else:
            resp = self._request(session, "POST", f"{self.wql_base}/data", params=params, json_body={"query": query})
        if resp.status_code == 400:
            body = self._json(resp)
            detail = body.get("error") or body.get("message") or resp.text[:500]
            raise WorkdayError(f"Workday rejected the WQL query: {detail}")
        self._raise_for(resp, "WQL query")
        return self._json(resp)

    def run_wql(self, query: str, max_rows: Optional[int] = None) -> Tuple[List[dict], Optional[int]]:
        """Run one WQL statement, paging until done or the row cap. Returns
        (rows, server total)."""
        self._require_wql()
        query = (query or "").strip().rstrip(";").strip()
        if not query:
            raise WorkdayError("Empty WQL query.")
        if len(query) > WQL_POST_MAX_CHARS:
            raise WorkdayError(f"WQL query is {len(query)} characters; Workday accepts at most {WQL_POST_MAX_CHARS}.")
        cap = max_rows or self.max_rows
        rows: List[dict] = []
        total: Optional[int] = None
        with self.connect() as session:
            # offset=0 starts a fresh server-side result; later pages read the
            # cached result Workday keeps for up to 30 minutes.
            offset = 0
            while len(rows) < cap:
                limit = min(self.page_size, cap - len(rows))
                body = self._send_wql(session, query, limit, offset)
                page = body.get("data") or []
                if isinstance(body.get("total"), int):
                    total = body["total"]
                rows.extend(page)
                offset += len(page)
                if not page or len(page) < limit or (total is not None and offset >= total):
                    break
        return rows, total

    # ── RaaS ───────────────────────────────────────────────────────────────

    def _report_table_name(self, spec: dict) -> str:
        return f"{REPORT_TABLE_PREFIX}{spec['name']}"

    def _find_report(self, name: str) -> dict:
        key = (name or "").strip()
        if key.lower().startswith(REPORT_TABLE_PREFIX):
            key = key[len(REPORT_TABLE_PREFIX):]
        for spec in self.report_specs:
            if spec["name"].lower() == key.lower() or f"{spec['owner']}/{spec['name']}".lower() == key.lower():
                return spec
        known = ", ".join(self._report_table_name(s) for s in self.report_specs) or "none configured"
        raise WorkdayError(f"Unknown Workday report {name!r}. Configured reports: {known}.")

    def _report_columns(self, session, spec: dict) -> List[TableColumn]:
        cache_key = f"{spec['owner']}/{spec['name']}"
        if cache_key in self._xsd_cache:
            return self._xsd_cache[cache_key]
        resp = self._request(session, "GET", self._report_url(spec), params={"xsds": ""}, accept="application/xml")
        self._raise_for(resp, f"report {cache_key} (?xsds)")
        columns = self._parse_xsd(resp.content)
        self._xsd_cache[cache_key] = columns
        return columns

    @staticmethod
    def _parse_xsd(content: bytes) -> List[TableColumn]:
        """Columns of a RaaS report from its XSD: the children of
        ``Report_EntryType``. A complex type carrying a ``Descriptor``
        attribute is a reference (instance) field; any other complex type is
        a group (a list of sub-entries)."""
        root = SafeET.fromstring(content)
        q = lambda tag: f"{{{_XSD_NS}}}{tag}"  # noqa: E731
        complex_types = {ct.get("name"): ct for ct in root.iter(q("complexType")) if ct.get("name")}
        entry = complex_types.get("Report_EntryType")
        if entry is None:
            # Fall back to the type of the Report_Entry element.
            for el in root.iter(q("element")):
                if el.get("name") == "Report_Entry" and el.get("type"):
                    entry = complex_types.get(el.get("type").split(":")[-1])
                    break
        if entry is None:
            raise WorkdayError("The report XSD has no Report_Entry definition.")
        columns: List[TableColumn] = []
        for el in entry.iter(q("element")):
            name = el.get("name")
            if not name:
                continue
            doc = el.find(f"{q('annotation')}/{q('documentation')}")
            label = (doc.text or "").strip() if doc is not None and doc.text else None
            xtype = (el.get("type") or "").split(":")[-1]
            many = el.get("maxOccurs") == "unbounded"
            if xtype in _XSD_TYPES:
                dtype = _XSD_TYPES[xtype]
            elif xtype in complex_types:
                ct = complex_types[xtype]
                is_ref = any((a.get("ref") or a.get("name") or "").split(":")[-1] == "Descriptor"
                             for a in ct.iter(q("attribute")))
                dtype = ("Multi-instance" if many else "Single instance") if is_ref else "Group"
            else:
                dtype = "Text"
            columns.append(TableColumn(name=name, dtype=dtype, description=label,
                                       metadata={"workday": {"type": dtype}}))
        return columns

    def _report_table(self, session, spec: dict) -> Table:
        try:
            columns = self._report_columns(session, spec)
        except WorkdayError as exc:
            # Without the XSD, infer columns from a sample of rows.
            logger.info("Workday report %s: XSD unavailable (%s); inferring columns from rows", spec["name"], exc)
            rows = self._fetch_report(session, spec, spec["prompts"])
            names: List[str] = []
            for r in rows[:100]:
                for k in r:
                    if k not in names:
                        names.append(k)
            columns = [TableColumn(name=n, dtype=None, description=None) for n in names]
        title = spec["name"].replace("_", " ")
        return Table(
            name=self._report_table_name(spec),
            description=f"Workday custom report {title}",
            columns=columns,
            pks=[],
            fks=[],
            metadata_json={"workday": {
                "kind": "raas", "title": title, "owner": spec["owner"],
                "prompts": ", ".join(f"{k}={v}" for k, v in spec["prompts"].items()) or None,
            }},
        )

    def _fetch_report(self, session, spec: dict, prompts: Dict[str, Any]) -> List[dict]:
        params = {k: v for k, v in prompts.items() if v is not None and v != ""}
        params["format"] = "json"
        resp = self._request(session, "GET", self._report_url(spec), params=params)
        what = f"report {spec['owner']}/{spec['name']}"
        if resp.status_code == 400:
            detail = (self._json(resp).get("error") or resp.text or "").strip()[:500]
            raise WorkdayError(f"Workday rejected {what}: {detail}. Pass the report's prompts in "
                               '"prompts", e.g. {"Effective_as_of_Date": "2026-01-01"}.')
        self._raise_for(resp, what)
        body = self._json(resp)
        if "Report_Entry" not in body:
            raise WorkdayError(f"{what} did not return Report_Entry JSON — is it an Advanced report "
                               "enabled as a web service?")
        return body.get("Report_Entry") or []

    # ── DataSourceClient contract ──────────────────────────────────────────

    def test_connection(self):
        try:
            with self.connect() as session:
                parts: List[str] = []
                warnings: List[str] = []
                wql_ok = False
                if self.wql_enabled:
                    try:
                        resp = self._request(session, "GET", f"{self.wql_base}/dataSources",
                                             params={"limit": 1, "offset": 0})
                        self._raise_for(resp, "WQL /dataSources")
                        total = self._json(resp).get("total")
                        parts.append(f"WQL: {total} data source(s) visible" if total is not None else "WQL reachable")
                        wql_ok = True
                    except WorkdayError as exc:
                        if not self.report_specs:
                            raise
                        warnings.append(f"WQL unavailable: {exc}")
                for spec in self.report_specs:
                    cols = self._report_columns(session, spec)
                    parts.append(f"report {spec['name']}: {len(cols)} field(s)")
                if not wql_ok and not self.report_specs:
                    return {"success": False, "message": (
                        "Integration System User Basic auth only reaches RaaS reports — add at least one "
                        "report URL, or use an OAuth API client to query with WQL.")}
                if self.refresh_token_rotated:
                    warnings.append(
                        "Workday issued a new refresh token: the saved one is now spent. Generate a token "
                        "with Non-Expiring Refresh Tokens enabled on the API client and save it.")
                message = f"Connected to Workday tenant {self.tenant} ({'; '.join(parts)})."
                if warnings:
                    message += " Warning: " + " ".join(warnings)
                return {"success": True, "message": message}
        except IndexingCancelled:
            raise
        except Exception as exc:
            return {"success": False, "message": str(exc)}

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> List[Table]:
        tables: List[Table] = []
        with self.connect() as session:
            if self.wql_enabled:
                available = self._paged_catalog(session, "/dataSources")
                chosen = self._select_data_sources(available)
                for ds in discovery_items(chosen, "data sources", label=lambda d: d.get("alias") or d.get("descriptor")):
                    tables.append(self._wql_table(ds, self._data_source_fields(session, ds)))
            for spec in discovery_items(self.report_specs, "reports", label=lambda s: s["name"]):
                tables.append(self._report_table(session, spec))
        return tables

    def get_schema(self, table_name: str) -> Table:
        with self.connect() as session:
            if table_name.lower().startswith(REPORT_TABLE_PREFIX):
                return self._report_table(session, self._find_report(table_name))
            self._require_wql()
            matches = self._paged_catalog(session, "/dataSources", {"search": table_name})
            ds = next((d for d in matches if str(d.get("alias", "")).lower() == table_name.lower()), None)
            if ds is None:
                raise WorkdayError(f"WQL data source {table_name!r} not found.")
            return self._wql_table(ds, self._data_source_fields(session, ds))

    def prompt_schema(self) -> str:
        return TableFormatter(self.get_schemas()).table_str

    def _parse_query(self, query: Any) -> Tuple[str, Any]:
        if isinstance(query, dict):
            return "report", query
        text = (query or "").strip() if isinstance(query, str) else ""
        if text.startswith("{"):
            try:
                return "report", json.loads(text)
            except json.JSONDecodeError as exc:
                raise WorkdayError(f"Invalid report spec JSON: {exc}") from exc
        if not text:
            raise WorkdayError("Empty query: pass WQL text, or a report spec "
                               '{"report": "report/<Report_Name>", "prompts": {...}}.')
        return "wql", text

    def _to_frame(self, rows: List[dict], types: Optional[Dict[str, str]] = None) -> pd.DataFrame:
        types = types or {}
        records = []
        id_columns: List[str] = []
        for row in rows:
            rec: Dict[str, Any] = {}
            for key, value in row.items():
                text, ids = _flatten_cell(value)
                rec[key] = text
                ftype = types.get(key, "")
                if ids is not None or ftype in ("Single instance", "Multi-instance"):
                    id_key = f"{key}_id" if (ftype != "Multi-instance" and not isinstance(value, list)) else f"{key}_ids"
                    if ftype != "Group":
                        rec[id_key] = ids
                        if id_key not in id_columns:
                            id_columns.append(id_key)
            records.append(rec)
        df = pd.DataFrame(records)
        for col in df.columns:
            ftype = types.get(col, "")
            series = df[col]
            if ftype in ("Numeric", "Currency"):
                df[col] = pd.to_numeric(series, errors="coerce")
            elif ftype == "Boolean":
                df[col] = series.map(lambda v: None if v is None or v == "" else
                                     (v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes")))
            elif ftype in ("Date", "DateTime") or (not ftype and col not in id_columns and self._looks_like_dates(series)):
                df[col] = pd.to_datetime(series, errors="coerce", utc=ftype == "DateTime")
        # Drop id columns that came back entirely empty (e.g. RaaS references,
        # which carry descriptors only).
        for col in id_columns:
            if col in df.columns and df[col].isna().all():
                df = df.drop(columns=[col])
        return df

    @staticmethod
    def _looks_like_dates(series: pd.Series) -> bool:
        values = [v for v in series.head(200) if v is not None and v != ""]
        return bool(values) and all(isinstance(v, str) and _DATE_RE.match(v) for v in values)

    def _wql_source(self, query: str) -> Optional[str]:
        m = re.search(r"\bfrom\s+([A-Za-z_][A-Za-z0-9_]*)", query, re.I)
        return m.group(1) if m else None

    def execute_query(self, query: Any = None, **kwargs) -> pd.DataFrame:
        """Run WQL text, or a RaaS report spec.

        WQL: ``SELECT fullName, hireDate FROM allWorkers WHERE hireDate >= '2024-01-01' LIMIT 100``.
        Report: ``{"report": "report/Headcount_by_Org", "prompts": {"Effective_as_of_Date": "2026-01-01"},
        "limit": 500}``.
        """
        if query is None:
            query = kwargs.pop("sql", None) or kwargs.pop("wql", None)
        kind, payload = self._parse_query(query)
        if kind == "report":
            if not isinstance(payload, dict) or not payload.get("report"):
                raise WorkdayError('A report spec needs "report": {"report": "report/<Report_Name>", '
                                   '"prompts": {...}}.')
            spec = self._find_report(str(payload["report"]))
            prompts = dict(spec["prompts"])
            extra = payload.get("prompts") or {}
            if not isinstance(extra, dict):
                raise WorkdayError('"prompts" must be an object of prompt name to value.')
            prompts.update({str(k): v for k, v in extra.items()})
            limit = int(payload.get("limit") or self.max_rows)
            with self.connect() as session:
                try:
                    types = {c.name: c.dtype or "" for c in self._report_columns(session, spec)}
                except WorkdayError:
                    types = {}
                rows = self._fetch_report(session, spec, prompts)
            truncated = len(rows) > limit
            df = self._to_frame(rows[:limit], types)
            if truncated:
                df.attrs["bow_notice"] = (f"Workday report {spec['name']} returned {len(rows)} rows; "
                                          f"showing the first {limit}.")
            return df

        rows, total = self.run_wql(payload)
        source = self._wql_source(payload)
        types = self._wql_types.get(source or "", {})
        if not types and source and rows:
            types = self._wql_field_types(source)
        df = self._to_frame(rows, types)
        if total is not None and total > len(rows):
            df.attrs["bow_notice"] = (f"Workday matched {total} rows; returned the first {len(rows)} "
                                      f"(row cap {self.max_rows}). Add a WHERE or LIMIT to narrow it.")
        return df

    def _wql_field_types(self, source: str) -> Dict[str, str]:
        """Field types of one data source (for typing a result frame), from
        the catalog API; best effort."""
        try:
            with self.connect() as session:
                matches = self._paged_catalog(session, "/dataSources", {"search": source})
                ds = next((d for d in matches if str(d.get("alias", "")).lower() == source.lower()), None)
                if not ds:
                    return {}
                types = {f.get("alias"): f.get("type") or "" for f in self._data_source_fields(session, ds)}
        except WorkdayError:
            return {}
        self._wql_types[source] = types
        return types

    def system_prompt(self) -> str:
        reports = ", ".join(self._report_table_name(s) for s in self.report_specs)
        report_part = ""
        if self.report_specs:
            report_part = f"""
### RaaS reports ({reports})
Tables named `report/<Report_Name>` are customer-built Workday reports. Query them with a JSON spec,
not WQL:
```python
df = client.execute_query({{"report": "report/<Report_Name>", "prompts": {{"Effective_as_of_Date": "2026-12-01"}}}})
```
A report returns its whole result in one response; filter, group and join in pandas. Pass the report's
prompts (shown on the table) in "prompts"; a missing required prompt is a 400 that names it.
"""
        wql_part = ""
        if self.wql_enabled:
            wql_part = """
### WQL (Workday Query Language)
Tables that are not `report/...` are WQL data sources; column names are WQL field aliases.
```python
df = client.execute_query(\"\"\"
    SELECT fullName, hireDate, supervisoryOrganization, annualBaseSalary
    FROM allWorkers
    WHERE hireDate >= '2024-01-01' AND isActive = true
    ORDER BY hireDate DESC
    LIMIT 500
\"\"\")
```
- Syntax: SELECT <fields> FROM <dataSource> [WHERE ...] [GROUP BY ...] [ORDER BY ... ASC|DESC] [LIMIT n].
  No SELECT *, no joins, no subqueries. Aggregates: count(*), sum(f), avg(f), min(f), max(f) with GROUP BY.
- Strings and dates are single-quoted ('2024-01-01'); booleans are true/false; numbers bare.
- Operators: = != < > <= >=, IN (...), NOT IN (...), IS EMPTY, IS NOT EMPTY, AND, OR, NOT.
- Instance fields (dtype "Single instance" / "Multi-instance") are references. In results they become two
  columns: the name (`location`) and the Workday ID (`location_id`; `_ids` for multi-instance, "; "-joined).
  In WHERE they compare by Workday ID: `location IN ('<id>')`. To filter by name, select the field and filter
  the DataFrame in pandas.
- Join data sources in pandas: query each one, then merge on a shared ID column.
- Results are paged automatically (10,000 rows per page); always add a LIMIT or a selective WHERE on large
  sources.
"""
        return f"""
## Workday
Workday HCM / Financials data, read-only, filtered by the connection's Workday security.
{wql_part}{report_part}"""

    @property
    def description(self) -> str:
        return (f"Workday tenant '{self.tenant}' ({self.base_url}). Query with WQL"
                + (" and RaaS custom reports" if self.report_specs else "") + ".\n\n" + self.system_prompt())
