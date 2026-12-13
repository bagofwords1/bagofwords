"""Synthetic AppDynamics Controller + Events Service for EUM discovery and ADQL.

A sibling of `mock_controller.py` (which models the public 21.x REST surface
and is left as it is). This one serves the invented "greenhouse" estate used
by docs/feedback-loops/2026-12-13-appdynamics-eum-discovery-adql.md:

  Controller (one port)
    GET  /controller/rest/applications                       APM apps only
    GET  /controller/rest/applications/{id}/tiers|metrics|metric-data
    GET  /controller/restui/applicationManagerUiBean/getApplicationsAllTypes
    GET  /controller/restui/eumApplications/getAllMobileApplicationsData
    GET  /controller/restui/eumApplications/getAllEumApplicationsData
    POST /controller/api/oauth/access_token
  Events Service (a SECOND port: a different origin, as in production)
    POST /events/query?start=&end=&limit=

It is a fixture, not a compatibility statement: the restui shapes are the
minimal ones the connector reads, the ADQL replies are canned for the queries
below, and nothing is forwarded upstream. Every request is checked exactly —
method, path, required query parameters, headers — and recorded; anything
unknown is a 404 that also lands in `Sim.unexpected`, so a client that talks
to the wrong origin or guesses an ID is caught rather than humoured.

Stdlib only, so tests can start it on loopback ports:

    sim = Sim()
    controller, events = serve(sim)          # two ThreadingHTTPServer
    ...
    controller.shutdown(); events.shutdown()

Run by hand:  python tools/appdynamics/mock_synthetic.py  (ports 8091 / 8092)
Credentials (synthetic, override with APPD_SYN_* env vars): Controller
`reader@greenhouse` / `synthetic-controller-pw`, OAuth client
`bow_api@greenhouse` / `synthetic-oauth-secret`; Analytics account
`greenhouse-global_a1b2`, key `synthetic-analytics-key`.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ACCOUNT = "greenhouse"
ANALYTICS_ACCOUNT = "greenhouse-global_a1b2"
HOUR_START_MS = 1893456000000   # 2030-01-01T00:00:00Z
HOUR_END_MS = 1893459600000     # 2030-01-01T01:00:00Z

APM = [{"id": 7101, "name": "Sensor Relay"}, {"id": 7102, "name": "Climate Engine"}]
BROWSER = [{"id": 8201, "name": "Canopy Viewer"}, {"id": 8202, "name": "Archive Viewer"}]
MOBILE = [{"id": 9301, "name": "Field Kit"}, {"id": 9302, "name": "Vent Monitor"}]
CHILDREN = [
    {"applicationId": 9301, "children": [
        {"mobileAppId": 9401, "platform": "iOS", "name": "org.example.sprout"},
        {"mobileAppId": 9402, "platform": "Android", "name": "org.example.sprout"}]},
    {"applicationId": 9302, "children": [
        {"mobileAppId": 9403, "platform": "Android", "name": "org.example.vent"}]},
]
# Hourly rollups: metric path -> (sum, value). Leaf total 1,440; the Field Kit
# parent aggregate (420) is there to be told apart from its leaves.
SERIES = {
    8201: {"End User Experience|App|Page Requests per Minute": (600, 10),
           "End User Experience|App|AJAX Requests per Minute": (300, 5)},
    8202: {},   # visible, no traffic: no series at all
    9301: {"Mobile|Apps|iOS|org.example.sprout|Requests per Minute": (180, 3),
           "Mobile|Apps|Android|org.example.sprout|Requests per Minute": (240, 4),
           "Mobile|Requests per Minute": (420, 7)},
    9302: {"Mobile|Apps|Android|org.example.vent|Requests per Minute": (120, 2)},
}
ADQL = {
    "SELECT mobileappname, mobileappversion, count(*) FROM mobile_snapshots": {
        "fields": [{"label": "mobileappname", "field": "mobileappname", "type": "string"},
                   {"label": "mobileappversion", "field": "mobileappversion", "type": "string"},
                   {"label": "count(*)", "field": "*", "type": "integer", "aggregation": "count"}],
        "results": [["org.example.sprout", "3.0", 32], ["org.example.sprout", "3.1", 18]],
    },
    # The inactive Browser app is absent on purpose: events are not inventory.
    "SELECT appkey, count(*) FROM browser_records": {
        "fields": [{"label": "appkey", "field": "appkey", "type": "string"},
                   {"label": "count(*)", "field": "*", "type": "integer", "aggregation": "count"}],
        "results": [["EUM-CANOPY", 600]],
    },
}
_COUNT = {"fields": [{"label": "count(*)", "field": "*", "type": "integer", "aggregation": "count"}]}


class Sim:
    """Mutable state + request log shared by both servers."""

    def __init__(self):
        env = os.environ.get
        self.users = {f"reader@{ACCOUNT}": env("APPD_SYN_PASSWORD", "synthetic-controller-pw")}
        self.oauth_clients = {f"bow_api@{ACCOUNT}": env("APPD_SYN_OAUTH_SECRET", "synthetic-oauth-secret")}
        self.analytics_keys = {env("APPD_SYN_ANALYTICS_KEY", "synthetic-analytics-key")}
        self.tokens: set = set()
        # "ok" | "denied" | "missing" | "html" for each private route.
        self.all_types = "ok"
        self.mobile_children = "ok"
        self.browser_fallback = "missing"
        self.controller_log: list = []   # (method, path, query, auth kind)
        self.events_log: list = []       # (path, query, headers, body)
        self.unexpected: list = []
        self.lock = threading.Lock()

    def reset_logs(self):
        with self.lock:
            self.controller_log.clear()
            self.events_log.clear()
            self.unexpected.clear()


def _children(path: str, series: dict) -> list:
    """Direct children of `path` in a pipe-delimited metric tree."""
    prefix = [p for p in path.split("|") if p] if path else []
    seen: dict = {}
    for full in series:
        parts = full.split("|")
        if parts[:len(prefix)] != prefix or len(parts) <= len(prefix):
            continue
        name = parts[len(prefix)]
        seen.setdefault(name, "leaf" if len(parts) == len(prefix) + 1 else "folder")
        if len(parts) > len(prefix) + 1:
            seen[name] = "folder"
    return [{"name": n, "type": t} for n, t in seen.items()]


class _Base(BaseHTTPRequestHandler):
    sim: Sim
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):   # keep test output clean
        pass

    def _send(self, status: int, payload=None, *, text: str = None, content_type="application/json", headers=None):
        body = (text if text is not None else json.dumps(payload)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> str:
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length).decode("utf-8") if length else ""

    def _unknown(self, method: str):
        with self.sim.lock:
            self.sim.unexpected.append((type(self).__name__, method, self.path))
        self._send(404, {"error": "no such route in the synthetic fixture"})


class ControllerHandler(_Base):
    def _auth(self):
        """'basic' / 'bearer', or None after answering 401."""
        header = self.headers.get("Authorization") or ""
        if header.startswith("Basic "):
            try:
                user, _, password = base64.b64decode(header[6:]).decode().partition(":")
            except Exception:
                user, password = "", ""
            if self.sim.users.get(user) == password and password:
                return "basic"
        elif header.startswith("Bearer ") and header[7:] in self.sim.tokens:
            return "bearer"
        self._send(401, {"error": "unauthenticated"})
        return None

    def do_POST(self):
        parts = urlsplit(self.path)
        if parts.path != "/controller/api/oauth/access_token":
            return self._unknown("POST")
        form = parse_qs(self._body())
        client_id = (form.get("client_id") or [""])[0]
        if (form.get("grant_type") != ["client_credentials"]
                or self.sim.oauth_clients.get(client_id) != (form.get("client_secret") or [""])[0]):
            return self._send(401, {"error": "invalid_client"})
        token = secrets.token_urlsafe(16)
        self.sim.tokens.add(token)
        self._send(200, {"access_token": token, "expires_in": 300})

    def do_GET(self):
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
        kind = self._auth()
        if kind is None:
            return
        with self.sim.lock:
            self.sim.controller_log.append(("GET", parts.path, query, kind))
        path = parts.path
        if path.startswith("/controller/restui/"):
            return self._restui(path[len("/controller/restui/"):], query)
        if not path.startswith("/controller/rest/applications"):
            return self._unknown("GET")
        if query.get("output") != "JSON":
            return self._send(200, text="<applications/>", content_type="application/xml")
        rest = [p for p in path[len("/controller/rest/applications"):].split("/") if p]
        if not rest:
            return self._send(200, APM)
        if len(rest) != 2 or not rest[0].isdigit():
            return self._unknown("GET")
        app_id, resource = int(rest[0]), rest[1]
        apm_ids = {a["id"] for a in APM}
        if app_id not in apm_ids and app_id not in SERIES:
            # Includes mobileAppIds: a child ID is not an application ID.
            return self._send(404, {"error": f"Invalid application id {app_id} is specified"})
        series = SERIES.get(app_id, {})
        if resource == "tiers" and app_id in apm_ids:
            return self._send(200, [{"id": app_id * 10, "name": "core", "numberOfNodes": 1}])
        if resource == "metrics":
            return self._send(200, _children(query.get("metric-path", ""), series))
        if resource == "metric-data":
            path_q = query.get("metric-path", "")
            if path_q not in series:
                return self._send(200, [])
            total, value = series[path_q]
            return self._send(200, [{
                "metricId": abs(hash(path_q)) % 100000, "metricName": path_q.split("|")[-1],
                "metricPath": path_q, "frequency": "SIXTY_MIN",
                "metricValues": [{"startTimeInMillis": HOUR_START_MS, "value": value, "min": 0,
                                  "max": total, "sum": total, "count": 60}],
            }])
        return self._unknown("GET")

    def _restui(self, route: str, query: dict):
        routes = {
            "applicationManagerUiBean/getApplicationsAllTypes": (
                self.sim.all_types, False,
                {"apmApplications": APM, "eumWebApplications": BROWSER, "mobileAppContainers": MOBILE}),
            "eumApplications/getAllMobileApplicationsData": (self.sim.mobile_children, True, CHILDREN),
            "eumApplications/getAllEumApplicationsData": (self.sim.browser_fallback, True, [BROWSER[0]]),
        }
        if route not in routes:
            return self._unknown("GET")
        mode, needs_range, payload = routes[route]
        if mode == "denied":
            return self._send(403, {"error": "forbidden"})
        if mode == "missing":
            return self._send(404, text="Not Found", content_type="text/plain")
        if mode == "html":
            return self._send(200, text="<html><body>Sign in</body></html>", content_type="text/html")
        if needs_range and not query.get("time-range"):
            return self._send(400, {"error": "time-range is required"})
        self._send(200, payload)


class EventsHandler(_Base):
    def do_GET(self):
        self._unknown("GET")

    def do_POST(self):
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        headers = {k.lower(): v for k, v in self.headers.items()}
        body = self._body()
        with self.sim.lock:
            self.sim.events_log.append((parts.path, query, headers, body))
        if parts.path != "/events/query":
            return self._unknown("POST")
        if "authorization" in headers or "cookie" in headers:
            # Controller credentials have no business here.
            return self._send(400, {"message": "unexpected credentials"})
        if (headers.get("x-events-api-accountname") != ANALYTICS_ACCOUNT
                or headers.get("x-events-api-key") not in self.sim.analytics_keys):
            return self._send(401, {"message": "invalid account or key"})
        if (headers.get("content-type") != "application/vnd.appd.events+text;v=2"
                or headers.get("accept") != "application/vnd.appd.events+json;v=2"):
            return self._send(415, {"message": "unsupported media type"})
        try:
            start, end, limit = int(query["start"]), int(query["end"]), int(query["limit"])
        except (KeyError, ValueError):
            return self._send(400, {"message": "start, end and limit are required integers"})
        if not (0 <= start < end) or limit < 1:
            return self._send(400, {"message": "invalid window or limit"})
        if body in ADQL:
            reply = ADQL[body]
        elif body in ("SELECT count(*) FROM browser_records", "SELECT count(*) FROM mobile_snapshots"):
            reply = {**_COUNT, "results": [[0]]}
        else:
            return self._send(400, {"message": "query is not part of the synthetic fixture"})
        self._send(200, [{"label": "0", **reply, "moreData": False, "total": len(reply["results"])}])


def serve(sim: Sim, controller_port: int = 0, events_port: int = 0, host: str = "127.0.0.1"):
    """Start both servers on daemon threads → (controller_server, events_server)."""
    servers = []
    for handler, port in ((ControllerHandler, controller_port), (EventsHandler, events_port)):
        bound = type(handler.__name__, (handler,), {"sim": sim})
        server = ThreadingHTTPServer((host, port), bound)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
    return tuple(servers)


if __name__ == "__main__":
    controller, events = serve(Sim(), int(os.environ.get("APPD_SYN_CONTROLLER_PORT", "8091")),
                               int(os.environ.get("APPD_SYN_EVENTS_PORT", "8092")))
    print(f"controller http://127.0.0.1:{controller.server_address[1]}  "
          f"events http://127.0.0.1:{events.server_address[1]}", flush=True)
    threading.Event().wait()
