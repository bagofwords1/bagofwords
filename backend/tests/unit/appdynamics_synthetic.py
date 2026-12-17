"""Synthetic AppDynamics estate + a strict in-memory transport.

Shared by the EUM-discovery and Analytics (ADQL) unit tests. Nothing here
comes from a real controller: hosts are the reserved ``*.invalid`` names, the
"greenhouse" estate is invented, and the clock is pinned to
2030-01-01T01:00:00Z.

The transport is strict on purpose. A route is one exact (method, URL); a
request to anything else is recorded in ``unexpected`` and raises, and the
``transport`` fixture fails the test at teardown if any were seen — the
clients catch broad exceptions in places, so the raise alone could be
swallowed. A lenient "any URL ending in ..." fake would let a request to the
wrong host or the wrong application ID pass.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest
import requests

CONTROLLER = "https://controller.invalid"
EVENTS = "https://events.invalid"
NOW_S = 1893459600            # 2030-01-01T01:00:00Z
HOUR_START_MS = 1893456000000
HOUR_END_MS = 1893459600000

ALL_TYPES_URL = f"{CONTROLLER}/controller/restui/applicationManagerUiBean/getApplicationsAllTypes"
MOBILE_URL = f"{CONTROLLER}/controller/restui/eumApplications/getAllMobileApplicationsData"
BROWSER_FALLBACK_URL = f"{CONTROLLER}/controller/restui/eumApplications/getAllEumApplicationsData"
APPS_URL = f"{CONTROLLER}/controller/rest/applications"
TOKEN_URL = f"{CONTROLLER}/controller/api/oauth/access_token"
EVENTS_QUERY_URL = f"{EVENTS}/events/query"

PAGE_PATH = "End User Experience|App|Page Requests per Minute"
AJAX_PATH = "End User Experience|App|AJAX Requests per Minute"


class Response:
    def __init__(self, payload: Any = None, status: int = 200, text: Optional[str] = None,
                 headers: Optional[dict] = None):
        self._payload = payload
        self.status_code = status
        self.text = text if text is not None else json.dumps(payload)
        self.headers = headers or {}
        self.closed = False

    @property
    def content(self) -> bytes:
        return self.text.encode("utf-8")

    def iter_content(self, chunk_size: int = 65536):
        data = self.content
        for i in range(0, len(data), chunk_size):
            yield data[i:i + chunk_size]

    def json(self):
        return json.loads(self.text)

    def close(self):
        self.closed = True


class Queue:
    """Responses consumed in order; the last one repeats."""

    def __init__(self, *items):
        self.items = list(items)

    def next(self):
        return self.items.pop(0) if len(self.items) > 1 else self.items[0]


@dataclass
class Call:
    session: int
    method: str
    url: str
    params: dict
    headers: dict
    auth: Optional[Tuple[str, str]]
    data: Any
    kwargs: dict = field(default_factory=dict)

    @property
    def body(self) -> str:
        if isinstance(self.data, bytes):
            return self.data.decode("utf-8")
        return "" if self.data is None else str(self.data)

    def everything(self) -> str:
        """Every byte the request put on the wire, for leak assertions."""
        return json.dumps([self.url, self.params, self.headers, self.auth, self.body], default=str)


class StrictTransport:
    def __init__(self):
        self.routes: Dict[Tuple[str, str], Any] = {}
        self.calls: List[Call] = []
        self.unexpected: List[Call] = []
        self.sessions = 0

    # -- scripting ---------------------------------------------------------
    def route(self, method: str, url: str, result: Any) -> "StrictTransport":
        """``result``: a JSON payload, a ``Response``, an exception to raise,
        a ``Queue`` of those, or a callable taking the ``Call``."""
        self.routes[(method, url)] = result
        return self

    def get(self, url: str, result: Any) -> "StrictTransport":
        return self.route("GET", url, result)

    def post(self, url: str, result: Any) -> "StrictTransport":
        return self.route("POST", url, result)

    # -- inspection --------------------------------------------------------
    def to(self, prefix: str, method: Optional[str] = None) -> List[Call]:
        return [c for c in self.calls if c.url.startswith(prefix) and (method is None or c.method == method)]

    def count(self, url: str) -> int:
        return len([c for c in self.calls if c.url == url])

    # -- the requests boundary --------------------------------------------
    def session_factory(self, *args, **kwargs):
        self.sessions += 1
        transport, session_id = self, self.sessions

        class _Session:
            def get(self, url, **kw):
                return transport._request(session_id, "GET", url, **kw)

            def post(self, url, **kw):
                return transport._request(session_id, "POST", url, **kw)

            def close(self):
                pass

        return _Session()

    def _request(self, session_id, method, url, params=None, headers=None, auth=None,
                 data=None, **kwargs):
        call = Call(session_id, method, url.split("?")[0], dict(params or {}), dict(headers or {}),
                    auth, data, kwargs)
        self.calls.append(call)
        if "?" in url:
            raise AssertionError(f"query string must go through params: {url}")
        key = (method, call.url)
        if key not in self.routes:
            self.unexpected.append(call)
            raise AssertionError(f"unexpected outbound request: {method} {url}")
        result = self.routes[key]
        if isinstance(result, Queue):
            result = result.next()
        if callable(result) and not isinstance(result, type):
            result = result(call)
        if isinstance(result, BaseException):
            raise result
        return result if isinstance(result, Response) else Response(result)


@pytest.fixture
def transport(monkeypatch):
    t = StrictTransport()
    import importlib

    for name in ("appdynamics_client", "appdynamics_events"):
        try:
            module = importlib.import_module(f"app.data_sources.clients.{name}")
        except ModuleNotFoundError:
            continue  # the test then fails on the missing capability itself
        monkeypatch.setattr(module, "pinned_session", t.session_factory)
    yield t
    assert not t.unexpected, "unexpected outbound requests: " + ", ".join(
        f"{c.method} {c.url}" for c in t.unexpected
    )


@pytest.fixture
def clock(monkeypatch):
    """A controllable clock pinned to the fixture's "now"."""

    class _Clock:
        now = float(NOW_S)

        def advance(self, seconds: float):
            self.now += seconds

    c = _Clock()
    monkeypatch.setattr("app.data_sources.clients.appdynamics_client.time.time", lambda: c.now)
    return c


# ── the estate ────────────────────────────────────────────────────────────────

@dataclass
class MobileChild:
    mobile_app_id: int
    platform: str
    package: str
    hourly_sum: Optional[int]      # None = no series
    value: Optional[int] = None


@dataclass
class MobileContainer:
    id: int
    name: str
    children: List[MobileChild]
    parent_aggregate: Optional[int] = None


@dataclass
class BrowserApp:
    id: int
    name: str
    page_sum: Optional[int] = None  # None = no series at all (inactive)
    ajax_sum: Optional[int] = None


@dataclass
class Estate:
    apm: List[dict]
    browser: List[BrowserApp]
    mobile: List[MobileContainer]

    @property
    def leaf_total(self) -> int:
        total = sum((b.page_sum or 0) + (b.ajax_sum or 0) for b in self.browser)
        return total + sum(c.hourly_sum or 0 for m in self.mobile for c in m.children)

    @property
    def child_ids(self) -> set:
        return {c.mobile_app_id for m in self.mobile for c in m.children}

    @property
    def controller_ids(self) -> set:
        return {b.id for b in self.browser} | {m.id for m in self.mobile}


def greenhouse() -> Estate:
    """The plan's fixture: expected leaf total 1,440; with the Field Kit
    parent aggregate wrongly added, 1,860."""
    return Estate(
        apm=[{"id": 7101, "name": "Sensor Relay"}, {"id": 7102, "name": "Climate Engine"}],
        browser=[BrowserApp(8201, "Canopy Viewer", 600, 300), BrowserApp(8202, "Archive Viewer")],
        mobile=[
            MobileContainer(9301, "Field Kit", [
                MobileChild(9401, "iOS", "org.example.sprout", 180, 3),
                MobileChild(9402, "Android", "org.example.sprout", 240, 4),
            ], parent_aggregate=420),
            MobileContainer(9302, "Vent Monitor", [
                MobileChild(9403, "Android", "org.example.vent", 120, 2),
            ]),
        ],
    )


def orchard() -> Estate:
    """Same shape, disjoint IDs, other names and volumes — a lookup table
    keyed on the greenhouse values cannot pass both."""
    return Estate(
        apm=[{"id": 311, "name": "Irrigation Core"}, {"id": 312, "name": "Frost Guard"}],
        browser=[BrowserApp(5120, "Dormant Portal"), BrowserApp(5110, "Grove Console", 77, 13)],
        mobile=[
            MobileContainer(6620, "Picker Pad", [
                MobileChild(41, "Android", "net.example.picker", 9, 1),
            ]),
            MobileContainer(6610, "Scout", [
                MobileChild(43, "Android", "net.example.scout", 50, 5),
                MobileChild(42, "iOS", "net.example.scout", 31, 2),
            ], parent_aggregate=81),
        ],
    )


ESTATES = {"greenhouse": greenhouse, "orchard": orchard}


def all_types_payload(estate: Estate, reverse: bool = False) -> dict:
    order = (lambda xs: list(reversed(xs))) if reverse else list
    return {
        "apmApplications": order(estate.apm),
        "eumWebApplications": order([{"id": b.id, "name": b.name} for b in estate.browser]),
        "mobileAppContainers": order([{"id": m.id, "name": m.name} for m in estate.mobile]),
    }


def mobile_payload(estate: Estate, reverse: bool = False) -> list:
    order = (lambda xs: list(reversed(xs))) if reverse else list
    return order([
        {"applicationId": m.id, "children": order([
            {"mobileAppId": c.mobile_app_id, "platform": c.platform, "name": c.package}
            for c in m.children
        ])}
        for m in estate.mobile
    ])


def _series(path: str, total: int, value: Optional[int] = None) -> list:
    return [{
        "metricId": abs(hash(path)) % 100000, "metricName": path.split("|")[-1], "metricPath": path,
        "frequency": "SIXTY_MIN",
        "metricValues": [{"startTimeInMillis": HOUR_START_MS, "value": value if value is not None else total // 60,
                          "min": 0, "max": total, "sum": total, "count": 60}],
    }]


def install_controller(transport: StrictTransport, estate: Estate, *, reverse: bool = False,
                       discovery: bool = True) -> None:
    """Script the controller for ``estate``: the public APM list (EUM apps
    are never in it), the two discovery responses, and the metric tree."""
    transport.get(APPS_URL, list(estate.apm))
    if discovery:
        transport.get(ALL_TYPES_URL, lambda call: all_types_payload(estate, reverse))
        transport.get(MOBILE_URL, lambda call: mobile_payload(estate, reverse))

    for app in estate.apm:
        base = f"{APPS_URL}/{app['id']}"
        transport.get(f"{base}/tiers", [{"id": app["id"] * 10, "name": "core", "numberOfNodes": 1}])
        transport.get(f"{base}/metrics", [])       # EUM branches of an APM app are empty
        transport.get(f"{base}/metric-data", [])

    for b in estate.browser:
        base = f"{APPS_URL}/{b.id}"

        def browser_data(call, b=b):
            path = call.params.get("metric-path")
            if path == PAGE_PATH and b.page_sum is not None:
                return _series(path, b.page_sum)
            if path == AJAX_PATH and b.ajax_sum is not None:
                return _series(path, b.ajax_sum)
            return []

        def browser_browse(call, b=b):
            path = call.params.get("metric-path") or ""
            if path == "":
                return [{"name": "End User Experience", "type": "folder"}]
            if path == "End User Experience":
                return [{"name": "App", "type": "folder"}]
            if path == "End User Experience|App" and b.page_sum is not None:
                return [{"name": "Page Requests per Minute", "type": "leaf"},
                        {"name": "AJAX Requests per Minute", "type": "leaf"}]
            return []

        transport.get(f"{base}/metric-data", browser_data)
        transport.get(f"{base}/metrics", browser_browse)

    for m in estate.mobile:
        base = f"{APPS_URL}/{m.id}"

        def mobile_data(call, m=m):
            path = call.params.get("metric-path") or ""
            if path == "Mobile|Requests per Minute" and m.parent_aggregate is not None:
                return _series(path, m.parent_aggregate)
            for c in m.children:
                if path == f"Mobile|Apps|{c.platform}|{c.package}|Requests per Minute" and c.hourly_sum is not None:
                    return _series(path, c.hourly_sum, c.value)
            return []

        def mobile_browse(call, m=m):
            path = call.params.get("metric-path") or ""
            platforms = sorted({c.platform for c in m.children})
            if path == "":
                return [{"name": "Mobile", "type": "folder"}]
            if path == "Mobile":
                # The parent-level aggregate sits next to the per-app folder:
                # summing it with the leaves double counts.
                return [{"name": "Apps", "type": "folder"}, {"name": "Requests per Minute", "type": "leaf"}]
            if path == "Mobile|Apps":
                return [{"name": p, "type": "folder"} for p in platforms]
            for p in platforms:
                if path == f"Mobile|Apps|{p}":
                    return [{"name": c.package, "type": "folder"} for c in m.children if c.platform == p]
            for c in m.children:
                if path == f"Mobile|Apps|{c.platform}|{c.package}":
                    return [{"name": "Requests per Minute", "type": "leaf"}]
            return []

        transport.get(f"{base}/metric-data", mobile_data)
        transport.get(f"{base}/metrics", mobile_browse)


def channel_totals(client, hint: Optional[List[dict]] = None) -> Dict[str, Any]:
    """What an agent does to answer "requests per channel, last hour", using
    only the client's public query surface.

    ``hint`` is a saved inventory the agent was handed. It is consulted only
    to show it is *not* needed: targets always come from the live inventory.
    """
    inventory = client.execute_query({"table": "eum_applications"})
    targets = sorted(set(inventory["controller_application_id"]))
    totals = {"browser": 0, "mobile": 0}
    no_data: List[int] = []
    window = {"start_time": HOUR_START_MS, "end_time": HOUR_END_MS, "rollup": True}
    for row in inventory.drop_duplicates("controller_application_id").itertuples():
        app_id = int(row.controller_application_id)
        if row.kind == "browser":
            got = 0
            for path in (PAGE_PATH, AJAX_PATH):
                df = client.execute_query({"table": "metric_data", "application": app_id,
                                           "metric_path": path, **window})
                got += len(df)
                totals["browser"] += int(df["sum"].sum()) if len(df) else 0
            if not got:
                no_data.append(app_id)
            continue
        # Mobile: walk the tree under the parent ID and read leaves only.
        for platform in client.execute_query({"table": "metric_browse", "application": app_id,
                                              "metric_path": "Mobile|Apps"})["name"]:
            for package in client.execute_query({"table": "metric_browse", "application": app_id,
                                                 "metric_path": f"Mobile|Apps|{platform}"})["name"]:
                df = client.execute_query({
                    "table": "metric_data", "application": app_id,
                    "metric_path": f"Mobile|Apps|{platform}|{package}|Requests per Minute", **window})
                totals["mobile"] += int(df["sum"].sum()) if len(df) else 0
    return {"targets": targets, "totals": totals, "no_data": no_data,
            "total": totals["browser"] + totals["mobile"],
            "hint_ids": sorted({h["id"] for h in (hint or [])})}
