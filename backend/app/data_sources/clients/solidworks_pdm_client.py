"""SOLIDWORKS PDM Professional connector over the PDM Web API (read-only, live).

The PDM Professional Web API Server (IIS, ``https://host/<site>/api/``) signs a
vault user in with ``POST {vault}/authenticate`` and answers with a bearer
token. Everything here runs as that vault user, so PDM's folder, state and file
permissions decide what is seen. Nothing is indexed or stored.

Two surfaces share one identity:

  * tables, through ``execute_query`` (a JSON spec): ``files`` (search by name,
    folder and data card variables), ``card_variables``, ``bom``, ``where_used``,
    ``history``, ``versions``, ``state_changes`` and ``workflow_states``;
  * files, through ``search_files`` / ``list_files`` / ``read_file``: drawings,
    models and documents in the vault, read with the same readers as any other
    file source (SOLIDWORKS and STEP files included).

The Web API can also check in, change states and delete. ``OPS`` is the
complete list of what this client can send: every request goes through
``_request`` with one of those entries, and none of them changes the vault.

The API answers searches in one piece (no paging), so a broad search over a
large vault is one large answer: it is read with a size cap and the row limit
is applied here, with a notice on the frame saying how many rows matched.

Messages leaving this module are fixed strings: never a request URL, a
response body or a credential.
"""
from __future__ import annotations

import base64
import fnmatch
import hashlib
import hmac
import io
import json
import logging
import mimetypes
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urljoin, urlsplit

import pandas as pd
import requests

from app.ai.prompt_formatters import ServiceFormatter, Table, TableColumn
from app.core.egress import pinned_session
from app.data_sources.clients._atlassian_dc_http import TRANSPORT_ERRORS, flag
from app.data_sources.clients._document_text import (
    DOC_EXTS, doc_text_is_usable, extract_document_text_from_bytes,
)
from app.data_sources.clients._file_source_common import (
    EXCEL_EXTS, DocumentText, FileTooLargeError, NamedBytes, read_excel_sheet,
)
from app.data_sources.clients.base import Capability, DataSourceClient, SearchStopped
from app.data_sources.clients.progress import discovery_progress

logger = logging.getLogger(__name__)

DEFAULT_MAX_ROWS = 20_000
DEFAULT_MAX_FILE_MB = 100
ROOT_FOLDER_ID = 1
MAX_BOM_DEPTH = 50
_MAX_RESPONSE_BYTES = 128 * 1024 * 1024
_MAX_FILES_PER_QUERY = 200         # files one card/bom/history query may name
_MAX_CARD_LOOKUPS = 2_000          # files one `files` query may read data cards for
_MAX_WHERE_USED_LOOKUPS = 1_000
_PARALLEL = 6
_INFO_BATCH = 500
_CONNECT_TIMEOUT_S = 10
_READ_TIMEOUT_S = 120
_META_TTL_S = 600
_SESSION_IDLE_S = 900
_MAX_SESSIONS = 128
_MAX_DOWNLOAD_HOPS = 4
_SEARCH_WORDS = 5

# op -> (method, path under /api/). The only requests this client can send.
OPS: dict[str, tuple[str, str]] = {
    "login": ("POST", "{vault}/authenticate"),
    "vault_info": ("GET", "{vault}/info"),
    "api_version": ("GET", "version/webapi"),
    "search": ("POST", "{vault}/search"),
    "search_variables": ("POST", "{vault}/searchvariables"),
    "browse": ("GET", "{vault}/folders/{folder_id}/browse"),
    "file_info": ("GET", "{vault}/files/{file_id}/{version}/info"),
    "files_info": ("POST", "{vault}/files/info"),
    "info_from_path": ("POST", "{vault}/files/infofrompath"),
    "variables": ("GET", "{vault}/files/{file_id}/{version}/variables"),
    "configurations": ("GET", "{vault}/files/{file_id}/{version}/configurations"),
    "references": ("GET", "{vault}/files/{file_id}/{version}/references"),
    "where_used": ("GET", "{vault}/files/{file_id}/{version}/whereused"),
    "bom_info": ("GET", "{vault}/files/{file_id}/{version}/bominfo"),
    "history": ("GET", "{vault}/files/{file_id}/history"),
    "versions": ("GET", "{vault}/files/{file_id}/versions"),
    "transitions": ("GET", "{vault}/files/{file_id}/{version}/transitions"),
    "download": ("GET", "{vault}/files/{file_id}/{version}/download"),
    "computed_bom": ("GET", "{vault}/bom/{bom_id}/{file_id}/{version}/{folder_id}/computed"),
    "named_bom": ("GET", "{vault}/bom/{bom_id}/{version}/{folder_id}/named"),
    "workflows": ("GET", "{vault}/workflows"),
    "users": ("GET", "{vault}/users"),
}

HISTORY_TYPES = {1: "share", 2: "rename", 3: "move", 4: "rollback", 5: "delete", 7: "version", 9: "label",
                 10: "transition", 11: "revision", 12: "cold store"}
VERSION_KINDS = {0: "version", 1: "revision", 2: "label"}
VARIABLE_TYPES = {1: "text", 2: "int", 3: "float", 4: "bool", 5: "date"}

_FILE_COLUMNS = [
    ("name", "str", "file name with its extension, e.g. BR-100.sldprt"),
    ("path", "str", "vault path, e.g. /Designs/Frame/BR-100.sldprt"),
    ("folder", "str", "folder path in the vault"),
    ("extension", "str", "sldprt = part, sldasm = assembly, slddrw = drawing"),
    ("state", "str", "current workflow state, e.g. Released"),
    ("version", "int", "latest version number"),
    ("modified_at", "datetime", None),
    ("size", "int", "bytes"),
    ("checked_out", "bool", None),
    ("checked_out_by", "str", "vault user holding the check-out"),
    ("file_id", "str", "pass as `file` in the other tables, or to read_file"),
]
TABLES: dict[str, dict] = {
    "files": {
        "description": "Every file in the vault this identity can see: search by name, folder, workflow state, date "
                       "and data card variables. card_columns adds data card values as columns.",
        "columns": _FILE_COLUMNS,
    },
    "card_variables": {
        "description": "Data card values of a file, one row per configuration and variable (part number, description, "
                       "material, revision, ...). Needs `file`.",
        "columns": [("file_name", "str", None), ("file_id", "str", None),
                    ("configuration", "str", "'@' is the file-level tab"), ("variable", "str", None),
                    ("value", "str", None), ("type", "str", None)],
    },
    "bom": {
        "description": "Bill of materials of an assembly, one row per line, plus the BOM layout's own columns. "
                       "Needs `file`.",
        "columns": [("root", "str", "the assembly asked for"), ("level", "int", "1 = direct child"),
                    ("parent_name", "str", None), ("file_name", "str", None), ("configuration", "str", None),
                    ("quantity", "float", "per parent; empty when the layout has no quantity"),
                    ("total_quantity", "float", "in the whole root assembly"), ("version", "int", None),
                    ("path", "str", None), ("file_id", "str", None),
                    ("source", "str", "bom = a PDM BOM layout, references = file references only (no quantities)")],
    },
    "where_used": {
        "description": "The assemblies and drawings that use a file, level by level. Needs `file`.",
        "columns": [("item", "str", "the file asked for"), ("level", "int", "1 = uses it directly"),
                    ("used_by", "str", "the assembly or drawing"), ("uses", "str", "the file it uses on this level"),
                    ("configuration", "str", None), ("version", "int", None), ("path", "str", None),
                    ("file_id", "str", None)],
    },
    "history": {
        "description": "Who did what to a file and when: versions, revisions, state changes, renames, moves. Needs `file`.",
        "columns": [("file_name", "str", None), ("file_id", "str", None), ("date", "datetime", None),
                    ("type", "str", "version | revision | transition | rename | move | ..."), ("event", "str", None),
                    ("user", "str", None), ("version", "int", None), ("comment", "str", None)],
    },
    "versions": {
        "description": "Versions, revisions and labels of a file. Needs `file`.",
        "columns": [("file_name", "str", None), ("file_id", "str", None),
                    ("kind", "str", "version | revision | label"), ("version", "int", None), ("revision", "str", None),
                    ("text", "str", None), ("date", "datetime", None), ("size", "int", None)],
    },
    "state_changes": {
        "description": "Workflow transitions of a file (who released it, when, from which state). Needs `file`.",
        "columns": [("file_name", "str", None), ("file_id", "str", None), ("date", "datetime", None),
                    ("from_state", "str", None), ("to_state", "str", None), ("user", "str", None),
                    ("version", "int", None), ("comment", "str", None)],
    },
    "workflow_states": {
        "description": "The vault's workflows and the states in each.",
        "columns": [("workflow", "str", None), ("state", "str", None), ("workflow_id", "int", None),
                    ("state_id", "int", None)],
    },
}
_FILE_TABLES = ("card_variables", "bom", "where_used", "history", "versions", "state_changes")

_URL_MESSAGE = ("The PDM Web API URL must be the HTTP(S) address of the SOLIDWORKS PDM Web API Server, such as "
                "https://pdm.example.com, with no query, fragment or user name in it.")
_HTTPS_REQUIRED = "HTTPS is required. Enable Allow HTTP only for an isolated test lab."
_VAULT_REQUIRED = "Enter the vault name exactly as it appears in SOLIDWORKS PDM."
_NO_CREDENTIAL = "Provide a SOLIDWORKS PDM username and password."
_LOGIN_REFUSED = "SOLIDWORKS PDM refused the sign-in. Check the username and password."
_LOGIN_BAD_REQUEST = ("SOLIDWORKS PDM could not sign in to that vault (HTTP {status}). Check the vault name, the "
                      "username and the password.")
_NOT_FOUND_API = ("No PDM Web API answered at that address (HTTP 404). Check the URL, including the port or site path, "
                  "and the vault name.")
_SESSION_LOST = "The SOLIDWORKS PDM session ended and could not be restored. Try again."
_FORBIDDEN = "SOLIDWORKS PDM refused access to that for this identity (HTTP 403)."
_NOT_FOUND = "Not found in the vault, or this identity may not see it."
_NOT_API = ("The server answered, but not with the SOLIDWORKS PDM Web API. Check the URL: it is the address of the "
            "Web API Server, not of Web2.")
_REDIRECTED = "The server redirected the request. Enter the final address of the PDM Web API Server."
_UNREACHABLE = "Cannot reach the SOLIDWORKS PDM Web API Server. Check the URL, DNS and network access."
_PROXY = ("Could not reach SOLIDWORKS PDM through the deployment's proxy (HTTPS_PROXY). Check the proxy, or add the "
          "PDM host to NO_PROXY if it is reachable directly.")
_TLS = ("Could not verify the SOLIDWORKS PDM server's TLS certificate. Add the issuing CA to the deployment trust store "
        "(REQUESTS_CA_BUNDLE), or turn off Verify SSL for this connection.")
_TIMEOUT = "SOLIDWORKS PDM did not answer in time. Narrow the search and try again."
_TOO_LARGE = "SOLIDWORKS PDM's answer is larger than the size limit. Narrow the search (a folder, a name or a card value)."
_THROTTLED = "SOLIDWORKS PDM is refusing more requests right now (HTTP {status}). Try again in a minute."
_SERVER_ERROR = "SOLIDWORKS PDM could not complete {what} (HTTP {status})."
_NO_SEARCH = ("This SOLIDWORKS PDM Web API Server has no search service. Search needs PDM Professional 2024 or later "
              "on the Web API Server.")
_BAD_SPEC = ('A PDM query must be a JSON object like {"table": "files", "filter": {"name": "*bracket*"}}.')
_UNKNOWN_TABLE = "Unknown PDM table {table!r}. Available tables: {tables}."
_UNKNOWN_KEYS = "Unknown key(s) for {table}: {keys}. Allowed: {allowed}."
_UNKNOWN_COLUMNS = "Unknown column(s) for {table}: {columns}. Available: {available}."
_BAD_LIMIT = "The limit must be a positive whole number."
_BAD_FILTER = ("A filter is a JSON object of column -> value: a string (with * wildcards), a number, true/false, a list "
               'of values, or a range such as {"gte": "2025-01-01"}.')
_BAD_CARD = 'card is a JSON object of data card variable -> value, such as {"Material": "*6061*"}.'
_NEEDS_FILE = ('The {table} table needs a file: {{"table": "{table}", "file": "BR-100.sldprt"}} (a name, a vault path '
               "or a file_id).")
_TOO_MANY_FILES = "Name at most {n} files in one query."
_TOO_MANY_CARDS = ("{found} files matched, and data cards can be read for at most {cap} files in one query. Narrow the "
                   "search, or search by the card value with card.")
_TOO_MANY_PARENTS = ("Following every level of where-used needs more than {cap} lookups. Ask for fewer levels.")
_FILE_NOT_FOUND = "No file {ref!r} that this identity can see."
_FILE_AMBIGUOUS = "Several files are named {ref!r}. Use a path or file_id: {options}"
_BAD_FILE_ID = "That is not a PDM file id; use an id returned by list_files or search_files."
_BAD_FOLDER = "No folder {ref!r} that this identity can see. Use a vault path such as /Designs, or a folder id from list_files."
_NO_LAYOUT = "No BOM layout named {name!r} for this file. Available: {options}."
_NO_CONFIG = "No configuration named {name!r} in this file. Available: {options}."
_FILES_OFF = "Reading files is turned off for this connection; query the tables instead."
_FILE_TOO_LARGE = "The file is larger than this connection's size limit."
_NO_DOWNLOAD = "SOLIDWORKS PDM did not return the file. It may not be on the archive server, or this identity may not read it."
_DOWNLOAD_HTTP = ("SOLIDWORKS PDM pointed the download to an unencrypted address, which is refused. Set up HTTPS on the "
                  "server the Web API uses for downloads.")

_FILE_ID_RE = re.compile(r"^(\d{1,10})(?:@(\d{1,10}))?(?:v(\d{1,6}))?$")
_FOLDER_ID_RE = re.compile(r"^folder:(\d{1,10})$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_QTY_RE = re.compile(r"^(qty\.?|quantity|reference count|ref\.? count|count|menge|cantidad|quantité|quantità|antal)$", re.I)
_QTY_CELL_RE = re.compile(r"^(\d[\d.,' \u00a0\u202f]*|[.,]\d+)([^\d]*)$")
_WORD_RE = re.compile(r"[^\s,;()\[\]{}\"']+")
_STOPWORDS = {"the", "a", "an", "of", "for", "in", "on", "and", "or", "to", "with", "file", "files", "drawing",
              "drawings", "part", "parts", "assembly", "model", "find", "show", "all"}


def _quantity(text: str | None) -> float | None:
    """A BOM quantity cell as a number, or None when it can't be read with certainty.

    The cell is text in the vault's own number format, which the API doesn't name: "1,000" is a thousand in one
    vault and one in another, so that one stays unread rather than wrong.
    """
    match = _QTY_CELL_RE.match((text or "").strip())
    if not match:
        return None
    number = re.sub(r"[ '\u00a0\u202f]", " ", match[1].strip()).rstrip(".,")
    if " " in number:
        if not re.match(r"^\d{1,3}( \d{3})+([.,]\d+)?$", number):
            return None
        number = number.replace(" ", "")
        return float(number.replace(",", "."))
    marks = [c for c in number if c in ".,"]
    if not marks:
        return float(number)
    if len(marks) == 1:
        whole, part = re.split(r"[.,]", number)
        if len(part) == 3 and 1 <= len(whole) <= 3 and not whole.startswith("0"):
            return None
        return float(f"{whole or 0}.{part}")
    group, last = marks[0], marks[-1]
    if group != last:
        if marks.count(last) != 1:
            return None
        whole, part = number.rsplit(last, 1)
    else:
        whole, part = number, "0"
    if not re.match(r"^\d{1,3}(%s\d{3})+$" % re.escape(group), whole):
        return None
    return float(whole.replace(group, "") + "." + part)


class SolidworksPdmError(ValueError):
    """A fixed, user-facing SOLIDWORKS PDM connector error."""


class SolidworksPdmHTTPError(SolidworksPdmError):
    """One failed exchange. ``kind`` is a stable machine word; the text is fixed."""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


class _Session:
    """One signed-in vault identity: its bearer token, shared by every client with the same login."""

    def __init__(self):
        self.lock = threading.RLock()
        self.token: str | None = None
        self.expires: float | None = None
        self.last_used = time.monotonic()
        self.meta: dict[str, tuple[float, object]] = {}
        self.slots = threading.BoundedSemaphore(_PARALLEL)     # requests in flight for this identity


_SESSIONS: dict[str, _Session] = {}
_SESSIONS_LOCK = threading.Lock()
_KEY_SECRET = os.urandom(32)


def clear_cache() -> None:
    with _SESSIONS_LOCK:
        _SESSIONS.clear()


# ---------------------------------------------------------------------- helpers
def parse_base_url(value, allow_http: bool) -> tuple[str, str]:
    """``(base, host)``; a pasted trailing ``/api`` is accepted and dropped."""
    text = str(value or "").strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise SolidworksPdmError(_URL_MESSAGE) from None
    if (parts.scheme.lower() not in ("http", "https") or not parts.hostname or "@" in parts.netloc
            or parts.query or parts.fragment or re.search(r"[\s\\]", text)):
        raise SolidworksPdmError(_URL_MESSAGE)
    if parts.scheme.lower() == "http" and not allow_http:
        raise SolidworksPdmError(_HTTPS_REQUIRED)
    segments = [s for s in parts.path.split("/") if s]
    if any(s in (".", "..") for s in segments):
        raise SolidworksPdmError(_URL_MESSAGE)
    if segments and segments[-1].lower() == "api":
        segments.pop()
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    netloc = f"{host}:{port}" if port else host
    return f"{parts.scheme.lower()}://{netloc}" + "".join(f"/{s}" for s in segments), parts.hostname


def _int(value) -> int | None:
    try:
        return None if value is None or isinstance(value, bool) else int(value)
    except (TypeError, ValueError):
        return None


def _bounded(value, default: int, low: int, high: int) -> int:
    number = _int(value)
    return default if not number else max(low, min(high, number))


def _dicts(value) -> list[dict]:
    """The dict rows of an answer: a list, or a single object where the API returns one."""
    if isinstance(value, dict):
        return [value]
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _str(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _ext(name) -> str:
    return os.path.splitext(str(name or ""))[1].lstrip(".").lower()


def _token_expiry(token: str) -> float | None:
    """The monotonic time a JWT stops being accepted, from its own ``exp`` (unverified: only a hint to renew early)."""
    try:
        body = token.split(".")[1]
        exp = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))).get("exp")
        return time.monotonic() + float(exp) - time.time()
    except Exception:
        return None


def _like(text: str) -> str:
    """The API's ``%`` wildcard for the ``*`` the query language uses."""
    return re.sub(r"%+", "%", str(text).replace("*", "%"))


def _file_ref(info) -> dict:
    """A ``FileInfo`` ({File, Folder, Version, Config}) as flat values; missing parts are None."""
    info = _dict(info)
    file = _dict(info.get("File")) or info
    folder, config = _dict(info.get("Folder")), _dict(info.get("Config"))
    return {"id": _int(file.get("FileId")), "name": _str(file.get("FileName")),
            "folder_id": _int(folder.get("FolderId")), "folder": _str(folder.get("FolderPath")),
            "version": _int(info.get("Version")), "configuration": _str(config.get("ConfigurationName")),
            "configuration_id": _int(config.get("ConfigurationId"))}


def _is_true(value) -> bool:
    return bool(_int(value)) if not isinstance(value, bool) else value


class SolidworksPdmClient(DataSourceClient):
    capabilities = {Capability.QUERY, Capability.LIST_FILES, Capability.READ_FILE, Capability.SEARCH_FILES}
    sql_literal_style = "standard"     # execute_query takes a JSON spec; string params render as '...'
    cheap_live_listing = True

    def __init__(self, base_url: str, vault: str | None = None, include_documents: bool = True,
                 max_rows: int = DEFAULT_MAX_ROWS, max_file_size_mb: int = DEFAULT_MAX_FILE_MB,
                 allow_http: bool = False, verify_ssl: bool = True, username: str | None = None,
                 password: str | None = None, **kwargs):
        self.allow_http = flag(allow_http)
        self.verify_ssl = flag(verify_ssl) if verify_ssl is not None else True
        self._base, self.host = parse_base_url(base_url, self.allow_http)
        self.vault = str(vault or "").strip()
        if not self.vault or self.vault in (".", "..") or re.search(r"[/\\?#\x00-\x1f]", self.vault):
            raise SolidworksPdmError(_VAULT_REQUIRED)
        self.include_documents = flag(include_documents) if include_documents is not None else True
        if not self.include_documents:
            self.capabilities = {Capability.QUERY}
        self.max_rows = _bounded(max_rows, DEFAULT_MAX_ROWS, 1, 100_000)
        self._max_bytes = _bounded(max_file_size_mb, DEFAULT_MAX_FILE_MB, 1, 500) * 1024 * 1024
        self._username = (username or "").strip()
        self._password = password or ""
        if not self._username or not self._password:
            raise SolidworksPdmError(_NO_CREDENTIAL)
        self._key = hmac.new(_KEY_SECRET, "\0".join(
            (self._base, self.vault.lower(), self._username, self._password)).encode("utf-8", "surrogatepass"),
            hashlib.sha256).hexdigest()
        self._local = threading.local()

    # ================================================================== transport
    def _http(self) -> requests.Session:
        http = getattr(self._local, "http", None)
        if http is None:
            http = pinned_session()
            http.headers["Accept"] = "application/json"
            self._local.http = http
        return http

    def _session(self) -> _Session:
        now = time.monotonic()
        with _SESSIONS_LOCK:
            for key in [k for k, s in _SESSIONS.items() if now - s.last_used > _SESSION_IDLE_S and k != self._key]:
                del _SESSIONS[key]
            while len(_SESSIONS) >= _MAX_SESSIONS and self._key not in _SESSIONS:
                del _SESSIONS[min(_SESSIONS, key=lambda k: _SESSIONS[k].last_used)]
            session = _SESSIONS.setdefault(self._key, _Session())
            session.last_used = now
        return session

    def _url(self, op: str, ids: dict) -> tuple[str, str]:
        method, template = OPS[op]
        values = {k: str(int(v)) for k, v in ids.items()}
        return method, f"{self._base}/api/" + template.format(vault=quote(self.vault, safe=""), **values)

    def _exchange(self, method: str, url: str, *, params=None, body=None, token=None, cap=_MAX_RESPONSE_BYTES,
                  deadline=None) -> tuple[int, bytes, dict]:
        """One request, redirects not followed. Returns (status, body, headers)."""
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        timeout = (_CONNECT_TIMEOUT_S, _READ_TIMEOUT_S)
        if deadline is not None:
            left = max(1.0, deadline - time.monotonic())
            timeout = (min(timeout[0], left), min(timeout[1], left))
        failure, status, chunks, out = None, None, [], {}
        try:
            # verify goes with the request: on the session, REQUESTS_CA_BUNDLE would override a False (psf/requests#3829).
            with self._http().request(method, url, params=params, data=data, headers=headers, timeout=timeout,
                                      allow_redirects=False, stream=True, verify=self.verify_ssl) as resp:
                status, out = resp.status_code, {k.lower(): v for k, v in resp.headers.items()}
                size = 0
                if (_int(out.get("content-length")) or 0) > cap:
                    failure = "too_large"
                elif status == 200:
                    for chunk in resp.iter_content(256 * 1024):
                        size += len(chunk)
                        if size > cap:
                            failure = "too_large"
                            break
                        if deadline is not None and time.monotonic() > deadline:
                            failure = "timeout"
                            break
                        chunks.append(chunk)
        except requests.exceptions.SSLError:
            failure = "tls"
        except requests.exceptions.ProxyError:
            failure = "proxy"
        except (requests.exceptions.Timeout, TimeoutError):
            failure = "timeout"
        except TRANSPORT_ERRORS as exc:
            failure = "timeout" if "timed out" in str(exc).lower() else "unreachable"
            logger.debug("solidworks_pdm transport failure: %s", type(exc).__name__)
        # Raised outside the except blocks, so no exception chain carries the URL.
        if failure:
            raise SolidworksPdmHTTPError(failure, {"tls": _TLS, "proxy": _PROXY, "timeout": _TIMEOUT,
                                                   "too_large": _TOO_LARGE}.get(failure, _UNREACHABLE), status)
        return status, b"".join(chunks), out

    @staticmethod
    def _json(body: bytes, headers: dict):
        text = body.decode("utf-8-sig", errors="replace").strip()
        if not text:
            return None
        if "html" in (headers.get("content-type") or "").lower() or text[:1] == "<":
            raise SolidworksPdmHTTPError("not_api", _NOT_API, 200)
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            pass
        raise SolidworksPdmHTTPError("not_api", _NOT_API, 200)

    def _login(self) -> str:
        method, url = self._url("login", {})
        status, body, headers = self._exchange(method, url, body={"Username": self._username, "Password": self._password})
        if status in (401, 403):
            raise SolidworksPdmHTTPError("auth", _LOGIN_REFUSED, status)
        if status == 404:
            raise SolidworksPdmHTTPError("not_api", _NOT_FOUND_API, status)
        if 300 <= status < 400:
            raise SolidworksPdmHTTPError("redirect", _REDIRECTED, status)
        if status in (429, 503):
            raise SolidworksPdmHTTPError("throttled", _THROTTLED.format(status=status), status)
        if status != 200:
            raise SolidworksPdmHTTPError("login", _LOGIN_BAD_REQUEST.format(status=status), status)
        answer = self._json(body, headers)
        token = _dict(answer).get("JwtString")
        if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]+", token):
            # The API's own sample treats an empty JwtString as "not authorized".
            if isinstance(answer, dict):
                raise SolidworksPdmHTTPError("auth", _LOGIN_REFUSED, status)
            raise SolidworksPdmHTTPError("not_api", _NOT_API, status)
        return token

    def _token(self, refused: str | None = None) -> str:
        """The session's bearer token, signing in when there is none, it is about to expire, or ``refused`` was."""
        session = self._session()
        with session.lock:
            stale = session.expires is not None and session.expires - time.monotonic() < 30
            if session.token is None or stale or (refused is not None and session.token == refused):
                session.token = None
                session.token = self._login()
                session.expires = _token_expiry(session.token)
                if session.expires is not None and session.expires - time.monotonic() < 60:
                    session.expires = None      # clocks disagree: rely on the 401 instead of signing in every call
            return session.token

    def _request(self, op: str, what: str, *, params=None, body=None, deadline=None, **ids):
        """One signed-in API call, signing in again once if the token was refused. Returns the decoded answer."""
        method, url = self._url(op, ids)
        token = self._token()
        for attempt in range(2):
            with self._session().slots:
                status, raw, headers = self._exchange(method, url, params=params, body=body, token=token, deadline=deadline)
            if status != 401 or attempt:
                break
            token = self._token(refused=token)
        self._raise_for(op, status, what)
        return self._json(raw, headers)

    @staticmethod
    def _raise_for(op: str, status: int, what: str) -> None:
        if status in (200, 204):
            return
        if op in ("search", "search_variables") and status in (404, 405, 501):
            raise SolidworksPdmHTTPError("no_search", _NO_SEARCH, status)
        if status == 401:
            raise SolidworksPdmHTTPError("session", _SESSION_LOST, status)
        if status == 403:
            raise SolidworksPdmHTTPError("forbidden", _FORBIDDEN, status)
        if status in (404, 410):
            raise SolidworksPdmHTTPError("not_found", _NOT_FOUND, status)
        if 300 <= status < 400:
            raise SolidworksPdmHTTPError("redirect", _REDIRECTED, status)
        if status in (429, 503):
            raise SolidworksPdmHTTPError("throttled", _THROTTLED.format(status=status), status)
        raise SolidworksPdmHTTPError("server", _SERVER_ERROR.format(what=what, status=status), status)

    def _cached(self, name: str, loader):
        session = self._session()
        hit = session.meta.get(name)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        value = loader()
        session.meta[name] = (time.monotonic() + _META_TTL_S, value)
        return value

    def _parallel(self, fn, items: list) -> list:
        """``fn`` over ``items`` with a few requests in flight, in order; the first failure stops the rest."""
        if len(items) < 2:
            return [fn(i) for i in items]
        with ThreadPoolExecutor(max_workers=_PARALLEL, thread_name_prefix="pdm") as pool:
            futures = [pool.submit(fn, i) for i in items]
            try:
                return [f.result() for f in futures]
            except BaseException:
                for f in futures:
                    f.cancel()
                raise

    # ================================================================== vault objects
    def _norm_path(self, path) -> str:
        """A folder path as ``/A/B`` from the vault root, whether the API gives it relative or as a local vault view."""
        text = str(path or "").replace("\\", "/").strip()
        segments = [s for s in text.split("/") if s]
        if segments and _DRIVE_RE.match(segments[0]):
            lowered = [s.lower() for s in segments]
            cut = lowered.index(self.vault.lower()) + 1 if self.vault.lower() in lowered else 1
            segments = segments[cut:]
        return "/" + "/".join(segments)

    def _api_path(self, path: str) -> str:
        return self._norm_path(path).replace("/", "\\")

    def _users(self) -> dict[int, str]:
        def load():
            try:
                rows = _dicts(self._request("users", "reading users"))
            except SolidworksPdmHTTPError as exc:
                if exc.kind in ("forbidden", "not_found", "server"):
                    return {}
                raise
            out = {}
            for row in rows:
                info = _dict(row.get("UserInfo"))
                uid = _int(info.get("UserId"))
                if uid is not None:
                    out[uid] = _str(row.get("FullName")) or _str(info.get("UserName")) or str(uid)
            return out
        return self._cached("users", load)

    def _object(self, raw: dict) -> dict | None:
        """One ``ObjectInfo`` as a ``files`` row (plus private keys), or None for a deleted or non-file/folder one."""
        oid, name, kind = _int(raw.get("Id")), _str(raw.get("Name")), _int(raw.get("Type"))
        if oid is None or not name or _is_true(raw.get("IsDeleted")) or kind not in (0, 1):
            return None
        folder = self._norm_path(raw.get("Path"))
        if folder.rsplit("/", 1)[-1].lower() == name.lower() and (kind == 1 or folder.lower().endswith("/" + name.lower())):
            folder = folder.rsplit("/", 1)[0] or "/"        # the server gave the object's own path
        path = f"{folder.rstrip('/')}/{name}"
        parent = _int(raw.get("ParentFolderId")) or 0
        locked = _is_true(raw.get("IsLocked"))
        return {
            "name": name, "path": path, "folder": folder, "extension": _ext(name) if kind == 1 else None,
            "state": _str(raw.get("State")), "version": _int(raw.get("Version")),
            "modified_at": _str(raw.get("ModifiedDate")), "size": _int(raw.get("Size")) or 0, "checked_out": locked,
            "checked_out_by": _int(raw.get("LockedBy")) if locked else None,
            "file_id": f"{oid}@{parent or 0}" if kind == 1 else f"folder:{oid}",
            "_id": oid, "_folder_id": parent, "_is_folder": kind == 0,
        }

    def _objects(self, answer) -> list[dict]:
        return [o for o in (self._object(r) for r in _dicts(answer)) if o]

    def _name_users(self, rows: list[dict]) -> None:
        if any(r.get("checked_out_by") is not None for r in rows):
            users = self._users()
            for r in rows:
                uid = r.get("checked_out_by")
                if isinstance(uid, int):
                    r["checked_out_by"] = users.get(uid, str(uid))

    def _search(self, name: str = "", *, folder: str | None = None, subfolders: bool = True, card: dict | None = None,
                any_card: bool = False, kinds: int = 1, deadline=None) -> list[dict]:
        """``POST searchvariables`` over latest versions. ``kinds``: 1 files, 2 folders, 3 both."""
        body = {
            "Name": _like(name), "ObjectTypeCriteria": kinds,
            "StartPath": self._api_path(folder) if folder and self._norm_path(folder) != "/" else "",
            "PathCriteria": 2 if subfolders else 1, "VersionCriteria": 1,
            "SearchOperand": 0 if not card else (2 if any_card else 1),
            "Variables": [{"VariableName": k, "SearchValue": _like(v)} for k, v in (card or {}).items()],
        }
        rows = self._objects(self._request("search_variables", "the search", body=body, deadline=deadline))
        found = {}
        for row in rows:                 # a file shared into several folders is one row per folder
            found.setdefault((row["_is_folder"], row["_id"], row["_folder_id"]), row)
        rows = list(found.values())
        if folder:
            root = self._norm_path(folder).rstrip("/").lower()
            rows = [r for r in rows if r["folder"].lower() == (root or "/")
                    or (subfolders and (r["folder"].lower() + "/").startswith(root + "/"))]
        return rows

    def _infos(self, ids: list[int]) -> list[dict]:
        out = []
        for start in range(0, len(ids), _INFO_BATCH):
            out += self._objects(self._request("files_info", "reading file details", body=ids[start:start + _INFO_BATCH]))
        return out

    def _by_name(self, text: str) -> list[dict]:
        rows = [r for r in self._search(text) if r["name"].lower() == text.lower()]
        if not rows:                    # "BR-100" for BR-100.sldprt
            rows = [r for r in self._search(text + ".*") if os.path.splitext(r["name"])[0].lower() == text.lower()]
        return rows

    def _id_exists(self, fid: int) -> bool:
        try:
            rows = self._objects(self._request("file_info", "reading file details", file_id=fid, version=0,
                                               params={"folderId": 0}))
        except SolidworksPdmHTTPError as exc:
            if exc.kind not in ("not_found", "server"):
                raise
            return False
        return any(r["_id"] == fid and not r["_is_folder"] for r in rows)

    def _resolve(self, ref) -> dict:
        """The file for a file_id, a vault path or a file name, as a ``files`` row; ``_version`` is the version to read."""
        text = str(ref if ref is not None else "").strip()
        match = _FILE_ID_RE.match(text)
        named = self._by_name(text) if text.isdigit() else []    # "100234" may be an id, or 100234.sldprt
        if match and not (named and not self._id_exists(int(text))):
            fid, folder_id = int(match[1]), int(match[2] or 0)
            rows = self._objects(self._request("file_info", "reading file details", file_id=fid, version=0,
                                               params={"folderId": folder_id}))
            row = next((r for r in rows if r["_id"] == fid and not r["_is_folder"]), None)
            if row is None:
                raise SolidworksPdmHTTPError("not_found", _FILE_NOT_FOUND.format(ref=text[:120]))
            if any(r["_id"] != fid for r in named):
                options = ", ".join(f"{r['path']} ({r['file_id']})" for r in [row, *named][:10])
                raise SolidworksPdmError(_FILE_AMBIGUOUS.format(ref=text[:120], options=options))
            row["_folder_id"] = folder_id or row["_folder_id"]
            row["_version"] = int(match[3]) if match[3] else (row["version"] or 0)
            return row
        if not text:
            raise SolidworksPdmError(_BAD_FILE_ID)
        if "/" in text or "\\" in text:
            try:
                rows = self._objects(self._request("info_from_path", "finding the file", body=self._api_path(text)))
            except SolidworksPdmHTTPError as exc:
                if exc.kind not in ("not_found", "server"):
                    raise
                rows = []
            rows = [r for r in rows if not r["_is_folder"]]
        else:
            rows = named or self._by_name(text)
        if not rows:
            raise SolidworksPdmHTTPError("not_found", _FILE_NOT_FOUND.format(ref=text[:120]))
        if len({r["_id"] for r in rows}) > 1:
            options = ", ".join(f"{r['path']} ({r['file_id']})" for r in rows[:10])
            raise SolidworksPdmError(_FILE_AMBIGUOUS.format(ref=text[:120], options=options))
        row = rows[0]
        row["_version"] = row["version"] or 0
        return row

    # ================================================================== prompts / discovery
    @property
    def description(self):
        return f"SOLIDWORKS PDM vault {self.vault} at {self.host} (read-only, live)" + "\n\n" + self.system_prompt()

    def system_prompt(self):
        text = f"""
        ## SOLIDWORKS PDM Integration (read-only, live)
        Query the vault via `execute_query(query)` where `query` is a JSON string. Tables: {', '.join(TABLES)}.

        Find files (aggregate the frame in pandas):
        ```json
        {{"table": "files", "filter": {{"name": "*bracket*", "extension": "sldprt", "state": "Released"}},
         "folder": "/Designs", "card": {{"Material": "*6061*"}}, "card_columns": ["Part Number", "Description"]}}
        ```
        - `filter` (optional): column -> value. Strings match whole values case-insensitively with `*` wildcards; a list
          matches any of its values; null matches empty; ranges: {{"modified_at": {{"gte": "2025-01-01"}}}}.
        - `folder` (optional): a vault path; `"subfolders": false` stays in that folder. Paths use `/`.
        - `card` (optional): data card variable -> value, searched in the vault. Use this to find files by part number,
          description, material or project: those are card variables, not file names.
        - `card_columns` (optional): data card values to add as columns; for at most {_MAX_CARD_LOOKUPS} matched files.
        - `columns`, `limit` (optional): at most {self.max_rows} rows; a notice says when more matched. Filter by name,
          folder or card on a large vault: a search with none of them returns the whole vault.

        About one file: `file` is a name, a vault path or a file_id (or a list of up to {_MAX_FILES_PER_QUERY}):
        - {{"table": "card_variables", "file": "BR-100.sldprt"}} — all data card values; use it to learn the names of the
          vault's card variables before using `card`.
        - {{"table": "bom", "file": "FRAME.sldasm", "depth": 1}} — omit depth for all levels; `layout` picks a BOM layout
          and `configuration` a configuration. `quantity` is per parent, `total_quantity` in the whole assembly. source
          "references" means PDM offered no BOM layout: the rows are right but carry no quantities.
        - {{"table": "where_used", "file": "BR-100.sldprt", "levels": "all"}} (default 1 = direct parents).
        - {{"table": "history", "file": ...}}, {{"table": "versions", "file": ...}},
          {{"table": "state_changes", "file": ...}} — who released it and when.
        - {{"table": "workflow_states"}} — the state names this vault uses.

        Examples:
        ```python
        parts = client.execute_query('{{"table": "files", "filter": {{"extension": "sldprt"}}, "folder": "/Designs"}}')
        bom = client.execute_query('{{"table": "bom", "file": "/Designs/FRAME.sldasm"}}')
        ```
        """
        if self.include_documents:
            text += (
                "\n        ### Files\n"
                "        Models, drawings and documents in the vault are read with read_file(file_id): a SOLIDWORKS or\n"
                "        STEP file gives its properties, configurations and components, and a preview.\n"
                "        search_files(query) matches file names and the vault's own search; list_files(folder_id)\n"
                "        lists one folder (a path such as '/Designs', or none for the vault root).\n"
            )
        return text

    def prompt_schema(self):
        return ServiceFormatter(self.get_schemas()).table_str

    def get_schema_text(self):
        return self.prompt_schema()

    @staticmethod
    def _table(name: str) -> Table:
        spec = TABLES[name]
        return Table(name=name, description=spec["description"], pks=[], fks=[],
                     columns=[TableColumn(name=c, dtype=d, description=desc) for c, d, desc in spec["columns"]])

    @discovery_progress
    def get_schemas(self, progress_callback=None):
        """The fixed tables. The sign-in is checked, so a refused login never reads as an empty catalog."""
        self._token()
        return [self._table(name) for name in TABLES]

    def get_schema(self, table_name):
        return self._table(table_name) if table_name in TABLES else None

    # ================================================================== test
    def test_connection(self):
        """Sign in, then check the vault and its search separately so a partial setup says what is missing."""
        try:
            self._token()
            info = _dict(self._request("vault_info", "reading the vault"))
            version = None
            try:
                version = _str(_dict(self._request("api_version", "reading the version")).get("ProdAppVersion"))
            except SolidworksPdmHTTPError:
                pass
            try:
                self._search("bow-connection-check-no-such-file")
            except SolidworksPdmHTTPError as exc:
                return {"success": False, "message": f"Signed in as {self._username}, but search failed. {exc}",
                        "reachable": True}
        except SolidworksPdmHTTPError as exc:
            logger.info("solidworks_pdm test_connection failed: %s", exc.kind)
            result = {"success": False, "message": str(exc)}
            if exc.kind == "auth":
                result["login_refused"] = "rejected"
            return result
        except Exception as exc:
            logger.warning("solidworks_pdm test_connection failed unexpectedly: %s", type(exc).__name__)
            return {"success": False, "message": "SOLIDWORKS PDM connection test failed."}
        return {"success": True, "message": f"Connected to vault {self.vault} at {self.host} as {self._username}.",
                "details": {"host": self.host, "vault": self.vault, "identity": self._username,
                            "server_version": version, "vault_version": _str(info.get("Version"))}}

    # ================================================================== query
    _COMMON_KEYS = {"table", "filter", "columns", "limit"}
    _KEYS = {"files": {"folder", "subfolders", "card", "card_match", "card_columns"},
             "bom": {"file", "depth", "layout", "configuration"},
             "where_used": {"file", "levels", "configuration", "any_version"}, "workflow_states": set()}

    def _parse_spec(self, query) -> dict:
        spec = query
        if not isinstance(query, dict):
            try:
                spec = json.loads(str(query))
            except (TypeError, ValueError, RecursionError):
                spec = None
        if isinstance(spec, str):
            spec = {"table": spec}
        if not isinstance(spec, dict) or not spec.get("table"):
            raise SolidworksPdmError(_BAD_SPEC)
        table = str(spec["table"]).strip().lower()
        if table not in TABLES:
            raise SolidworksPdmError(_UNKNOWN_TABLE.format(table=str(spec["table"])[:80], tables=", ".join(TABLES)))
        allowed = self._COMMON_KEYS | self._KEYS.get(table, {"file"})
        unknown = [str(k) for k in spec if k not in allowed]
        if unknown:                      # a dropped condition would silently widen the answer
            raise SolidworksPdmError(_UNKNOWN_KEYS.format(table=table, keys=", ".join(unknown)[:200],
                                                          allowed=", ".join(sorted(allowed))))
        return {**spec, "table": table}

    def _limit(self, spec) -> int:
        raw = spec.get("limit")
        if raw is None:
            return self.max_rows
        limit = _int(raw)
        if limit is None or limit <= 0:
            raise SolidworksPdmError(_BAD_LIMIT)
        return min(limit, self.max_rows)

    def execute_query(self, query=None, **kwargs):
        """Run one JSON spec and return a DataFrame with the table's columns (see ``system_prompt``)."""
        spec = self._parse_spec(query if query is not None else kwargs)
        table, limit = spec["table"], self._limit(spec)
        types = {c: d for c, d, _ in TABLES[table]["columns"]}
        filters = self._parse_filter(spec.get("filter"))
        wanted = spec.get("columns")
        if isinstance(wanted, str):
            wanted = [w.strip() for w in wanted.split(",") if w.strip()]
        if wanted is not None and not (isinstance(wanted, list) and all(isinstance(w, str) for w in wanted)):
            raise SolidworksPdmError(_BAD_SPEC)
        notes: list[str] = []
        if table == "files":
            card_columns = self._card_columns(spec, types)
            self._check_columns(table, [*filters, *(wanted or [])], [*types, *card_columns])
            rows = self._file_rows(spec, filters, types, card_columns, limit)
            columns = [*types, *card_columns]
            if wanted:
                wanted = [*wanted, *card_columns]
        elif table == "workflow_states":
            columns = list(types)
            self._check_columns(table, [*filters, *(wanted or [])], columns)
            rows = self._workflow_rows()
        else:
            files = self._spec_files(spec)
            run = {"card_variables": self._card_rows, "bom": self._bom_rows, "where_used": self._where_used_rows,
                   "history": self._history_rows, "versions": self._version_rows,
                   "state_changes": self._transition_rows}[table]
            rows = [r for part in self._parallel(lambda f: run(f, spec), files) for r in part]
            extra = dict.fromkeys(k for r in rows for k in r if k not in types and not k.startswith("_"))
            columns = [*types, *extra]
            if rows or table != "bom":   # an empty BOM has no layout columns to check against
                self._check_columns(table, [*filters, *(wanted or [])], columns)
            if table == "bom" and any(r["source"] == "references" for r in rows):
                notes.append("PDM returned no BOM layout for this file, so these rows come from its file references: "
                             "they carry no quantities.")
        rows = [r for r in rows if self._matches(r, filters, types)]
        unread = sum(1 for r in rows if r.get("_unread_quantity"))
        if unread:
            notes.append(f"{unread} quantities could not be read with certainty (such as 1,000, which is a thousand or "
                         "one depending on the number format), so quantity and total_quantity are empty there and "
                         "below. The original text is in the layout's own column.")
        if len(rows) > limit:
            notes.insert(0, f"{len(rows)} rows matched; only the first {limit} are returned.")
        frame = self._frame(rows[:limit], list(dict.fromkeys(wanted)) if wanted else columns, types)
        if notes:
            frame.attrs["bow_notice"] = " ".join(notes)
        return frame

    @staticmethod
    def _check_columns(table: str, used, available) -> None:
        unknown = [str(c) for c in dict.fromkeys(used) if c not in available]
        if unknown:
            raise SolidworksPdmError(_UNKNOWN_COLUMNS.format(table=table, columns=", ".join(unknown)[:300],
                                                             available=", ".join(available)))

    @staticmethod
    def _parse_filter(raw) -> dict:
        if raw in (None, "", {}):
            return {}
        if not isinstance(raw, dict):
            raise SolidworksPdmError(_BAD_FILTER)
        for value in raw.values():
            if isinstance(value, dict):
                if not value or set(value) - {"gt", "gte", "lt", "lte", "eq", "ne"}:
                    raise SolidworksPdmError(_BAD_FILTER)
            elif isinstance(value, list):
                if not all(isinstance(v, (str, int, float)) for v in value):
                    raise SolidworksPdmError(_BAD_FILTER)
            elif value is not None and not isinstance(value, (str, int, float, bool)):
                raise SolidworksPdmError(_BAD_FILTER)
        return dict(raw)

    @staticmethod
    def _comparable(value, dtype):
        if value is None:
            return None
        if dtype == "datetime":
            ts = pd.to_datetime(value, utc=True, errors="coerce")
            return None if pd.isna(ts) else ts
        if dtype in ("int", "float", "bool"):
            try:
                return float(value)
            except (TypeError, ValueError):
                return None
        try:
            return float(value)          # card values are text; numbers in them compare as numbers
        except (TypeError, ValueError):
            return str(value).lower()

    def _equals(self, value, want, dtype) -> bool:
        if want is None or want == "":
            return value in (None, "")
        if isinstance(want, bool):
            return bool(value) == want
        if value is None:
            return False
        if dtype == "datetime":          # a date or a prefix of one: "2026-06-02", "2026-06"
            return str(value).lower().startswith(str(want).strip().lower())
        if dtype in ("int", "float"):
            return self._comparable(value, dtype) == self._comparable(want, dtype)
        want = str(want).lower().strip()
        # Only * is a wildcard: a name may hold [ ] or ?.
        pattern = "".join("*" if c == "*" else f"[{c}]" if c in "?[" else c for c in want)
        return fnmatch.fnmatchcase(str(value).lower(), pattern)

    def _matches(self, row: dict, filters: dict, types: dict) -> bool:
        for col, cond in filters.items():
            value, dtype = row.get(col), types.get(col, "card")
            if isinstance(cond, list):
                if not any(self._equals(value, w, dtype) for w in cond):
                    return False
            elif isinstance(cond, dict):
                have = self._comparable(value, dtype)
                for op, raw in cond.items():
                    want = self._comparable(raw, dtype)
                    if want is None:
                        raise SolidworksPdmError(_BAD_FILTER)
                    if op == "ne" and have is None:
                        continue
                    if have is None or (type(have) is not type(want)):
                        return False
                    if not {"gt": have > want, "gte": have >= want, "lt": have < want, "lte": have <= want,
                            "eq": have == want, "ne": have != want}[op]:
                        return False
            elif not self._equals(value, cond, dtype):
                return False
        return True

    @staticmethod
    def _frame(rows: list[dict], columns: list[str], types: dict) -> pd.DataFrame:
        frame = pd.DataFrame(rows, columns=columns) if rows else pd.DataFrame(columns=columns)
        for col in columns:
            kind = types.get(col)
            if kind == "datetime":
                frame[col] = pd.to_datetime(frame[col], utc=True, errors="coerce", format="mixed")
            elif kind in ("int", "float") and not frame.empty:
                frame[col] = pd.to_numeric(frame[col], errors="coerce")
        return frame

    # ---- files
    @staticmethod
    def _card_columns(spec, types) -> list[str]:
        raw = spec.get("card_columns") or []
        if isinstance(raw, str):
            raw = [r.strip() for r in raw.split(",")]
        if not isinstance(raw, list) or not all(isinstance(r, str) and r.strip() for r in raw):
            raise SolidworksPdmError(_BAD_SPEC)
        out = list(dict.fromkeys(r.strip() for r in raw))
        clash = [c for c in out if c in types]
        if clash:
            raise SolidworksPdmError(f"card_columns names file columns, which are already returned: {', '.join(clash)}.")
        return out

    def _file_rows(self, spec, filters, types, card_columns, limit) -> list[dict]:
        card = spec.get("card") or {}
        if not isinstance(card, dict) or not all(
                isinstance(k, str) and k.strip() and isinstance(v, (str, int, float)) for k, v in card.items()):
            raise SolidworksPdmError(_BAD_CARD)
        folder = spec.get("folder")
        if folder is not None and not isinstance(folder, str):
            raise SolidworksPdmError(_BAD_FOLDER.format(ref=str(folder)[:80]))
        subfolders = flag(spec["subfolders"]) if spec.get("subfolders") is not None else True
        # What the search can narrow on the server; every filter is applied again below on the rows that come back.
        if isinstance(filters.get("extension"), (str, list)):       # ".sldprt" and "sldprt" are the same extension
            exts = filters["extension"]
            filters["extension"] = [str(e).lstrip(".") for e in exts] if isinstance(exts, list) else exts.lstrip(".")
        name, exts, patterns = filters.get("name"), filters.get("extension"), [""]
        if isinstance(name, str) and name:
            patterns = [name]
        elif isinstance(name, list) and 0 < len(name) <= 50:
            patterns = [str(n) for n in name]
        elif not name and isinstance(exts, (str, list)) and exts:
            exts = [exts] if isinstance(exts, str) else exts
            if len(exts) <= 10:
                patterns = [f"*.{e}" for e in exts]
        any_card = str(spec.get("card_match") or "all").lower() == "any"
        found: dict = {}
        for rows in self._parallel(lambda p: self._search(p, folder=folder, subfolders=subfolders, card=card,
                                                          any_card=any_card), patterns):
            for row in rows:
                found.setdefault((row["_id"], row["_folder_id"]), row)
        plain = {k: v for k, v in filters.items() if k in types and k != "checked_out_by"}
        rows = [r for r in found.values() if self._matches(r, plain, types)]
        rows.sort(key=lambda r: r["path"].lower())
        self._name_users(rows)
        if "checked_out_by" in filters:
            rows = [r for r in rows if self._matches(r, {"checked_out_by": filters["checked_out_by"]}, types)]
        if card_columns:
            narrowed = any(k in card_columns for k in filters)
            targets = rows if narrowed else rows[:limit]
            if len(targets) > _MAX_CARD_LOOKUPS:
                raise SolidworksPdmError(_TOO_MANY_CARDS.format(found=len(rows), cap=_MAX_CARD_LOOKUPS))
            for row, values in zip(targets, self._parallel(self._card_of, targets)):
                for col in card_columns:
                    row[col] = values.get(col.lower())
        return rows

    def _card_of(self, row: dict) -> dict:
        """The file's data card as ``variable -> value``: the file-level tab first, then the configurations."""
        out: dict = {}
        cards = self._cards(row)
        for card in sorted(cards, key=lambda c: c["configuration"] != "@"):
            if card["value"]:
                out.setdefault(card["variable"].lower(), card["value"])
        return out

    def _cards(self, row: dict) -> list[dict]:
        answer = self._request("variables", "reading data card values", file_id=row["_id"],
                               version=row.get("_version") or row["version"] or 0, params={"folderId": row["_folder_id"]})
        return [{"configuration": _str(cfg.get("ConfigurationName")) or "@", "variable": _str(var.get("VarName")),
                 "value": _str(var.get("VarValue")), "type": VARIABLE_TYPES.get(_int(var.get("VarType")))}
                for cfg in _dicts(answer) for var in _dicts(cfg.get("Models")) if _str(var.get("VarName"))]

    # ---- one file
    def _spec_files(self, spec) -> list[dict]:
        raw = spec.get("file")
        refs = raw if isinstance(raw, list) else [raw]
        refs = [r for r in refs if isinstance(r, (str, int)) and not isinstance(r, bool) and str(r).strip()]
        if not refs:
            raise SolidworksPdmError(_NEEDS_FILE.format(table=spec["table"]))
        if len(refs) > _MAX_FILES_PER_QUERY:
            raise SolidworksPdmError(_TOO_MANY_FILES.format(n=_MAX_FILES_PER_QUERY))
        return self._parallel(self._resolve, list(dict.fromkeys(str(r) for r in refs)))

    def _card_rows(self, file: dict, spec) -> list[dict]:
        return [{"file_name": file["name"], "file_id": file["file_id"], **card} for card in self._cards(file)]

    def _configuration_id(self, file: dict, name) -> int:
        """-1 (the API's "unspecified") when no configuration is asked for."""
        if name in (None, ""):
            return -1
        rows = _dicts(self._request("configurations", "reading configurations", file_id=file["_id"],
                                    version=file["_version"], params={"folderId": file["_folder_id"]}))
        names = {(_str(r.get("ConfigurationName")) or ""): _int(r.get("ConfigurationId")) for r in rows}
        for key, value in names.items():
            if key.lower() == str(name).strip().lower() and value is not None:
                return value
        raise SolidworksPdmError(_NO_CONFIG.format(name=str(name)[:80], options=", ".join(list(names)[:20]) or "none"))

    def _bom_rows(self, file: dict, spec) -> list[dict]:
        depth = spec.get("depth")
        if depth not in (None, "", "all"):
            depth = _int(depth)
            if not depth or depth < 1:
                raise SolidworksPdmError("depth must be a positive whole number, or omitted for all levels.")
        depth = min(depth, MAX_BOM_DEPTH) if isinstance(depth, int) else MAX_BOM_DEPTH
        ids = {"file_id": file["_id"], "version": file["_version"]}
        params = {"folderId": file["_folder_id"]}
        try:
            offered = _dict(self._request("bom_info", "reading BOM layouts", params=params, **ids))
        except SolidworksPdmHTTPError as exc:
            if exc.kind not in ("not_found", "server"):
                raise
            offered = {}
        computed = _dicts(_dict(offered.get("ComputedBOM")).get("BOMList"))
        named = _dicts(_dict(offered.get("NamedBOM")).get("BOMList"))
        wanted = _str(spec.get("layout"))
        pick, is_named = None, False
        if wanted:
            for group, flagged in ((computed, False), (named, True)):
                pick = pick or next((b for b in group if (_str(b.get("BOMName")) or "").lower() == wanted.lower()), None)
                if pick:
                    is_named = flagged
                    break
            if pick is None:
                options = ", ".join(n for n in (_str(b.get("BOMName")) for b in [*computed, *named]) if n)
                raise SolidworksPdmError(_NO_LAYOUT.format(name=wanted[:80], options=options or "none"))
        elif computed:
            pick = computed[0]
        config = self._configuration_id(file, spec.get("configuration"))
        if pick is not None and _int(pick.get("BOMId")) is not None:
            if is_named:
                if spec.get("depth") not in (None, "", "all") or spec.get("configuration") not in (None, ""):
                    raise SolidworksPdmError("A saved BOM is returned as it was saved: leave out depth and configuration.")
                answer = self._request("named_bom", "reading the BOM", bom_id=_int(pick["BOMId"]),
                                       version=_int(pick.get("VersionNo")) or 0, folder_id=file["_folder_id"])
                return self._named_bom(answer, file)
            answer = self._request("computed_bom", "reading the BOM", bom_id=_int(pick["BOMId"]),
                                   folder_id=file["_folder_id"], params={"configId": config, "latest": "false"}, **ids)
            rows = self._computed_bom(answer, file, depth)
            if rows is not None:
                return rows
            if wanted:
                raise SolidworksPdmHTTPError("not_api", _SERVER_ERROR.format(what="reading that BOM layout", status=200))
        answer = self._request("references", "reading file references", params={**params, "configId": config}, **ids)
        return self._reference_rows(answer, file, depth)

    @staticmethod
    def _bom_values(row: dict, columns: list[tuple[int | None, str]]) -> dict:
        """A BOM line's cells by column name.

        The API documents the line only as "BOMRow", without its members, so its cells are found by shape: a list
        of {ColumnNo, Value} objects (the documented form of a named BOM), or a plain list in column order.
        """
        names = {no: name for no, name in columns}
        for value in row.values():
            if not isinstance(value, list) or not value:
                continue
            cells = [c for c in value if isinstance(c, dict) and "ColumnNo" in c]
            if cells:
                return {names[_int(c["ColumnNo"])]: _str(c.get("Value")) for c in cells if _int(c["ColumnNo"]) in names}
            if len(value) == len(columns) and not any(isinstance(c, (dict, list)) for c in value):
                return {name: _str(v) for (_, name), v in zip(columns, value)}
        return {}

    @staticmethod
    def _bom_line(base: dict, cells: dict, fixed) -> dict:
        """``base`` plus the layout's own cells; a layout column named like one of ours keeps its own column."""
        for name, value in cells.items():
            if _QTY_RE.match(name) and base["quantity"] is None:
                base["quantity"] = _quantity(value)
                base["_unread_quantity"] = bool(value and value.strip()) and base["quantity"] is None
            base[f"{name} (BOM)" if name in fixed else name] = value
        return base

    def _computed_bom(self, answer, file: dict, depth: int) -> list[dict] | None:
        """The lines of a ``ComputedBOM`` tree, or None when nothing in it could be read as a line."""
        answer = _dict(answer)
        columns = [(_int(c.get("ColumnNo")), _str(c.get("ColumnName")) or f"Column {i + 1}")
                   for i, c in enumerate(_dicts(answer.get("Columns")))]
        fixed = {c for c, _, _ in TABLES["bom"]["columns"]}
        root, rows, readable = _dict(answer.get("File")), [], False
        stack = [(child, 1, file["name"], 1.0) for child in reversed(_dicts(root.get("References")))]
        lines = bool(stack)
        while stack:
            node, level, parent, multiplier = stack.pop()
            raw = _dict(node.get("File"))
            ref = _file_ref(raw)
            if ref["id"] is None and ref["name"] is None:       # a BOMRow that wraps its FileInfo
                ref = next((r for r in (_file_ref(v) for v in raw.values() if isinstance(v, dict))
                            if r["id"] is not None or r["name"]), ref)
            cells = self._bom_values(raw, columns)
            readable = readable or bool(cells) or ref["name"] is not None
            line = self._bom_line(self._bom_base(file, level, parent, ref, "bom"), cells, fixed)
            if line["file_name"] is None:
                line["file_name"] = next((v for k, v in cells.items() if k.lower() in ("file name", "filename", "name")), None)
            qty = line["quantity"]
            total = multiplier * qty if multiplier is not None and qty is not None else None
            line["total_quantity"] = total
            rows.append(line)
            if level < depth:
                stack += [(c, level + 1, line["file_name"], total) for c in reversed(_dicts(node.get("References")))]
        return None if lines and not readable or (not lines and not columns) else rows

    def _bom_base(self, file, level, parent, ref, source) -> dict:
        folder = self._norm_path(ref["folder"]) if ref["folder"] else None
        name = ref["name"]
        path = None
        if folder and name:
            path = folder if folder.lower().endswith("/" + name.lower()) else f"{folder.rstrip('/')}/{name}"
        fid = None if ref["id"] is None else f"{ref['id']}@{ref['folder_id'] or 0}"
        return {"root": file["name"], "level": level, "parent_name": parent, "file_name": name,
                "configuration": ref["configuration"], "quantity": None, "total_quantity": None,
                "version": ref["version"], "path": path, "file_id": fid, "source": source}

    def _named_bom(self, answer, file: dict) -> list[dict]:
        answer = _dict(answer)
        columns = {_int(c.get("ColumnNo")): _str(c.get("ColumnName")) or "" for c in _dicts(answer.get("Columns"))}
        table: dict[int, dict] = {}
        for cell in _dicts(answer.get("Values")):
            name = columns.get(_int(cell.get("ColumnNo")))
            if name:
                table.setdefault(_int(cell.get("RowNo")) or 0, {})[name] = _str(cell.get("Value"))
        fixed = {c for c, _, _ in TABLES["bom"]["columns"]}
        empty = _file_ref(None)
        rows = []
        for _, cells in sorted(table.items()):
            line = self._bom_line(self._bom_base(file, None, None, empty, "bom"), cells, fixed)
            line["file_name"] = next((v for k, v in cells.items() if k.lower() in ("file name", "filename", "name")), None)
            rows.append(line)
        return rows

    def _reference_rows(self, answer, file: dict, depth: int) -> list[dict]:
        roots = _dicts(answer)
        rows, queue = [], []
        for root in roots:
            top = _file_ref(root.get("File"))
            if top["id"] in (None, file["_id"]):
                queue += [(c, 1, file["name"]) for c in _dicts(root.get("References"))]
            else:                       # the children themselves rather than the file with its children
                queue.append((root, 1, file["name"]))
        queue.reverse()
        while queue:
            node, level, parent = queue.pop()
            ref = _file_ref(node.get("File"))
            if ref["name"] is None:
                continue
            rows.append(self._bom_base(file, level, parent, ref, "references"))
            if level < depth and not _is_true(node.get("IsCyclic")):
                queue += [(c, level + 1, ref["name"]) for c in reversed(_dicts(node.get("References")))]
        return rows

    def _where_used_rows(self, file: dict, spec) -> list[dict]:
        levels = spec.get("levels")
        if levels in (None, ""):
            levels = 1
        elif str(levels).lower() == "all":
            levels = MAX_BOM_DEPTH
        else:
            levels = _int(levels)
            if not levels or levels < 1:
                raise SolidworksPdmError('levels must be a positive whole number or "all".')
        any_version = flag(spec.get("any_version"))
        config = self._configuration_id(file, spec.get("configuration"))

        def parents(node):
            fid, version, folder_id, cfg, _ = node
            answer = self._request("where_used", "reading where-used", file_id=fid, version=version,
                                   params={"configId": cfg, "folderId": folder_id,
                                           "anyVersion": "true" if any_version else "false"})
            out = []
            for item in _dicts(answer):
                ref = _file_ref(item.get("File"))
                # Some servers wrap the parents in the file itself.
                if ref["id"] == fid and _dicts(item.get("References")):
                    out += [_file_ref(c.get("File")) for c in _dicts(item["References"])]
                else:
                    out.append(ref)
            return [r for r in out if r["id"] is not None and r["id"] != fid]

        rows, seen, lookups = [], {file["_id"]}, 0
        frontier = [(file["_id"], file["_version"], file["_folder_id"], config, file["name"])]
        for level in range(1, levels + 1):
            lookups += len(frontier)
            if lookups > _MAX_WHERE_USED_LOOKUPS:
                raise SolidworksPdmError(_TOO_MANY_PARENTS.format(cap=_MAX_WHERE_USED_LOOKUPS))
            following = []
            for node, found in zip(frontier, self._parallel(parents, frontier)):
                for ref in found:
                    base = self._bom_base(file, level, None, ref, "")
                    rows.append({"item": file["name"], "level": level, "used_by": ref["name"], "uses": node[4],
                                 "configuration": ref["configuration"], "version": ref["version"],
                                 "path": base["path"], "file_id": base["file_id"]})
                    if ref["id"] not in seen:
                        seen.add(ref["id"])
                        following.append((ref["id"], ref["version"] or 0, ref["folder_id"] or 0, -1, ref["name"]))
            frontier = following
            if not frontier:
                break
        return rows

    def _about(self, file: dict) -> dict:
        return {"file_name": file["name"], "file_id": file["file_id"]}

    def _history_rows(self, file: dict, spec) -> list[dict]:
        answer = self._request("history", "reading the history", file_id=file["_id"], params={"folderId": file["_folder_id"]})
        return [{**self._about(file), "date": _str(r.get("Date")),
                 "type": HISTORY_TYPES.get(_int(r.get("HistoryType")), "other"), "event": _str(r.get("Event")),
                 "user": _str(_dict(r.get("User")).get("UserName")), "version": _int(r.get("Version")),
                 "comment": _str(r.get("Comment"))} for r in _dicts(answer)]

    def _version_rows(self, file: dict, spec) -> list[dict]:
        answer = self._request("versions", "reading the versions", file_id=file["_id"], params={"folderId": file["_folder_id"]})
        return [{**self._about(file), "kind": VERSION_KINDS.get(_int(r.get("InfoType")), "other"),
                 "version": _int(r.get("VersionNumber")), "revision": _str(r.get("Revision")), "text": _str(r.get("Text")),
                 "date": _str(r.get("VersionDate")), "size": _int(r.get("FileSize"))} for r in _dicts(answer)]

    def _transition_rows(self, file: dict, spec) -> list[dict]:
        answer = self._request("transitions", "reading the state changes", file_id=file["_id"], version=file["_version"],
                               params={"folderId": file["_folder_id"]})
        return [{**self._about(file), "date": _str(r.get("Date")),
                 "from_state": _str(_dict(r.get("SourceState")).get("StateName")),
                 "to_state": _str(_dict(r.get("DestinationState")).get("StateName")),
                 "user": _str(_dict(r.get("User")).get("UserName")), "version": _int(r.get("VersionNo")),
                 "comment": _str(r.get("Comment"))} for r in _dicts(answer)]

    def _workflow_rows(self) -> list[dict]:
        answer = self._cached("workflows", lambda: self._request("workflows", "reading the workflows"))
        return [{"workflow": _str(w.get("WorkflowName")), "state": _str(s.get("StateName")),
                 "workflow_id": _int(w.get("WorkflowId")), "state_id": _int(s.get("StateId"))}
                for w in _dicts(_dict(answer).get("Workflows")) for s in _dicts(w.get("States"))]

    # ================================================================== files
    def _require_files(self) -> None:
        if not self.include_documents:
            raise SolidworksPdmError(_FILES_OFF)

    @staticmethod
    def _entry(row: dict) -> dict:
        folder = row["_is_folder"]
        return {"id": row["file_id"], "name": row["name"], "path": row["path"].lstrip("/"),
                "size": 0 if folder else row["size"], "modified_at": row["modified_at"],
                "mime_type": None if folder else mimetypes.guess_type(row["name"])[0] or "application/octet-stream",
                "is_folder": folder, "kind": "folder" if folder else "document"}

    def search_files(self, query, limit=50, deadline=None, cancel_check=None, **_):
        """Files whose name matches the words, plus what PDM's own search finds for the whole text, best first."""
        self._require_files()
        text = " ".join(str(query or "").split())
        cap = _bounded(limit, 50, 1, 1000)
        words = [w for w in dict.fromkeys(_WORD_RE.findall(text)) if w.lower() not in _STOPWORDS and len(w.strip("*")) > 1]
        words = sorted(words, key=lambda w: (not any(c.isdigit() for c in w), -len(w)))[:_SEARCH_WORDS]
        if not text:
            return []
        found: dict = {}
        hits: set = set()

        def stop(reason):
            raise SearchStopped(reason, [self._entry(r) for r in ranked()[:cap]])

        def ranked():
            low = [w.strip("*").lower() for w in words] or [text.lower()]

            def score(row):
                name, path = row["name"].lower(), row["path"].lower()
                return (100 * (os.path.splitext(name)[0] == text.lower() or name == text.lower())
                        + sum(3 * (w in name) + (w in path) for w in low) + 2 * (row["_id"] in hits))
            return sorted((r for r in found.values() if score(r) > 0), key=lambda r: (-score(r), r["path"].lower()))

        def checkpoint():
            if cancel_check and cancel_check():
                stop("cancelled")
            if deadline is not None and time.monotonic() >= deadline:
                stop("deadline")

        names = list(dict.fromkeys(f"*{w.strip('*')}*" for w in ([text] if " " not in text else []) + words)) or [f"*{text}*"]
        try:
            for pattern in names:
                checkpoint()
                for row in self._search(pattern, deadline=deadline):
                    found.setdefault((row["_id"], row["_folder_id"]), row)
            checkpoint()
            try:
                answer = self._request("search", "the search", body=text, deadline=deadline)
                ids = [i for i in (_int(r.get("Id")) for r in _dicts(answer) if _int(r.get("Type")) == 1) if i is not None]
                hits.update(ids)
                known = {r["_id"] for r in found.values()}
                for row in self._infos([i for i in dict.fromkeys(ids) if i not in known][:_INFO_BATCH]):
                    found.setdefault((row["_id"], row["_folder_id"]), row)
            except SolidworksPdmHTTPError as exc:
                # The name search already answered; a server without the plain search still gives those.
                if exc.kind in ("timeout", "session"):
                    raise
                logger.info("solidworks_pdm vault search skipped: %s", exc.kind)
        except SolidworksPdmHTTPError as exc:
            if exc.kind == "timeout":
                stop("deadline")
            raise
        rows = ranked()
        if len(rows) > cap:
            stop("max_results")
        return [self._entry(r) for r in rows]

    def list_files(self, folder_id=None, recursive=None, limit=None, progress_callback=None, **_):
        """One folder (``folder:<id>`` or a vault path; none: the vault root), or everything under it when recursive."""
        self._require_files()
        cap = _bounded(limit, self.max_rows, 1, self.max_rows)
        ref = str(folder_id or "").strip()
        match = _FOLDER_ID_RE.match(ref)
        path = None
        if match:
            fid = int(match[1])
        elif self._norm_path(ref) == "/":
            fid, path = ROOT_FOLDER_ID, "/"
        else:
            path = self._norm_path(ref)
            parent, _, name = path.rpartition("/")
            hit = next((r for r in self._search(name, folder=parent or "/", subfolders=False, kinds=2)
                        if r["_is_folder"] and r["path"].lower() == path.lower()), None)
            if hit is None:
                raise SolidworksPdmError(_BAD_FOLDER.format(ref=ref[:120]))
            fid = hit["_id"]
        if not recursive or path is None:
            rows = self._objects(self._request("browse", "listing the folder", folder_id=fid))
            if recursive and rows:
                path = rows[0]["folder"]
        if recursive and path is not None:
            rows = self._search("", folder=path, kinds=3)
        rows.sort(key=lambda r: (not r["_is_folder"], r["path"].lower()))
        return [self._entry(r) for r in rows[:cap]]

    def read_raw_bytes(self, file_id, *, max_bytes=None):
        self._require_files()
        row = self._resolve(file_id)
        limit = min(self._max_bytes, max_bytes) if max_bytes is not None else self._max_bytes
        latest = row["_version"] == (row["version"] or 0)
        if limit < 1 or (latest and row["size"] > limit):
            raise FileTooLargeError(_FILE_TOO_LARGE)
        data = self._download(row, limit)
        return data, row["name"], mimetypes.guess_type(row["name"])[0] or "application/octet-stream"

    def _download(self, row: dict, limit: int) -> bytes:
        """The file's bytes. The API answers with a redirect to where the file is served.

        The token goes only to the API's own scheme, host and port. Another address is followed without it, over
        HTTPS, and is checked by the egress policy like any connection.
        """
        _, url = self._url("download", {"file_id": row["_id"], "version": row["_version"]})
        params, token = {"folderId": row["_folder_id"]}, self._token()
        origin = urlsplit(self._base)[:2]
        renewed = False
        for _ in range(_MAX_DOWNLOAD_HOPS + 1):
            own = urlsplit(url)[:2] == origin
            try:
                status, body, headers = self._exchange("GET", url, params=params, token=token if own else None, cap=limit)
            except SolidworksPdmHTTPError as exc:
                if exc.kind == "too_large":
                    raise FileTooLargeError(_FILE_TOO_LARGE) from None
                raise
            if status == 401 and own and not renewed:
                renewed, token = True, self._token(refused=token)
                continue
            target = headers.get("location") if 300 <= status < 400 else None
            if status == 200:
                target = self._redirect_in_body(body, headers)
                if target is None:
                    if "html" in (headers.get("content-type") or "").lower() and _ext(row["name"]) not in ("html", "htm"):
                        raise SolidworksPdmHTTPError("download", _NO_DOWNLOAD, status)
                    return body
            if not target:
                if status in (401, 403):
                    raise SolidworksPdmHTTPError("forbidden", _FORBIDDEN, status)
                raise SolidworksPdmHTTPError("download", _NO_DOWNLOAD, status)
            url, params = urljoin(url, target), None
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
                raise SolidworksPdmHTTPError("download", _NO_DOWNLOAD, status)
            if parts.scheme == "http" and not self.allow_http:
                raise SolidworksPdmHTTPError("download", _DOWNLOAD_HTTP, status)
        raise SolidworksPdmHTTPError("download", _NO_DOWNLOAD)

    @staticmethod
    def _redirect_in_body(body: bytes, headers: dict) -> str | None:
        """The target of a ``RedirectResult`` answered as JSON (the documented response body) instead of a 302."""
        if len(body) > 64 * 1024 or "json" not in (headers.get("content-type") or "").lower():
            return None
        try:
            answer = json.loads(body)
        except (ValueError, RecursionError):
            return None
        if isinstance(answer, dict) and set(answer) <= {"Location", "Request"} and isinstance(answer.get("Location"), str):
            return answer["Location"]
        return None

    def read_file(self, file_id, sheet=None, max_bytes=None, page_range=None, **_):
        from app.data_sources.clients.graph_drive_client import TEXT_EXTS, _extract_pdf_pages_from_bytes, _trim_to_data
        content, name, mime = self.read_raw_bytes(file_id, max_bytes=max_bytes)
        ext = _ext(name)
        if page_range is not None:
            if ext != "pdf" or page_range[0] < 1 or page_range[1] < page_range[0]:
                raise SolidworksPdmError("page_range requires a PDF and a positive, ordered page interval.")
            text, total = _extract_pdf_pages_from_bytes(content, name, *page_range)
            return {"__doc_pages__": True, "text": text, "pages_total": total,
                    "first": page_range[0], "last": min(page_range[1], total), "raw": content, "name": name}
        if ext in DOC_EXTS:
            text = extract_document_text_from_bytes(content, name)
            if doc_text_is_usable(text, ext):
                return DocumentText(text, raw=content, name=name, mime=mime)
            return NamedBytes(content, name=name, mime=mime)
        if ext in ("csv", "tsv"):
            return _trim_to_data(pd.read_csv(io.BytesIO(content), sep="\t" if ext == "tsv" else ",", header=None))
        if ext in EXCEL_EXTS:
            return read_excel_sheet(content, sheet)
        if ext == "json":
            return json.loads(content.decode("utf-8-sig"))
        if ext in TEXT_EXTS:
            return DocumentText(content.decode("utf-8-sig", errors="replace"), raw=content, name=name, mime=mime)
        return NamedBytes(content, name=name, mime=mime)
