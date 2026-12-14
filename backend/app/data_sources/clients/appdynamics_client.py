"""AppDynamics (Cisco / Splunk AppDynamics) data source client.

Talks to the Controller REST API (`https://<controller>/controller/rest/...`).
Target deployment is on-premises controllers (validated against the 21.x API
surface, which has been stable since the 4.x era); SaaS controllers use the
same API. There is no free-form query language: queries are JSON specs (see
`system_prompt`) that map to a fixed catalog of virtual tables — topology
(applications, tiers, nodes, backends, business transactions, service flows)
plus time-bounded activity (metric data, events, health-rule violations,
snapshots).

The service map: AppDynamics has no official flow-map endpoint (the UI uses
the unsupported `/controller/restui/*` API, which this client does not use
for it). The `service_flows` virtual table derives the edge list
by enumerating metric *names* (not data) under
`Overall Application Performance|<tier>|External Calls|` — each child name
encodes an outbound call edge such as `Call-HTTP to Discovered backend call
"PaymentsGateway"`. One cheap metrics-browse call per tier; no metric data is
fetched, so it stays under Controller rate limits.

Auth (Controller-native, both work on 21.4):
  - `userpass`   → HTTP Basic. The Controller expects the login qualified with
                   the account name: `user@account` (on-prem single-tenant is
                   `customer1`). The account is appended automatically unless
                   the username already contains "@".
  - `api_client` → OAuth 2.0 client-credentials against
                   `/controller/api/oauth/access_token` with
                   `client_id=<clientName>@<accountName>`. Tokens are short-
                   lived (default 5 min) — cached and refreshed on expiry/401.

Every REST request passes `output=JSON` (the API defaults to XML without it).

Two capabilities sit beside the REST catalog, each usable without the other
and neither needed for anything above:

  - Browser (EUM) and Mobile app discovery (`eum_applications`). The REST
    application list is APM-only, so these are read from the Controller's
    private UI routes with the same credentials — isolated in
    `appdynamics_eum.py`, switchable off per connection (`eum_discovery`),
    and reported per route when one is denied, missing or malformed.
  - Analytics / ADQL (`adql`), optional and off by default. It talks to the
    Events Service — another origin, account name and secret — through the
    separate client in `appdynamics_events.py`.
"""
from app.data_sources.clients.progress import discovery_progress, discovery_items, IndexingCancelled
import json
import re
import time
from typing import Dict, List, Optional, Tuple

import pandas as pd
import requests
from app.core.egress import pinned_session

from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients import appdynamics_eum as eum
from app.data_sources.clients import appdynamics_mobile as mobile
from app.data_sources.clients import appdynamics_snapshots as snap
from app.data_sources.clients.appdynamics_events import (
    EVENT_FIELD_COLUMNS, EVENT_TYPE_COLUMNS, EVENT_TYPES, AnalyticsError, AppDynamicsEventsClient,
    describe_query, event_type_rows, resolve_window, validate_adql,
)
from app.ai.prompt_formatters import ForeignKey, Table, TableColumn, ServiceFormatter


MAX_ROWS = 50_000            # hard cap per execute_query
DEFAULT_LIMIT = 500          # when the query spec omits `limit`
DEFAULT_DURATION_MINS = 60   # default time window for activity tables
HTTP_TIMEOUT = 120           # seconds per request
FLOW_TIER_LIMIT = 200        # max tiers browsed per app when deriving flows
SUMMARY_APP_LIMIT = 25       # apps named in catalog descriptions
SUMMARY_EDGE_LIMIT = 60      # flow edges embedded in the catalog description
TOKEN_EXPIRY_SLACK = 30      # refresh OAuth tokens this many seconds early
APP_CACHE_TTL = 30           # seconds to reuse the applications list — every
                             # execute_query resolves apps first, and topology
                             # does not churn at sub-minute granularity
EUM_HTTP_TIMEOUT = 30        # seconds per EUM discovery request (private UI
                             # routes: never let them hold a query for long)
ANALYTICS_PROBE_MINS = 60    # window of the count-only Analytics access probe

# Matches "Call-HTTP to Discovered backend call \"X\"", "Call-JDBC to X", etc.
_EXTERNAL_CALL_RE = re.compile(
    r"^(?:Call-)?(?P<exit>[A-Za-z0-9_. ]+?)\s+to\s+"
    r"(?:Discovered backend call\s+)?"
    r"[\"']?(?P<target>.+?)[\"']?$"
)

# Event types that exist on every 21.x controller and cover the common
# "what happened" questions. The API rejects calls without event-types.
# NB: verified against a live 26.7 controller — the deploy-marker type is
# APPLICATION_DEPLOYMENT; plain "DEPLOYMENT" is a 400.
DEFAULT_EVENT_TYPES = (
    "APPLICATION_ERROR,APPLICATION_CONFIG_CHANGE,APP_SERVER_RESTART,"
    "DIAGNOSTIC_SESSION,POLICY_OPEN_WARNING,POLICY_OPEN_CRITICAL,"
    "POLICY_CLOSE_WARNING,POLICY_CLOSE_CRITICAL,APPLICATION_DEPLOYMENT"
)
DEFAULT_EVENT_SEVERITIES = "INFO,WARN,ERROR"


# ── virtual table catalog ─────────────────────────────────────────────────────
#
# Topology tables map to entity-list endpoints (cheap, enumerable). Activity
# tables are time-bounded and only fetched at query time. `application` names
# thread the graph together (AppD scopes almost everything per application).
_CATALOG = {
    "applications": {
        "pk": "id",
        "columns": [("id", "int"), ("name", "str"), ("description", "str")],
        "fks": [],
        "desc": "Monitored business applications (the top-level unit in AppDynamics).",
    },
    "eum_applications": {
        "pk": None,
        "columns": [
            ("kind", "str"), ("display_name", "str"),
            ("controller_application_id", "int"), ("container_name", "str"),
            ("mobile_app_id", "int"), ("platform", "str"), ("package_name", "str"),
            ("discovery_status", "str"), ("coverage", "str"),
            ("total_apps", "int"),
        ],
        "fks": [],
        "desc": ("Browser (EUM) and Mobile applications — the ones `applications` never lists. "
                 "One row per Browser app (kind='browser') and per Mobile app build "
                 "(kind='mobile': a platform + package under a container). "
                 "controller_application_id is the ID to pass as `application` to metric_browse "
                 "and metric_data; for Mobile it is the CONTAINER's ID, shared by its builds. "
                 "mobile_app_id only tells builds apart — never query with it. "
                 "coverage is 'complete' only when the whole inventory was read; otherwise it is "
                 "'partial' on every row and each part that could not be read in full has a row "
                 "with kind='coverage_gap' (no IDs; display_name names the part, discovery_status "
                 "says why). Those rows are not apps. "
                 "total_apps is how many apps the inventory holds, on every row: when the row "
                 "limit leaves some out, coverage is 'partial' and the first row is a "
                 "coverage_gap named 'row_limit' (discovery_status='truncated')."),
    },
    "tiers": {
        "pk": "id",
        "columns": [
            ("id", "int"), ("name", "str"), ("type", "str"),
            ("agentType", "str"), ("numberOfNodes", "int"),
            ("application_id", "int"), ("application_name", "str"),
        ],
        "fks": [("application_id", "applications", "id")],
        "desc": "Service tiers (deployment units) within each application — the nodes of the service map.",
    },
    "nodes": {
        "pk": "id",
        "columns": [
            ("id", "int"), ("name", "str"), ("tierId", "int"), ("tierName", "str"),
            ("machineName", "str"), ("agentType", "str"), ("appAgentVersion", "str"),
            ("application_id", "int"), ("application_name", "str"),
        ],
        "fks": [("tierId", "tiers", "id"), ("application_id", "applications", "id")],
        "desc": "Agent-instrumented processes (JVMs/CLRs/...) grouped under tiers.",
    },
    "backends": {
        "pk": "id",
        "columns": [
            ("id", "int"), ("name", "str"), ("exitPointType", "str"),
            ("application_id", "int"), ("application_name", "str"),
        ],
        "fks": [("application_id", "applications", "id")],
        "desc": "Discovered external dependencies (databases, queues, remote HTTP services) — exit points of the service map.",
    },
    "business_transactions": {
        "pk": "id",
        "columns": [
            ("id", "int"), ("name", "str"), ("tierName", "str"),
            ("entryPointType", "str"), ("internalName", "str"),
            ("application_id", "int"), ("application_name", "str"),
        ],
        "fks": [("application_id", "applications", "id")],
        "desc": "Named user-facing operations (e.g. /checkout) with the tier that serves them.",
    },
    "service_flows": {
        "pk": None,
        "columns": [
            ("from_tier", "str"), ("to_target", "str"), ("to_type", "str"),
            ("exit_type", "str"), ("metric_name", "str"),
            ("application_id", "int"), ("application_name", "str"),
        ],
        "fks": [("application_id", "applications", "id")],
        "desc": ("THE SERVICE MAP as an edge list: which tier calls which tier/backend, "
                 "derived from External Calls metric names. to_type is 'tier' when "
                 "to_target matches a tier name in the same application, else 'backend'. "
                 "Join from_tier/to_target with tiers and backends to build the full topology graph."),
    },
    "metric_data": {
        "pk": None,
        "columns": [
            ("metricId", "int"), ("metricName", "str"), ("metricPath", "str"),
            ("frequency", "str"), ("startTimeInMillis", "int"),
            ("value", "float"), ("min", "float"), ("max", "float"),
            ("sum", "float"), ("count", "int"),
            ("application_id", "int"), ("application_name", "str"),
        ],
        "fks": [],
        "desc": ("Time-series metric datapoints. Query with a metric_path (wildcards '*' "
                 "allowed per pipe-delimited segment) and a time range. rollup=true returns "
                 "one aggregated row per metric instead of the series."),
    },
    "events": {
        "pk": "id",
        "columns": [
            ("id", "int"), ("type", "str"), ("severity", "str"),
            ("summary", "str"), ("eventTime", "int"),
            ("application_name", "str"),
        ],
        "fks": [],
        "desc": ("Controller events (errors, config changes, restarts, policy/health-rule "
                 "state changes, deployments). eventTime is epoch millis."),
    },
    "health_rule_violations": {
        "pk": "id",
        "columns": [
            ("id", "int"), ("name", "str"), ("severity", "str"),
            ("incidentStatus", "str"), ("affectedEntityType", "str"),
            ("affectedEntityName", "str"), ("startTimeInMillis", "int"),
            ("endTimeInMillis", "int"), ("application_name", "str"),
        ],
        "fks": [],
        "desc": ("Health-rule violations (open and resolved). endTimeInMillis is -1 while "
                 "the violation is still open."),
    },
    "snapshots": {
        "pk": None,
        "columns": [
            ("requestGUID", "str"), ("businessTransaction", "str"),
            ("applicationComponent", "str"), ("applicationComponentNode", "str"),
            ("userExperience", "str"), ("timeTakenInMilliSecs", "int"),
            ("errorOccured", "bool"), ("localStartTime", "int"),
            ("application_name", "str"),
        ],
        "fks": [],
        "desc": ("Captured request snapshots for slow/error transactions. userExperience is "
                 "NORMAL/SLOW/VERY_SLOW/ERROR/STALL. applicationComponent is the tier. "
                 "NB the API spells errorOccured with one 'r'. `id` is the segment id; "
                 "hasDeepDiveData says whether a call graph was captured. Pass "
                 '"request_guid" to get every segment of one snapshot.'),
    },
    "snapshot_exit_calls": {
        "pk": None,
        "columns": [
            ("application_name", "str"), ("requestGUID", "str"), ("segment_id", "int"),
            ("exit_type", "str"), ("detail", "str"), ("time_ms", "float"), ("count", "float"),
            ("error_count", "float"), ("calling_method", "str"), ("to_component", "str"),
        ],
        "fks": [],
        "desc": ("The outbound calls (SQL, HTTP, messaging, ...) recorded in snapshots: one row per "
                 "exit call, with its text (`detail`: the SQL statement or URL) and time. Same filters "
                 'as `snapshots`; "request_guid" narrows it to one snapshot. Group by `detail` to '
                 "rank slow queries."),
    },
    "snapshot_call_graph": {
        "pk": None,
        "columns": [
            ("application_name", "str"), ("requestGUID", "str"), ("segment_id", "int"),
            ("node", "int"), ("parent", "int"), ("depth", "int"), ("type", "str"),
            ("class_name", "str"), ("method_name", "str"), ("line_number", "int"),
            ("total_ms", "float"), ("self_ms", "float"), ("wait_ms", "float"),
            ("block_ms", "float"), ("cpu_ms", "float"), ("exit_calls", "int"),
            ("exit_ms", "float"), ("exit_detail", "str"),
        ],
        "fks": [],
        "desc": ("The method-level call graph of ONE snapshot: one row per call, in call order. "
                 '`parent` is the `node` of the caller, `self_ms` the time in the method itself. Needs '
                 '"application" and "request_guid" (from `snapshots`). Read from the route the '
                 "Controller UI uses, which not every Controller or identity allows: an error "
                 "says so and is not 'no call graph'."),
    },
    "snapshot_hotspots": {
        "pk": None,
        "columns": [
            ("application_name", "str"), ("kind", "str"), ("name", "str"), ("self_ms", "float"),
            ("calls", "int"), ("snapshots", "int"), ("slowest_ms", "float"),
        ],
        "fks": [],
        "desc": ("Where the time went across the slowest snapshots of one application: methods "
                 "(kind='method', by their own time) and outbound calls (kind='exit_call', e.g. the "
                 'SQL text), slowest first. Needs "application"; "max_snapshots" (default 5, at most '
                 "20) sets how many call graphs are read. Same route and caveat as "
                 "`snapshot_call_graph`."),
    },
}


# Analytics (ADQL) event types, present in the catalog only while Analytics
# is enabled on the connection. The columns are the commonly documented fields
# for each type — suggestions to start from, not this account's schema (which
# the Events API only reveals to keys with schema permission).
_ANALYTICS_CATALOG = {
    "browser_records": {
        "columns": [
            ("appkey", "str"), ("eventTimestamp", "str"), ("pagetype", "str"),
            ("pagename", "str"), ("pageurl", "str"), ("pageexperience", "str"),
            ("browser", "str"), ("browserversion", "str"), ("device", "str"),
            ("os", "str"), ("geocountry", "str"), ("georegion", "str"), ("geocity", "str"),
        ],
        "desc": "Analytics: one recorded Browser RUM request (page view, AJAX call, ...) per event.",
    },
    "mobile_snapshots": {
        "columns": [
            ("appkey", "str"), ("eventTimestamp", "str"), ("mobileappname", "str"),
            ("mobileappversion", "str"), ("platform", "str"), ("osversion", "str"),
            ("devicemodel", "str"), ("carrier", "str"), ("connectiontype", "str"),
            ("geocountry", "str"),
        ],
        "desc": "Analytics: one recorded Mobile RUM network request per event.",
    },
}
assert set(_ANALYTICS_CATALOG) == set(EVENT_TYPES)

# Analytics-backed tables that are not event types: queried by table name,
# present in the catalog only while Analytics is enabled.
_ANALYTICS_VIEWS = {
    "analytics_event_types": {
        "columns": [(c, "str") for c in EVENT_TYPE_COLUMNS],
        "desc": ("The Analytics event types AppDynamics documents, by the internal name ADQL uses "
                 "(not the UI label). A fixed, advisory list: this account may lack some and has "
                 "its own custom event names besides. No request is made."),
    },
    "analytics_fields": {
        "columns": [(c, "str") for c in EVENT_FIELD_COLUMNS],
        "desc": ('The fields of one event type as this account has them: {"table": '
                 '"analytics_fields", "event_type": "transactions"}. Names and types only, read '
                 "from one event in the window (widen the window if none is found). Use `field` "
                 "in ADQL; put backquotes around a name with spaces."),
    },
    "mobile_crash_groups": {
        "columns": [("groupid", "str"), ("crashfunction", "str"), ("mobileappname", "str"),
                    ("platform", "str"), ("crashes", "int")],
        "desc": ("Mobile crashes grouped by crash signature, most frequent first. Optional "
                 '"app_key" or "mobile_app_name" narrows it to one app.'),
    },
    "mobile_crash_breakdown": {
        "columns": [("dimension", "str"), ("value", "str"), ("crashes", "int"),
                    ("sessions", "int"), ("crashes_per_session", "float")],
        "desc": ('Mobile crashes by one dimension: "by" is one of '
                 f"{', '.join(mobile.BREAKDOWNS)} (default mobileappversion). `sessions` and "
                 "`crashes_per_session` are empty when sessions cannot be counted on that "
                 "dimension: the rate is then unknown, not zero."),
    },
    "mobile_app_scorecard": {
        "columns": [("mobileappname", "str"), ("platform", "str"), ("requests", "int"),
                    ("avg_request_time_ms", "float"), ("http_errors", "int"),
                    ("http_error_rate", "float"), ("crashes", "int"), ("coverage", "str")],
        "desc": ("One row per Mobile app and platform for the window: network requests, average "
                 "request time, HTTP errors (status 400 and above) and crashes. coverage is "
                 "'partial' when a part could not be read; its columns are then empty, not zero."),
    },
}

_ANALYTICS_LABELS = {
    "events_service_url": "Events Service URL",
    "analytics_account_name": "Global Account Name",
    "analytics_api_key": "Analytics API Key",
}


class AppDynamicsClient(DataSourceClient):

    def __init__(
        self,
        controller_url: str,
        account_name: str = "customer1",
        username: Optional[str] = None,
        password: Optional[str] = None,
        client_name: Optional[str] = None,
        client_secret: Optional[str] = None,
        verify_ssl: bool = True,
        eum_discovery: bool = True,
        analytics_enabled: bool = False,
        events_service_url: Optional[str] = None,
        analytics_account_name: Optional[str] = None,
        analytics_api_key: Optional[str] = None,
    ):
        # Accept a bare host, host:port, or a full URL, with or without the
        # trailing /controller. Normalize to "https://host[:port]".
        base = (controller_url or "").strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            base = f"https://{base}"
        if base.endswith("/controller"):
            base = base[: -len("/controller")]
        self.base_url = base
        self.account_name = (account_name or "customer1").strip()
        self.username = username or None
        self.password = password or None
        self.client_name = client_name or None
        self.client_secret = client_secret or None
        self.verify_ssl = verify_ssl
        # OAuth token cache (api_client auth only).
        self._token: Optional[str] = None
        self._token_expiry: float = 0.0
        # Shared session for HTTP keep-alive: schema discovery makes many
        # sequential calls, and without connection reuse each one pays a full
        # TCP+TLS handshake (~700ms against a SaaS controller).
        self._session: Optional[requests.Session] = None
        # Short-TTL applications-list cache (see APP_CACHE_TTL).
        self._apps_cache: Optional[List[dict]] = None
        self._apps_cache_at: float = 0.0
        # Browser/Mobile discovery (private UI routes; see appdynamics_eum).
        # The cache lives on the instance, and an instance is built per
        # connection + resolved credentials, so one principal's inventory is
        # never served to another.
        self.eum_discovery = bool(eum_discovery)
        self._eum_cache: Optional[eum.Inventory] = None
        self._eum_cache_at: float = 0.0
        # Analytics (ADQL) — optional, separate destination and secret.
        self.analytics_enabled = bool(analytics_enabled)
        self.events_service_url = (events_service_url or "").strip() or None
        self.analytics_account_name = (analytics_account_name or "").strip() or None
        self._analytics_api_key = (analytics_api_key or "").strip() or None
        self._events: Optional[AppDynamicsEventsClient] = None

    def _http(self) -> requests.Session:
        if self._session is None:
            self._session = pinned_session()
        return self._session

    @property
    def description(self):
        text = ("AppDynamics client — query APM topology (applications, tiers, nodes, "
                "backends, business transactions), the service map (service_flows), "
                "Browser (EUM) and Mobile applications (eum_applications), "
                "metrics, events, health-rule violations and request snapshots via the "
                "Controller REST API"
                + (", plus Analytics events with ADQL." if self.analytics_enabled else "."))
        return text + "\n\n" + self.system_prompt()

    # ── auth ──────────────────────────────────────────────────────────────────

    @property
    def _basic_login(self) -> Optional[str]:
        """Effective Basic-auth login: append @account unless the username
        already carries an account qualifier."""
        if not self.username:
            return None
        if "@" in self.username:
            return self.username
        return f"{self.username}@{self.account_name}"

    def _fetch_token(self) -> str:
        url = f"{self.base_url}/controller/api/oauth/access_token"
        try:
            resp = self._http().post(
                url,
                data={
                    "grant_type": "client_credentials",
                    "client_id": f"{self.client_name}@{self.account_name}",
                    "client_secret": self.client_secret or "",
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                verify=self.verify_ssl,
                timeout=HTTP_TIMEOUT,
            )
        except requests.exceptions.SSLError as e:
            raise RuntimeError(
                f"AppDynamics TLS error: {e}. Enable 'Skip TLS verification' for "
                "self-signed or private-CA controllers."
            )
        except requests.exceptions.RequestException as e:
            raise RuntimeError(f"AppDynamics connection failed to {url}: {e}")
        if resp.status_code != 200:
            raise RuntimeError(
                f"AppDynamics OAuth token request failed ({resp.status_code}): "
                f"{resp.text[:300]}. Check the API client name/secret and account name."
            )
        body = resp.json()
        token = body.get("access_token")
        if not token:
            raise RuntimeError("AppDynamics OAuth response had no access_token.")
        self._token = token
        self._token_expiry = time.time() + int(body.get("expires_in", 300)) - TOKEN_EXPIRY_SLACK
        return token

    def _request_kwargs(self) -> dict:
        """Auth material for one request: Basic tuple or Bearer header."""
        if self.username and self.password:
            return {"auth": (self._basic_login, self.password)}
        if self.client_name and self.client_secret:
            if not self._token or time.time() >= self._token_expiry:
                self._fetch_token()
            return {"headers": {"Authorization": f"Bearer {self._token}"}}
        raise RuntimeError(
            "AppDynamics requires either username/password or an API client "
            "name/secret. None were provided."
        )

    # ── transport ─────────────────────────────────────────────────────────────

    def _get(self, path: str, params: Optional[dict] = None) -> object:
        """One authenticated GET, JSON-decoded. Retries once on 401 for the
        OAuth variant (expired token); never retries Basic auth (a bad
        password must not trip the controller's lockout)."""
        url = f"{self.base_url}/controller/{path.lstrip('/')}"
        q = dict(params or {})
        q["output"] = "JSON"
        for attempt in (0, 1):
            kwargs = self._request_kwargs()
            try:
                resp = self._http().get(url, params=q, verify=self.verify_ssl,
                                        timeout=HTTP_TIMEOUT, **kwargs)
            except requests.exceptions.SSLError as e:
                raise RuntimeError(
                    f"AppDynamics TLS error: {e}. Enable 'Skip TLS verification' "
                    "for self-signed or private-CA controllers."
                )
            except requests.exceptions.RequestException as e:
                raise RuntimeError(f"AppDynamics connection failed to {url}: {e}")

            if resp.status_code == 401:
                # OAuth: token may have just expired — refresh once. Basic:
                # fail immediately (retrying a wrong password risks lockout).
                if attempt == 0 and self.client_name and not self.username:
                    self._token = None
                    continue
                raise RuntimeError(
                    "AppDynamics authentication failed (401). Check the username "
                    f"('{self._basic_login}' — the account name is appended "
                    "automatically unless the username contains '@') and password."
                    if self.username else
                    "AppDynamics authentication failed (401) for the API client."
                )
            if resp.status_code == 403:
                raise RuntimeError(
                    "AppDynamics authorization failed (403): the account lacks "
                    "view permission on this resource. Grant a read-only role "
                    "such as Applications & Dashboards Viewer."
                )
            if resp.status_code == 404:
                detail = (resp.text or "").strip()[:300] or "(empty response body)"
                raise RuntimeError(
                    f"AppDynamics resource not found (404) at /controller/{path}. "
                    f"Controller response: {detail} — check the Controller URL "
                    "and that the application ID exists."
                )
            if resp.status_code == 429:
                raise RuntimeError(
                    "AppDynamics rate limit hit (429). Narrow the metric path or "
                    "time range, or retry later."
                )
            if resp.status_code != 200:
                raise RuntimeError(
                    f"AppDynamics HTTP error ({resp.status_code}): {resp.text[:300]}"
                )
            try:
                return resp.json()
            except ValueError:
                raise RuntimeError(
                    f"AppDynamics returned non-JSON (is output=JSON being dropped "
                    f"by a proxy?): {resp.text[:300]}"
                )

    def _restui_fetch(self, path: str, params: Optional[dict] = None) -> Tuple[str, object]:
        """One GET of a private UI route for EUM discovery → (status, payload).

        Same session and credentials as `_get`, but a failure is a status
        (see appdynamics_eum), not an exception: these routes are optional.
        Like `_get`, only the OAuth variant retries a 401 (token expiry).
        """
        url = f"{self.base_url}/controller/{path.lstrip('/')}"
        for attempt in (0, 1):
            kwargs = self._request_kwargs()
            try:
                resp = self._http().get(url, params=dict(params or {}), verify=self.verify_ssl,
                                        timeout=EUM_HTTP_TIMEOUT, **kwargs)
            except (requests.exceptions.SSLError, requests.exceptions.RequestException):
                return eum.UNAVAILABLE, None
            code = resp.status_code
            if code == 401 and attempt == 0 and self.client_name and not self.username:
                self._token = None
                continue
            if code in (401, 403):
                return eum.DENIED, None
            if code == 429 or code >= 500:
                return eum.UNAVAILABLE, None
            if code != 200:
                return eum.UNSUPPORTED, None
            try:
                return eum.OK, resp.json()
            except ValueError:
                # Typically an HTML sign-in page: the route wants a UI session.
                return eum.MALFORMED, None
        return eum.DENIED, None

    def _eum_inventory(self, refresh: bool = False) -> eum.Inventory:
        if not self.eum_discovery:
            return eum.disabled_inventory()
        if (not refresh and self._eum_cache is not None
                and time.time() - self._eum_cache_at < APP_CACHE_TTL):
            return self._eum_cache
        inventory = eum.discover(self._restui_fetch)
        # Only a complete answer is reused. A partial or failed one is asked
        # again next time, so a blip never sticks.
        self._eum_cache = inventory if inventory.complete else None
        self._eum_cache_at = time.time()
        return inventory

    def _analytics(self) -> AppDynamicsEventsClient:
        """The Events Service client, or a ValueError saying what to set."""
        if not self.analytics_enabled:
            raise ValueError(
                "Analytics (ADQL) is not enabled on this AppDynamics connection. To use it, "
                "an admin turns on \"Enable Analytics (ADQL)\" in the connection settings and "
                "provides the Events Service URL, the Global Account Name and an Analytics API Key. "
                "Controller metrics (metric_data) do not need it."
            )
        missing = self._analytics_missing()
        if missing:
            raise ValueError(
                "Analytics (ADQL) is enabled but not fully set up — missing: "
                + ", ".join(missing) + ". Complete it in the connection settings"
                + (" (each user provides their own Analytics API Key when the connection "
                   "uses per-user credentials)." if "Analytics API Key" in missing else ".")
            )
        if self._events is None:
            self._events = AppDynamicsEventsClient(
                self.events_service_url, self.analytics_account_name,
                self._analytics_api_key, verify_ssl=self.verify_ssl,
            )
        return self._events

    def _analytics_missing(self) -> List[str]:
        """Labels of the Analytics settings that are enabled-but-empty."""
        values = {
            "events_service_url": self.events_service_url,
            "analytics_account_name": self.analytics_account_name,
            "analytics_api_key": self._analytics_api_key,
        }
        return [_ANALYTICS_LABELS[k] for k, v in values.items() if not v]

    def _probe_analytics(self) -> Dict[str, str]:
        """Per event type: 'ok' or the failure category. Count-only, so a
        probe never brings event rows back."""
        events = self._analytics()
        end_ms = int(time.time() * 1000)
        start_ms = end_ms - ANALYTICS_PROBE_MINS * 60_000
        out: Dict[str, str] = {}
        self._analytics_probe_error = None
        for event_type in EVENT_TYPES:
            try:
                events.query(f"SELECT count(*) FROM {event_type}", start_ms, end_ms, 1)
                out[event_type] = "ok"
            except AnalyticsError as e:
                out[event_type] = e.category
                self._analytics_probe_error = self._analytics_probe_error or str(e)
        return out

    def test_connection(self):
        """Controller, EUM discovery and Analytics are checked and reported
        separately. The Controller alone decides success: EUM discovery and
        Analytics are optional capabilities whose state is reported in
        `capabilities` and in the message, so an Events Service outage never
        marks a connection with working Controller queries as down.

        Analytics states: `disabled`, `ok`, `no_key` (enabled, everything set
        but the API key — normal for a member of a per-user connection who
        has none), `incomplete`, or a failure category with `detail`. Setup
        and edits treat a non-working Analytics as a failed test; that rule
        lives in `connection_service._require_appdynamics_analytics`, which
        knows the credential scope this client does not."""
        try:
            apps = self._get("rest/applications") or []
        except Exception as e:
            return {"success": False, "message": str(e)}
        # Visibility check: an account with no application grants
        # authenticates fine but sees an empty world — say so here
        # instead of failing silently at query time.
        if not apps:
            message = (
                "Connected to the AppDynamics controller, but 0 applications "
                "are visible to this account — all queries will return empty "
                "results. Grant the account a view role (e.g. Applications & "
                "Dashboards Viewer) on the relevant applications."
            )
        else:
            message = (
                f"Connected to the AppDynamics controller "
                f"({len(apps)} applications visible)"
            )
        capabilities: Dict[str, dict] = {"controller": {"status": "ok", "applications": len(apps)}}
        notes: List[str] = []

        try:
            inventory = self._eum_inventory(refresh=True)
        except Exception:
            inventory = eum.Inventory(capabilities={
                name: eum.Capability(eum.UNAVAILABLE) for name in eum.CAPABILITIES})
        for name, cap in inventory.capabilities.items():
            capabilities[name] = {"status": cap.status, "count": cap.count}
        notes.append(self._eum_note(inventory))

        result = {"success": True, "connectivity": True, "capabilities": capabilities,
                  "details": {"capabilities": capabilities}, "notes": notes}
        if not self.analytics_enabled:
            capabilities["analytics"] = {"status": "disabled"}
        elif self._analytics_missing() == [_ANALYTICS_LABELS["analytics_api_key"]]:
            capabilities["analytics"] = {"status": "no_key"}
            notes.append(
                "Analytics (ADQL) is enabled, but no Analytics API Key is saved for these "
                "credentials: ADQL queries are unavailable until one is added."
            )
        else:
            failure = None
            try:
                by_type = self._probe_analytics()
                if "ok" in by_type.values():
                    capabilities["analytics"] = {"status": "ok", "event_types": by_type}
                    notes.append("Analytics (ADQL): connected (" + ", ".join(
                        f"{t}: {'ok' if s == 'ok' else 'not accessible'}" for t, s in by_type.items()) + ").")
                else:
                    capabilities["analytics"] = {"status": next(iter(by_type.values())), "event_types": by_type}
                    failure = self._analytics_probe_error or "the Events Service did not accept the query."
            except ValueError as e:
                capabilities["analytics"] = {"status": "incomplete"}
                failure = str(e)
            if failure:
                # Reported, not fatal: the Controller answered, so Controller
                # queries work and this connection stays healthy. Whether a
                # broken Analytics blocks a save is the service's call (setup
                # and edits are strict; ongoing health follows the Controller).
                capabilities["analytics"]["detail"] = failure
                notes.append(
                    f"Analytics (ADQL) is not working: {failure} "
                    "Controller queries are unaffected."
                )
        result["message"] = message.rstrip(".") + ". " + " ".join(notes)
        return result

    @staticmethod
    def _eum_note(inventory: eum.Inventory) -> str:
        caps = inventory.capabilities
        if all(c.status == eum.DISABLED for c in caps.values()):
            return "Browser/Mobile (EUM) discovery is off; query those apps by numeric ID."
        if inventory.complete:
            return (f"Browser (EUM) apps: {caps['browser_applications'].count}. "
                    f"Mobile: {caps['mobile_containers'].count} containers, "
                    f"{caps['mobile_children'].count} apps.")
        parts = "; ".join(
            f"{name.replace('_', ' ')}: {cap.status}" + (f" ({cap.count})" if cap.count else "")
            for name, cap in caps.items()
        )
        return (f"Browser/Mobile (EUM) discovery is incomplete — {parts}. "
                "Controller queries and numeric application IDs are unaffected.")

    # ── schema discovery ──────────────────────────────────────────────────────

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> List[Table]:
        tables = [self._build_table(name) for name in _CATALOG]
        if self.analytics_enabled:
            tables.extend(self._analytics_tables())
        # Best-effort enrichment: put the real estate into the catalog so the
        # agent sees actual app/tier names and the observed service map without
        # issuing a single query. Never fail discovery on this.
        try:
            apps = self._list_applications()
            by_name = {t.name: t for t in tables}
            if apps:
                names = ", ".join(a["name"] for a in apps[:SUMMARY_APP_LIMIT])
                more = f" (+{len(apps) - SUMMARY_APP_LIMIT} more)" if len(apps) > SUMMARY_APP_LIMIT else ""
                by_name["applications"].description += f" Present: {names}{more}."
            edges: List[dict] = []
            tier_names: List[str] = []
            for app in discovery_items(apps, 'applications', label=lambda app: app.get('name')):
                tiers = self._get(f"rest/applications/{app['id']}/tiers") or []
                tier_names.extend(f"{app['name']}/{t['name']}" for t in tiers)
                edges.extend(self._flows_for_app(app, tiers))
            if tier_names:
                shown = ", ".join(tier_names[:SUMMARY_APP_LIMIT])
                more = f" (+{len(tier_names) - SUMMARY_APP_LIMIT} more)" if len(tier_names) > SUMMARY_APP_LIMIT else ""
                by_name["tiers"].description += f" Present (app/tier): {shown}{more}."
            if edges:
                lines = [
                    f"{e['application_name']}: {e['from_tier']} -[{e['exit_type']}]-> {e['to_target']}"
                    for e in edges[:SUMMARY_EDGE_LIMIT]
                ]
                more = f" (+{len(edges) - SUMMARY_EDGE_LIMIT} more edges)" if len(edges) > SUMMARY_EDGE_LIMIT else ""
                by_name["service_flows"].description += (
                    " Observed flows: " + "; ".join(lines) + f".{more}"
                )
        except IndexingCancelled:
            raise
        except Exception:
            pass
        # Same idea for Browser/Mobile apps, kept apart so neither enrichment
        # depends on the other. A catalog refresh is an explicit refresh.
        try:
            self._describe_eum(next(t for t in tables if t.name == "eum_applications"),
                               self._eum_inventory(refresh=True))
        except IndexingCancelled:
            raise
        except Exception:
            pass
        return tables

    @staticmethod
    def _describe_eum(table: Table, inventory: eum.Inventory) -> None:
        rows = inventory.rows
        if rows:
            seen: Dict[int, str] = {}
            for r in rows:
                app_id = r["controller_application_id"]
                builds = seen.setdefault(app_id, f"{r['kind']} {r['display_name'] or '(unnamed)'} (id {app_id})")
                if r["mobile_app_id"]:
                    seen[app_id] = builds + f" [{r['platform'] or '?'} {r['package_name'] or '?'}]"
            shown = "; ".join(list(seen.values())[:SUMMARY_APP_LIMIT])
            more = f" (+{len(seen) - SUMMARY_APP_LIMIT} more)" if len(seen) > SUMMARY_APP_LIMIT else ""
            table.description += f" Present when last indexed: {shown}{more}. Query the table for the current list."
        if not inventory.complete and any(c.status != eum.DISABLED for c in inventory.capabilities.values()):
            table.description += (
                " Discovery was incomplete when last indexed ("
                + (inventory.failure_summary() or "some entries could not be matched")
                + "); check `eum_discovery_status`."
            )

    def _analytics_tables(self) -> List[Table]:
        """Catalog entries for the ADQL event types described here. Access is
        probed best-effort so an event type the key cannot read says so."""
        try:
            access = self._probe_analytics()
        except Exception:
            access = {}
        tables = []
        for name, spec in _ANALYTICS_CATALOG.items():
            desc = (
                f"{spec['desc']} Query with ADQL: "
                f'{{"table": "adql", "query": "SELECT ... FROM {name}"}}. '
                "The columns listed are suggested, commonly documented fields — not this "
                "account's verified schema; an unknown field is rejected by the service."
            )
            state = access.get(name)
            if state == "authorization":
                desc += " NOT ACCESSIBLE with the configured Analytics API key (permission denied)."
            elif state and state != "ok":
                desc += f" Access could not be checked when last indexed ({state})."
            tables.append(Table(
                name=name, description=desc,
                columns=[TableColumn(name=c, dtype=d) for c, d in spec["columns"]], pks=[], fks=[],
            ))
        tables.extend(self._analytics_view(name) for name in _ANALYTICS_VIEWS)
        return tables

    @staticmethod
    def _analytics_view(name: str) -> Table:
        spec = _ANALYTICS_VIEWS[name]
        return Table(
            name=name, description="Analytics: " + spec["desc"],
            columns=[TableColumn(name=c, dtype=d) for c, d in spec["columns"]], pks=[], fks=[],
        )

    def get_schema(self, table_name: str) -> Table:
        if self.analytics_enabled and table_name in _ANALYTICS_VIEWS:
            return self._analytics_view(table_name)
        if self.analytics_enabled and table_name in _ANALYTICS_CATALOG:
            return next(t for t in self._analytics_tables() if t.name == table_name)
        if table_name not in _CATALOG:
            raise ValueError(
                f"Unknown AppDynamics table '{table_name}'. Available: {', '.join(_CATALOG)}."
            )
        return self._build_table(table_name)

    def _build_table(self, name: str) -> Table:
        spec = _CATALOG[name]
        columns = [TableColumn(name=c, dtype=d) for c, d in spec["columns"]]
        by_name = {c.name: c for c in columns}
        fks = [
            ForeignKey(
                column=by_name[col],
                references_name=ref_table,
                references_column=TableColumn(name=ref_col, dtype="int"),
            )
            for col, ref_table, ref_col in spec["fks"]
            if col in by_name
        ]
        pks = [by_name[spec["pk"]]] if spec.get("pk") and spec["pk"] in by_name else []
        return Table(name=name, description=spec["desc"], columns=columns, pks=pks, fks=fks)

    # ── querying ──────────────────────────────────────────────────────────────

    def execute_query(self, query) -> pd.DataFrame:
        """Execute an AppDynamics query spec and return a DataFrame.

        `query` is a JSON string (or dict):
            {"table": "metric_data",                       (required)
             "application": "retail-banking",              (name or id; omit to span all apps)
             "metric_path": "Business Transaction Performance|*|*|Average Response Time (ms)",
             "duration_in_mins": 60,                       (or start_time/end_time epoch ms)
             "rollup": false,
             "params": {...},                              (extra query params, passed through)
             "limit": 500}
        """
        spec = self._parse_spec(query)
        table = spec["table"]
        limit = min(int(spec.get("limit") or DEFAULT_LIMIT), MAX_ROWS)

        if table == "applications":
            rows = self._list_applications()
            return pd.DataFrame(rows[:limit])

        # Inventory and Analytics are not per-APM-application: dispatch them
        # before application resolution (no APM list call, no APM scoping).
        if table == "eum_applications":
            return self._query_eum_applications(spec, limit)
        if table == "eum_discovery_status":
            inventory = self._eum_inventory(refresh=bool(spec.get("refresh")))
            return pd.DataFrame(inventory.status_rows(),
                                columns=["capability", "status", "count", "source", "detail"])
        if table == "adql":
            return self._query_adql(spec, limit)
        if table in _ANALYTICS_VIEWS:
            return self._query_analytics_view(table, spec, limit)

        apps = self._resolve_apps(spec.get("application"))

        if table in ("tiers", "nodes", "backends", "business_transactions"):
            path = {"tiers": "tiers", "nodes": "nodes", "backends": "backends",
                    "business_transactions": "business-transactions"}[table]
            rows = []
            for app in apps:
                for row in (self._get(f"rest/applications/{app['id']}/{path}") or []):
                    row["application_id"] = app["id"]
                    row["application_name"] = app["name"]
                    rows.append(row)
            return pd.DataFrame(rows[:limit])

        if table == "service_flows":
            rows = []
            for app in apps:
                tiers = self._get(f"rest/applications/{app['id']}/tiers") or []
                rows.extend(self._flows_for_app(app, tiers))
            return pd.DataFrame(rows[:limit])

        if table == "metric_browse":
            rows = []
            for app in apps:
                params = {"metric-path": spec.get("metric_path") or ""}
                for row in (self._get(f"rest/applications/{app['id']}/metrics", params) or []):
                    row["application_id"] = app["id"]
                    row["application_name"] = app["name"]
                    rows.append(row)
            return pd.DataFrame(rows[:limit])

        time_params = self._time_params(spec)

        if table == "metric_data":
            metric_path = spec.get("metric_path")
            if not metric_path:
                raise ValueError(
                    'metric_data requires "metric_path", e.g. '
                    '"Business Transaction Performance|*|*|Average Response Time (ms)".'
                )
            rows = []
            for app in apps:
                params = {
                    "metric-path": metric_path,
                    "rollup": "true" if spec.get("rollup") else "false",
                    **time_params,
                    **(spec.get("params") or {}),
                }
                for series in (self._get(f"rest/applications/{app['id']}/metric-data", params) or []):
                    values = series.get("metricValues") or []
                    meta = {
                        "metricId": series.get("metricId"),
                        "metricName": series.get("metricName"),
                        "metricPath": series.get("metricPath"),
                        "frequency": series.get("frequency"),
                        "application_id": app["id"],
                        "application_name": app["name"],
                    }
                    for v in values:
                        rows.append({**meta, **v})
            df = pd.DataFrame(rows[:limit])
            return df

        if table == "events":
            rows = []
            for app in apps:
                params = {
                    "event-types": spec.get("event_types") or DEFAULT_EVENT_TYPES,
                    "severities": spec.get("severities") or DEFAULT_EVENT_SEVERITIES,
                    **time_params,
                    **(spec.get("params") or {}),
                }
                for row in (self._get(f"rest/applications/{app['id']}/events", params) or []):
                    row["application_name"] = app["name"]
                    rows.append(row)
            return pd.DataFrame(rows[:limit])

        if table == "health_rule_violations":
            rows = []
            for app in apps:
                params = {**time_params, **(spec.get("params") or {})}
                for row in (self._get(
                    f"rest/applications/{app['id']}/problems/healthrule-violations", params
                ) or []):
                    row["application_name"] = app["name"]
                    rows.append(row)
            return pd.DataFrame(rows[:limit])

        if table == "snapshots":
            rows = []
            for app in apps:
                rows.extend(self._snapshot_segments(app, spec, time_params))
            return pd.DataFrame(rows[:limit])

        if table == "snapshot_exit_calls":
            rows = []
            for app in apps:
                for segment in self._snapshot_segments(app, spec, time_params, exit_calls=True):
                    rows.extend(snap.exit_call_rows(segment, app["name"]))
            df = pd.DataFrame(rows[:limit], columns=list(snap.EXIT_CALL_COLUMNS))
            df.attrs["truncated"] = len(rows) > limit
            return df

        if table == "snapshot_call_graph":
            return self._query_call_graph(self._one_app(apps, table), spec, time_params, limit)

        if table == "snapshot_hotspots":
            return self._query_hotspots(self._one_app(apps, table), spec, time_params, limit)

        raise ValueError(f"Unhandled AppDynamics table '{table}'.")

    def _query_eum_applications(self, spec: dict, limit: int) -> pd.DataFrame:
        if not self.eum_discovery:
            raise ValueError(
                "Browser/Mobile (EUM) discovery is turned off for this AppDynamics connection. "
                "Query those apps by their numeric application ID (metric_browse / metric_data), "
                "or ask an admin to turn discovery on in the connection settings."
            )
        inventory = self._eum_inventory(refresh=bool(spec.get("refresh")))
        if not inventory.usable:
            # Nothing could be read: that is a failure with a reason, not
            # "there are no Browser or Mobile apps".
            raise RuntimeError(
                "AppDynamics Browser/Mobile (EUM) discovery failed — "
                + inventory.failure_summary()
                + ". This says nothing about whether such apps exist. Numeric application IDs "
                "you already know still work with metric_browse and metric_data."
            )
        df = pd.DataFrame(inventory.table_rows(limit), columns=list(eum.COLUMNS))
        df.attrs["discovery"] = inventory.status_rows()
        return df

    # ── snapshots ─────────────────────────────────────────────────────────────

    def _snapshot_segments(self, app: dict, spec: dict, time_params: dict,
                           exit_calls: bool = False) -> List[dict]:
        """Snapshot segments of one application from the documented REST API.

        Without a `request_guid` only the first segment of each snapshot is
        listed (unless `first_in_chain` is false); with one, every segment of
        that snapshot, since that is what "open this snapshot" means.
        """
        params = {**time_params, **(spec.get("params") or {})}
        guid = spec.get("request_guid")
        if guid:
            params["guids"] = str(guid)
        elif spec.get("first_in_chain") is not False and not exit_calls:
            params.setdefault("first-in-chain", "true")
        if exit_calls:
            params["need-exit-calls"] = "true"
        rows = self._get(f"rest/applications/{app['id']}/request-snapshots", params) or []
        out = []
        for row in rows:
            if isinstance(row, dict):
                row["application_name"] = app["name"]
                out.append(row)
        return out

    @staticmethod
    def _one_app(apps: List[dict], table: str) -> dict:
        if len(apps) != 1:
            raise ValueError(f'`{table}` reads one application: give "application" (a name or an ID).')
        return apps[0]

    def _call_graph(self, segment: dict, app: dict) -> Tuple[List[dict], bool]:
        """The call graph of one segment, through the Controller UI's route."""
        try:
            time_range = snap.graph_time_range(segment.get("serverStartTime"))
        except ValueError as e:
            raise RuntimeError(f"AppDynamics call graph: {e}.")
        status, payload = self._restui_fetch(
            snap.CALL_GRAPH_PATH, {"rsdId": segment.get("id"), "timeRange": time_range})
        if status == eum.OK:
            try:
                return snap.call_graph_rows(payload, segment, app["name"])
            except ValueError:
                status = eum.MALFORMED
        raise RuntimeError(
            f"AppDynamics could not return the call graph of snapshot segment {segment.get('id')} "
            f"({status}: {eum._WHY.get(status, status)}). Call graphs are read from a route the "
            "Controller UI uses, which this Controller or this identity may not allow. This is not "
            "'no call graph'. `snapshots` and `snapshot_exit_calls` use the documented API and "
            "still work."
        )

    def _query_call_graph(self, app: dict, spec: dict, time_params: dict, limit: int) -> pd.DataFrame:
        guid = spec.get("request_guid")
        if not guid:
            raise ValueError(
                '`snapshot_call_graph` needs "request_guid": the requestGUID of one row of `snapshots`.')
        segments = self._snapshot_segments(app, spec, time_params)
        if not segments:
            raise ValueError(
                f"No snapshot with requestGUID '{guid}' in the time range. Snapshots are looked up "
                "within the window: pass the start_time/end_time (or duration_in_mins) it was listed with."
            )
        wanted = spec.get("segment_id")
        if wanted is not None:
            segments = [s for s in segments if str(s.get("id")) == str(wanted)]
            if not segments:
                raise ValueError(f"Snapshot '{guid}' has no segment with id {wanted}.")
        captured = [s for s in segments if s.get("hasDeepDiveData") or wanted is not None]
        rows: List[dict] = []
        cut = len(captured) > snap.MAX_SEGMENTS
        for segment in captured[:snap.MAX_SEGMENTS]:
            graph, graph_cut = self._call_graph(segment, app)
            rows.extend(graph)
            cut = cut or graph_cut
        df = pd.DataFrame(rows[:limit], columns=list(snap.CALL_GRAPH_COLUMNS))
        df.attrs["truncated"] = cut or len(rows) > limit
        df.attrs["segments"] = len(segments)
        df.attrs["segments_with_call_graph"] = len(captured)
        if not captured:
            df.attrs["note"] = "AppDynamics captured no call graph for this snapshot (hasDeepDiveData is false)."
        return df

    def _query_hotspots(self, app: dict, spec: dict, time_params: dict, limit: int) -> pd.DataFrame:
        try:
            wanted = int(spec.get("max_snapshots") or snap.DEFAULT_HOTSPOT_SNAPSHOTS)
        except (TypeError, ValueError):
            raise ValueError('"max_snapshots" must be a number.')
        wanted = max(1, min(wanted, snap.MAX_HOTSPOT_SNAPSHOTS))
        # Every segment, not just the first of each snapshot: the slow method
        # may be in a downstream tier.
        segments = self._snapshot_segments(app, {**spec, "first_in_chain": False}, time_params)
        captured = sorted(
            (s for s in segments if s.get("hasDeepDiveData")),
            key=lambda s: -(s.get("timeTakenInMilliSecs") or 0),
        )
        graphs = [self._call_graph(segment, app)[0] for segment in captured[:wanted]]
        rows = snap.hotspot_rows(graphs, app["name"])
        df = pd.DataFrame(rows[:limit], columns=list(snap.HOTSPOT_COLUMNS))
        df.attrs["segments_examined"] = len(graphs)
        df.attrs["segments_with_call_graph"] = len(captured)
        df.attrs["truncated"] = len(rows) > limit
        if not captured:
            df.attrs["note"] = "No snapshot in the window has a captured call graph."
        return df

    # ── analytics ─────────────────────────────────────────────────────────────

    def _adql_rows(self, events, query: str, window: tuple, limit: int = 1_000):
        # Queries this client writes itself go through the same check as
        # one the caller wrote: one read-only statement, nothing else.
        return events.query(validate_adql(query), window[0], window[1], limit)

    def _query_analytics_view(self, table: str, spec: dict, limit: int) -> pd.DataFrame:
        events = self._analytics()
        if table == "analytics_event_types":
            return pd.DataFrame(event_type_rows()[:limit], columns=list(EVENT_TYPE_COLUMNS))

        window = resolve_window(spec, time.time(), DEFAULT_DURATION_MINS)
        attrs = {"window": {"start_time": window[0], "end_time": window[1]}}

        if table == "analytics_fields":
            query = describe_query(spec.get("event_type"))
            event_type = query.rsplit(" ", 1)[-1]
            try:
                # One row is asked for and none is kept: only the reply's
                # description of its columns is used.
                result = self._adql_rows(events, query, window, 1)
            except AnalyticsError as e:
                if e.category != "malformed":
                    raise
                raise RuntimeError(
                    f"AppDynamics Analytics returned no field list for '{event_type}'. The fields "
                    "are read from one event in the window: widen it with duration_in_mins, or "
                    "check the event type name against analytics_event_types."
                )
            rows = [{"event_type": event_type, **f} for f in result.fields]
            df = pd.DataFrame(rows[:limit], columns=list(EVENT_FIELD_COLUMNS))

        elif table == "mobile_crash_groups":
            result = self._adql_rows(events, mobile.crash_groups_query(spec), window)
            df = pd.DataFrame(mobile.crash_group_rows(result.rows)[:limit],
                              columns=list(mobile.CRASH_GROUP_COLUMNS))
            attrs["truncated"] = result.truncated

        elif table == "mobile_crash_breakdown":
            dimension = mobile.breakdown_dimension(spec)
            crash_query, session_query = mobile.breakdown_queries(spec)
            crashes = self._adql_rows(events, crash_query, window)
            sessions, truncated = None, crashes.truncated
            if session_query:
                try:
                    counted = self._adql_rows(events, session_query, window)
                    sessions, truncated = counted.rows, truncated or counted.truncated
                except AnalyticsError as e:
                    attrs["sessions"] = e.category
            df = pd.DataFrame(mobile.breakdown_rows(dimension, crashes.rows, sessions)[:limit],
                              columns=list(mobile.BREAKDOWN_COLUMNS))
            attrs["truncated"] = truncated

        else:  # mobile_app_scorecard
            parts, states, first_error, truncated = {}, {}, None, False
            for name, query in mobile.scorecard_queries(spec).items():
                try:
                    result = self._adql_rows(events, query, window)
                    parts[name], states[name] = result.rows, "ok"
                    truncated = truncated or result.truncated
                except AnalyticsError as e:
                    parts[name], states[name] = None, e.category
                    first_error = first_error or e
            if first_error is not None and all(rows is None for rows in parts.values()):
                raise first_error
            df = pd.DataFrame(mobile.scorecard_rows(parts)[:limit], columns=list(mobile.SCORECARD_COLUMNS))
            attrs["parts"] = states
            attrs["truncated"] = truncated

        df.attrs.update(attrs)
        return df

    def _query_adql(self, spec: dict, limit: int) -> pd.DataFrame:
        events = self._analytics()
        adql = validate_adql(spec.get("query"))
        start_ms, end_ms = resolve_window(spec, time.time(), DEFAULT_DURATION_MINS)
        result = events.query(adql, start_ms, end_ms, limit)
        # Two selected expressions can share a label; a DataFrame needs
        # distinct column names to be usable downstream.
        columns, seen = [], {}
        for label in result.columns:
            seen[label] = seen.get(label, 0) + 1
            columns.append(label if seen[label] == 1 else f"{label}_{seen[label]}")
        df = pd.DataFrame(result.rows, columns=columns)
        df.attrs["truncated"] = result.truncated
        df.attrs["window"] = {"start_time": start_ms, "end_time": end_ms}
        return df

    # ── helpers ───────────────────────────────────────────────────────────────

    def _list_applications(self) -> List[dict]:
        if self._apps_cache is not None and time.time() - self._apps_cache_at < APP_CACHE_TTL:
            return self._apps_cache
        apps = list(self._get("rest/applications") or [])
        self._apps_cache = apps
        self._apps_cache_at = time.time()
        return apps

    def _resolve_apps(self, application) -> List[dict]:
        """Resolve the spec's `application` (name or id) to app dicts; when
        omitted, span every visible application (the all-services case).

        `/rest/applications` lists APM business applications only. Browser
        (EUM) and Mobile apps are separate controller applications that the
        list never returns, yet their numeric IDs work on the per-application
        endpoints (`metric-data`, `metrics`). So a listed id or name resolves
        through the list, and an unlisted numeric ID goes to the controller
        as-is: the controller, not the APM list, decides whether it exists.
        """
        apps = self._list_applications()
        if application in (None, "", "*", "all"):
            return apps
        wanted = str(application).strip()
        for app in apps:
            if str(app.get("id")) == wanted or app.get("name") == wanted:
                return [app]
        app_id = self._numeric_app_id(application)
        if app_id is not None:
            return [{"id": app_id, "name": str(app_id)}]
        names = ", ".join(a["name"] for a in apps[:SUMMARY_APP_LIMIT])
        more = f" (+{len(apps) - SUMMARY_APP_LIMIT} more)" if len(apps) > SUMMARY_APP_LIMIT else ""
        raise ValueError(
            f"AppDynamics application '{application}' not found among the "
            f"{len(apps)} APM applications visible: {names or '(none)'}{more}. "
            "Browser (EUM) and Mobile apps are not in that list: pass their "
            "numeric application ID instead of a name (the `eum_applications` "
            "table lists them as controller_application_id)."
        )

    @staticmethod
    def _numeric_app_id(application) -> int | None:
        """A positive integer application ID (int or digit string), else None."""
        if isinstance(application, bool):
            return None
        if isinstance(application, int):
            return application if application > 0 else None
        text = str(application).strip()
        if text.isascii() and text.isdigit() and int(text) > 0:
            return int(text)
        return None

    def _time_params(self, spec: dict) -> Dict[str, str]:
        start = spec.get("start_time")
        end = spec.get("end_time")
        if start and end:
            return {
                "time-range-type": "BETWEEN_TIMES",
                "start-time": str(int(start)),
                "end-time": str(int(end)),
            }
        duration = int(spec.get("duration_in_mins") or DEFAULT_DURATION_MINS)
        return {
            "time-range-type": "BEFORE_NOW",
            "duration-in-mins": str(duration),
        }

    def _flows_for_app(self, app: dict, tiers: List[dict]) -> List[dict]:
        """Derive service-map edges for one app from External Calls metric names."""
        edges: List[dict] = []
        tier_names = {t["name"] for t in tiers}
        for tier in tiers[:FLOW_TIER_LIMIT]:
            path = f"Overall Application Performance|{tier['name']}|External Calls"
            try:
                children = self._get(
                    f"rest/applications/{app['id']}/metrics", {"metric-path": path}
                ) or []
            except RuntimeError:
                continue  # tier without external calls (or no branch) — skip
            for child in children:
                name = child.get("name") or ""
                exit_type, target = self._parse_external_call(name)
                if not target:
                    continue
                edges.append({
                    "from_tier": tier["name"],
                    "to_target": target,
                    "to_type": "tier" if target in tier_names else "backend",
                    "exit_type": exit_type,
                    "metric_name": name,
                    "application_id": app["id"],
                    "application_name": app["name"],
                })
        return edges

    @staticmethod
    def _parse_external_call(name: str) -> Tuple[str, Optional[str]]:
        """'Call-HTTP to Discovered backend call "X"' → ("HTTP", "X")."""
        m = _EXTERNAL_CALL_RE.match(name.strip())
        if not m:
            return ("", None)
        exit_type = m.group("exit").strip()
        if exit_type.lower().startswith("call-"):
            exit_type = exit_type[5:]
        return (exit_type, m.group("target").strip())

    def _parse_spec(self, query) -> dict:
        if isinstance(query, dict):
            spec = query
        else:
            try:
                spec = json.loads(query)
            except (TypeError, json.JSONDecodeError):
                raise ValueError(
                    "AppDynamics query must be a JSON object like "
                    '{"table": "metric_data", "application": "myapp", '
                    '"metric_path": "...", "duration_in_mins": 60} — got: '
                    f"{str(query)[:200]}"
                )
        if not isinstance(spec, dict) or not spec.get("table"):
            raise ValueError('AppDynamics query spec must include a "table" key.')
        known = set(_CATALOG) | set(_ANALYTICS_VIEWS) | {"metric_browse", "eum_discovery_status", "adql"}
        if spec["table"] in _ANALYTICS_CATALOG:
            raise ValueError(
                f"'{spec['table']}' is an Analytics event type: query it with ADQL, "
                f'{{"table": "adql", "query": "SELECT ... FROM {spec["table"]}"}}.'
            )
        if spec["table"] not in known:
            raise ValueError(
                f"Unknown AppDynamics table '{spec['table']}'. Available: "
                f"{', '.join(sorted(known))}."
            )
        return spec

    # ── prompts ───────────────────────────────────────────────────────────────

    def prompt_schema(self):
        return ServiceFormatter(self.get_schemas()).table_str

    def system_prompt(self):
        text = self._SYSTEM_PROMPT
        if self.analytics_enabled:
            text += self._ANALYTICS_PROMPT
        return text

    _SYSTEM_PROMPT = """
        ## AppDynamics Integration
        Query AppDynamics via `execute_query(query)` where `query` is a JSON string:

        ```json
        {"table": "metric_data",
         "application": "retail-banking",
         "metric_path": "Business Transaction Performance|*|*|Average Response Time (ms)",
         "duration_in_mins": 60,
         "rollup": false,
         "limit": 500}
        ```

        - `table` (required): one of applications, eum_applications, tiers,
          nodes, backends, business_transactions, service_flows, metric_data,
          events, health_rule_violations, snapshots — plus metric_browse to
          explore the metric tree.
        - `application` (optional): app name or id. OMIT it to span every
          visible APM application (use this for estate-wide questions and the
          full service map). The `applications` table lists APM business
          applications only; Browser (EUM) and Mobile apps are not in it, so
          query those by their NUMERIC application ID (a name will not
          resolve). Spanning all applications never includes them.

        BROWSER (EUM) AND MOBILE APPS:
        - `{"table": "eum_applications"}` lists them live — always read it
          rather than relying on a remembered or pasted list of IDs (add
          `"refresh": true` right after an app was created). One row per
          Browser app and per Mobile build (platform + package).
        - Use `controller_application_id` as `application`. For Mobile that
          is the container's ID, shared by its iOS/Android builds;
          `mobile_app_id` is NOT an application ID — never query with it.
        - Find metric paths by browsing, not guessing: `metric_browse` with
          `"metric_path": "End User Experience"` (Browser) or `"Mobile"`,
          then descend. Mobile leaves sit under platform and package, e.g.
          `Mobile|Apps|iOS|<package>|...`; spelling comes from the controller.
        - Totals: add LEAF series only. A metric higher in the tree (e.g.
          directly under `Mobile`) already aggregates the builds below it —
          adding both double counts. With `rollup: true`, `sum` is the total
          over the window and `value` the average; do not convert one into
          the other.
        - An app that is listed but returns no series has NO DATA for the
          window: report that, not zero, and not a permission problem.
        - `coverage` other than 'complete', or an error from
          `eum_applications`, means the inventory is incomplete — even when
          every app row looks fine or there are no app rows at all. Rows
          with kind='coverage_gap' name the part that is missing and why
          (denied, unsupported, malformed, unavailable, partial); they are
          not apps: exclude them from counts and never query their IDs.
          A gap named 'row_limit' (discovery_status 'truncated') means the
          row limit left apps out: `total_apps` on every row is how many
          there are, so query again with a `limit` above it (the row says
          which) before totalling anything.
          `{"table": "eum_discovery_status"}` has the same per part. Any
          total over a partial inventory is a partial total: say so and say
          what is missing; do not conclude that no such apps exist. Known
          numeric IDs still work.
        - Time ranges: `duration_in_mins` (default 60, relative to now) or
          `start_time`/`end_time` in EPOCH MILLISECONDS. Timestamps in
          results (eventTime, startTimeInMillis, ...) are epoch millis:
          convert with `pd.to_datetime(df[col], unit="ms")`.
        - `limit` (optional): max rows, default 500.

        THE SERVICE MAP / topology:
        - `service_flows` returns the dependency edge list: from_tier →
          to_target with exit_type (HTTP/JDBC/JMS/...) and to_type
          ('tier' = internal call to another tier, 'backend' = external
          dependency). Build the topology by combining `tiers` (graph nodes)
          + `backends` (leaf nodes) + `service_flows` (edges); aggregate and
          join in pandas. Omit `application` to map the whole estate.
        - An edge appears only if calls actually occurred in the metric
          retention window (observed topology, like AppD's own flow map).

        METRICS (`metric_data`):
        - `metric_path` is pipe-delimited; '*' wildcards one segment. The
          most useful roots:
          - `Business Transaction Performance|Business Transactions|<tier>|<bt>|<metric>`
            with metrics like `Average Response Time (ms)`, `Calls per Minute`,
            `Errors per Minute` (wildcard tier/bt: `...|Business Transactions|*|*|Calls per Minute`)
          - `Overall Application Performance|<tier>|<metric>` — per-tier totals
          - `Overall Application Performance|<tier>|External Calls|<edge>|<metric>` —
            per-dependency traffic (edge weights for the service map)
          - `Application Infrastructure Performance|<tier>|Hardware Resources|CPU|%Busy`
          - Browser (EUM) apps: `End User Experience|...`; Mobile apps:
            `Mobile|...` — query these with the app's numeric ID and use
            `metric_browse` to discover the branches under each root.
        - `rollup=true` → one aggregated row per metric; `rollup=false` →
          the time series.
        - Use `metric_browse` with a partial `metric_path` to discover what
          exists under a branch.

        EVENTS / HEALTH:
        - `events` needs `event_types` + `severities` (sensible defaults are
          applied). severity values: INFO, WARN, ERROR.
        - `health_rule_violations` returns open + resolved incidents in the
          window; endTimeInMillis is -1 while still open.
        - `snapshots` returns slow/error request captures (userExperience:
          NORMAL/SLOW/VERY_SLOW/ERROR/STALL; the error flag is spelled
          `errorOccured`). Each row is one segment: `id` is the segment id,
          `requestGUID` the snapshot, `hasDeepDiveData` whether a call graph
          was captured. Add `"request_guid": "<guid>"` for every segment of
          one snapshot.

        INSIDE A SNAPSHOT (why was this request slow?):
        - `{"table": "snapshot_exit_calls", "application": "...",
            "request_guid": "<guid>"}`: its outbound calls, one row each
          (`detail` is the SQL text or URL, `time_ms` the time). Without
          `request_guid` it covers every snapshot in the window: group by
          `detail` to rank slow queries.
        - `{"table": "snapshot_call_graph", "application": "...",
            "request_guid": "<guid>"}`: the method-level call graph, one row
          per call in call order (`parent` points at the caller's `node`;
          `self_ms` is the method's own time, `total_ms` includes callees).
          An empty result with `df.attrs["note"]` means AppDynamics captured
          no call graph for it.
        - `{"table": "snapshot_hotspots", "application": "...",
            "duration_in_mins": 60, "max_snapshots": 5}`: the methods
          (kind 'method') and outbound calls (kind 'exit_call') where the
          slowest snapshots spent their time, slowest first. It samples a
          few snapshots (`df.attrs["segments_examined"]`): say how many.
        - Use the window the snapshot was listed with: a snapshot outside
          the time range is not found.
        - Call graphs come from a route the Controller UI uses. If it is
          refused, the error says so: report that call graphs are not
          available on this connection, and fall back to
          `snapshot_exit_calls`. Never read that error as "no slow methods".

        Examples:
        ```python
        # Full-estate service map (all applications)
        df = client.execute_query('{"table": "service_flows"}')
        # Slowest business transactions in one app, last hour
        df = client.execute_query('{"table": "metric_data", "application": "retail-banking", "metric_path": "Business Transaction Performance|Business Transactions|*|*|Average Response Time (ms)", "duration_in_mins": 60, "rollup": true}')
        # Open health-rule violations across the estate, last 24h
        df = client.execute_query('{"table": "health_rule_violations", "duration_in_mins": 1440}')
        ```
        Aggregate by fetching rows and grouping in pandas.
        """

    _ANALYTICS_PROMPT = """
        ANALYTICS (ADQL) — enabled on this connection:
        - `{"table": "adql", "query": "SELECT ... FROM <event type>",
            "start_time": <epoch ms>, "end_time": <epoch ms>, "limit": 100}`
          runs ONE read-only ADQL statement against the Events Service.
          Any event type of the account can be read. Documented names:
          transactions, logs, browser_records, session_records (Browser
          Sessions), mobile_snapshots (Mobile Requests),
          mobile_session_records, mobile_crash_reports,
          synth_session_records, plus the account's custom event names.
          Use these internal names, not the UI labels. Only browser_records
          and mobile_snapshots are listed as tables; for the others, a field
          or type the service does not have comes back as a query error,
          which is not "no data".
        - Set the window with start_time/end_time or duration_in_mins
          (default 60), never with SINCE/UNTIL in the text. `application`
          does not apply.
        - Aggregate in ADQL, e.g.
          `SELECT mobileappname, mobileappversion, count(*) FROM mobile_snapshots`.
        - Do not guess event type or field names:
          `{"table": "analytics_event_types"}` lists the documented types,
          and `{"table": "analytics_fields", "event_type": "transactions"}`
          the fields this account has for one (names and types, read from
          one event in the window). Check fields before writing ADQL over a
          type that is not listed as a table.
        - Mobile crashes and app health (these run ADQL for you; optional
          `"app_key"` or `"mobile_app_name"` narrows to one app):
          `{"table": "mobile_crash_groups"}`: crashes by crash signature;
          `{"table": "mobile_crash_breakdown", "by": "mobileappversion"}`:
          crashes by version, device model, OS version, carrier, connection
          type, country or platform, with crashes per session where sessions
          can be counted (an empty rate is unknown, not zero);
          `{"table": "mobile_app_scorecard"}`: requests, average request
          time, HTTP errors and crashes per app and platform. A
          `coverage` of 'partial' means a part could not be read
          (`df.attrs["parts"]` says which): its columns are empty, not zero.
        - These are RECORDED EVENTS, a different measure from Controller
          metrics (metric_data): label them as such and do not reconcile one
          against the other. Apps with no events in the window are simply
          absent, so an ADQL result is never the list of monitored apps —
          that is `eum_applications`.
        - One query returns at most 1,000 rows, whatever `limit` asks for.
          `df.attrs["truncated"]` is True when more rows may have matched
          than were returned (including any full page): aggregate in ADQL or
          narrow the window instead of treating such a result as complete.
        """


# Alias so dynamic naming and the explicit client_path both resolve.
AppDynamicsClient = AppDynamicsClient
