"""Tableau client: published data sources through the REST API, the Metadata
API and VizQL Data Service.

Sign-in is one of:

* ``pat`` — a personal access token. Tableau keeps ONE session per token: a new
  sign-in ends the previous one, so the session is shared by every client of
  this process (see ``_SESSIONS``) and replaced only when Tableau rejects it.
* ``connected_app`` — a connected app with Direct Trust. BOW signs a short-lived
  JWT with the app's secret; its ``sub`` names the Tableau user the session
  belongs to, so Tableau applies that user's own permissions and row-level
  security. The user is fixed (a service account) or, under "Require user
  authentication", each member's admin-set attribute.

``projects`` limits the connection to some Tableau projects (by name, path or
id, sub-projects included by default). The limit holds for discovery and for
every query: a data source outside it is refused even when its id is known.
"""
from app.data_sources.clients.progress import discovery_progress, discovery_items, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient
from app.ai.prompt_formatters import Table, TableColumn, ServiceFormatter
from typing import Any, List, Dict, Optional
from collections import OrderedDict
from app.core.egress import pinned_session
import hashlib
import os
import tempfile
import threading
import time
import uuid
import pandas as pd
import requests


AUTH_PAT = "pat"
AUTH_CONNECTED_APP = "connected_app"
AUTH_PASSWORD = "password"

# What a Direct Trust session may do: read content (the data source listing
# and the Metadata API) and query through VizQL Data Service. Nothing that
# writes or administers.
DEFAULT_CONNECTED_APP_SCOPES = ("tableau:content:read", "tableau:viz_data_service:read")

# Tableau accepts a Direct Trust JWT for at most 10 minutes. It is used once,
# straight away, so a short life only has to cover clock drift.
_JWT_LIFETIME_SEC = 300

# Signed-in sessions, shared by every client of this process that signs in as
# the same identity. Clients are built per query, so without this each query
# would sign in again — and with a personal access token each sign-in ends the
# session a concurrent query is still using.
_SESSION_MAX_AGE_SEC = 30 * 60
_SESSION_CACHE_SIZE = 512
_SESSIONS: "OrderedDict[str, tuple]" = OrderedDict()   # key -> (token, site_id, signed_in_at)
_SESSIONS_LOCK = threading.Lock()
_SIGNIN_LOCKS: Dict[str, threading.Lock] = {}

# What a project limit resolves to, and which project a data source is in:
# asked of Tableau once per identity, then reused for a few minutes so a query
# does not pay for the project listing each time.
_LOOKUP_MAX_AGE_SEC = 5 * 60
_LOOKUP_CACHE_SIZE = 4096
_LOOKUPS: "OrderedDict[tuple, tuple]" = OrderedDict()   # key -> (value, stored_at)


def _flag(value: Any) -> bool:
    """A form boolean: the connect form may send "false" / "0"."""
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _scope_list(value: Any) -> List[str]:
    """Scopes from the form (space / comma separated) or a list."""
    if value is None:
        return list(DEFAULT_CONNECTED_APP_SCOPES)
    if isinstance(value, str):
        items = value.replace(",", " ").split()
    else:
        items = [str(v).strip() for v in value]
    items = [i for i in items if i]
    return items or list(DEFAULT_CONNECTED_APP_SCOPES)


def _write_ca_bundle(pem: str) -> str:
    """Write a pasted CA certificate to a stable temp file and return its path."""
    text = pem.strip()
    if "-----BEGIN CERTIFICATE-----" not in text:
        raise ValueError("Trusted CA certificate must be PEM text starting with -----BEGIN CERTIFICATE-----.")
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    path = os.path.join(tempfile.gettempdir(), f"bow-tableau-ca-{digest}.pem")
    if not os.path.exists(path):
        fd, tmp = tempfile.mkstemp(prefix="bow-tableau-ca-", suffix=".pem")
        with os.fdopen(fd, "w") as f:
            f.write(text + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return path


def _tableau_error(resp) -> tuple:
    """``(code, text)`` from a Tableau error body, ``(None, raw text)`` otherwise."""
    try:
        err = (resp.json() or {}).get("error") or {}
    except Exception:
        err = {}
    if isinstance(err, dict) and err:
        code = _text(err.get("code"))
        parts = [_text(err.get("summary")), _text(err.get("detail"))]
        return code, ": ".join(p for p in parts if p)
    try:
        body = resp.json() or {}
    except Exception:
        body = {}
    if isinstance(body, dict) and (body.get("errorCode") or body.get("message")):
        # VizQL Data Service: {"errorCode": "403157", "message": "..."}
        return _text(body.get("errorCode")), _text(body.get("message")) or ""
    return None, (getattr(resp, "text", "") or "")[:500]


# VizQL Data Service says "this feature does not exist here" two ways: an
# unknown endpoint (a server older than 2025.1) and a switched-off feature.
_VDS_FEATURE_DISABLED = "403157"
_VDS_NO_API_ACCESS = "403800"


def _vds_unavailable(resp) -> bool:
    if resp.status_code == 404:
        return True
    return resp.status_code == 403 and _tableau_error(resp)[0] == _VDS_FEATURE_DISABLED


# What a refused Direct Trust sign-in means, by the code Tableau puts in the
# error text. Each names the one thing to fix.
_CONNECTED_APP_HINTS = (
    (("10084",), "Tableau could not read the token: the clocks of the two servers differ, or the app's audience is wrong."),
    (("10085", "127"), "The Secret ID is not a secret of this connected app."),
    (("10089", "126"), "The Client ID is not a connected app on this site."),
    (("10090",), "The connected app is disabled on this site."),
    (("10096",), "The server allows a shorter token lifetime than BOW uses; raise the connected-app maximum expiration on the server."),
    (("10097", "10099"), "The server refused the scopes; check the Scopes field."),
    (("10092", "10105", "10106", "133"), "The connected app's domain allowlist blocks this sign-in; allow all domains for a server-side connection."),
)


def _connected_app_hint(text: str) -> Optional[str]:
    import re

    codes = set(re.findall(r"\b\d{2,5}\b", text or ""))
    for wanted, hint in _CONNECTED_APP_HINTS:
        if codes & set(wanted):
            return hint
    return None


class TableauClient(DataSourceClient):

    def __init__(
        self,
        server_url: str,
        site_name: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        pat_name: Optional[str] = None,
        pat_token: Optional[str] = None,
        verify_ssl: bool = True,
        timeout_sec: int = 30,
        default_project_id: Optional[str] = None,
        api_version: str = "3.21",
        include_datasource_ids: Optional[List[str]] = None,
        auth_type: Optional[str] = None,
        client_id: Optional[str] = None,
        secret_id: Optional[str] = None,
        secret_value: Optional[str] = None,
        run_as_user: Optional[str] = None,
        scopes: Any = None,
        ca_certificate: Optional[str] = None,
        projects: Optional[str] = None,
        include_sub_projects: bool = True,
    ):
        self.server_url = server_url
        self.site_name = site_name
        self.username = username
        self.password = password
        self.pat_name = pat_name
        self.pat_token = pat_token
        self.client_id = _text(client_id)
        self.secret_id = _text(secret_id)
        self.secret_value = _text(secret_value)
        self.run_as_user = _text(run_as_user)
        self.scopes = _scope_list(scopes)
        self.auth_type = _text(auth_type)
        self.verify_ssl = _flag(verify_ssl)
        self.timeout_sec = timeout_sec
        self.default_project_id = default_project_id
        self.include_datasource_ids = include_datasource_ids or []
        self.projects = projects
        self.include_sub_projects = _flag(include_sub_projects)
        # Project names, paths ("Finance/Sales") or ids this connection is
        # limited to; empty = every project.
        self._project_entries: List[str] = []
        for entry in str(projects or "").split(","):
            entry = entry.strip()
            if entry and entry.lower() not in {e.lower() for e in self._project_entries}:
                self._project_entries.append(entry)
        # The older single-project setting adds exactly that project, as it
        # always did: never its sub-projects.
        self._exact_project_id = _text(default_project_id)

        # What `verify=` takes on every request: off, the pasted CA, or the
        # deployment trust store. Passed per request so REQUESTS_CA_BUNDLE in
        # the environment cannot turn a switched-off check back on.
        self._verify: Any = False
        if self.verify_ssl:
            self._verify = _write_ca_bundle(ca_certificate) if _text(ca_certificate) else True

        self._site_id = None
        self._auth_token = None
        self._http = None
        self._api_version = _text(api_version) or "3.21"
        self._auth_lock = threading.RLock()

    # ----------------------------
    # Sign-in
    # ----------------------------

    def _auth_mode(self) -> str:
        """Which sign-in this connection uses. The connection's saved method
        wins; without one (older connections) it follows the fields present."""
        if self.auth_type in (AUTH_PAT, AUTH_CONNECTED_APP):
            return self.auth_type
        if self.client_id or self.secret_id or self.secret_value:
            return AUTH_CONNECTED_APP
        if self.pat_name and self.pat_token:
            return AUTH_PAT
        if self.username and self.password:
            return AUTH_PASSWORD
        return AUTH_PAT

    def _build_jwt(self) -> str:
        import jwt

        now = int(time.time())
        claims = {
            "iss": self.client_id,
            "sub": self.run_as_user,
            "aud": "tableau",
            "exp": now + _JWT_LIFETIME_SEC,
            "jti": str(uuid.uuid4()),
            "scp": list(self.scopes),
        }
        return jwt.encode(
            claims,
            self.secret_value,
            algorithm="HS256",
            headers={"kid": self.secret_id, "iss": self.client_id},
        )

    def _signin_credentials(self) -> Dict[str, Any]:
        """The ``credentials`` object of the sign-in request."""
        site = {"contentUrl": self.site_name or ""}
        mode = self._auth_mode()
        if mode == AUTH_CONNECTED_APP:
            missing = [
                label for label, value in (
                    ("Client ID", self.client_id),
                    ("Secret ID", self.secret_id),
                    ("Secret value", self.secret_value),
                ) if not value
            ]
            if missing:
                raise RuntimeError(
                    "Tableau connected app sign-in needs " + ", ".join(missing) + "."
                )
            if not self.run_as_user:
                raise RuntimeError(
                    "No Tableau user to run as: set \"Run queries as\" on the connection, "
                    "or map it to a member attribute under \"Require user authentication\"."
                )
            return {"jwt": self._build_jwt(), "site": site}
        if mode == AUTH_PAT:
            if not (self.pat_name and self.pat_token):
                raise RuntimeError("Tableau personal access token sign-in needs both the token name and the token secret.")
            return {
                "personalAccessTokenName": self.pat_name,
                "personalAccessTokenSecret": self.pat_token,
                "site": site,
            }
        return {"name": self.username, "password": self.password, "site": site}

    def _session_key(self) -> str:
        """Identity of a signed-in session: who signs in, where. The secret is
        part of it (hashed) so a rotated secret never reuses an old session."""
        mode = self._auth_mode()
        if mode == AUTH_CONNECTED_APP:
            who = (self.client_id, self.secret_id, self.run_as_user, " ".join(self.scopes), self.secret_value)
        elif mode == AUTH_PAT:
            who = (self.pat_name, self.pat_token)
        else:
            who = (self.username, self.password)
        raw = "\x1f".join(str(v or "") for v in (
            self.server_url.rstrip("/"), self.site_name, self._api_version, mode, *who,
        ))
        return hashlib.sha256(raw.encode()).hexdigest()

    def _session(self) -> requests.Session:
        if self._http is None:
            self._http = pinned_session()
        return self._http

    def _send(self, method: str, url: str, **kwargs):
        """One HTTP call with this connection's timeout and TLS settings."""
        try:
            return self._session().request(
                method, url, timeout=self.timeout_sec, verify=self._verify, **kwargs
            )
        except requests.exceptions.SSLError as e:
            raise RuntimeError(
                "Could not verify the Tableau server's TLS certificate. If the server uses an "
                "internal certificate authority, paste its certificate into \"Trusted CA "
                "certificate\" (or add it to the deployment trust store); turning off "
                f"\"Verify SSL\" skips the check. ({e.__class__.__name__})"
            ) from e

    def _sign_in(self) -> tuple:
        signin_url = f"{self.server_url.rstrip('/')}/api/{self._api_version}/auth/signin"
        payload = {"credentials": self._signin_credentials()}
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        resp = self._send("POST", signin_url, json=payload, headers=headers)
        if resp.status_code >= 300:
            raise RuntimeError(self._signin_failure(resp))
        data = (resp.json() or {}).get("credentials") or {}
        token = data.get("token")
        site_id = (data.get("site") or {}).get("id")
        if not token or not site_id:
            raise RuntimeError("Sign-in did not return token or site id")
        return token, site_id

    def _signin_failure(self, resp) -> str:
        code, text = _tableau_error(resp)
        code_part = f" (Tableau error {code})" if code else ""
        mode = self._auth_mode()
        if resp.status_code == 404:
            return (
                f"Failed to sign in to Tableau: HTTP 404{code_part} {text}. Check the server URL, and that "
                f"the server supports REST API version {self._api_version} (lower \"API Version\" for an "
                "older Tableau Server)."
            )
        if mode == AUTH_CONNECTED_APP:
            # The run-as user was refused (or the app is not trusted): the
            # "<operation> failed: HTTP <status>" shape lets a member's failed
            # run be shown as "no access" rather than a broken connection.
            hint = _connected_app_hint(text) or (
                "Check that this user exists on the site (the user name is case-sensitive), that the "
                "connected app is enabled there, and that the secret is current."
            )
            return (
                f"Tableau sign-in failed: HTTP {resp.status_code}{code_part} {text}. Signing in as "
                f"'{self.run_as_user}' with the connected app was refused. {hint}"
            )
        hint = ""
        if mode == AUTH_PAT and resp.status_code == 401:
            hint = (
                " Check the site name, and that the token has not expired or been revoked "
                "(Tableau expires a token that goes unused)."
            )
        return f"Failed to sign in to Tableau: HTTP {resp.status_code}{code_part} {text}.{hint}"

    def connect(self):
        """
        Sign in to Tableau via REST API to obtain X-Tableau-Auth and site id.
        Reuses this client's session, then a session another client of this
        process already holds for the same identity.
        """
        if self._auth_token and self._site_id:
            return

        if not self.server_url:
            raise RuntimeError("server_url is required")

        with self._auth_lock:
            if self._auth_token and self._site_id:
                return
            key = self._session_key()
            with _SESSIONS_LOCK:
                signin_lock = _SIGNIN_LOCKS.setdefault(key, threading.Lock())
            # One sign-in at a time per identity: the others reuse its result.
            with signin_lock:
                cached = _cached_session(key)
                if cached is None:
                    token, site_id = self._sign_in()
                    _store_session(key, token, site_id)
                else:
                    token, site_id = cached
            self._session()
            self._auth_token = token
            self._site_id = site_id

    def _reconnect(self, rejected_token: Optional[str]):
        """Sign in again after Tableau rejected ``rejected_token``. A session
        another thread already replaced is reused, not replaced again."""
        with self._auth_lock:
            if rejected_token and self._auth_token and self._auth_token != rejected_token:
                return
            _forget_session(self._session_key(), rejected_token)
            self._auth_token = None
            self._site_id = None
            self.connect()

    def _request(self, method: str, url: str, *, json: Any = None, extra_headers: Optional[Dict[str, str]] = None):
        """An authenticated call. A session Tableau no longer accepts (expired,
        or ended by another sign-in of the same token) is replaced once."""
        self.connect()
        for attempt in (0, 1):
            token = self._auth_token
            headers = self._build_headers()
            if extra_headers:
                headers.update(extra_headers)
            kwargs = {"headers": headers}
            if json is not None:
                kwargs["json"] = json
            resp = self._send(method, url, **kwargs)
            if resp.status_code != 401 or attempt:
                return resp
            self._reconnect(token)
        return resp

    def server_info(self) -> Dict[str, Optional[str]]:
        """Product and REST API version of the server (no sign-in needed).
        Empty when the server does not answer; never raises."""
        base = self.server_url.rstrip("/")
        for version in (self._api_version, "2.4"):
            try:
                resp = self._send("GET", f"{base}/api/{version}/serverinfo", headers={"Accept": "application/json"})
                if resp.status_code >= 300:
                    continue
                info = (resp.json() or {}).get("serverInfo") or {}
                product = info.get("productVersion") or {}
                return {
                    "product_version": _text(product.get("value")) if isinstance(product, dict) else _text(product),
                    "rest_api_version": _text(info.get("restApiVersion")),
                }
            except Exception:
                continue
        return {}

    def test_connection(self):
        """
        Validate sign-in and that the signed-in identity can actually query:
        the listing answers, and VizQL Data Service reads a data source's
        fields. A server without VizQL Data Service fails the test — nothing
        could be queried through this connection.
        """
        try:
            info = self.server_info()
            self.connect()
            base_url = self.server_url.rstrip('/')
            details: Dict[str, Any] = {}
            if info.get("product_version"):
                details["server_version"] = info["product_version"]
            if info.get("rest_api_version"):
                details["rest_api_version"] = info["rest_api_version"]
            version_note = f" (Tableau {info['product_version']})" if info.get("product_version") else ""

            scope = self._project_scope()
            if scope is not None:
                # Limited to projects: a name that matches nothing is a
                # mistake to fix now, not an empty catalog to find later.
                allowed, unknown = scope
                if unknown:
                    return {
                        "success": False,
                        "message": (
                            "Signed in, but no project on this site matches "
                            + ", ".join(f"'{e}'" for e in unknown)
                            + ". Use a project name, a path such as Finance/Sales, or a project ID "
                            "that the signed-in user can see."
                        ),
                        **details,
                    }
                in_scope = self.list_published_datasources()
                datasource_id = in_scope[0].get("id") if in_scope else None
                details["projects"] = len(allowed)
            else:
                list_url = f"{base_url}/api/{self._api_version}/sites/{self._site_id}/datasources?pageNumber=1&pageSize=1&format=json"
                resp = self._request("GET", list_url)
                if resp.status_code >= 300:
                    _, text = _tableau_error(resp)
                    return {
                        "success": False,
                        "message": f"Signed in, but listing published data sources failed: HTTP {resp.status_code} {text}",
                        **details,
                    }
                ds_items = ((resp.json() or {}).get("datasources") or {}).get("datasource") or []
                datasource_id = ds_items[0].get("id") if ds_items else None

            unavailable = (
                f"Signed in, but VizQL Data Service is not available on this server{version_note}. "
                "BOW queries Tableau through it: it needs Tableau Cloud or Tableau Server 2025.1 or later, "
                "with the service left enabled by the server administrator."
            )

            if not datasource_id:
                # Nothing to read fields from: the health endpoint still tells
                # whether the service exists.
                health = self._request("GET", f"{base_url}/api/v1/vizql-data-service/simple-request")
                details["vizql_health"] = health.status_code
                if _vds_unavailable(health):
                    return {"success": False, "message": unavailable, **details}
                who = f" '{self.run_as_user}'" if self._auth_mode() == AUTH_CONNECTED_APP else ""
                where = "in the projects this connection is limited to" if scope is not None else "on this site"
                return {
                    "success": True,
                    "message": (
                        f"Connected to Tableau, but the signed-in user{who} sees no published data "
                        f"sources {where}. Grant it access to the projects BOW should reach."
                    ),
                    **details,
                }

            probe = self._request(
                "POST",
                f"{base_url}/api/v1/vizql-data-service/read-metadata",
                json={"datasource": {"datasourceLuid": datasource_id}, "options": {"returnFormat": "OBJECTS", "debug": False}},
            )
            details["vizql_status"] = probe.status_code
            if probe.status_code < 300:
                return {"success": True, "message": "Connected; VizQL Data Service is answering.", **details}
            if _vds_unavailable(probe):
                return {"success": False, "message": unavailable, **details}
            _, text = _tableau_error(probe)
            if probe.status_code in (401, 403):
                return {
                    "success": True,
                    "message": (
                        "Connected to Tableau, but VizQL Data Service refused the first data source "
                        f"(HTTP {probe.status_code}). The signed-in user needs the API Access capability "
                        "on each data source BOW should query."
                    ),
                    **details,
                }
            return {
                "success": False,
                "message": f"Signed in, but VizQL Data Service answered HTTP {probe.status_code} {text}",
                **details,
            }
        except Exception as e:
            return {"success": False, "message": str(e)}

    def list_published_datasources(self) -> List[Dict]:
        """
        List published datasources (id, name, project) via REST API.
        Respects include_datasource_ids if provided.
        """
        self.connect()
        results: List[Dict] = []
        page_size = 100
        page_number = 1
        while True:
            url = f"{self.server_url.rstrip('/')}/api/{self._api_version}/sites/{self._site_id}/datasources?pageNumber={page_number}&pageSize={page_size}&format=json"
            resp = self._request("GET", url)
            if resp.status_code >= 300:
                raise RuntimeError(f"Failed to list datasources: HTTP {resp.status_code} {resp.text}")
            payload = resp.json() or {}
            ds_container = (payload.get("datasources") or {})
            ds_items = ds_container.get("datasource") or []
            for ds in ds_items:
                item = {
                    "id": ds.get("id"),
                    "name": ds.get("name"),
                    "project_id": (ds.get("project") or {}).get("id"),
                    "project_name": (ds.get("project") or {}).get("name"),
                }
                results.append(item)
            pagination = (payload.get("pagination") or {})
            total_available = int(pagination.get("totalAvailable", len(results)))
            if len(results) >= total_available or not ds_items:
                break
            page_number += 1

        if self.include_datasource_ids:
            results = [r for r in results if r.get("id") in set(self.include_datasource_ids)]
        allowed = self._require_projects()
        if allowed is not None:
            results = [r for r in results if r.get("project_id") in allowed]
        return results

    # ----------------------------
    # Project limit
    # ----------------------------

    def list_projects(self) -> List[Dict]:
        """Every project the signed-in user can see: id, name, parent id."""
        self.connect()
        results: List[Dict] = []
        page_number = 1
        while True:
            url = (
                f"{self.server_url.rstrip('/')}/api/{self._api_version}/sites/{self._site_id}/projects"
                f"?pageNumber={page_number}&pageSize=1000&format=json"
            )
            resp = self._request("GET", url)
            if resp.status_code >= 300:
                raise RuntimeError(f"Listing projects failed: HTTP {resp.status_code} {resp.text}")
            payload = resp.json() or {}
            items = (payload.get("projects") or {}).get("project") or []
            for p in items:
                results.append({
                    "id": p.get("id"),
                    "name": p.get("name") or "",
                    "parent_id": p.get("parentProjectId") or None,
                })
            total = int((payload.get("pagination") or {}).get("totalAvailable", len(results)))
            if len(results) >= total or not items:
                break
            page_number += 1
        return results

    def _project_scope(self) -> Optional[tuple]:
        """``(allowed project ids, entries that match no project)``, or None
        when the connection is not limited to projects."""
        if not self._project_entries and not self._exact_project_id:
            return None
        if not self._project_entries:
            # Only the older setting: the listing already carries each data
            # source's project id, so nothing has to be resolved.
            return {self._exact_project_id}, []
        key = ("scope", self._session_key(), "\x1f".join(e.lower() for e in self._project_entries),
               self.include_sub_projects, self._exact_project_id)
        cached = _cached_lookup(key)
        if cached is not None:
            return cached
        allowed, unknown = _resolve_projects(self.list_projects(), self._project_entries, self.include_sub_projects)
        if self._exact_project_id:
            allowed = allowed | {self._exact_project_id}
        scope = (allowed, unknown)
        _store_lookup(key, scope)
        return scope

    def _require_projects(self) -> Optional[set]:
        """The allowed project ids, raising when the limit names only projects
        that are not on the site (as this user sees it). None = no limit."""
        scope = self._project_scope()
        if scope is None:
            return None
        allowed, unknown = scope
        if not allowed:
            raise RuntimeError(
                "This connection is limited to the Tableau project(s) "
                + ", ".join(f"'{e}'" for e in unknown)
                + ", and the signed-in user sees none of them on this site. Check the names in "
                "\"Projects\" and the user's permissions on those projects."
            )
        return allowed

    def _datasource_project_id(self, datasource_luid: str) -> Optional[str]:
        """The project a data source is in, as Tableau reports it for this user."""
        key = ("ds-project", self._session_key(), str(datasource_luid))
        cached = _cached_lookup(key)
        if cached is not None:
            return cached
        from urllib.parse import quote

        url = (
            f"{self.server_url.rstrip('/')}/api/{self._api_version}/sites/{self._site_id}"
            f"/datasources/{quote(str(datasource_luid), safe='')}?format=json"
        )
        resp = self._request("GET", url)
        if resp.status_code >= 300:
            raise RuntimeError(f"Data source lookup failed: HTTP {resp.status_code} {resp.text}")
        project_id = (((resp.json() or {}).get("datasource") or {}).get("project") or {}).get("id")
        if project_id:
            _store_lookup(key, project_id)
        return project_id

    def _check_datasource_in_scope(self, datasource_luid: str) -> None:
        """Refuse a data source outside the connection's project limit. The
        limit is a boundary, not a listing filter: an id learned elsewhere
        must not get around it."""
        allowed = self._require_projects()
        if allowed is None:
            return
        if self._datasource_project_id(datasource_luid) not in allowed:
            raise RuntimeError(
                f"Data source {datasource_luid} is outside the Tableau projects this connection is "
                "limited to. Query only the data sources listed in the schema."
            )

    @discovery_progress
    def get_schemas(self, prior_tables: Optional[Dict[str, Dict]] = None, progress_callback=None) -> List[Table]:
        """
        Build Table objects representing published datasources with columns
        discovered by combining VizQL read-metadata with Metadata GraphQL API (publishedDatasources).

        `prior_tables` enables INCREMENTAL discovery (same contract as the
        Power BI client): a mapping of previously indexed schema tables
        ({schema_table_name: {"columns": [...], "pks": [...], "fks": [...],
        "metadata_json": {...}}}). Datasources already present in it (matched
        by tableau.datasourceLuid, with non-empty columns) are rebuilt from the
        stored definition instead of re-fetching read-metadata + Metadata
        GraphQL per datasource — the listing alone decides what the caller can
        see, so only NEW datasources pay the two per-datasource metadata calls.
        Renames propagate from the listing; datasources that vanished from it
        drop out. Callers that must detect field-level drift in known
        datasources (scheduled/background reindexing) should NOT pass
        prior_tables.
        """
        import logging
        from concurrent.futures import ThreadPoolExecutor, as_completed

        datasources = self.list_published_datasources()
        tables: List[Table] = []
        scope = self._project_scope()
        if scope is not None and scope[1]:
            # A listed project that no longer resolves (renamed, or hidden from
            # this user) must not read as "its data sources were deleted".
            self.mark_discovery_incomplete(
                "tableau projects",
                RuntimeError("No project matches " + ", ".join(f"'{e}'" for e in scope[1])),
            )

        # datasourceLuid -> prior entry (entries without columns are ignored so
        # a previously-unreadable datasource still gets a real introspection).
        prior_by_luid: Dict[str, Dict] = {}
        for entry in (prior_tables or {}).values():
            try:
                meta = ((entry or {}).get("metadata_json") or {}).get("tableau") or {}
                luid = meta.get("datasourceLuid")
                if luid and (entry.get("columns") or []):
                    prior_by_luid[str(luid)] = entry
            except IndexingCancelled:
                raise
            except Exception:
                continue

        introspect: List[Dict] = []
        for ds in discovery_items(datasources, 'datasets', label=lambda ds: ds.get('name') or ds.get('id')):
            entry = prior_by_luid.get(str(ds.get("id")))
            if entry is not None:
                tables.append(self._table_from_prior(ds, entry))
            else:
                introspect.append(ds)

        if prior_by_luid:
            logging.info(
                "Tableau incremental discovery: %d datasource(s) reused from prior catalog, "
                "%d introspected live",
                len(tables), len(introspect),
            )

        with ThreadPoolExecutor(max_workers=10) as pool:
            try:
                futures = {pool.submit(self._combined_fields_for_datasource, ds["id"]): ds for ds in introspect}
                for fut in discovery_items(as_completed(futures), 'dataset_schemas', label=lambda fut: futures[fut].get('name') or futures[fut].get('id'), total=len(futures)):
                    ds = futures[fut]
                    try:
                        ds_description, fields = fut.result()
                    except IndexingCancelled:
                        raise
                    except Exception as discovery_error:
                        self.mark_discovery_incomplete("tableau catalog", discovery_error)
                        continue
                    columns = [
                        TableColumn(
                            name=(f.get("fieldCaption") or f.get("fieldName") or ""),
                            dtype=(f.get("dataType") or "unknown"),
                            description=f.get("description"),
                            metadata=f.get("metadata"),
                        )
                        for f in fields
                    ]
                    table_name = f"{(ds.get('project_name') or '').strip()}/{ds.get('name') or ds.get('id')}".strip("/")
                    tables.append(Table(
                        name=table_name,
                        description=ds_description,
                        columns=columns,
                        pks=[],
                        fks=[],
                        is_active=True,
                        metadata_json=self._datasource_metadata(ds, table_name),
                    ))
            except IndexingCancelled:
                for pending in futures:
                    pending.cancel()
                raise
        return tables

    def _table_from_prior(self, ds: Dict, entry: Dict) -> Table:
        """Rebuild a known datasource's Table from its stored definition
        (incremental discovery). Columns come from the prior catalog; the
        name, project, and path are refreshed from the live listing so
        renames/moves propagate without metadata calls."""
        table_name = f"{(ds.get('project_name') or '').strip()}/{ds.get('name') or ds.get('id')}".strip("/")
        columns = []
        for c in entry.get("columns") or []:
            name = c.get("name") if isinstance(c, dict) else getattr(c, "name", None)
            if not name:
                continue
            dtype = c.get("dtype") if isinstance(c, dict) else getattr(c, "dtype", None)
            desc = c.get("description") if isinstance(c, dict) else None
            meta = c.get("metadata") if isinstance(c, dict) else None
            columns.append(TableColumn(name=name, dtype=dtype or "unknown", description=desc, metadata=meta))
        return Table(
            name=table_name,
            description=None,
            columns=columns,
            pks=[],
            fks=[],
            is_active=True,
            metadata_json=self._datasource_metadata(ds, table_name),
        )

    def _datasource_metadata(self, ds: Dict, table_name: str) -> Dict:
        return {
            "tableau": {
                "datasourceLuid": ds.get("id"),
                "projectId": ds.get("project_id"),
                "projectName": ds.get("project_name"),
                "name": ds.get("name"),
                "path": table_name,
                "siteName": self.site_name,
            }
        }

    def get_schema(self, table_name: str) -> Table:
        """
        Resolve a single datasource by project/name or by id, then fetch fields via read-metadata.
        Accepts:
          - datasource LUID (exact id)
          - "project/datasource" name path
          - datasource display name (first match)
        """
        datasources = self.list_published_datasources()
        target = None
        # Direct id match
        for ds in datasources:
            if ds.get("id") == table_name:
                target = ds
                break
        if not target:
            # project/name path
            for ds in datasources:
                path = f"{(ds.get('project_name') or '').strip()}/{ds.get('name') or ''}".strip("/")
                if path == table_name:
                    target = ds
                    break
        if not target:
            # fallback: first name match
            for ds in datasources:
                if (ds.get("name") or "") == table_name:
                    target = ds
                    break
        if not target:
            raise RuntimeError(f"Datasource not found for '{table_name}'")

        ds_description, fields = self._combined_fields_for_datasource(target["id"])
        if not fields:
            raise RuntimeError(
                "No fields returned. Ensure Metadata API is enabled or VizQL Data Service (Headless BI) is available for your site."
            )
        columns = [
            TableColumn(
                name=(f.get("fieldCaption") or f.get("fieldName") or ""),
                dtype=(f.get("dataType") or "unknown"),
                description=f.get("description"),
                metadata=f.get("metadata"),
            )
            for f in fields
        ]
        resolved_name = f"{(target.get('project_name') or '').strip()}/{target.get('name') or target.get('id')}".strip("/")
        metadata_json = {
            "tableau": {
                "datasourceLuid": target.get("id"),
                "projectId": target.get("project_id"),
                "projectName": target.get("project_name"),
                "name": target.get("name"),
                "path": resolved_name,
                "siteName": self.site_name,
            }
        }
        return Table(
            name=resolved_name,
            description=ds_description,
            columns=columns,
            pks=[],
            fks=[],
            is_active=True,
            metadata_json=metadata_json
        )

    def execute_query(
        self,
        datasource_luid: str,
        fields: List[Dict],
        filters: Optional[List[Dict]] = None,
        return_format: str = "OBJECTS",
        disaggregate: bool = False,
        max_rows: Optional[int] = None,
    ):
        """
        Execute Headless BI query-datasource against a published datasource and return a DataFrame.
        """

        self.connect()
        self._check_datasource_in_scope(datasource_luid)
        url = f"{self.server_url.rstrip('/')}/api/v1/vizql-data-service/query-datasource"
        body = {
            "datasource": {
                "datasourceLuid": datasource_luid,
            },
            "query": {
                "fields": fields or [],
                "filters": filters or [],
            },
            "options": {
                "returnFormat": return_format,
                "debug": False,
                "disaggregate": disaggregate,
            },
        }

        resp = self._request("POST", url, json=body)
        if _vds_unavailable(resp):
            # Not "HTTP 403": a switched-off service is a server setting, not
            # this user being refused the data.
            raise RuntimeError(
                "query-datasource could not run: VizQL Data Service is not available on this Tableau "
                "server (it needs Tableau Cloud or Tableau Server 2025.1 or later, with the service "
                f"enabled), or the data source no longer exists. {resp.text}"
            )
        if resp.status_code >= 300:
            raise RuntimeError(f"query-datasource failed: HTTP {resp.status_code} {resp.text}")
        payload = resp.json() or {}
        data = payload.get("data")
        if data is None:
            return pd.DataFrame([])
        # Normalize to DataFrame
        if isinstance(data, list):
            if len(data) == 0:
                return pd.DataFrame([])
            if isinstance(data[0], dict):
                df = pd.DataFrame(data)
            elif isinstance(data[0], list):
                # Map columns from fields list if available
                col_names = []
                for f in fields or []:
                    alias = f.get("fieldAlias")
                    caption = f.get("fieldCaption")
                    col_names.append(alias or caption or "col")
                df = pd.DataFrame(data, columns=col_names if col_names else None)
            else:
                df = pd.DataFrame(data)
        elif isinstance(data, dict):
            # Single object
            df = pd.DataFrame([data])
        else:
            df = pd.DataFrame([])

        if max_rows is not None and max_rows > 0 and len(df) > max_rows:
            df = df.head(max_rows)
        return df

    def prompt_schema(self) -> str:
        schemas = self.get_schemas()
        return ServiceFormatter(schemas).table_str

    @property
    def description(self):
        text = "Tableau Client: discover schemas via Metadata API and query published data sources via VizQL Data Service."
        text += self.system_prompt()

        return text
    
    def system_prompt(self):
        text = """
Executes VizQL queries against Tableau data sources to answer business questions from published data. This tool allows you to retrieve aggregated and filtered data with proper sorting and grouping.

## IMPORTANT: This client is NOT SQL-based
Tableau does NOT accept a SQL string. Do NOT call `execute_query("SELECT ...")` — that will fail.
The `execute_query` method signature is:

    execute_query(datasource_luid: str, fields: list[dict], filters: list[dict] = None, ...) -> pandas.DataFrame

Both `datasource_luid` and `fields` are REQUIRED. `datasource_luid` is the version-4 UUID of the
published data source (take it from the schema). `fields` is a list of field dicts (see examples below).
Call it on the connection client using the exact client_key, e.g.
`ds_clients["<client_key>"].execute_query(datasource_luid="...", fields=[...])`.

## Examples

```python
# Quick profiling: record count
df = ds_clients["<client_key>"].execute_query(
  datasource_luid="version-4 UUID (take it from the schema)",
  fields=[{"fieldCaption": "Order ID", "function": "COUNT", "fieldAlias": "Total Records"}]
)
```

```python
# Top 10 customers by revenue (with current year filter)
df = ds_clients["<client_key>"].execute_query(
  datasource_luid="version-4 UUID (take it from the schema)",
  fields=[
    {"fieldCaption": "Customer Name"},
    {
      "fieldCaption": "Sales",
      "function": "SUM",
      "fieldAlias": "Total Revenue",
      "sortDirection": "DESC",
      "sortPriority": 1
    }
  ],
  filters=[
    {
      "field": {"fieldCaption": "Customer Name"},
      "filterType": "TOP",
      "howMany": 10,
      "direction": "TOP",
      "fieldToMeasure": {"fieldCaption": "Sales", "function": "SUM"}
    },
    {
      "field": {"fieldCaption": "Order Date"},
      "filterType": "DATE",
      "periodType": "YEARS",
      "dateRangeType": "CURRENT"
    }
  ]
)
```

```python
# Monthly sales trend (last 12 months)
df = ds_clients["<client_key>"].execute_query(
  datasource_luid="version-4 UUID (take it from the schema)",
  fields=[
    {
      "fieldCaption": "Order Date",
      "function": "TRUNC_MONTH",
      "fieldAlias": "Month",
      "sortDirection": "ASC",
      "sortPriority": 1
    },
    {"fieldCaption": "Sales", "function": "SUM", "fieldAlias": "Monthly Sales"},
    {"fieldCaption": "Order ID", "function": "COUNT", "fieldAlias": "Order Count"}
  ],
  filters=[
    {
      "field": {"fieldCaption": "Order Date"},
      "filterType": "DATE",
      "periodType": "MONTHS",
      "dateRangeType": "LAST",
      "amount": 12
    }
  ]
)
```

### Data Volume Management
- **Always prefer aggregation** - Use aggregated fields (SUM, COUNT, AVG, etc.) instead of raw row-level data to reduce response size
- **Profile data before querying** - When unsure about data volume, first run a COUNT query to understand the scale:
  ```json
  {
    "fields": [
      {
        "fieldCaption": "Order ID",
        "function": "COUNT",
        "fieldAlias": "Total Records"
      }
    ]
  }
  ```
- **Use TOP filters for rankings** - When users ask for "top N" results, use TOP filter type to limit results at the database level
- **Apply restrictive filters** - Use SET, QUANTITATIVE, or DATE filters to reduce data volume before processing
- **Avoid row-level queries when possible** - Only retrieve individual records when specifically requested and the business need is clear

### Field Usage Guidelines
- **Prefer existing fields** - Use fields already modeled in the data source rather than creating custom calculations
- **Use calculations sparingly** - Only create calculated fields when absolutely necessary and the calculation cannot be achieved through existing fields and aggregations
- **Validate field availability** - Always check field metadata before constructing queries

### Query Construction
- **Group by meaningful dimensions** - Ensure grouping supports the business question being asked
- **Order results logically** - Use sortDirection and sortPriority to present data in a meaningful way
- **Use appropriate date functions** - Choose the right date aggregation (YEAR, QUARTER, MONTH, WEEK, DAY, or TRUNC_* variants)
- **Leverage filter capabilities** - Use the extensive filter options to narrow results

## Data Profiling Strategy

When a query might return large amounts of data, follow this profiling approach:

**Step 1: Count total records**
```json
{
  "fields": [
    {
      "fieldCaption": "Primary_Key_Field",
      "function": "COUNT",
      "fieldAlias": "Total Records"
    }
  ]
}
```

**Step 2: Count by key dimensions**
```json
{
  "fields": [
    {
      "fieldCaption": "Category",
      "fieldAlias": "Category"
    },
    {
      "fieldCaption": "Order ID",
      "function": "COUNT",
      "fieldAlias": "Record Count"
    }
  ]
}
```

**Step 3: Apply appropriate aggregation or filtering based on counts**

## Filter Types and Usage

### SET Filters
Filter by specific values:
```json
{
  "field": {"fieldCaption": "Region"},
  "filterType": "SET",
  "values": ["North", "South", "East"],
  "exclude": false
}
```

### TOP Filters  
Get top/bottom N records by a measure:
```json
{
  "field": {"fieldCaption": "Customer Name"},
  "filterType": "TOP",
  "howMany": 10,
  "direction": "TOP",
  "fieldToMeasure": {"fieldCaption": "Sales", "function": "SUM"}
}
```

### QUANTITATIVE Filters
Filter numeric ranges:
```json
{
  "field": {"fieldCaption": "Sales"},
  "filterType": "QUANTITATIVE_NUMERICAL",
  "quantitativeFilterType": "RANGE",
  "min": 1000,
  "max": 50000,
  "includeNulls": false
}
```

### DATE Filters
Filter relative date periods:
```json
{
  "field": {"fieldCaption": "Order Date"},
  "filterType": "DATE",
  "periodType": "MONTHS",
  "dateRangeType": "LAST"
}
```

## Example Queries (JSON structure)
- The JSON snippets below illustrate the shape of `fields` and `filters` when constructing queries.

"""

        return text

    # ----------------------------
    # Internal helpers
    # ----------------------------

    def _build_headers(self) -> Dict[str, str]:
        if not self._auth_token or not self._site_id:
            raise RuntimeError("Not authenticated")
        return {
            "X-Tableau-Auth": self._auth_token,
            "X-Tableau-Site-Id": self._site_id,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _vizql_read_metadata(self, datasource_luid: str) -> List[Dict]:
        """
        Call VizQL Data Service read-metadata for a single datasource and return fields list.
        """
        self.connect()
        url = f"{self.server_url.rstrip('/')}/api/v1/vizql-data-service/read-metadata"
        body = {
            "datasource": {
                "datasourceLuid": datasource_luid,
            },
            "options": {
                "returnFormat": "OBJECTS",
                "debug": False,
            },
        }
        resp = self._request("POST", url, json=body)
        if _vds_unavailable(resp):
            # Feature or endpoint may be unavailable; allow fallback to Metadata API
            return []
        if resp.status_code >= 300:
            raise RuntimeError(f"read-metadata failed for {datasource_luid}: HTTP {resp.status_code} {resp.text}")
        payload = resp.json() or {}
        fields = payload.get("data") or []
        if not isinstance(fields, list):
            return []
        return fields

    def _metadata_fields_for_datasource(self, datasource_luid: str) -> tuple:
        """
        Fetch fields via Tableau Metadata API using publishedDatasources(filter: { luid: "..." }).
        Returns (datasource_description, list of field dicts with enriched metadata).
        """
        self.connect()
        # The id travels as a GraphQL variable, never spliced into the query text.
        query = """
            query datasourceFieldInfo($luid: String!) {
              publishedDatasources(filter: { luid: $luid }) {
                name
                description
                fields {
                  name
                  description
                  __typename
                  ... on ColumnField { dataType role }
                  ... on CalculatedField { dataType role formula }
                  ... on BinField { dataType }
                  ... on GroupField { dataType role }
                }
              }
            }
            """.strip()
        result = self._metadata_graphql_post(query, {"luid": str(datasource_luid)})
        if not isinstance(result, dict) or not result.get("data"):
            return None, []
        data = result.get("data") or {}
        published = data.get("publishedDatasources") or []
        if not isinstance(published, list) or len(published) == 0:
            return None, []
        ds_info = published[0] or {}
        ds_description = ds_info.get("description")
        raw_fields = ds_info.get("fields") or []
        if not isinstance(raw_fields, list):
            return ds_description, []
        out: List[Dict] = []
        for f in raw_fields:
            if not isinstance(f, dict):
                continue
            # Build metadata dict for BI semantics
            metadata = {}
            if f.get("__typename"):
                metadata["__typename"] = f["__typename"]
            if f.get("formula"):
                metadata["formula"] = f["formula"]
            if f.get("role"):
                metadata["role"] = f["role"]
            out.append(
                {
                    "fieldName": f.get("name") or "",
                    "fieldCaption": f.get("name") or "",
                    "dataType": f.get("dataType") or "unknown",
                    "description": f.get("description"),
                    "metadata": metadata if metadata else None,
                }
            )
        return ds_description, out

    def _combined_fields_for_datasource(self, datasource_luid: str) -> tuple:
        """
        Combine VizQL read-metadata with Metadata API fields by name, preferring VizQL types.
        Returns (datasource_description, list of enriched field dicts).
        """
        read_fields = self._vizql_read_metadata(datasource_luid)  # list of dicts
        ds_description, gql_fields = self._metadata_fields_for_datasource(datasource_luid)
        if not read_fields and not gql_fields:
            return ds_description, []
        name_to_gql = {str(f.get("fieldName") or f.get("fieldCaption") or f.get("name") or ""): f for f in gql_fields}
        combined: List[Dict] = []
        for rf in read_fields or []:
            n = str(rf.get("fieldCaption") or rf.get("fieldName") or "")
            gf = name_to_gql.get(n, {})
            combined.append(
                {
                    "fieldName": rf.get("fieldName") or n,
                    "fieldCaption": n,
                    "dataType": rf.get("dataType") or gf.get("dataType") or "unknown",
                    "description": gf.get("description"),
                    "metadata": gf.get("metadata"),
                }
            )
        # Include any extra fields present only in GQL
        read_names = {str(rf.get("fieldCaption") or rf.get("fieldName") or "") for rf in (read_fields or [])}
        for gf in gql_fields or []:
            n = str(gf.get("fieldCaption") or gf.get("fieldName") or gf.get("name") or "")
            if n and n not in read_names:
                combined.append(
                    {
                        "fieldName": gf.get("fieldName") or n,
                        "fieldCaption": n,
                        "dataType": gf.get("dataType") or "unknown",
                        "description": gf.get("description"),
                        "metadata": gf.get("metadata"),
                    }
                )
        return ds_description, combined

    def _metadata_graphql_post(self, query: str, variables: Optional[Dict] = None) -> Dict:
        """
        POST to Tableau Metadata GraphQL endpoint and return JSON dict.
        """
        self.connect()
        base_url = self.server_url.rstrip('/')
        url = f"{base_url}/api/metadata/graphql"
        payload = {"query": query}
        if variables:
            payload["variables"] = variables
        resp = self._request("POST", url, json=payload, extra_headers={"X-Requested-With": "XMLHttpRequest"})
        if resp.status_code >= 300:
            return {"errors": [{"message": f"HTTP {resp.status_code}", "raw": resp.text}]}
        try:
            return resp.json() or {}
        except Exception:
            return {"errors": [{"message": "Invalid JSON", "raw": resp.text}]}

    # Note: _extract_fields_from_metadata_result removed as we now query a single shape

    def _vizql_site_prefix(self) -> str:
        """
        Build the site-scoped prefix for VizQL endpoints (Tableau Cloud/Server).
        On Default site (empty contentUrl), returns empty string.
        """
        if self.site_name:
            content = str(self.site_name).strip()
            if content and content.lower() != "default":
                return f"/t/{content}"
        return ""


def _cached_session(key: str) -> Optional[tuple]:
    with _SESSIONS_LOCK:
        entry = _SESSIONS.get(key)
        if entry is None:
            return None
        token, site_id, signed_in_at = entry
        if time.monotonic() - signed_in_at > _SESSION_MAX_AGE_SEC:
            _SESSIONS.pop(key, None)
            return None
        _SESSIONS.move_to_end(key)
        return token, site_id


def _store_session(key: str, token: str, site_id: str) -> None:
    with _SESSIONS_LOCK:
        _SESSIONS[key] = (token, site_id, time.monotonic())
        _SESSIONS.move_to_end(key)
        while len(_SESSIONS) > _SESSION_CACHE_SIZE:
            old, _ = _SESSIONS.popitem(last=False)
            _SIGNIN_LOCKS.pop(old, None)


def _cached_lookup(key: tuple):
    with _SESSIONS_LOCK:
        entry = _LOOKUPS.get(key)
        if entry is None:
            return None
        value, stored_at = entry
        if time.monotonic() - stored_at > _LOOKUP_MAX_AGE_SEC:
            _LOOKUPS.pop(key, None)
            return None
        _LOOKUPS.move_to_end(key)
        return value


def _store_lookup(key: tuple, value) -> None:
    with _SESSIONS_LOCK:
        _LOOKUPS[key] = (value, time.monotonic())
        _LOOKUPS.move_to_end(key)
        while len(_LOOKUPS) > _LOOKUP_CACHE_SIZE:
            _LOOKUPS.popitem(last=False)


def reset_caches() -> None:
    """Forget every shared session and lookup (tests; nothing in the app needs it)."""
    with _SESSIONS_LOCK:
        _SESSIONS.clear()
        _SIGNIN_LOCKS.clear()
        _LOOKUPS.clear()


def _resolve_projects(projects: List[Dict], entries: List[str], include_sub_projects: bool) -> tuple:
    """``(allowed ids, unmatched entries)`` for a project limit.

    An entry is tried as a project id, then as a path from a top-level project
    ("Finance/Sales"; a top-level project's path is its name), then as the
    bare name of nested projects: every one of that name. Names compare
    without case.
    Tableau lets two projects share a name under different parents, which is
    what the path form is for.
    """
    by_id = {p["id"]: p for p in projects if p.get("id")}
    children: Dict[str, List[str]] = {}
    for p in by_id.values():
        parent = p.get("parent_id")
        if parent in by_id:
            children.setdefault(parent, []).append(p["id"])

    def path_of(pid: str) -> str:
        parts, seen = [], set()
        while pid in by_id and pid not in seen:
            seen.add(pid)
            parts.append(by_id[pid]["name"].strip().lower())
            pid = by_id[pid].get("parent_id")
        return "/".join(reversed(parts))

    paths = {pid: path_of(pid) for pid in by_id}
    allowed: set = set()
    unknown: List[str] = []
    for entry in entries:
        wanted = entry.strip().lower()
        as_path = "/".join(part.strip() for part in wanted.split("/"))
        matches = [pid for pid in by_id if pid.lower() == wanted]
        if not matches:
            matches = [pid for pid, path in paths.items() if path == as_path]
        if not matches:
            # No top-level project has this name (its path would have matched).
            matches = [pid for pid, p in by_id.items() if p["name"].strip().lower() == wanted]
        if not matches:
            unknown.append(entry)
            continue
        stack = list(matches)
        while stack:
            pid = stack.pop()
            if pid in allowed:
                continue
            allowed.add(pid)
            if include_sub_projects:
                stack.extend(children.get(pid, []))
    return allowed, unknown


def _forget_session(key: str, token: Optional[str] = None) -> None:
    """Drop a shared session — only if it is still ``token`` when one is given,
    so a session another thread just renewed survives."""
    with _SESSIONS_LOCK:
        entry = _SESSIONS.get(key)
        if entry is not None and (token is None or entry[0] == token):
            _SESSIONS.pop(key, None)
