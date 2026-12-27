"""A small Tableau Server on loopback, for the Tableau client tests.

It keeps the rules of the real server that the client has to live with:

* sign-in by personal access token or by a connected-app (Direct Trust) JWT,
  which is verified for real — signature, ``kid`` / ``iss``, audience, expiry
  window, one-time ``jti``, ``scp`` as a list, and a ``sub`` that is a user of
  the site;
* ONE session per personal access token: a new sign-in ends the previous one;
* a session token that stops working once revoked (401);
* content permissions per user: the listing and VizQL Data Service answer for
  the signed-in user only;
* projects that nest, and may share a name under different parents;
* VizQL Data Service that can be missing (404, a server before 2025.1),
  switched off (403 / 403157) or refuse a data source (403 / 403800).

Run it by hand for a live pass against the app::

    uv run python -m tests.unit.fake_tableau 8850
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt

SITE_ID = "site-luid-1"
MAX_JWT_LIFETIME_SEC = 600


class FakeTableau:
    def __init__(self):
        self.lock = threading.RLock()
        self.product_version = "2025.1.4"
        self.rest_api_version = "3.25"
        self.users: set[str] = set()
        self.pats: dict[str, tuple[str, str]] = {}          # token name -> (secret, user)
        self.apps: dict[str, dict] = {}                     # client id -> {"secrets": {id: value}, "enabled": bool}
        self.datasources: list[dict] = []                   # {"id", "name", "project", "project_id", "viewers": set|None, "rows": [...], "fields": [...]}
        self.projects: dict[str, dict] = {}                 # project id -> {"name", "parent"}
        self.vds = "on"                                     # on | missing | disabled | invalid_field
        self.no_api_access: set[tuple[str, str]] = set()    # (user, datasource id)
        self.sessions: dict[str, dict] = {}                 # session token -> {"user", "pat"}
        self.used_jti: set[str] = set()
        self.signins: list[dict] = []                       # every sign-in attempt, accepted or not
        self.jwt_claims: list[dict] = []                    # claims + header of every JWT presented
        self.requests: list[dict] = []                      # authenticated calls: {"path", "user", "body"}
        self.server: ThreadingHTTPServer | None = None

    # ── setup ───────────────────────────────────────────────────────────────

    def add_user(self, name: str) -> str:
        self.users.add(name)
        return name

    def add_pat(self, name: str, secret: str, user: str) -> None:
        self.add_user(user)
        self.pats[name] = (secret, user)

    def add_app(self, client_id: str, secret_id: str, secret_value: str, enabled: bool = True) -> None:
        app = self.apps.setdefault(client_id, {"secrets": {}, "enabled": enabled})
        app["secrets"][secret_id] = secret_value
        app["enabled"] = enabled

    def add_project(self, name: str, parent: str | None = None) -> str:
        """A project under ``parent`` (a project id), or top-level. Returns its id."""
        project_id = "proj-" + uuid.uuid4().hex[:12]
        self.projects[project_id] = {"name": name, "parent": parent}
        return project_id

    def _top_level(self, name: str) -> str:
        for project_id, p in self.projects.items():
            if p["name"] == name and p["parent"] is None:
                return project_id
        return self.add_project(name)

    def add_datasource(self, name: str, project: str = "Finance", viewers=None, rows=None, fields=None,
                       project_id: str | None = None) -> str:
        """In top-level project ``project`` (by name), or in ``project_id``."""
        luid = str(uuid.uuid4())
        project_id = project_id or self._top_level(project)
        self.datasources.append({
            "id": luid, "name": name, "project": self.projects[project_id]["name"], "project_id": project_id,
            "viewers": set(viewers) if viewers is not None else None,
            "rows": rows if rows is not None else [{"Region": "East", "Sales": 10}],
            "fields": fields if fields is not None else [
                {"fieldName": "Region", "fieldCaption": "Region", "dataType": "STRING"},
                {"fieldName": "Sales", "fieldCaption": "Sales", "dataType": "REAL"},
            ],
        })
        return luid

    def revoke_sessions(self) -> None:
        """Every session ends, as after the idle limit or an admin revoke."""
        with self.lock:
            self.sessions.clear()

    def accepted_signins(self) -> list[dict]:
        return [s for s in self.signins if s["ok"]]

    # ── serving ─────────────────────────────────────────────────────────────

    def start(self, port: int = 0, ssl_context=None) -> str:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # noqa: D401 - silence
                pass

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    return json.loads(raw) if raw else {}
                except ValueError:
                    return {}

            def _reply(self, status, payload):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._reply(*fake.handle("GET", self.path, dict(self.headers), {}))

            def do_POST(self):
                self._reply(*fake.handle("POST", self.path, dict(self.headers), self._body()))

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        scheme = "http"
        if ssl_context is not None:
            self.server.socket = ssl_context.wrap_socket(self.server.socket, server_side=True)
            scheme = "https"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return f"{scheme}://127.0.0.1:{self.server.server_address[1]}"

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None

    # ── the API ─────────────────────────────────────────────────────────────

    def handle(self, method: str, path: str, headers: dict, body: dict):
        headers = {k.lower(): v for k, v in headers.items()}
        path = path.split("?", 1)[0]
        with self.lock:
            if re.fullmatch(r"/api/[\d.]+/serverinfo", path):
                return 200, {"serverInfo": {
                    "productVersion": {"value": self.product_version, "build": "20251.25.0101.0001"},
                    "restApiVersion": self.rest_api_version,
                }}
            m = re.fullmatch(r"/api/([\d.]+)/auth/signin", path)
            if m:
                if float(m.group(1)) > float(self.rest_api_version):
                    return 404, _rest_error("404003", "Resource Not Found", "Unknown API version")
                return self._signin(body.get("credentials") or {})

            session = self.sessions.get(headers.get("x-tableau-auth") or "")
            if path.startswith("/api/v1/vizql-data-service/"):
                return self._vds(method, path.rsplit("/", 1)[1], session, body)
            if session is None:
                return 401, _rest_error("401002", "Unauthorized Access", "Invalid authentication credentials were provided.")
            user = session["user"]
            self.requests.append({"path": path, "user": user, "body": body})
            if re.fullmatch(r"/api/[\d.]+/sites/[^/]+/datasources", path):
                visible = [d for d in self.datasources if d["viewers"] is None or user in d["viewers"]]
                return 200, {
                    "pagination": {"pageNumber": "1", "pageSize": "100", "totalAvailable": str(len(visible))},
                    "datasources": {"datasource": [
                        {"id": d["id"], "name": d["name"], "project": {"id": d["project_id"], "name": d["project"]}}
                        for d in visible
                    ]},
                }
            m = re.fullmatch(r"/api/[\d.]+/sites/[^/]+/datasources/([^/]+)", path)
            if m:
                d = next((d for d in self.datasources
                          if d["id"] == m.group(1) and (d["viewers"] is None or user in d["viewers"])), None)
                if d is None:
                    return 404, _rest_error("404004", "Resource Not Found", "Datasource could not be found.")
                return 200, {"datasource": {"id": d["id"], "name": d["name"],
                                            "project": {"id": d["project_id"], "name": d["project"]}}}
            if re.fullmatch(r"/api/[\d.]+/sites/[^/]+/projects", path):
                items = []
                for project_id, p in self.projects.items():
                    item = {"id": project_id, "name": p["name"]}
                    if p["parent"]:
                        item["parentProjectId"] = p["parent"]
                    items.append(item)
                return 200, {
                    "pagination": {"pageNumber": "1", "pageSize": "1000", "totalAvailable": str(len(items))},
                    "projects": {"project": items},
                }
            if path == "/api/metadata/graphql":
                luid = (body.get("variables") or {}).get("luid")
                found = [d for d in self.datasources
                         if d["id"] == luid and (d["viewers"] is None or user in d["viewers"])]
                return 200, {"data": {"publishedDatasources": [
                    {"name": d["name"], "description": f"About {d['name']}",
                     "fields": [{"name": f["fieldCaption"], "description": None, "__typename": "ColumnField",
                                 "dataType": f["dataType"], "role": "DIMENSION"} for f in d["fields"]]}
                    for d in found
                ]}}
            return 404, _rest_error("404000", "Resource Not Found", path)

    def _signin(self, credentials: dict):
        attempt = {"ok": False, "user": None, "kind": None}
        self.signins.append(attempt)
        refused = lambda extra: (401, _rest_error(  # noqa: E731
            "401001", "Signin Error", f"Error signing in to Tableau Server ({extra})" if extra else "Error signing in to Tableau Server"))

        if "jwt" in credentials:
            attempt["kind"] = "jwt"
            user, error = self._check_jwt(credentials["jwt"])
            if error:
                return refused(error)
            pat = None
        elif "personalAccessTokenName" in credentials:
            attempt["kind"] = "pat"
            pat = credentials.get("personalAccessTokenName")
            secret, user = self.pats.get(pat, (None, None))
            if secret is None or secret != credentials.get("personalAccessTokenSecret"):
                return refused("")
            # One session per token: the new sign-in ends the previous one.
            for token in [t for t, s in self.sessions.items() if s["pat"] == pat]:
                del self.sessions[token]
        else:
            return refused("")

        token = uuid.uuid4().hex
        self.sessions[token] = {"user": user, "pat": pat}
        attempt.update(ok=True, user=user)
        return 200, {"credentials": {"token": token, "site": {"id": SITE_ID, "contentUrl": ""}, "user": {"id": "u-" + user}}}

    def _check_jwt(self, token: str):
        """``(user, None)`` or ``(None, tableau error code)``."""
        try:
            header = jwt.get_unverified_header(token)
        except Exception:
            return None, "10084"
        kid, iss = header.get("kid"), header.get("iss")
        if not kid or not iss or header.get("alg") != "HS256":
            return None, "10083"
        app = self.apps.get(iss)
        if app is None:
            return None, "10089"
        if not app["enabled"]:
            return None, "10090"
        secret = app["secrets"].get(kid)
        if secret is None:
            return None, "10085"
        try:
            claims = jwt.decode(token, secret, algorithms=["HS256"], audience="tableau",
                                options={"require": ["exp", "aud", "sub", "iss"]})
        except Exception:
            return None, "10084"
        self.jwt_claims.append({"header": header, **claims})
        if claims["iss"] != iss:
            return None, "10089"
        if claims["exp"] - time.time() > MAX_JWT_LIFETIME_SEC:
            return None, "10096"
        jti = claims.get("jti")
        if not jti:
            return None, "10094"
        if jti in self.used_jti:
            return None, "10091"
        self.used_jti.add(jti)
        scp = claims.get("scp")
        if scp is None:
            return None, "10099"
        if not isinstance(scp, list):
            return None, "10097"
        if claims["sub"] not in self.users:
            return None, "5"
        return claims["sub"], None

    def _vds(self, method: str, op: str, session, body: dict):
        if self.vds == "missing":
            return 404, {"errorCode": "404950", "message": "API endpoint doesn't exist."}
        if session is None:
            return 401, {"errorCode": "401001", "message": "The log-in failed for the given user."}
        if self.vds == "disabled":
            return 403, {"errorCode": "403157", "message": "The feature is disabled."}
        user = session["user"]
        self.requests.append({"path": "/vds/" + op, "user": user, "body": body})
        if op == "simple-request":
            return 200, {"message": "ok"}
        luid = ((body.get("datasource") or {}).get("datasourceLuid"))
        ds = next((d for d in self.datasources
                   if d["id"] == luid and (d["viewers"] is None or user in d["viewers"])), None)
        if ds is None or (user, luid) in self.no_api_access:
            return 403, {"errorCode": "403800",
                         "message": "The user doesn't have API Access granted on the given data source."}
        if op == "read-metadata":
            if self.vds == "invalid_field" or "returnFormat" in body.get("options", {}):
                return 404, {"errorCode": "404934", "message": "Unrecognized field in request: options->returnFormat."}
            return 200, {"data": ds["fields"]}
        if op == "query-datasource":
            return 200, {"data": ds["rows"]}
        return 404, {"errorCode": "404950", "message": "API endpoint doesn't exist."}


def _rest_error(code: str, summary: str, detail: str) -> dict:
    return {"error": {"code": code, "summary": summary, "detail": detail}}


if __name__ == "__main__":  # pragma: no cover - manual live pass
    import sys

    fake = FakeTableau()
    fake.add_app("bow-client-id", "bow-secret-id", "bow-secret-value-0123456789abcdef0123456789")
    fake.add_pat("bow", "pat-secret", fake.add_user("svc-bow"))
    fake.add_user("ana")
    fake.add_user("ben")
    fake.add_datasource("Superstore", "Sales")
    fake.add_datasource("Payroll", "Finance", viewers={"svc-bow", "ana"},
                        rows=[{"Department": "R&D", "Salary": 100}],
                        fields=[{"fieldName": "Department", "fieldCaption": "Department", "dataType": "STRING"},
                                {"fieldName": "Salary", "fieldCaption": "Salary", "dataType": "REAL"}])
    print(fake.start(int(sys.argv[1]) if len(sys.argv) > 1 else 8850), flush=True)
    threading.Event().wait()
