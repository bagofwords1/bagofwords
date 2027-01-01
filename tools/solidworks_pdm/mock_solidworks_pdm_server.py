"""Mock of the SOLIDWORKS PDM Professional Web API for tests and local work.

Written from the published API reference (help.solidworks.com, "PDM Pro API Web Service" 2025): the
paths, request bodies and response members are the documented ones. What the reference leaves open is a
switch in ``STATE`` so tests can cover each reading (the members of a BOMRow, how a download redirects).

    python tools/solidworks_pdm/mock_solidworks_pdm_server.py [port] [extra file count]

Vault ``Engineering`` under ``/api/Engineering``. Users: ``admin`` sees everything, ``jdoe`` everything
but ``/Designs/Secret``. Any request that would change the vault answers 500 and is recorded in ``WRITES``.
"""
from __future__ import annotations

import base64
import datetime as dt
import fnmatch
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

VAULT = "Engineering"
USERS = {"admin": {"password": "pdm-admin-pw", "id": 1, "full": "Vault Admin"},
         "jdoe": {"password": "pdm-jdoe-pw", "id": 2, "full": "Jane Doe"}}
HIDDEN = {"jdoe": "/Designs/Secret"}
STATES = {1: "Work in Process", 2: "In Review", 3: "Released"}

_DEFAULTS = {
    "bom_shape": "cells",        # cells | positional | opaque : the undocumented members of a BOMRow
    "bom_layouts": True,         # False: no computed BOM is offered
    "download": "redirect",      # redirect | json | direct | html | other_host | http
    "download_host": None,       # base address for other_host
    "search": True,              # False: a server before 2024 (no search endpoints)
    "plain_search": True,        # False: POST search fails
    "delay": 0.0,                # seconds before each answer after sign-in
    "login_delay": 0.0,
    "empty_token": False,        # a refused login answers 200 with an empty JwtString
    "users_forbidden": False,
    "path_style": "relative",    # relative (\\Designs) | local (C:\\Vaults\\Engineering\\Designs)
}
STATE: dict = dict(_DEFAULTS)
REQUEST_LOG: list[tuple[str, str, str]] = []      # (user, method, path without query)
WRITES: list[str] = []
DOWNLOAD_AUTH: list[str | None] = []              # the Authorization header each served download came with
TOKENS: dict[str, str] = {}
_LOCK = threading.Lock()


class Vault:
    def __init__(self):
        self.folders = {1: ("", 0)}                 # id -> (path, parent)
        self.files: dict[int, dict] = {}
        self.bom: dict[int, list[tuple[int, int]]] = {}
        self.history: dict[int, list[dict]] = {}

    def folder(self, path: str) -> int:
        for fid, (p, _) in self.folders.items():
            if p.lower() == path.lower():
                return fid
        parent = self.folder(path.rsplit("/", 1)[0])
        fid = max(self.folders) + 1
        self.folders[fid] = (path, parent)
        return fid

    def add(self, path: str, content: bytes = b"", state: int = 3, version: int = 1, card: dict | None = None,
            configs: dict | None = None, locked_by: int = 0, modified: str = "2026-03-02T10:00:00-05:00",
            shared_in: tuple[str, ...] = (), folder_id: int | None = None) -> int:
        folder, name = path.rsplit("/", 1)
        fid = 100 + len(self.files)
        self.files[fid] = {"id": fid, "name": name, "folders": [folder_id or self.folder(folder)]
                           + [self.folder(s) for s in shared_in], "content": content, "state": state,
                           "version": version, "card": card or {}, "configs": configs or {}, "locked_by": locked_by,
                           "modified": modified}
        return fid


def _cad_writers():
    """The backend tests' CAD writers, so the vault's files are real SOLIDWORKS and STEP bytes."""
    from pathlib import Path
    backend = Path(__file__).resolve().parents[2] / "backend"
    if str(backend) not in sys.path:
        sys.path.append(str(backend))
    from tests.fixtures import cad_files as cad
    return cad


def build_vault() -> Vault:
    v = Vault()
    cad = _cad_writers()

    def part(number, material=""):
        return cad.solidworks_part({"Part Number": number}, material=material, dimensions={"D1@Sketch1": "20"})
    bracket_card = {"Part Number": "BR-100", "Description": "Mounting bracket", "Material": "6061-T6 Aluminium",
                    "Revision": "B", "Weight": "0.42"}
    bracket = v.add("/Designs/Frame/BR-100.sldprt", part("BR-100", "6061-T6 Aluminium"), version=3, card=bracket_card,
                    configs={"Default": {"Finish": "Anodised"}, "Long": {"Part Number": "BR-100-L"}},
                    shared_in=("/Projects/Atlas",))
    bolt = v.add("/Library/Fasteners/M8x20.sldprt", part("HW-008", "Steel 8.8"), version=1,
                 card={"Part Number": "HW-008", "Description": "Hex bolt M8x20", "Material": "Steel 8.8"})
    plate = v.add("/Designs/Frame/PL-200.sldprt", part("PL-200", "S355 Steel"), state=1, version=2, locked_by=2,
                  card={"Part Number": "PL-200", "Description": "Base plate", "Material": "S355 Steel"},
                  modified="2026-06-15T08:30:00-05:00")
    sub = v.add("/Designs/Frame/SUB-010.sldasm", cad.solidworks_assembly({"Description": "Bracket subassembly"}, [("BR-100", "BR-100.sldprt", 2), ("M8x20", "M8x20.sldprt", 3)]), version=2,
                card={"Part Number": "SUB-010", "Description": "Bracket subassembly"})
    frame = v.add("/Designs/Frame/FRAME-001.sldasm", cad.solidworks_assembly({"Description": "Main frame"}, [("SUB-010", "SUB-010.sldasm", 2), ("PL-200", "PL-200.sldprt", 1), ("M8x20", "M8x20.sldprt", 4)]), version=4,
                  card={"Part Number": "FRAME-001", "Description": "Main frame"}, configs={"Default": {}, "Heavy": {}})
    drawing = v.add("/Designs/Frame/FRAME-001.slddrw", b"\xd0\xcf\x11\xe0not a real drawing", version=4,
                    card={"Part Number": "FRAME-001", "Description": "Main frame drawing"})
    v.add("/Designs/Frame/housing.step", cad.step_box("HOUSING", 80, 60, 40), version=1, card={"Description": "Supplier housing"})
    v.add("/Designs/Frame/FRAME-001 spec.txt", b"Torque for M8 bolts: 24 Nm.\nPaint: RAL 7016.\n", version=2,
          card={"Description": "Frame assembly specification"})
    v.add("/Designs/Secret/X-1.sldprt", part("X-1", "Titanium"), card={"Part Number": "X-1", "Material": "Titanium"})
    v.add("/Archive/BR-100.sldprt", part("BR-100-OLD"), state=2, card={"Part Number": "BR-100-OLD"})
    v.bom = {frame: [(sub, 2), (plate, 1), (bolt, 4)], sub: [(bracket, 2), (bolt, 3)], drawing: [(frame, 1)]}
    v.history[bracket] = [
        {"Version": 1, "Date": "2026-01-10T09:00:00-05:00", "HistoryType": 7, "Event": "Initially checked in",
         "Comment": "", "user": 2},
        {"Version": 3, "Date": "2026-03-01T09:00:00-05:00", "HistoryType": 7, "Event": "Checked in",
         "Comment": "Hole moved 2 mm", "user": 2},
        {"Version": 3, "Date": "2026-03-02T10:00:00-05:00", "HistoryType": 10, "Event": "Transition from In Review to Released",
         "Comment": "Approved", "user": 1},
        {"Version": 3, "Date": "2026-03-02T10:00:01-05:00", "HistoryType": 11, "Event": "Revision B", "Comment": "", "user": 1},
    ]
    return v


VAULT_DATA = build_vault()


def reset() -> None:
    global VAULT_DATA
    STATE.clear()
    STATE.update(_DEFAULTS)
    REQUEST_LOG.clear()
    WRITES.clear()
    DOWNLOAD_AUTH.clear()
    TOKENS.clear()
    VAULT_DATA = build_vault()


def add_bulk(count: int) -> None:
    """``count`` generated parts, 200 per folder, for scale runs."""
    v = VAULT_DATA
    materials = ["6061-T6 Aluminium", "S355 Steel", "POM", "Steel 8.8"]
    folder_id = 0
    for i in range(count):
        if i % 200 == 0:
            folder_id = v.folder(f"/Bulk/{i // 200:04d}")
        v.add(f"/Bulk/{i // 200:04d}/P-{i:06d}.sldprt", b"x" * 64, state=1 + i % 3, version=1 + i % 5, folder_id=folder_id,
              card={"Part Number": f"P-{i:06d}", "Material": materials[i % 4], "Description": f"Generated part {i}"})


def forget_sessions() -> None:
    TOKENS.clear()


# ---------------------------------------------------------------------- shapes
def _path(folder_id: int) -> str:
    path = VAULT_DATA.folders[folder_id][0].replace("/", "\\")
    return ("C:\\Vaults\\" + VAULT + path) if STATE["path_style"] == "local" else (path or "\\")


def _visible(user: str, folder_id: int) -> bool:
    hidden = HIDDEN.get(user)
    return not (hidden and (VAULT_DATA.folders[folder_id][0] + "/").lower().startswith(hidden.lower() + "/"))


def _file_object(f: dict, folder_id: int) -> dict:
    return {"Id": f["id"], "Name": f["name"], "Size": len(f["content"]), "ModifiedDate": f["modified"],
            "Version": f["version"], "State": STATES[f["state"]], "StateId": f["state"], "ParentFolderId": folder_id,
            "Path": _path(folder_id), "Type": 1, "IsLocked": int(bool(f["locked_by"])), "LockedBy": f["locked_by"],
            "IsShared": int(len(f["folders"]) > 1), "IsToolbox": 0, "IsDeleted": 0}


def _folder_object(fid: int) -> dict:
    path, parent = VAULT_DATA.folders[fid]
    return {"Id": fid, "Name": path.rsplit("/", 1)[-1], "Size": 0, "ModifiedDate": "2026-01-01T00:00:00-05:00",
            "Version": 0, "State": "", "StateId": 0, "ParentFolderId": parent, "Path": _path(parent), "Type": 0,
            "IsLocked": 0, "LockedBy": 0, "IsShared": 0, "IsToolbox": 0, "IsDeleted": 0}


def _file_info(fid: int, config: str = "Default") -> dict:
    f = VAULT_DATA.files[fid]
    folder = f["folders"][0]
    return {"File": {"FileId": fid, "FileName": f["name"]}, "Folder": {"FolderId": folder, "FolderPath": _path(folder)},
            "Version": f["version"], "Config": {"ConfigurationName": config, "ConfigurationId": 1}}


def _ref(fid: int, children: bool) -> dict:
    return {"File": _file_info(fid), "IsCyclic": False, "IsToolbox": 0, "ObjectType": 1, "Warnings": [],
            "References": [_ref(c, True) for c, _ in VAULT_DATA.bom.get(fid, [])] if children else []}


BOM_COLUMNS = ["Item No.", "Part Number", "Description", "Qty"]


def _bom_ref(fid: int, qty: int, number: str) -> dict:
    card = VAULT_DATA.files[fid]["card"]
    values = [number, card.get("Part Number", ""), card.get("Description", ""), str(qty)]
    row: dict = _file_info(fid)
    if STATE["bom_shape"] == "cells":
        row["Values"] = [{"ColumnNo": i + 1, "Value": v} for i, v in enumerate(values)]
    elif STATE["bom_shape"] == "positional":
        row = {"FileInfo": row, "Cells": values}
    else:
        row = {"Token": "?"}
    return {"File": row, "References": [_bom_ref(c, q, f"{number}.{i + 1}" if number else str(i + 1))
                                        for i, (c, q) in enumerate(VAULT_DATA.bom.get(fid, []))]}


def _like(pattern: str, value: str) -> bool:
    return not pattern or fnmatch.fnmatchcase(value.lower(), re.sub(r"([\[?])", r"[\1]", pattern.lower()).replace("%", "*"))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, status: int, payload=None, *, raw: bytes | None = None, ctype="application/json; charset=utf-8",
              headers: dict | None = None):
        body = raw if raw is not None else (b"" if payload is None else json.dumps(payload).encode())
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PUT(self):
        self._route("PUT")

    def do_DELETE(self):
        self._route("DELETE")

    def _route(self, method: str):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        split = urlsplit(self.path)
        path, query = unquote(split.path), {k: v[0] for k, v in parse_qs(split.query).items()}
        if path.startswith("/FileServer/"):
            DOWNLOAD_AUTH.append(self.headers.get("Authorization"))
            f = VAULT_DATA.files.get(int(path.rsplit("/", 1)[-1]))
            return self._send(200, raw=f["content"], ctype="application/octet-stream") if f else self._send(404)
        if path == "/api/version/webapi":
            return self._send(200, {"SwCompany": "Dassault Systemes", "ProdName": "SOLIDWORKS PDM Web API",
                                    "ProdAppVersion": "33.2.0", "ProdFileVersion": "33.2.0.1"})
        if not path.startswith("/api/"):
            return self._send(200, raw=b"<html><body>IIS Windows Server</body></html>", ctype="text/html")
        vault, _, rest = path[5:].partition("/")
        if vault.lower() != VAULT.lower():
            return self._send(404)
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            return self._send(400)
        if rest == "authenticate" and method == "POST":
            return self._login(body or {})
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        user = TOKENS.get(token)
        if not user:
            return self._send(401, {"Message": "Authorization has been denied for this request."})
        with _LOCK:
            REQUEST_LOG.append((user, method, path))
        if STATE["delay"]:
            time.sleep(STATE["delay"])
        self._vault(user, method, rest, query, body, path)

    def _login(self, body: dict):
        if STATE["login_delay"]:
            time.sleep(STATE["login_delay"])
        user = str(body.get("Username") or "").lower()
        with _LOCK:
            REQUEST_LOG.append(("", "POST", "authenticate"))
        if user not in USERS or USERS[user]["password"] != body.get("Password"):
            return self._send(200, {"JwtString": ""}) if STATE["empty_token"] else self._send(401, {"Message": "Login failed"})

        def part(obj):
            return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()
        exp = int(dt.datetime.now().timestamp()) + 3600
        token = f"{part({'alg': 'HS256', 'typ': 'JWT'})}.{part({'sub': user, 'exp': exp, 'n': time.time_ns()})}.sig"
        TOKENS[token] = user
        self._send(200, {"JwtString": token})

    def _vault(self, user, method, rest, query, body, path):
        v = VAULT_DATA
        seen = [(f, d) for f in v.files.values() for d in f["folders"] if _visible(user, d)]
        if (method, rest) == ("GET", "info"):
            return self._send(200, {"Version": "33.2", "VaultType": 1, "DatabaseName": VAULT, "VaultID": "mock"})
        if (method, rest) == ("GET", "workflows"):
            return self._send(200, {"Workflows": [{"WorkflowId": 1, "WorkflowName": "Default Workflow", "States": [
                {"StateId": k, "StateName": s, "IgnorePreviousPermissions": 0} for k, s in STATES.items()]}]})
        if (method, rest) == ("GET", "users"):
            if STATE["users_forbidden"]:
                return self._send(403)
            return self._send(200, [{"UserInfo": {"UserName": n, "UserId": u["id"]}, "FullName": u["full"], "Initials": ""}
                                    for n, u in USERS.items()])
        if method == "POST" and rest in ("search", "searchvariables"):
            if not STATE["search"]:
                return self._send(404)
            return self._search(rest, seen, user, body)
        if (method, rest) == ("POST", "files/info"):
            wanted = set(body or [])
            return self._send(200, [_file_object(f, d) for f, d in seen if f["id"] in wanted])
        if (method, rest) == ("POST", "files/infofrompath"):
            want = "/" + str(body).replace("\\", "/").strip("/").lower()
            hit = next(((f, d) for f, d in seen if f"{v.folders[d][0]}/{f['name']}".lower() == want), None)
            return self._send(200, _file_object(*hit)) if hit else self._send(500, {"Message": "File not found"})
        m = re.fullmatch(r"folders/(\d+)/browse", rest)
        if m and method == "GET":
            fid = int(m[1])
            if fid not in v.folders or not _visible(user, fid):
                return self._send(404)
            return self._send(200, [_folder_object(k) for k, (_, p) in v.folders.items() if p == fid and _visible(user, k)]
                              + [_file_object(f, d) for f, d in seen if d == fid])
        m = re.fullmatch(r"bom/(\d+)/(\d+)/(\d+)/(\d+)/computed", rest)
        if m and method == "GET" and int(m[2]) in v.files:
            root = _bom_ref(int(m[2]), 1, "")
            return self._send(200, {"Columns": [{"ColumnNo": i + 1, "ColumnName": c} for i, c in enumerate(BOM_COLUMNS)],
                                    "File": root})
        m = re.fullmatch(r"bom/(\d+)/(\d+)/(\d+)/named", rest)
        if m and method == "GET":
            rows = [["FRAME BOM A", "1"], ["Paint RAL 7016", "0.5"]]
            return self._send(200, {"Columns": [{"ColumnNo": 1, "ColumnName": "Name"}, {"ColumnNo": 2, "ColumnName": "Quantity"}],
                                    "Values": [{"RowNo": r, "ColumnNo": c + 1, "Value": x}
                                               for r, row in enumerate(rows, 1) for c, x in enumerate(row)]})
        m = re.fullmatch(r"files/(\d+)(?:/(\d+))?/(\w+)", rest)
        if m and method == "GET":
            return self._file(seen, int(m[1]), int(m[2] or 0), m[3], query)
        WRITES.append(f"{method} {path}")
        self._send(500, {"Message": "Not a read"})

    def _search(self, kind, seen, user, body):
        v = VAULT_DATA
        if kind == "search":
            if not STATE["plain_search"]:
                return self._send(500)
            text = str(body or "").lower()
            return self._send(200, [{"Id": f["id"], "Type": 1} for f, _ in seen
                                    if text in f["name"].lower() or any(text in x.lower() for x in f["card"].values())])
        start = "/" + str(body.get("StartPath") or "").replace("\\", "/").strip("/")
        start = "" if start == "/" else start.lower()

        def inside(path):
            path = path.lower()
            return path == start or (body.get("PathCriteria") != 1 and (path + "/").startswith(start + "/"))

        def card_ok(f):
            tests = [_like(x["SearchValue"], next((c[k] for c in [f["card"], *f["configs"].values()] for k in c
                                                    if k.lower() == x["VariableName"].lower()), "\0"))
                     for x in body.get("Variables") or []]
            return not tests or (any(tests) if body.get("SearchOperand") == 2 else all(tests))
        kinds, name = body.get("ObjectTypeCriteria"), body.get("Name") or ""
        out = []
        if kinds & 2:
            out += [_folder_object(k) for k, (p, parent) in v.folders.items()
                    if k != 1 and _visible(user, k) and inside(v.folders[parent][0]) and _like(name, p.rsplit("/", 1)[-1])]
        if kinds & 1:
            out += [_file_object(f, d) for f, d in seen if _like(name, f["name"]) and inside(v.folders[d][0]) and card_ok(f)]
        self._send(200, out)

    def _file(self, seen, fid, version, what, query):
        v = VAULT_DATA
        folder = int(query.get("folderId") or 0)
        hits = [(f, d) for f, d in seen if f["id"] == fid]
        if not hits:
            return self._send(404)
        f, d = next((h for h in hits if h[1] == folder), hits[0])
        users = {u["id"]: n for n, u in USERS.items()}
        if what == "info":
            return self._send(200, [_file_object(f, d)])
        if what == "variables":
            def model(card):
                return [{"VarId": i, "VarName": k, "VarValue": x, "VarType": 1, "Mandatory": False, "VersionFree": False}
                        for i, (k, x) in enumerate(card.items(), 1)]
            return self._send(200, [{"ConfigurationName": "@", "ConfigurationId": 0, "Models": model(f["card"])}]
                              + [{"ConfigurationName": n, "ConfigurationId": i, "Models": model(c)}
                                 for i, (n, c) in enumerate(f["configs"].items(), 1)])
        if what == "configurations":
            return self._send(200, [{"ConfigurationName": n, "ConfigurationId": i} for i, n in enumerate(f["configs"], 1)])
        if what == "references":
            return self._send(200, _ref(fid, True))
        if what == "whereused":
            return self._send(200, [_ref(p, False) for p, kids in v.bom.items() if any(c == fid for c, _ in kids)
                                    and any(s["id"] == p for s, _ in seen)])
        if what == "bominfo":
            offered = [{"Folder": {"FolderId": d}, "Configs": [], "BOMId": 7, "BOMName": "BOM"}] if STATE["bom_layouts"] else []
            named = [{"Folder": {"FolderId": d}, "BOMId": 70, "BOMName": "Paint shop", "VersionNo": 1, "SavedBOM": True}]
            return self._send(200, {"NamedBOM": {"BOMList": named if fid in v.bom else []}, "ComputedBOM": {"BOMList": offered},
                                    "WeldmentCutlistBOM": {"BOMList": []}, "WeldmentBOM": {"BOMList": []}})
        if what == "history":
            return self._send(200, [{**{k: x for k, x in h.items() if k != "user"}, "DocumentId": fid,
                                     "User": {"UserName": users[h["user"]], "UserId": h["user"]}} for h in v.history.get(fid, [])])
        if what == "versions":
            return self._send(200, [{"InfoType": 0, "VersionNumber": n, "Text": f"Version {n}", "Revision": "", "FileSize": 10,
                                     "VersionDate": f["modified"]} for n in range(1, f["version"] + 1)]
                              + [{"InfoType": 1, "VersionNumber": f["version"], "Text": "", "Revision": "B", "FileSize": 10,
                                  "VersionDate": f["modified"]}])
        if what == "transitions":
            return self._send(200, [{"TransitionId": 1, "VersionNo": h["Version"], "Comment": h["Comment"], "Date": h["Date"],
                                     "SourceState": {"StateId": 2, "StateName": "In Review"},
                                     "DestinationState": {"StateId": 3, "StateName": "Released"},
                                     "User": {"UserName": users[h["user"]], "UserId": h["user"]}}
                                    for h in v.history.get(fid, []) if h["HistoryType"] == 10])
        if what == "download":
            mode, target = STATE["download"], f"/FileServer/{fid}"
            if mode == "direct":
                return self._send(200, raw=f["content"], ctype="application/octet-stream")
            if mode == "html":
                return self._send(200, raw=b"<html>Sign in</html>", ctype="text/html")
            if mode == "json":
                return self._send(200, {"Location": target, "Request": {}})
            if mode == "other_host":
                target = STATE["download_host"] + target
            if mode == "http":
                target = "http://files.example.com" + target
            return self._send(302, headers={"Location": target})
        self._send(404)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128


def make_server(port: int = 0, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    return _Server((host, port), Handler)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9120
    if len(sys.argv) > 2:
        add_bulk(int(sys.argv[2]))
    print(f"SOLIDWORKS PDM Web API mock on http://127.0.0.1:{port} (vault {VAULT})", flush=True)
    make_server(port).serve_forever()
