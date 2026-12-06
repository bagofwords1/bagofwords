"""Readable outlines of BI app files: Qlik Sense apps and Tableau files.

Qlik ``.qvf`` and Tableau ``.tds`` / ``.tdsx`` / ``.twb`` / ``.twbx`` files
describe a semantic model: where data comes from, how tables join, and the
business definitions on top (master measures, calculated fields, parameters,
sheets and worksheets). This module turns one such file into a plain-text
outline so the agent can ``read_file`` it and ``grep_files`` it the same way
it reads a PDF or a Word file. It is dispatched from
``_document_text.extract_document_text``; every file source that reads
``DOC_EXTS`` (chat uploads, network_dir, object stores, SharePoint, Drive)
picks these formats up from there.

The outline is written for grep: one definition per line, each line naming
the object it belongs to, so a matching line makes sense on its own::

    measure "Sales $" = Sum(SalesAmount)
    field "Profit Ratio" [measure, real] (datasource "Orders") = SUM([Profit])/SUM([Sales])

Nothing here returns row data. A QVF also holds the app's data (symbol tables)
— only the field and table NAMES are recovered from it; Tableau extracts
(``.hyper`` / ``.tde``) inside a packaged file are listed by name and size.

Format notes
------------
* Tableau files are XML (``.tdsx`` / ``.twbx`` are zips holding one). Parsed
  with defusedxml.
* A QVF is undocumented. It is a sequence of zlib streams; the app's
  definitions are JSON documents inside some of them (``qScript``, master
  ``measure`` / ``dimension`` items, ``qvapp_variablelist``, sheet and
  master-object trees under ``qRoot``). Older saves keep the load script only
  in a binary document block, NUL-terminated after ``///$tab``. Streams are
  inflated raw (the 2-byte zlib header skipped) because some carry a checksum
  zlib rejects even though the deflate data is intact.

Every entry point is defensive: a corrupt, oversized or unexpected file yields
"" (or a partial outline) rather than raising, the contract of the rest of
``_document_text``.
"""
from __future__ import annotations

import json
import logging
import mmap
import re
import struct
import time
import zipfile
import zlib
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

QLIK_EXTS = {"qvf"}
TABLEAU_EXTS = {"tds", "tdsx", "twb", "twbx"}
BI_EXTS = QLIK_EXTS | TABLEAU_EXTS

# A QVF is scanned in place through mmap, so the file size does not bound
# memory; the limits below bound work. Apps with data can be large — the
# definitions sit in small blocks spread across the file.
MAX_QVF_BYTES = 2 * 1024 * 1024 * 1024
# One inflated JSON definition document (a sheet tree is tens of KB; a huge
# app's variable list or a script well under this).
_QVF_MAX_JSON_BLOCK = 32 * 1024 * 1024
# The binary document block that carries the script in older saves.
_QVF_MAX_DOC_BLOCK = 64 * 1024 * 1024
# A field / table name list (a few hundred names); a block claiming more is
# a data symbol table, not a name list.
_QVF_MAX_NAME_BLOCK = 4 * 1024 * 1024
_QVF_MAX_NAME_CANDIDATES = 400
# Total inflated bytes and wall time spent on one file.
_QVF_MAX_TOTAL_INFLATE = 512 * 1024 * 1024
_QVF_TIME_BUDGET_SECONDS = 30.0

# Tableau XML (the .tds/.twb itself, or the member inside a .tdsx/.twbx).
# Workbooks embed thumbnails as base64, so real ones reach tens of MB.
MAX_TABLEAU_XML_BYTES = 256 * 1024 * 1024
MAX_TABLEAU_ZIP_MEMBERS = 10_000

_ZLIB_HEADER_RE = re.compile(rb"\x78[\x01\x5e\x9c\xda]")


def is_bi_ext(ext: Optional[str]) -> bool:
    return bool(ext) and str(ext).lstrip(".").lower() in BI_EXTS


def extract_bi_text(path: str, ext: str, max_chars: int) -> str:
    """Outline of one BI file. ``ext`` is the lowercase extension without
    the dot. Returns "" when the file is not readable as that format."""
    ext = (ext or "").lstrip(".").lower()
    if ext in QLIK_EXTS:
        text = _qvf_text(path)
    elif ext in ("tds", "twb"):
        with open(path, "rb") as fh:
            data = fh.read(MAX_TABLEAU_XML_BYTES + 1)
        if len(data) > MAX_TABLEAU_XML_BYTES:
            raise ValueError("Tableau file too large to outline")
        text = _tableau_xml_text(data, source=_leaf(path), kind=ext)
    elif ext in ("tdsx", "twbx"):
        text = _tableau_package_text(path, ext)
    else:
        return ""
    if max_chars and len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n… (outline truncated)"
    return text


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

# Uploads are stored as "<uuid4>_<original name>" (file_service); the outline
# names the file the user knows, not the storage key.
_STORAGE_PREFIX_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}_(?=.)", re.I)


def _leaf(path: str) -> str:
    return _STORAGE_PREFIX_RE.sub("", str(path).replace("\\", "/").rsplit("/", 1)[-1])


def _one_line(value: Any, limit: int = 2000) -> str:
    """Collapse a formula/expression onto one line so a grep hit carries the
    whole definition. Newlines become spaces; runs of whitespace collapse."""
    s = "" if value is None else str(value)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[:limit].rstrip() + " …"
    return s


def _q(value: Any) -> str:
    """A name in double quotes, with embedded quotes kept readable."""
    return '"' + str(value or "").replace('"', "'") + '"'


# ---------------------------------------------------------------------------
# Qlik Sense .qvf
# ---------------------------------------------------------------------------

class _QvfBudget:
    def __init__(self) -> None:
        self.deadline = time.monotonic() + _QVF_TIME_BUDGET_SECONDS
        self.inflated = 0

    def exhausted(self) -> bool:
        return time.monotonic() > self.deadline or self.inflated > _QVF_MAX_TOTAL_INFLATE


def _inflate(buf, start: int, limit: int, budget: _QvfBudget, partial: bool = False) -> Optional[bytes]:
    """Inflate the zlib stream at ``start`` (header included) up to ``limit``
    output bytes. None unless the deflate stream ends within the limit —
    or, with ``partial``, whatever inflated before the stream broke off."""
    d = zlib.decompressobj(-15)
    out = bytearray()
    pos = start + 2
    chunk = 1 << 20
    try:
        while True:
            piece = buf[pos:pos + chunk]
            if not piece:
                break
            remaining = limit + 1 - len(out)
            out += d.decompress(piece, remaining)
            budget.inflated += len(piece)
            if d.eof:
                return bytes(out)
            if len(out) > limit or d.unconsumed_tail:
                # Output limit hit: the stream is larger than limit.
                break
            pos += len(piece)
    except zlib.error:
        pass
    return bytes(out[:limit]) if partial and out else None


# One field of the reload metadata: its name and the tables it comes from.
_RELOAD_FIELD_RE = re.compile(
    rb'\{"qname":"((?:[^"\\]|\\.)*)","qsrc_tables":\[((?:"(?:[^"\\]|\\.)*",?)*)\]([^{}]*)'
)


def _parse_reload_fields(block: bytes) -> List[Tuple[str, List[str], List[str]]]:
    """(field, source tables, tags) from a ``qreload_meta`` document. Parsed
    entry by entry, so a document whose tail is damaged still yields the
    fields before the damage. System fields ($Field, $Table, …) are left out."""
    fields = []
    for m in _RELOAD_FIELD_RE.finditer(block):
        try:
            name = json.loads(b'"' + m.group(1) + b'"')
            tables = json.loads(b"[" + m.group(2) + b"]") if m.group(2) else []
        except ValueError:
            continue
        rest = m.group(3)
        if b'"qis_system":true' in rest or name.startswith("$"):
            continue
        tags = re.findall(rb'"(\$[a-z_]+)"', rest)
        fields.append((name, [str(t) for t in tables], [t.decode("ascii", "replace") for t in tags]))
    return fields


def _peek(buf, start: int, n: int) -> bytes:
    """First ``n`` inflated bytes of the stream at ``start`` (b"" if it is
    not a deflate stream)."""
    d = zlib.decompressobj(-15)
    try:
        return d.decompress(buf[start + 2:start + 2 + 4096], n)
    except zlib.error:
        return b""


def _parse_name_list(block: bytes) -> Optional[List[str]]:
    """A QVF name list: 4 zero bytes, a little-endian count, then ``count``
    entries of ``0x04, len, utf-8 bytes``. None when the block is not exactly
    that shape (data symbol tables of other types fail the check)."""
    if len(block) < 9 or block[:4] != b"\0\0\0\0" or block[8] != 4:
        return None
    count = struct.unpack("<I", block[4:8])[0]
    if count == 0 or count > 100_000:
        return None
    names: List[str] = []
    p = 8
    while p < len(block) and len(names) < count:
        if block[p] != 4 or p + 2 > len(block):
            return None
        n = block[p + 1]
        if n >= 0x80:  # long entry: not a name list
            return None
        raw = block[p + 2:p + 2 + n]
        try:
            names.append(raw.decode("utf-8"))
        except UnicodeDecodeError:
            return None
        p += 2 + n
    if len(names) != count or p != len(block):
        return None
    return names


def _qvf_scan(path: str) -> Dict[str, Any]:
    """Walk the QVF's zlib streams and collect its definitions."""
    found: Dict[str, Any] = {
        "docs": [], "binary_script": None, "name_lists": [], "reload_fields": [],
        "complete": True,
    }
    budget = _QvfBudget()
    with open(path, "rb") as fh:
        try:
            buf = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:  # empty file
            return found
        try:
            for m in _ZLIB_HEADER_RE.finditer(buf):
                if budget.exhausted():
                    found["complete"] = False
                    break
                start = m.start()
                head = _peek(buf, start, 16)
                if not head:
                    continue
                if head.startswith(b'{"qreload_meta'):
                    # Reload metadata: every field of the data model with the
                    # tables it sits in. Read entry by entry (see
                    # _parse_reload_fields), so a damaged tail is tolerated.
                    block = _inflate(buf, start, _QVF_MAX_JSON_BLOCK, budget, partial=True)
                    if block and not found["reload_fields"]:
                        found["reload_fields"] = _parse_reload_fields(block)
                        try:
                            json.loads(block.rstrip(b"\0").decode("utf-8"))
                        except (UnicodeDecodeError, ValueError):
                            found["reload_partial"] = True
                    continue
                if head.startswith(b'{"'):
                    block = _inflate(buf, start, _QVF_MAX_JSON_BLOCK, budget)
                    if block is None:
                        continue
                    try:
                        doc = json.loads(block.rstrip(b"\0").decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        continue
                    if isinstance(doc, dict):
                        found["docs"].append(doc)
                    continue
                if head[:4] == b"\0\0\0\0" and len(head) >= 9 and head[8] == 4:
                    if len(found["name_lists"]) < _QVF_MAX_NAME_CANDIDATES:
                        block = _inflate(buf, start, _QVF_MAX_NAME_BLOCK, budget)
                        names = _parse_name_list(block) if block else None
                        if names:
                            found["name_lists"].append(names)
                    continue
                if found["binary_script"] is None:
                    # Older saves: the script sits early in a binary document
                    # block. Look at its first 64 KB before inflating it all.
                    probe = zlib.decompressobj(-15)
                    try:
                        first = probe.decompress(buf[start + 2:start + 2 + 65536], 65536)
                    except zlib.error:
                        continue
                    if b"///$tab" not in first:
                        continue
                    block = _inflate(buf, start, _QVF_MAX_DOC_BLOCK, budget)
                    if not block:
                        continue
                    i = block.find(b"///$tab")
                    end = block.find(b"\0", i)
                    raw = block[i:end if end > 0 else len(block)]
                    found["binary_script"] = raw.decode("utf-8", errors="replace")
        finally:
            buf.close()
    return found


def _qlik_title(prop: Dict[str, Any]) -> str:
    """Display title of a Qlik object: ``qMetaDef.title``, else ``title`` —
    a plain string or a ``{qStringExpression: {qExpr}}`` expression."""
    meta = prop.get("qMetaDef") or {}
    title = meta.get("title") or prop.get("title")
    if isinstance(title, dict):
        expr = str((title.get("qStringExpression") or {}).get("qExpr") or "").strip()
        if not expr:
            return ""
        return _one_line(expr if expr.startswith("=") else "=" + expr, 500)
    return _one_line(title, 500)


def _qlik_expr(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("qv") or value.get("qExpr") or "")
    return str(value or "")


def _script_name_hits(names: List[str], script: str) -> Tuple[int, int]:
    """(names present in the script, names that label a LOAD block)."""
    present = labels = 0
    for n in names:
        if not n:
            continue
        if n in script:
            present += 1
        if re.search(r"(?m)^\s*\[?" + re.escape(n) + r"\]?\s*:", script):
            labels += 1
    return present, labels


def _qvf_text(path: str) -> str:
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
    if size > MAX_QVF_BYTES:
        raise ValueError("QVF too large to outline")
    found = _qvf_scan(path)
    docs: List[Dict[str, Any]] = found["docs"]
    if not docs and not found["binary_script"] and not found["reload_fields"]:
        return ""

    app_props: Dict[str, Any] = {}
    script = ""
    measures: List[Dict[str, Any]] = []
    dimensions: List[Dict[str, Any]] = []
    variables: List[Dict[str, Any]] = []
    sheets: List[Dict[str, Any]] = []
    master_objects: Dict[str, Dict[str, Any]] = {}
    connections: List[str] = []

    for doc in docs:
        if "qSavedInProductVersion" in doc or "qLastReloadTime" in doc:
            app_props.update(doc)
        if isinstance(doc.get("qScript"), str) and len(doc["qScript"]) > len(script):
            script = doc["qScript"]
        q_type = (doc.get("qInfo") or {}).get("qType")
        if q_type == "measure":
            measures.append(doc)
        elif q_type == "dimension":
            dimensions.append(doc)
        if doc.get("qId") == "qvapp_variablelist":
            variables.extend(e for e in (doc.get("qEntryList") or []) if isinstance(e, dict))
        root = doc.get("qRoot")
        if isinstance(root, dict):
            prop = root.get("qProperty") or {}
            r_type = (prop.get("qInfo") or {}).get("qType") or (doc.get("qMetaData") or {}).get("qType")
            if r_type == "sheet":
                sheets.append(root)
            elif r_type == "masterobject":
                master_objects[str((prop.get("qInfo") or {}).get("qId"))] = root
            elif r_type == "LoadModel":
                for conn in (prop.get("connectionMetaDataModels") or {}).values():
                    if isinstance(conn, dict):
                        connections.append(_one_line(conn.get("name") or conn.get("connectionString") or conn))
    if not script and found["binary_script"]:
        script = found["binary_script"]

    measure_by_id = {
        str((m.get("qInfo") or {}).get("qId")): (m.get("qMeasure") or {}).get("qLabel")
        or (m.get("qMetaDef") or {}).get("title") or ""
        for m in measures
    }
    dim_by_id = {
        str((d.get("qInfo") or {}).get("qId")): (d.get("qDim") or {}).get("title")
        or (d.get("qMetaDef") or {}).get("title") or ""
        for d in dimensions
    }

    app_name = app_props.get("qTitle") or _leaf(path)
    out: List[str] = [f"# Qlik Sense app: {app_name}"]
    facts = []
    if app_props.get("qSavedInProductVersion"):
        facts.append(f"saved in Qlik Sense engine {app_props['qSavedInProductVersion']}")
    if app_props.get("qLastReloadTime"):
        facts.append(f"last reload {app_props['qLastReloadTime']}")
    if facts:
        out.append("app: " + ", ".join(facts))
    out.append(
        "This is the app's definition (data model, master items, sheets, then the load script). "
        "It holds no queryable rows; query the app's sources (e.g. its QVD files) for data."
    )
    if not found["complete"]:
        out.append("note: the file was only partly scanned (size/time limit); some definitions may be missing.")

    # --- Script sources (the script itself goes last) -----------------------
    # A production load script runs to thousands of lines; placed first it
    # would push the model, master items and sheets past a read window.
    if script:
        sources = _script_sources(script, _script_variables(script, variables))
        if sources:
            out += ["", "## Script sources"]
            out += [f"script source: {src}" for src in sources]

    # --- Data model names ---------------------------------------------------
    reload_fields = found["reload_fields"]
    fields, tables = ([], []) if reload_fields else _qvf_model_names(found["name_lists"], script)
    if reload_fields:
        out += ["", "## Data model"]
        by_table: Dict[str, List[str]] = {}
        for name, src, _tags in reload_fields:
            for t in src or ["(no table)"]:
                by_table.setdefault(t, []).append(name)
        for t, names_ in by_table.items():
            out.append(f"table {_q(t)} fields: " + ", ".join(names_))
        if found.get("reload_partial"):
            # The metadata block broke off: the binary field list (all names,
            # no tables) recovers the fields after the break.
            known = {n for n, _s, _t in reload_fields}
            for names_ in found["name_lists"]:
                if known and known.issubset(set(names_)):
                    rest = [n for n in names_ if n and n not in known]
                    if rest:
                        out.append("other fields (table not recorded): " + ", ".join(rest))
                    break
            out.append("note: part of the data model metadata was unreadable; the table lists may be incomplete.")
        keys = [n for n, src, tags in reload_fields if len(src) > 1 or "$key" in tags]
        if keys:
            out.append("key fields (link tables): " + ", ".join(
                f"{n} ({', '.join(src)})" for n, src, _t in reload_fields if n in keys and src
            ))
    elif tables or fields:
        out += ["", "## Data model"]
        if tables:
            out.append(f"tables ({len(tables)}): " + ", ".join(tables))
        if fields:
            out.append(f"fields ({len(fields)}): " + ", ".join(fields))

    # --- Master measures / dimensions ---------------------------------------
    if measures:
        out += ["", "## Master measures"]
        for m in measures:
            qm = m.get("qMeasure") or {}
            meta = m.get("qMetaDef") or {}
            label = qm.get("qLabel") or meta.get("title") or (m.get("qInfo") or {}).get("qId")
            line = f"measure {_q(label)} = {_one_line(qm.get('qDef'))}"
            if meta.get("description"):
                line += f"  -- {_one_line(meta['description'], 500)}"
            if meta.get("tags"):
                line += f"  [tags: {', '.join(map(str, meta['tags']))}]"
            out.append(line)
            for alt in qm.get("qExpressions") or []:
                if alt:
                    out.append(f"measure {_q(label)} alternative = {_one_line(alt)}")
    if dimensions:
        out += ["", "## Master dimensions"]
        for d in dimensions:
            qd = d.get("qDim") or {}
            meta = d.get("qMetaDef") or {}
            title = qd.get("title") or meta.get("title") or (d.get("qInfo") or {}).get("qId")
            defs = [_one_line(f) for f in qd.get("qFieldDefs") or [] if f]
            labels = [str(x) for x in qd.get("qFieldLabels") or [] if x]
            grouping = {"H": "drill-down", "C": "cyclic"}.get(qd.get("qGrouping"), "")
            line = f"dimension {_q(title)} = {' > '.join(defs) if grouping == 'drill-down' else ', '.join(defs)}"
            if grouping:
                line += f"  ({grouping})"
            if labels and labels != defs:
                line += f"  labels: {', '.join(labels)}"
            if meta.get("description"):
                line += f"  -- {_one_line(meta['description'], 500)}"
            out.append(line)

    # --- Variables -----------------------------------------------------------
    user_vars = [v for v in variables if not v.get("qIsScriptCreated")]
    # Script-created variables mirror the script's own SET/LET lines; the
    # engine also records system ones (QvPath, WinPath, …) that carry local
    # machine paths and no meaning. Keep only those the script defines.
    script_vars = [
        v for v in variables
        if v.get("qIsScriptCreated") and _script_defines((v.get("qProperties") or v).get("qName"), script)
    ]
    if user_vars or script_vars:
        out += ["", "## Variables"]
        for v in user_vars + script_vars:
            p = v.get("qProperties") or v
            name = p.get("qName") or v.get("qName")
            if not name:
                continue
            origin = " (set in script)" if v.get("qIsScriptCreated") else ""
            line = f"variable {name} = {_one_line(p.get('qDefinition'))}{origin}"
            if p.get("qComment"):
                line += f"  -- {_one_line(p['qComment'], 500)}"
            out.append(line)

    # --- Sheets and master visualizations -------------------------------------
    def describe(node: Dict[str, Any]) -> Optional[str]:
        prop = node.get("qProperty") or {}
        kind = (prop.get("qInfo") or {}).get("qType") or "object"
        title = _qlik_title(prop)
        ext_id = prop.get("qExtendsId")
        if ext_id and str(ext_id) in master_objects:
            mprop = master_objects[str(ext_id)].get("qProperty") or {}
            return f"{kind} (master visualization {_q(_qlik_title(mprop) or ext_id)})"
        parts = []
        cube = prop.get("qHyperCubeDef") or {}
        dims, meas = [], []
        for d in cube.get("qDimensions") or []:
            lib = d.get("qLibraryId")
            if lib:
                dims.append(dim_by_id.get(str(lib)) or f"dimension {lib}")
            else:
                fdefs = ((d.get("qDef") or {}).get("qFieldDefs") or [])
                dims.extend(_one_line(f, 300) for f in fdefs if f)
        for mm in cube.get("qMeasures") or []:
            lib = mm.get("qLibraryId")
            if lib:
                meas.append(measure_by_id.get(str(lib)) or f"measure {lib}")
            else:
                expr = (mm.get("qDef") or {}).get("qDef")
                if expr:
                    meas.append(_one_line(expr, 300))
        if dims:
            parts.append("dimensions: " + "; ".join(dims))
        if meas:
            parts.append("measures: " + "; ".join(meas))
        if not (title or parts) and kind in ("filterpane",):
            # Filter panes list their fields on child listboxes.
            fields_ = []
            for child in node.get("qChildren") or []:
                cprop = child.get("qProperty") or {}
                fd = ((cprop.get("qListObjectDef") or {}).get("qDef") or {}).get("qFieldDefs") or []
                fields_.extend(_one_line(f, 200) for f in fd if f)
            if fields_:
                parts.append("fields: " + "; ".join(fields_))
        head = kind + (f" {_q(title)}" if title else "")
        return head + (" — " + " | ".join(parts) if parts else "")

    if sheets:
        out += ["", "## Sheets"]
        for root in sheets:
            prop = root.get("qProperty") or {}
            title = _qlik_title(prop) or (prop.get("qInfo") or {}).get("qId")
            desc = (prop.get("qMetaDef") or {}).get("description")
            out.append(f"sheet {_q(title)}" + (f"  -- {_one_line(desc, 500)}" if desc else ""))
            for child in root.get("qChildren") or []:
                line = describe(child)
                if line:
                    out.append(f"sheet {_q(title)} > {line}")
    if master_objects:
        out += ["", "## Master visualizations"]
        for root in master_objects.values():
            prop = root.get("qProperty") or {}
            line = describe({"qProperty": {k: v for k, v in prop.items() if k != "qExtendsId"},
                             "qChildren": root.get("qChildren")})
            out.append(f"master visualization: {line}")
    if connections:
        out += ["", "## Data connections"]
        out += [f"connection: {c}" for c in connections]

    if script:
        out += ["", "## Load script", script.replace("\r\n", "\n").replace("\r", "\n").rstrip()]
    return "\n".join(out).rstrip() + "\n"


def _script_defines(name: Any, script: str) -> bool:
    if not name or not script:
        return False
    return bool(re.search(r"(?im)^\s*(SET|LET)\s+" + re.escape(str(name)) + r"\s*=", script))


def _script_variables(script: str, variables: List[Dict[str, Any]]) -> Dict[str, str]:
    """Values of the script's own variables, for expanding ``$(v)`` in the
    source paths it reads. The app's variable list wins (it holds the
    evaluated value); the script's SET lines fill in otherwise."""
    values: Dict[str, str] = {}
    for m in re.finditer(r"(?im)^\s*SET\s+([A-Za-z_][\w.]*)\s*=\s*'?([^';\r\n]*)'?\s*;", script or ""):
        values[m.group(1)] = m.group(2)
    for v in variables:
        p = v.get("qProperties") or v
        name, definition = p.get("qName"), p.get("qDefinition")
        if name and isinstance(definition, str) and _script_defines(name, script):
            values[name] = definition
    return values


def _script_sources(script: str, values: Optional[Dict[str, str]] = None) -> List[str]:
    """Data sources a load script reads: LIB CONNECT targets, FROM files and
    lib:// paths, and SQL statements' source tables. ``$(var)`` references
    are expanded where the script defines the variable. Deduplicated, in
    order."""
    seen: List[str] = []
    values = values or {}

    def expand(s: str) -> str:
        return re.sub(r"\$\(([^)]+)\)", lambda m: values.get(m.group(1).strip(), m.group(0)), s)

    def add(s: str) -> None:
        s = _one_line(s, 300)
        if s and s not in seen:
            seen.append(s)

    for m in re.finditer(r"(?i)\bLIB\s+CONNECT\s+TO\s+(\[[^\]]+\]|'[^']+'|\"[^\"]+\"|\S+)", script):
        add("connection " + m.group(1).strip("[]'\";"))
    for m in re.finditer(r"(?i)\bFROM\s+(\[[^\]]+\]|'[^']+'|\"[^\"]+\"|(?:\$\([^)]*\)|[^\s;(\[\]])+)\s*(\([^)]*\))?", script):
        target = m.group(1).strip("[]'\"")
        fmt = (m.group(2) or "").strip()
        # SQL FROM inside a SQL SELECT is a table; LOAD … FROM is a file.
        if re.search(r"(?i)\.(qvd|csv|txt|xlsx?|xml|json|parquet|qvx)\b|lib://|\$\(", target) or fmt:
            shown = expand(target)
            if shown != target:
                shown = f"{shown} (written {target})"
            add(f"file {shown}" + (f" {fmt}" if fmt else ""))
        else:
            add(f"table {target}")
    return seen[:200]


def _qvf_model_names(name_lists: List[List[str]], script: str) -> Tuple[List[str], List[str]]:
    """Pick the data model's field list and table list out of the QVF's
    name lists. Data symbol tables share the same block shape, so a list only
    counts when the load script names (nearly) all of it — fields appear in
    the script, tables label its LOAD blocks. Without a script nothing is
    trusted."""
    if not script or not name_lists:
        return [], []
    fields: List[str] = []
    tables: List[str] = []
    for names in name_lists:
        named = [n for n in names if n]
        if not named:
            continue
        present, labels = _script_name_hits(named, script)
        if not tables and labels >= max(1, int(0.6 * len(named))):
            tables = named
        elif not fields and len(named) >= 2 and present >= int(0.8 * len(named)):
            fields = named
        if fields and tables:
            break
    # A table list can also pass the field test; never report it twice.
    if fields and fields == tables:
        fields = []
    return fields[:2000], tables[:500]


# ---------------------------------------------------------------------------
# Tableau .tds / .twb / .tdsx / .twbx
# ---------------------------------------------------------------------------

def _tableau_package_text(path: str, ext: str) -> str:
    want = ".tds" if ext == "tdsx" else ".twb"
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_TABLEAU_ZIP_MEMBERS:
            raise ValueError("too many members in Tableau package")
        docs = [i for i in infos if i.filename.lower().endswith(want) and not i.is_dir()]
        if not docs:
            return ""
        # The package's own document is the top-level one.
        docs.sort(key=lambda i: (i.filename.count("/"), i.filename))
        main = docs[0]
        if main.file_size > MAX_TABLEAU_XML_BYTES:
            raise ValueError("Tableau document inside package too large")
        with zf.open(main) as fh:
            data = fh.read(MAX_TABLEAU_XML_BYTES + 1)
        if len(data) > MAX_TABLEAU_XML_BYTES:
            raise ValueError("Tableau document inside package too large")
        text = _tableau_xml_text(data, source=f"{_leaf(path)} → {main.filename}", kind=ext[:3])
        others = [i for i in infos if i is not main and not i.is_dir()]
    if others:
        lines = ["", "## Packaged files"]
        for i in others[:200]:
            kind = ""
            low = i.filename.lower()
            if low.endswith((".hyper", ".tde")):
                kind = " (extract — data snapshot, not readable here)"
            lines.append(f"packaged: {i.filename} ({_size(i.file_size)}){kind}")
        if len(others) > 200:
            lines.append(f"packaged: … and {len(others) - 200} more")
        text = text.rstrip("\n") + "\n" + "\n".join(lines) + "\n"
    return text


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _tag(el) -> str:
    """Local tag name. Tableau versions with the object model wrap some tags
    as ``_.fcp.<Feature>.true...relation``; keep the part after ``...``."""
    t = el.tag if isinstance(el.tag, str) else ""
    if "}" in t:
        t = t.rsplit("}", 1)[1]
    if "..." in t:
        t = t.rsplit("...", 1)[1]
    return t


def _children(el, name: str) -> Iterable:
    return (c for c in list(el) if _tag(c) == name)


def _child(el, name: str):
    return next(iter(_children(el, name)), None)


def _descendants(el, name: str) -> Iterable:
    return (c for c in el.iter() if _tag(c) == name)


def _text_of(el) -> str:
    """Plain text of a formatted-text / desc element (its <run>s)."""
    if el is None:
        return ""
    return _one_line(" ".join(t for t in el.itertext() if t and t.strip()), 1000)


def _strip_brackets(s: str) -> str:
    s = str(s or "")
    return s[1:-1] if s.startswith("[") and s.endswith("]") else s


_DERIVATIONS = {
    "sum": "SUM", "avg": "AVG", "cnt": "COUNT", "ctd": "COUNTD", "min": "MIN",
    "max": "MAX", "med": "MEDIAN", "attr": "ATTR", "yr": "YEAR", "qr": "QUARTER",
    "mn": "MONTH", "dy": "DAY", "wk": "WEEK", "tyr": "YEAR", "tqr": "QUARTER",
    "tmn": "MONTH", "tdy": "DAY", "twk": "WEEK", "my": "MONTH-YEAR", "mdy": "DATE",
    "stdev": "STDEV", "var": "VAR", "usr": "", "none": "",
}


class _TableauNames:
    """Internal-name → caption map across a document, so formulas and shelves
    read ``[Profit Ratio]`` instead of ``[Calculation_1590906174513693]``."""

    def __init__(self) -> None:
        self.by_ds: Dict[str, Dict[str, str]] = {}
        self.ds_caption: Dict[str, str] = {}

    def add(self, ds: str, internal: str, caption: str) -> None:
        if internal and caption and _strip_brackets(internal) != caption:
            self.by_ds.setdefault(ds, {})[_strip_brackets(internal)] = caption

    def field(self, ds: str, internal: str) -> str:
        name = _strip_brackets(internal)
        return self.by_ds.get(ds, {}).get(name) or self._any(name) or name

    def _any(self, name: str) -> Optional[str]:
        for m in self.by_ds.values():
            if name in m:
                return m[name]
        return None

    def formula(self, ds: str, text: str) -> str:
        if not text:
            return ""
        own = self.by_ds.get(ds, {})

        def sub(m: re.Match) -> str:
            inner = m.group(1)
            if inner in own:
                return f"[{own[inner]}]"
            if inner in self.ds_caption:
                return f"[{self.ds_caption[inner]}]"
            other = self._any(inner)
            return f"[{other}]" if other else m.group(0)

        return re.sub(r"\[([^\[\]]+)\]", sub, text)

    def shelf(self, text: str) -> str:
        """Readable form of a worksheet shelf: ``[ds].[sum:Calculation_1:qk] /
        [ds].[none:Region:nk]`` → ``SUM(Profit Ratio) / Region``."""
        if not text:
            return ""

        def sub(m: re.Match) -> str:
            ds, inner = m.group(1), m.group(2)
            parts = inner.split(":")
            if len(parts) >= 3:
                deriv, col = parts[0], ":".join(parts[1:-1])
                name = self.field(ds, col)
                fn = _DERIVATIONS.get(deriv.lower(), deriv.upper())
                return f"{fn}({name})" if fn else name
            return self.field(ds, inner)

        out = re.sub(r"\[([^\[\]]+)\]\.\[([^\[\]]+)\]", sub, text)
        return _one_line(out, 1000)


def _tableau_xml_text(data: bytes, *, source: str, kind: str) -> str:
    from defusedxml import ElementTree as ET  # XXE/billion-laughs safe

    root = ET.fromstring(data)
    rtag = _tag(root)
    if rtag not in ("workbook", "datasource"):
        return ""
    names = _TableauNames()
    if rtag == "workbook":
        ds_parent = _child(root, "datasources")
        datasources = list(_children(ds_parent, "datasource")) if ds_parent is not None else []
    else:
        datasources = [root]

    # First pass: captions, so every formula below can be rewritten.
    for ds in datasources:
        ds_name = ds.get("name") or ""
        if ds.get("caption"):
            names.ds_caption[ds_name] = ds.get("caption")
        for col in _children(ds, "column"):
            names.add(ds_name, col.get("name") or "", col.get("caption") or "")

    title = "workbook" if rtag == "workbook" else "data source"
    out: List[str] = [f"# Tableau {title}: {source}"]
    if root.get("version"):
        build = root.get("source-build") or ""
        out.append(f"tableau version: {root.get('version')}" + (f" (build {build})" if build else ""))
    out.append(
        "This is the Tableau definition (connections, fields, calculations"
        + (", worksheets, dashboards" if rtag == "workbook" else "")
        + "). It holds no queryable rows."
    )

    params: List[str] = []
    for ds in datasources:
        if (ds.get("name") or "") == "Parameters":
            params += _tableau_parameters(ds, names)
            continue
        out += _tableau_datasource(ds, names)
    if params:
        out += ["", "## Parameters"] + params

    if rtag == "workbook":
        out += _tableau_worksheets(root, names)
        out += _tableau_dashboards(root)
    return "\n".join(out).rstrip() + "\n"


def _tableau_parameters(ds, names: _TableauNames) -> List[str]:
    lines = []
    ds_name = ds.get("name") or ""
    for col in _children(ds, "column"):
        cap = col.get("caption") or _strip_brackets(col.get("name") or "")
        calc = _child(col, "calculation")
        value = (calc.get("formula") if calc is not None else None) or col.get("value") or ""
        line = f"parameter {_q(cap)} = {_one_line(value)} ({col.get('datatype') or 'unknown'}"
        domain = col.get("param-domain-type")
        if domain:
            line += f", {domain}"
        rng = _child(col, "range")
        if rng is not None:
            bits = [f"{k} {rng.get(k)}" for k in ("min", "max", "granularity") if rng.get(k)]
            if bits:
                line += ", " + ", ".join(bits)
        line += ")"
        members = [m.get("alias") or m.get("value") for m in _descendants(col, "member")]
        members = [m for m in members if m]
        if members:
            line += " values: " + ", ".join(members[:50]) + (" …" if len(members) > 50 else "")
        desc = _text_of(_child(col, "desc"))
        if desc:
            line += f"  -- {desc}"
        lines.append(names.formula(ds_name, line))
    return lines


_SECRET_ATTRS = {"password", "username", "authentication", "server-oauth", "workgroup-auth-mode"}


def _tableau_connection_lines(conn, label: str) -> List[str]:
    lines = []
    cls = conn.get("class") or ""
    if cls == "federated":
        for nc in _descendants(conn, "named-connection"):
            inner = _child(nc, "connection")
            if inner is not None:
                lines += _tableau_connection_lines(inner, f"{label} {_q(nc.get('caption') or nc.get('name'))}")
        return lines
    bits = [f"class={cls}"] if cls else []
    for key in ("server", "port", "dbname", "schema", "warehouse", "filename", "directory", "tablename", "service", "authentication"):
        val = conn.get(key)
        if val and key not in _SECRET_ATTRS:
            bits.append(f"{key}={val}")
    if bits:
        lines.append(f"{label}: " + " ".join(bits))
    return lines


def _relation_lines(rel, ds_label: str, names: _TableauNames, ds_name: str, depth: int = 0) -> List[str]:
    if depth > 50:
        return []
    lines: List[str] = []
    rtype = rel.get("type") or ""
    if rtype == "table":
        lines.append(f"table {_q(rel.get('name'))} = {rel.get('table') or rel.get('name')} (datasource {ds_label})")
    elif rtype == "text":
        sql = _one_line(rel.text or "", 20000)
        lines.append(f"custom SQL {_q(rel.get('name'))} (datasource {ds_label}) = {sql}")
    elif rtype == "join":
        clause = _child(rel, "clause")
        cond = _expression_text(_child(clause, "expression")) if clause is not None else ""
        kids = [c for c in rel if _tag(c) == "relation"]
        sides = [k.get("name") or k.get("table") or k.get("type") for k in kids]
        lines.append(
            f"join ({rel.get('join') or 'inner'}) {' ⋈ '.join(_q(s) for s in sides if s)}"
            + (f" on {cond}" if cond else "") + f" (datasource {ds_label})"
        )
        for k in kids:
            lines += _relation_lines(k, ds_label, names, ds_name, depth + 1)
    elif rtype == "union":
        kids = [c for c in rel if _tag(c) == "relation"]
        lines.append(f"union {_q(rel.get('name'))} of {len(kids)} tables (datasource {ds_label})")
        for k in kids:
            lines += _relation_lines(k, ds_label, names, ds_name, depth + 1)
    elif rtype == "collection":
        for k in (c for c in rel if _tag(c) == "relation"):
            lines += _relation_lines(k, ds_label, names, ds_name, depth + 1)
    return lines


def _expression_text(expr) -> str:
    """``<expression op='='><expression op='[A].[x]'/><expression op='[B].[x]'/>``
    → ``[A].[x] = [B].[x]``."""
    if expr is None:
        return ""
    op = expr.get("op") or ""
    kids = [c for c in expr if _tag(c) == "expression"]
    if not kids:
        return op
    if len(kids) == 2:
        return f"{_expression_text(kids[0])} {op} {_expression_text(kids[1])}"
    return f"{op}(" + ", ".join(_expression_text(k) for k in kids) + ")"


def _tableau_datasource(ds, names: _TableauNames) -> List[str]:
    ds_name = ds.get("name") or ""
    caption = ds.get("caption") or ds.get("formatted-name") or ds_name
    label = _q(caption)
    out = ["", f"## Data source {label}"]
    if caption != ds_name and ds_name:
        out.append(f"datasource {label} internal name: {ds_name}")

    conn = _child(ds, "connection")
    if conn is not None:
        out += _tableau_connection_lines(conn, f"connection (datasource {label})")
        # Physical layer: relations directly under the connection.
        for rel in _children(conn, "relation"):
            out += _relation_lines(rel, label, names, ds_name)
        # Physical columns from metadata records.
        by_table: Dict[str, List[str]] = {}
        for rec in _descendants(conn, "metadata-record"):
            if rec.get("class") != "column":
                continue
            remote = (_child(rec, "remote-name").text if _child(rec, "remote-name") is not None else "") or ""
            parent = (_child(rec, "parent-name").text if _child(rec, "parent-name") is not None else "") or ""
            ltype = (_child(rec, "local-type").text if _child(rec, "local-type") is not None else "") or ""
            if remote:
                by_table.setdefault(_strip_brackets(parent) or "?", []).append(f"{remote} ({ltype})" if ltype else remote)
        for table, cols in by_table.items():
            shown = cols[:400]
            more = f", … {len(cols) - 400} more" if len(cols) > 400 else ""
            out.append(f"table {_q(table)} columns (datasource {label}): " + ", ".join(shown) + more)

    # Object model (Tableau 2020.2+): logical tables and their relationships.
    og = _child(ds, "object-graph")
    if og is not None:
        objects = {}
        for obj in _descendants(og, "object"):
            cap = obj.get("caption") or obj.get("id") or ""
            objects[obj.get("id") or ""] = cap
            rels = [r.get("name") or r.get("table") for r in _descendants(obj, "relation")
                    if r.get("type") in ("table", "text")]
            out.append(f"logical table {_q(cap)} (datasource {label})"
                       + (f" built from {', '.join(_q(r) for r in rels if r)}" if rels else ""))
        for rs in _descendants(og, "relationship"):
            cond = _expression_text(_child(rs, "expression"))
            a = _child(rs, "first-end-point")
            b = _child(rs, "second-end-point")
            left = objects.get(a.get("object-id"), a.get("object-id")) if a is not None else "?"
            right = objects.get(b.get("object-id"), b.get("object-id")) if b is not None else "?"
            out.append(f"relationship {_q(left)} ↔ {_q(right)}" + (f" on {cond}" if cond else "") + f" (datasource {label})")
    # Tableau writes the physical layer twice (legacy + object-model forms).
    out = list(dict.fromkeys(out))

    # Logical layer: fields and calculations.
    fields: List[str] = []
    for col in _children(ds, "column"):
        internal = col.get("name") or ""
        if internal.startswith("[:") or internal in ("[Number of Records]", "[__tableau_internal_object_id__]"):
            continue
        if col.get("datatype") == "table":  # object-model table placeholder
            continue
        cap = col.get("caption") or _strip_brackets(internal)
        attrs = [a for a in (col.get("role"), col.get("datatype")) if a]
        if col.get("aggregation"):
            attrs.append(f"default {col.get('aggregation').lower()}")
        if col.get("hidden") == "true":
            attrs.append("hidden")
        calc = _child(col, "calculation")
        formula = calc.get("formula") if calc is not None else None
        if calc is not None and calc.get("class") == "categorical-bin":
            formula = f"group of [{names.field(ds_name, calc.get('column') or '')}]"
        elif calc is not None and calc.get("class") == "bin":
            formula = f"bins of [{names.field(ds_name, calc.get('column') or '')}] size {calc.get('size') or '?'}"
        if formula is not None and formula.strip() == "1" and cap == "Number of Records":
            continue
        line = f"field {_q(cap)} [{', '.join(attrs)}] (datasource {label})"
        if formula:
            line += f" = {_one_line(names.formula(ds_name, formula))}"
        desc = _text_of(_child(col, "desc"))
        if desc:
            line += f"  -- {desc}"
        if cap != _strip_brackets(internal) and formula:
            line += f"  (internal name {_strip_brackets(internal)})"
        fields.append(line)
    if fields:
        out.append("")
        out += fields

    # Hierarchies and folders.
    for dp in _descendants(ds, "drill-path"):
        levels = [names.field(ds_name, f.text or "") for f in _children(dp, "field")]
        if levels:
            out.append(f"hierarchy {_q(dp.get('name'))} (datasource {label}): " + " > ".join(levels))
    for folder in _descendants(ds, "folder"):
        items = [names.field(ds_name, i.get("name") or "") for i in _children(folder, "folder-item")]
        if items:
            out.append(f"folder {_q(folder.get('name'))} (datasource {label}): " + ", ".join(items))
    return out


def _tableau_worksheets(root, names: _TableauNames) -> List[str]:
    ws_parent = _child(root, "worksheets")
    if ws_parent is None:
        return []
    out: List[str] = []
    for ws in _children(ws_parent, "worksheet"):
        name = ws.get("name") or ""
        table = _child(ws, "table")
        lines = [f"worksheet {_q(name)}"]
        title_el = None
        layout = _child(ws, "layout-options")
        if layout is not None:
            title_el = _child(layout, "title")
        title = names.shelf(_text_of(title_el))
        if title and title != name:
            lines[0] += f" — title: {title}"
        if table is not None:
            view = _child(table, "view")
            if view is not None:
                dsl = _child(view, "datasources")
                used = [d.get("caption") or d.get("name") for d in _children(dsl, "datasource")] if dsl is not None else []
                used = [u for u in used if u and u != "Parameters"]
                if used:
                    lines.append(f"worksheet {_q(name)} datasources: " + ", ".join(used))
                for f in _children(view, "filter"):
                    col = f.get("column") or ""
                    if ":Measure Names" in col or ":Measure Values" in col:
                        continue
                    m = re.match(r"\[([^\[\]]+)\]\.\[([^\[\]]+)\]", col)
                    shown = names.shelf(col) if m else names.field("", col)
                    lines.append(f"worksheet {_q(name)} filter: {shown}")
            for shelf in ("rows", "cols"):
                el = _child(table, shelf)
                if el is not None and (el.text or "").strip():
                    lines.append(f"worksheet {_q(name)} {shelf}: {names.shelf(el.text)}")
            panes = _child(table, "panes")
            marks = sorted({m.get("class") for m in _descendants(panes, "mark") if m.get("class")}) if panes is not None else []
            if marks:
                lines.append(f"worksheet {_q(name)} marks: " + ", ".join(marks))
            encodings = []
            if panes is not None:
                for enc in _descendants(panes, "encodings"):
                    for e in enc:
                        col = e.get("column")
                        if col:
                            encodings.append(f"{_tag(e)}={names.shelf(col)}")
            if encodings:
                lines.append(f"worksheet {_q(name)} encodings: " + ", ".join(dict.fromkeys(encodings)))
        out += lines
    return (["", "## Worksheets"] + out) if out else []


def _tableau_dashboards(root) -> List[str]:
    db_parent = _child(root, "dashboards")
    if db_parent is None:
        return []
    out: List[str] = []
    for db in _children(db_parent, "dashboard"):
        name = db.get("name") or ""
        zones = []
        for z in _descendants(db, "zone"):
            zn = z.get("name")
            if zn and zn not in zones:
                zones.append(zn)
        title = ""
        layout = _child(db, "layout-options")
        if layout is not None:
            title = _text_of(_child(layout, "title"))
        line = f"dashboard {_q(name)}" + (f" — title: {title}" if title and title != name else "")
        if zones:
            line += " — sheets: " + ", ".join(zones)
        out.append(line)
    return (["", "## Dashboards"] + out) if out else []


__all__ = [
    "BI_EXTS",
    "QLIK_EXTS",
    "TABLEAU_EXTS",
    "extract_bi_text",
    "is_bi_ext",
]
