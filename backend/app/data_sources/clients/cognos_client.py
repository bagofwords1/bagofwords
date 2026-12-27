"""IBM Cognos Analytics client over the REST service (``/api/v1``).

What gets indexed (everything the signed-in identity can read in the content
store):

* **Data modules, data sets and uploaded files** — one table per query
  subject, with every query item tagged ``role=dimension`` / ``role=measure``,
  its default aggregate, its description, and the reference to use in an
  expression (``unique_name``). Relationships become foreign keys; the model's
  stand-alone calculations and filters get a ``<model>/Calculations`` table.
* **Packages** — the same shape. Where the server does not hand out a
  package's metadata, its query subjects are rebuilt from the query items the
  package's reports use, so the items people actually report on are there.
* **Reports and report views** — one entry each, named by its path: the data items of
  each query, the prompts (parameters), the filters and the model behind them.
* **Dashboards, stories and explorations** — one entry each, named by its path:
  which fields each visualisation shows and which model feeds it.

Queries take two forms, both returning a DataFrame:

* **Model query** — dimensions, measures, filters, sort and a row limit
  against a module or package. The client renders them into a report
  specification, runs it, and reads the typed result. Cognos has no endpoint
  that runs a specification directly, so the specification is saved as a
  temporary report in the signed-in user's own *My content*, run, and deleted.
* **Report run** — a saved report (or report view) with prompt values.

Reports are run through the REST service's execution route. Servers that do
not have it (Cognos Analytics 11.x and 12.0.x) are served through the Mashup
Service instead (``/bi/v1/disp/rds``), which has run saved reports since
Cognos 8.4.1: the report's XML data output when the server hands it out, its
DataSet output otherwise.

Sign-in is one of: user name / password in a namespace, an API login key
(works under any single sign-on setup), or Windows integrated authentication
at the web gateway (Kerberos service account or NTLM credentials).
"""
from __future__ import annotations

import base64
import contextlib
import io
import json
import logging
import re
import time
import uuid
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote
from xml.sax.saxutils import escape as _xml_escape

import pandas as pd
import requests
from defusedxml import ElementTree as SafeET

from app.ai.prompt_formatters import ForeignKey, ServiceFormatter, Table, TableColumn
from app.core.egress import pinned_session
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import (
    IndexingCancelled,
    discovery_items,
    discovery_progress,
)

logger = logging.getLogger(__name__)

NAMESPACE = "cognos"

# Content store object types, by what the connector does with them.
FOLDER_TYPES = {"folder", "content", "package", "namespaceFolder"}
MODULE_TYPES = {"module", "dataSet2", "uploadedFile"}
MODEL_TYPES = MODULE_TYPES | {"package"}
REPORT_TYPES = {"report", "interactiveReport", "query", "analysis"}
REPORT_VIEW_TYPES = {"reportView"}
DASHBOARD_TYPES = {"exploration", "dashboard", "story"}

# Entries are named by their content store path and nothing else: the
# platform matches a requested name at a "/" boundary, so a path, or the tail
# of one, finds its entry. What an entry is lives in its metadata `kind`.
CALCULATIONS_TABLE = "Calculations"

CONTENT_FIELDS = "defaultDescription,searchPath,creationTime,hidden,base,permissions"
_AGGREGATES = ("total", "count", "average", "minimum", "maximum")
_REF = re.compile(r"\[[^\]]*\](?:\.\[[^\]]*\])*")
_REF_PART = re.compile(r"\[([^\]]*)\]")
_STRING_OR_REF = re.compile(r"'(?:[^']|'')*'|\[[^\]]*\](?:\.\[[^\]]*\])*")


class CognosError(RuntimeError):
    """A Cognos request failed; the message is safe to show to the user."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _flag(value, default: bool) -> bool:
    """Form values can arrive as strings ("false", "0")."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple, set)) else [value]


def _split_names(value) -> list[str]:
    """A comma- or newline-separated form field as a list of trimmed names."""
    if not value:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip().strip("/") for v in value if str(v).strip()]
    return [part.strip().strip("/") for part in re.split(r"[,\n]", str(value)) if part.strip()]


def _field(obj: dict, name: str):
    """An extra content field: servers return it at the top level or under ``fields``."""
    if not isinstance(obj, dict):
        return None
    if obj.get(name) not in (None, ""):
        return obj[name]
    extra = obj.get("fields")
    return extra.get(name) if isinstance(extra, dict) else None


def _owner_name(obj: dict) -> str | None:
    owner = obj.get("owner")
    owner = owner[0] if isinstance(owner, list) and owner else owner
    return owner.get("defaultName") if isinstance(owner, dict) else None


def _ref(*parts: str) -> str:
    return ".".join(f"[{p}]" for p in parts)


def _ref_parts(ref: str) -> tuple[str, ...]:
    return tuple(_REF_PART.findall(ref))


def _literal(value) -> str:
    """A value as an expression literal."""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value != value or value in (float("inf"), float("-inf")):
            raise ValueError("Filter values must be finite numbers.")
        return repr(value)
    text = str(value)
    if "\x00" in text:
        raise ValueError("Filter values cannot contain NUL characters.")
    return "'" + text.replace("'", "''") + "'"


def _dtype(datatype: str | None, highlevel: str | None = None) -> str | None:
    """A module data type (``DECIMAL(18,2)``, ``NVARCHAR(40)``) as a short label."""
    raw = (highlevel or datatype or "").strip().lower()
    if not raw:
        return None
    head = re.split(r"[\s(]", raw, maxsplit=1)[0]
    if head in ("integer", "int", "bigint", "smallint", "tinyint", "int64", "int32"):
        return "integer"
    if head in ("decimal", "numeric", "number", "money"):
        return "decimal"
    if head in ("double", "float", "real"):
        return "double"
    if head in ("date",):
        return "date"
    if head in ("timestamp", "datetime", "timestamp_tz", "timestamptz"):
        return "datetime"
    if head in ("time", "interval"):
        return head
    if head in ("boolean", "bool", "bit"):
        return "boolean"
    if head in ("varchar", "nvarchar", "char", "nchar", "string", "text", "clob", "nclob"):
        return "string"
    return head


def _role(usage: str | None) -> str:
    return "measure" if str(usage or "").lower() in ("fact", "measure") else "dimension"


# ---------------------------------------------------------------------------
# Report specifications and dashboards → what they use
# ---------------------------------------------------------------------------

def _local(tag: str) -> str:
    return tag.split("}")[-1]


def parse_report_specification(xml_text: str) -> dict[str, Any]:
    """The parts of a report specification worth indexing.

    Returns ``{"model_path", "queries": {name: {"items": [{name, expression,
    aggregate}], "filters": [str], "source_queries": [str]}}, "primary",
    "parameters": [str], "containers": [{type, name, query}]}``. ``primary`` is
    the query behind the first list / crosstab / chart: the one a data-only
    output of the report carries.
    """
    root = SafeET.fromstring(xml_text)
    out: dict[str, Any] = {"model_path": None, "queries": {}, "primary": None,
                           "parameters": [], "containers": []}
    for node in root.iter():
        tag = _local(node.tag)
        if tag == "modelPath" and out["model_path"] is None:
            out["model_path"] = (node.text or "").strip() or None
        elif tag == "query" and node.get("name"):
            query = {"items": [], "filters": [], "source_queries": []}
            for child in node.iter():
                ctag = _local(child.tag)
                if ctag == "dataItem" and child.get("name"):
                    expr = next((e.text or "" for e in child if _local(e.tag) == "expression"), "")
                    query["items"].append({
                        "name": child.get("name"), "expression": expr.strip(),
                        "aggregate": child.get("aggregate"),
                        "label": child.get("label"),
                    })
                elif ctag == "filterExpression" and (child.text or "").strip():
                    query["filters"].append(child.text.strip())
                elif ctag == "queryRef" and child.get("refQuery"):
                    query["source_queries"].append(child.get("refQuery"))
            out["queries"][node.get("name")] = query
        elif tag in ("list", "crosstab", "repeaterTable", "repeater", "singleton") or tag.endswith("Chart") \
                or tag in ("viz", "vizControl", "mapChart"):
            query_name = node.get("refQuery")
            if query_name:
                out["containers"].append({"type": tag, "name": node.get("name"), "query": query_name})
    params: list[str] = []
    for query in out["queries"].values():
        for text in query["filters"] + [i["expression"] for i in query["items"]]:
            for name in re.findall(r"\?([^?\n]+?)\?", _strip_strings(text)):
                if name not in params:
                    params.append(name)
    out["parameters"] = params
    for container in out["containers"]:
        if container["query"] in out["queries"]:
            out["primary"] = container["query"]
            break
    if out["primary"] is None and out["queries"]:
        out["primary"] = next(iter(out["queries"]))
    return out


def _strip_strings(text: str) -> str:
    return re.sub(r"'(?:[^']|'')*'", "''", text or "")


def parse_dashboard_specification(spec_text: str) -> dict[str, Any]:
    """Sources and per-visualisation fields of a dashboard / story / exploration."""
    spec = json.loads(spec_text) if isinstance(spec_text, str) else (spec_text or {})
    sources: dict[str, dict[str, Any]] = {}
    widgets: list[dict[str, Any]] = []

    def title_of(node) -> str | None:
        name = node.get("name") or node.get("title")
        if isinstance(name, dict):
            table = name.get("translationTable")
            if isinstance(table, dict) and table:
                return str(table.get("Default") or next(iter(table.values())))
            return None
        return str(name) if name else None

    def walk(node):
        if isinstance(node, dict):
            if node.get("assetId") and node.get("id"):
                sources[str(node["id"])] = {"id": str(node["assetId"]), "type": node.get("type"),
                                            "name": node.get("name")}
            views = (node.get("data") or {}).get("dataViews") if isinstance(node.get("data"), dict) else None
            if isinstance(views, list):
                fields, refs = [], []
                for view in views:
                    if not isinstance(view, dict):
                        continue
                    if view.get("modelRef"):
                        refs.append(str(view["modelRef"]))
                    for item in view.get("dataItems") or []:
                        if isinstance(item, dict) and (item.get("itemId") or item.get("itemLabel")):
                            fields.append({"id": item.get("itemId"), "label": item.get("itemLabel") or item.get("itemId"),
                                           "aggregate": item.get("aggregate")})
                if fields:
                    vis = str(node.get("visId") or node.get("type") or "")
                    widgets.append({"title": title_of(node), "type": vis.rsplit(".", 1)[-1], "fields": fields,
                                    "sources": refs})
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(spec)
    return {"sources": sources, "widgets": widgets}


# ---------------------------------------------------------------------------
# Result sets
# ---------------------------------------------------------------------------

_XS_INT = {"int", "integer", "long", "short", "byte", "unsignedint", "unsignedlong", "unsignedshort"}
_XS_FLOAT = {"decimal", "double", "float"}
_XS_DATE = {"date"}
_XS_DATETIME = {"datetime"}


def parse_report_output(payload: bytes, content_type: str = "", max_rows: int | None = None) -> pd.DataFrame:
    """A report's data-only output (typed XML data set, or CSV) as a DataFrame.

    Accepts the output bytes as they are, or wrapped in a JSON envelope that
    carries them as a (base64) string.
    """
    data = payload or b""
    head = data.lstrip()[:1]
    if head == b"{" or "json" in (content_type or "").lower():
        try:
            envelope = json.loads(data.decode("utf-8-sig"))
        except ValueError:
            envelope = None
        if isinstance(envelope, dict):
            inner = next((envelope[k] for k in ("output", "content", "data", "result")
                          if isinstance(envelope.get(k), str)), None)
            if inner is None:
                message = envelope.get("error") or envelope.get("message") or "the server returned no output"
                raise CognosError(f"Report run returned no data: {message}")
            encoding = str(envelope.get("encoding") or "").lower()
            if encoding == "base64" or not inner.lstrip().startswith(("<", "\ufeff")) and _looks_base64(inner):
                data = base64.b64decode(inner)
            else:
                data = inner.encode("utf-8")
            content_type = str(envelope.get("contentType") or "")
    text_head = data[:4]
    if text_head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return _csv_frame(data.decode("utf-16"), max_rows)
    stripped = data.lstrip(b"\xef\xbb\xbf \r\n\t")
    if stripped.startswith(b"<"):
        if b"<dataset" not in stripped[:2000]:
            snippet = re.sub(r"<[^>]+>", " ", stripped[:600].decode("utf-8", "replace"))
            raise CognosError("Report run did not return a data set: " + " ".join(snippet.split())[:300])
        return _dataset_frame(stripped, max_rows)
    if "utf-16" in (content_type or "").lower():
        return _csv_frame(data.decode("utf-16-le"), max_rows)
    return _csv_frame(data.decode("utf-8-sig", "replace"), max_rows)


def _looks_base64(text: str) -> bool:
    sample = text.strip()[:200]
    return bool(sample) and re.fullmatch(r"[A-Za-z0-9+/=\s]+", sample) is not None


def _csv_frame(text: str, max_rows: int | None) -> pd.DataFrame:
    if not text.strip():
        return pd.DataFrame()
    first = text.split("\n", 1)[0]
    sep = "\t" if first.count("\t") >= first.count(",") and "\t" in first else ","
    return pd.read_csv(io.StringIO(text), sep=sep, nrows=max_rows)


def _dataset_frame(data: bytes, max_rows: int | None) -> pd.DataFrame:
    root = SafeET.fromstring(data)
    names: list[str] = []
    types: list[str] = []
    rows: list[list] = []
    for node in root:
        tag = _local(node.tag)
        if tag == "metadata":
            for item in node:
                names.append(item.get("name") or f"column_{len(names) + 1}")
                types.append((item.get("type") or "").split(":")[-1].lower())
        elif tag == "data":
            for row in node:
                if max_rows is not None and len(rows) >= max_rows:
                    break
                values = []
                for value in row:
                    nil = any(_local(k) == "nil" and v == "true" for k, v in value.attrib.items())
                    values.append(None if nil else (value.text or ""))
                rows.append(values)
    names = _unique_names(names)
    frame = pd.DataFrame(rows, columns=names) if names else pd.DataFrame(rows)
    for name, xs in zip(names, types, strict=True):
        if xs in _XS_INT:
            frame[name] = pd.to_numeric(frame[name], errors="coerce").astype("Int64")
        elif xs in _XS_FLOAT:
            frame[name] = pd.to_numeric(frame[name], errors="coerce")
        elif xs in _XS_DATETIME:
            frame[name] = pd.to_datetime(frame[name], errors="coerce")
        elif xs in _XS_DATE:
            # A calendar date stays a date (as a SQL DATE column does), not a
            # midnight timestamp.
            parsed = pd.to_datetime(frame[name], errors="coerce")
            frame[name] = [None if pd.isna(v) else v.date() for v in parsed]
        elif xs == "boolean":
            frame[name] = frame[name].map(lambda v: None if v is None else str(v).lower() in ("true", "1"))
    return frame


# ---------------------------------------------------------------------------
# Mashup Service (report data service) responses
# ---------------------------------------------------------------------------

_MASHUP_ROOT = re.compile(r"<(?:[\w.-]+:)?(receipt|error|credentialPrompt|dataSet)\b")
_MASHUP_NAME = re.compile(r"_x([0-9A-Fa-f]{4})_|__")
_INT_TEXT = re.compile(r"-?(?:0|[1-9]\d*)")
_FLOAT_TEXT = re.compile(r"-?(?:0|[1-9]\d*)?\.\d+(?:[eE][-+]?\d+)?|-?(?:0|[1-9]\d*)[eE][-+]?\d+")
_DATE_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATETIME_TEXT = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[-+]\d{2}:?\d{2})?")


def _mashup_root(resp: requests.Response) -> str | None:
    """Which Mashup Service document a response body is, if it is one."""
    head = (resp.content or b"")[:1500].decode("utf-8", "replace")
    head = re.sub(r"^\ufeff?\s*(<\?xml[^>]*\?>)?\s*", "", head)
    match = _MASHUP_ROOT.match(head)
    return match.group(1) if match else None


def _mashup_child(resp: requests.Response, name: str) -> str | None:
    try:
        root = SafeET.fromstring(resp.content)
    except Exception:
        match = re.search(rf"<(?:[\w.-]+:)?{name}\b[^>]*>([^<]*)<", resp.text or "")
        return match.group(1).strip() if match else None
    for node in root.iter():
        if _local(node.tag) == name and (node.text or "").strip():
            return node.text.strip()
    return None


def _mashup_message(resp: requests.Response) -> str:
    """The server's own explanation: an `error` document's message, else the body trimmed."""
    if _mashup_root(resp) == "error":
        return (_mashup_child(resp, "message") or "")[:500]
    return CognosClient._message(resp)


def _mashup_next(url: str | None) -> str | None:
    """The follow-up address of a running request, as a path under the
    Mashup Service root. Whatever host the server names, the request goes to
    the configured one."""
    match = re.search(r"/rds(/[^\s]+)$", (url or "").strip())
    return match.group(1) if match else None


def _mashup_state(resp: requests.Response) -> tuple[str, str | None]:
    """Where a Mashup Service request stands: ("output", None), ("running",
    path to ask next), ("sign_in", detail) or ("error", message)."""
    status = resp.status_code
    if status in (301, 302, 303, 307, 308):
        return "running", _mashup_next(resp.headers.get("Location"))
    root = _mashup_root(resp)
    if status == 401 or root == "credentialPrompt":
        return "sign_in", None
    if root == "error" or status >= 400:
        message = _mashup_message(resp)
        if "RDS-ERR-1020" in message:
            return "sign_in", message
        return "error", message
    if root == "receipt":
        target = _mashup_next(_mashup_child(resp, "url"))
        if target is None:
            conversation = _mashup_child(resp, "conversationID")
            target = f"/sessionOutput/conversationID/{quote(conversation, safe='')}" if conversation else None
        return "running", target
    if status == 202:
        return "running", _mashup_next(resp.headers.get("Location"))
    return "output", None


def _prompt_answers_xml(parameter_values: list[dict[str, Any]]) -> str:
    """Prompt values as the Mashup Service takes them (a `promptAnswers` document)."""
    def simple(item: dict[str, Any]) -> str:
        use = _xml_escape(str(item.get("use", "")))
        return f"<inclusive>true</inclusive><useValue>{use}</useValue><displayValue>{use}</displayValue>"

    out = ["<promptAnswers>"]
    for parameter in parameter_values:
        out.append(f"<promptValues><name>{_xml_escape(str(parameter.get('name')))}</name><values>")
        for item in parameter.get("value") or []:
            if "start" in item or "end" in item:
                edges = "".join(f"<{edge}>{simple(item[edge])}</{edge}>" for edge in ("start", "end") if edge in item)
                out.append(f"<item><RangePValue><inclusive>true</inclusive>{edges}</RangePValue></item>")
            else:
                out.append(f"<item><SimplePValue>{simple(item)}</SimplePValue></item>")
        out.append("</values></promptValues>")
    out.append("</promptAnswers>")
    return "".join(out)


def _mashup_column_name(tag: str) -> str:
    """A DataSet element name back to the column title it was made from:
    `Product__line` is "Product line", `_x002d_` is "-", `e2004` is "2004"."""
    name = _MASHUP_NAME.sub(lambda m: chr(int(m.group(1), 16)) if m.group(1) else " ", tag)
    if re.fullmatch(r"e\d.*", name):
        name = name[1:]
    return name


def parse_mashup_output(payload: bytes, content_type: str = "", max_rows: int | None = None) -> pd.DataFrame:
    """A Mashup Service report output as a DataFrame: the report's XML or CSV
    data output, or the service's own DataSet document."""
    data = (payload or b"").lstrip(b"\xef\xbb\xbf \r\n\t")
    head = re.sub(r"^(<\?xml[^>]*\?>)?\s*", "", data[:1500].decode("utf-8", "replace"))
    match = _MASHUP_ROOT.match(head)
    if match and match.group(1) == "dataSet":
        return _mashup_dataset_frame(data, max_rows)
    if match:
        text = re.sub(r"<[^>]+>", " ", data[:1500].decode("utf-8", "replace"))
        raise CognosError("Report run did not return a data set: " + " ".join(text.split())[:300])
    return parse_report_output(payload, content_type, max_rows)


def _mashup_dataset_frame(data: bytes, max_rows: int | None) -> pd.DataFrame:
    """The DataSet format: one `dataTable` per report part, each `row` an
    element per column, named after the column title and untyped. The first
    part that has rows is the report's data; types are read off the values."""
    root = SafeET.fromstring(data)
    tables = [node for node in root if _local(node.tag) == "dataTable"]
    table = next((t for t in tables if any(_local(c.tag) == "row" for c in t)), None)
    if table is None:
        return pd.DataFrame()
    names: list[str] = []
    rows: list[dict[str, Any]] = []
    for node in table:
        if _local(node.tag) != "row":
            continue
        if max_rows is not None and len(rows) >= max_rows:
            break
        row: dict[str, Any] = {}
        for cell in node:
            name = _local(cell.tag)
            if name not in names:
                names.append(name)
            text = cell.text
            row[name] = text if text not in (None, "") else None
        rows.append(row)
    frame = pd.DataFrame([[row.get(name) for name in names] for row in rows],
                         columns=_unique_names([_mashup_column_name(name) for name in names]))
    for column in frame.columns:
        values = [v for v in frame[column] if v is not None]
        if not values:
            continue
        if all(_INT_TEXT.fullmatch(v) for v in values):
            frame[column] = pd.to_numeric(frame[column], errors="coerce").astype("Int64")
        elif all(_INT_TEXT.fullmatch(v) or _FLOAT_TEXT.fullmatch(v) for v in values):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        elif all(_DATE_TEXT.fullmatch(v) for v in values):
            parsed = pd.to_datetime(frame[column], errors="coerce")
            frame[column] = [None if pd.isna(v) else v.date() for v in parsed]
        elif all(_DATETIME_TEXT.fullmatch(v) for v in values):
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    return frame


def _unique_names(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out = []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else f"{name} ({seen[name]})")
    return out


# ---------------------------------------------------------------------------
# A model as the query builder sees it
# ---------------------------------------------------------------------------

class _ModelView:
    """Name → reference lookup for one module or package.

    Built from the indexed catalog (so a query costs no metadata round trip) or
    from a live read of the model. ``complete`` is False for a package whose
    metadata the server does not hand out: then a reference the catalog does
    not know is passed through as written instead of being refused.
    """

    def __init__(self, model_id: str, model_ref: str, name: str, complete: bool = True):
        self.model_id = model_id
        self.model_ref = model_ref
        self.name = name
        self.complete = complete
        self.fields: dict[str, dict[str, Any]] = {}     # canonical ref -> info
        self._by_name: dict[str, list[str]] = {}        # lowered alias -> refs
        self.blocked_subjects: dict[str, str] = {}      # subject key -> table name

    def add(self, ref: str, label: str, subject_label: str | None, role: str,
            aggregate: str | None, table: str | None = None) -> None:
        if ref in self.fields:
            return
        self.fields[ref] = {"ref": ref, "label": label, "role": role, "aggregate": aggregate,
                            "subject": subject_label, "table": table}
        parts = _ref_parts(ref)
        aliases = {ref, label, parts[-1]}
        if subject_label:
            aliases |= {f"{subject_label}.{label}", f"{subject_label}.{parts[-1]}"}
        if len(parts) >= 2:
            aliases |= {f"{parts[-2]}.{parts[-1]}", f"{parts[-2]}.{label}", _ref(*parts[-2:])}
        for alias in aliases:
            self._by_name.setdefault(alias.strip().lower(), []).append(ref)

    def lookup(self, name: str) -> dict[str, Any] | None:
        """The field a name means, or None. Raises when the name is ambiguous."""
        key = str(name).strip()
        if key in self.fields:
            return self.fields[key]
        refs = list(dict.fromkeys(self._by_name.get(key.lower(), [])))
        if not refs:
            return None
        if len(refs) > 1:
            options = ", ".join(sorted(self._qualified(r) for r in refs)[:6])
            raise ValueError(
                f"'{name}' is ambiguous in {self.name}: it matches {options}. "
                "Qualify it as 'Query subject.Item'.")
        return self.fields[refs[0]]

    def _qualified(self, ref: str) -> str:
        info = self.fields[ref]
        return f"{info['subject']}.{info['label']}" if info.get("subject") else info["label"]

    def suggestions(self, name: str, limit: int = 8) -> list[str]:
        needle = re.sub(r"[^a-z0-9]", "", str(name).lower())
        scored = []
        for ref in self.fields:
            label = self._qualified(ref)
            flat = re.sub(r"[^a-z0-9]", "", label.lower())
            if needle and (needle in flat or flat.split(".")[-1] in needle):
                scored.append(label)
        return sorted(scored)[:limit] or sorted(self._qualified(r) for r in self.fields)[:limit]

    def translate(self, expression: str) -> str:
        """Rewrite the references of an expression into the model's own form.

        ``[Orders].[Order date]`` (labels) becomes ``[Orders].[Order_date]``
        (identifiers). String literals are left alone. An unknown reference is
        an error on a model whose metadata is complete.
        """
        def swap(match):
            token = match.group(0)
            if token.startswith("'"):
                return token
            info = self.lookup(token) or self.lookup(".".join(_ref_parts(token)))
            if info is not None:
                return info["ref"]
            self._refuse_blocked(token)
            if self.complete:
                raise ValueError(self.unknown_message(token))
            return token

        return _STRING_OR_REF.sub(swap, expression)

    def _refuse_blocked(self, token: str) -> None:
        parts = _ref_parts(token) or tuple(str(token).split("."))
        for part in parts[:-1] or parts:
            table = self.blocked_subjects.get(part.strip().lower())
            if table:
                raise PermissionError(
                    f"'{token}' belongs to the table '{table}', which is not enabled for this agent. "
                    "Ask an agent manager to enable it in the agent's tables.")

    def unknown_message(self, name: str) -> str:
        return (f"Unknown field '{name}' in {self.name}. "
                f"Did you mean: {', '.join(self.suggestions(name))}?")

    def resolve(self, name: str) -> dict[str, Any]:
        info = self.lookup(name)
        if info is None and _REF.fullmatch(str(name).strip()):
            info = self.lookup(".".join(_ref_parts(str(name))))
        if info is not None:
            return info
        self._refuse_blocked(str(name))
        if not self.complete and _REF.fullmatch(str(name).strip()):
            parts = _ref_parts(str(name))
            return {"ref": str(name).strip(), "label": parts[-1], "role": "dimension",
                    "aggregate": None, "subject": parts[-2] if len(parts) > 1 else None}
        raise ValueError(self.unknown_message(name))


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

class CognosClient(DataSourceClient):
    """IBM Cognos Analytics over its REST service. See the module docstring."""

    # Filter expressions quote strings the standard way: a quote inside a
    # literal is doubled (the inherited `sql_literal_style`).

    DEFAULT_MAX_ROWS = 10000
    HARD_MAX_ROWS = 1000000
    # Rows fetched for a sorted query before it is cut to max_rows.
    SORT_WINDOW_ROWS = 200000

    def __init__(
        self,
        server_url: str,
        namespace: str | None = None,
        username: str | None = None,
        password: str | None = None,
        api_key: str | None = None,
        kerberos: bool = False,
        principal: str | None = None,
        windows_auth: bool = False,
        api_path: str = "/api/v1",
        mashup_path: str = "/bi/v1/disp/rds",
        verify_ssl: bool = True,
        content_paths: str | None = None,
        include_my_content: bool = False,
        index_reports: bool = True,
        index_dashboards: bool = True,
        adhoc_queries: bool = True,
        report_spec_version: str = "14.3",
        timeout_sec: int = 120,
        query_timeout_sec: int = 600,
    ):
        self.base_url = self._build_base_url(server_url, api_path)
        self.mashup_url = self._build_mashup_url(self.base_url, api_path, mashup_path)
        self.namespace = (namespace or "").strip() or None
        self.username = (username or "").strip() or None
        self.password = password or None
        self.api_key = (api_key or "").strip() or None
        self.kerberos = _flag(kerberos, False)
        self.principal = (principal or "").strip() or None
        self.windows_auth = _flag(windows_auth, False)
        self.verify_ssl = _flag(verify_ssl, True)
        self.content_paths = _split_names(content_paths)
        self.include_my_content = _flag(include_my_content, False)
        self.index_reports = _flag(index_reports, True)
        self.index_dashboards = _flag(index_dashboards, True)
        self.adhoc_queries = _flag(adhoc_queries, True)
        self.report_spec_version = str(report_spec_version or "14.3").strip() or "14.3"
        self.timeout_sec = int(timeout_sec or 120)
        self.query_timeout_sec = int(query_timeout_sec or 600)

        self._http: requests.Session | None = None
        self._windows_sessions = None
        self._session_key: str | None = None
        self._cookie_session = False
        # True once the server answered that it has no REST execution route:
        # report runs then go to the Mashup Service without asking again.
        self._use_mashup = False
        self._roots: list[dict] | None = None
        self._schemas_cache: list[Table] | None = None
        self._unread_prefixes: list[str] = []
        # Indexed catalog handed over by the platform (attach_table_metadata).
        self._attached: dict[str, dict] | None = None
        self._blocked: dict[str, dict] = {}
        self._model_views: dict[str, _ModelView] = {}

    # ------------------------------------------------------------------
    # Session
    # ------------------------------------------------------------------

    @staticmethod
    def _build_base_url(server_url: str, api_path: str) -> str:
        url = (server_url or "").strip().rstrip("/")
        if not url:
            raise ValueError("A Cognos Analytics server URL is required.")
        if not re.match(r"^https?://", url, re.I):
            url = "https://" + url
        path = "/" + (api_path or "/api/v1").strip().strip("/")
        return url if url.endswith(path) else url + path

    @staticmethod
    def _build_mashup_url(base_url: str, api_path: str, mashup_path: str) -> str:
        """The Mashup Service lives beside the REST service, under the same server or gateway root."""
        api = "/" + (api_path or "/api/v1").strip().strip("/")
        root = base_url[: -len(api)] if base_url.endswith(api) else base_url
        return root.rstrip("/") + "/" + (mashup_path or "/bi/v1/disp/rds").strip().strip("/")

    @property
    def auth_mode(self) -> str:
        if self.api_key:
            return "api_key"
        if self.kerberos:
            return "kerberos"
        if self.windows_auth:
            return "ntlm"
        return "password"

    def _session(self) -> requests.Session:
        if self._http is not None:
            return self._http
        if self.auth_mode in ("kerberos", "ntlm"):
            from app.data_sources.clients._windows_auth_session import WindowsAuthSessions

            if self._windows_sessions is None:
                self._windows_sessions = WindowsAuthSessions(
                    self.username, self.password, kerberos=self.auth_mode == "kerberos",
                    principal=self.principal, verify_ssl=self.verify_ssl,
                )
            # One thread drives a client; the helper still hands out a session
            # that renews its Kerberos ticket before it runs out.
            return self._windows_sessions.get()
        session = pinned_session()
        session.verify = self.verify_ssl
        self._http = session
        return session

    def _verify(self):
        # Passed with every request so an ambient CA bundle variable cannot
        # turn certificate checking back on (or off) behind the form's switch.
        return None if self.auth_mode in ("kerberos", "ntlm") else self.verify_ssl

    def _send(self, method: str, path: str, *, authenticated: bool = True, timeout: int | None = None,
              base: str | None = None, **kwargs) -> requests.Response:
        session = self._session()
        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("Accept", "application/json")
        if authenticated and self._session_key:
            headers["IBM-BA-Authorization"] = self._session_key
        xsrf = None
        try:
            xsrf = session.cookies.get("XSRF-TOKEN")
        except Exception:
            xsrf = next((c.value for c in session.cookies if c.name == "XSRF-TOKEN"), None)
        if xsrf:
            headers["X-XSRF-Token"] = xsrf
        verify = self._verify()
        if verify is not None:
            kwargs["verify"] = verify
        try:
            return session.request(method, (base or self.base_url) + path, headers=headers,
                                   timeout=timeout or self.timeout_sec, **kwargs)
        except requests.exceptions.SSLError as exc:
            raise CognosError(
                "The server's TLS certificate could not be verified. Add the issuing CA to the "
                "deployment trust store, or turn off Verify SSL for this connection."
            ) from exc
        except requests.exceptions.ConnectionError as exc:
            raise CognosError(f"Could not reach the Cognos Analytics server at {self.base_url}: {exc}") from exc
        except requests.exceptions.Timeout as exc:
            raise CognosError(f"The Cognos Analytics server did not answer within {timeout or self.timeout_sec}s.",
                              408) from exc

    @staticmethod
    def _message(resp: requests.Response) -> str:
        """The server's own explanation of a failure, trimmed."""
        try:
            body = resp.json()
        except ValueError:
            text = re.sub(r"<[^>]+>", " ", resp.text or "")
            return " ".join(text.split())[:300]
        if isinstance(body, dict):
            messages = body.get("messages")
            if isinstance(messages, list) and messages:
                return "; ".join(str(m) for m in messages)[:500]
            for key in ("error", "message", "errorMessage", "msg"):
                if isinstance(body.get(key), str) and body[key]:
                    return body[key][:500]
        return str(body)[:300]

    @staticmethod
    def _namespaces_offered(resp: requests.Response) -> list[str]:
        try:
            body = resp.json()
        except ValueError:
            return []
        found: list[str] = []
        for display in ((body or {}).get("promptInfo") or {}).get("displayObjects") or []:
            if isinstance(display, dict) and display.get("name") == "CAMNamespace":
                for option in display.get("promptOptions") or []:
                    if isinstance(option, dict) and option.get("id"):
                        found.append(str(option["id"]))
                if not found and display.get("value"):
                    found.append(str(display["value"]))
        return found

    def connect(self) -> None:
        """Open a session (no-op when one is open)."""
        if self._session_key or self._cookie_session:
            return
        self._login()

    def _login(self) -> None:
        self._session_key = None
        self._cookie_session = False
        mode = self.auth_mode
        # The first GET hands out the XSRF cookie; behind a gateway that does
        # integrated authentication it is also the whole sign-in.
        probe = self._send("GET", "/session", authenticated=False)
        if mode in ("kerberos", "ntlm"):
            if probe.status_code >= 300:
                detail = self._message(probe)
                raise CognosError(
                    "Single sign-on was not accepted by the Cognos gateway "
                    f"(HTTP {probe.status_code}{': ' + detail if detail else ''}). Check that the gateway URL "
                    "is the one with integrated authentication enabled and that the account may sign in.",
                    probe.status_code)
            self._adopt_session(probe)
            return

        if mode == "api_key":
            params = [{"name": "CAMAPILoginKey", "value": self.api_key}]
        else:
            if not (self.username and self.password):
                raise CognosError("A user name and password are required (or use an API key).")
            params = []
            if self.namespace:
                params.append({"name": "CAMNamespace", "value": self.namespace})
            params += [{"name": "CAMUsername", "value": self.username},
                       {"name": "CAMPassword", "value": self.password}]
        resp = self._send("PUT", "/session", authenticated=False, json={"parameters": params})
        if resp.status_code in (200, 201):
            self._adopt_session(resp)
            return
        detail = self._message(resp)
        offered = self._namespaces_offered(resp) or self._namespaces_offered(probe)
        if mode == "password" and (resp.status_code == 403 or not self.namespace):
            hint = f" Namespaces on this server: {', '.join(offered)}." if offered else ""
            what = f"The namespace '{self.namespace}' was not accepted." if self.namespace else "A namespace is required."
            raise CognosError(f"Sign-in failed: {what}{hint} {detail}".strip(), resp.status_code)
        if mode == "api_key":
            raise CognosError(f"Sign-in failed: the API key was not accepted. {detail}".strip(), resp.status_code)
        raise CognosError(
            f"Sign-in failed (HTTP {resp.status_code}): {detail} If this server signs users in through "
            "single sign-on, a password will not work: use an API key instead.".strip(), resp.status_code)

    def _adopt_session(self, resp: requests.Response) -> None:
        try:
            body = resp.json()
        except ValueError:
            body = {}
        key = body.get("session_key") if isinstance(body, dict) else None
        if key:
            self._session_key = str(key)
        else:
            # A gateway session can live in cookies alone.
            self._cookie_session = True

    def close(self) -> None:
        """End the server session; an idle one holds a licence until it times out."""
        if not (self._session_key or self._cookie_session):
            return
        with contextlib.suppress(Exception):
            self._send("DELETE", "/session", timeout=15)
        self._session_key = None
        self._cookie_session = False

    def __del__(self):  # pragma: no cover - best effort
        with contextlib.suppress(Exception):
            self.close()

    def _request(self, method: str, path: str, *, ok: Iterable[int] = (200, 201, 204), what: str = "Request",
                 **kwargs) -> requests.Response:
        """An authenticated call. Signs in first, and once more if the session expired."""
        self.connect()
        resp = self._send(method, path, **kwargs)
        if resp.status_code == 401:
            self._login()
            resp = self._send(method, path, **kwargs)
        elif resp.status_code == 403 and method != "GET" and "xsrf" in self._message(resp).lower():
            # The anti-forgery cookie was rotated or never issued: fetch it and retry once.
            self._send("GET", "/session")
            resp = self._send(method, path, **kwargs)
        if resp.status_code not in tuple(ok):
            raise CognosError(f"{what} failed (HTTP {resp.status_code}): {self._message(resp)}", resp.status_code)
        return resp

    def _get_json(self, path: str, what: str, **kwargs) -> Any:
        resp = self._request("GET", path, what=what, **kwargs)
        try:
            return resp.json()
        except ValueError as exc:
            raise CognosError(f"{what} returned a response that is not JSON.") from exc

    # ------------------------------------------------------------------
    # Content store
    # ------------------------------------------------------------------

    def _content_roots(self) -> list[dict]:
        if self._roots is None:
            body = self._get_json(f"/content?fields={CONTENT_FIELDS}", "Listing the content store")
            self._roots = [o for o in (body.get("content") if isinstance(body, dict) else body) or []
                           if isinstance(o, dict) and o.get("id")]
        return self._roots

    @staticmethod
    def _is_personal_root(obj: dict) -> bool:
        return "my_folders" in str(obj.get("id") or "").lower() or \
            str(obj.get("defaultName") or "").strip().lower() in ("my content", "my folders")

    def _personal_root(self) -> dict | None:
        roots = self._content_roots()
        return next((o for o in roots if self._is_personal_root(o)), None)

    def _children(self, object_id: str) -> list[dict]:
        body = self._get_json(f"/content/{quote(object_id, safe='')}/items?fields={CONTENT_FIELDS}",
                              "Listing a folder")
        items = body.get("content") if isinstance(body, dict) else body
        return [o for o in items or [] if isinstance(o, dict) and o.get("id")]

    def _walk(self):
        """Every object under the roots this connection indexes, as
        ``(object, path)`` with ``path`` its location from the root."""
        wanted = [p.lower() for p in self.content_paths]

        def in_scope(path: str, is_folder: bool) -> bool:
            if not wanted:
                return True
            low = path.lower()
            for prefix in wanted:
                if low == prefix or low.startswith(prefix + "/"):
                    return True
                if is_folder and prefix.startswith(low + "/"):
                    return True     # an ancestor of a wanted folder: descend
            return False

        seen = set()
        stack: list[tuple[dict, str]] = []
        for root in self._content_roots():
            personal = self._is_personal_root(root)
            if personal and not self.include_my_content:
                continue
            stack.append((root, "My content" if personal else ""))
        while stack:
            parent, parent_path = stack.pop()
            if parent["id"] in seen:
                continue
            seen.add(parent["id"])
            try:
                children = self._children(parent["id"])
            except CognosError as exc:
                if exc.status in (403, 404):
                    continue    # not ours to read
                raise
            for child in sorted(children, key=lambda o: str(o.get("defaultName") or "")):
                name = str(child.get("defaultName") or child["id"]).replace("/", "∕")
                path = f"{parent_path}/{name}" if parent_path else name
                kind = child.get("type")
                is_folder = kind in FOLDER_TYPES
                if not in_scope(path, is_folder):
                    continue
                yield child, path
                if is_folder:
                    stack.append((child, path))

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> list[Table]:
        if self._schemas_cache is None:
            self._schemas_cache = self._discover()
        return self._schemas_cache

    def get_tables(self) -> list[Table]:
        return self.get_schemas()

    def unindexed_table_prefixes(self) -> list[str]:
        return list(self._unread_prefixes)

    def _discover(self) -> list[Table]:
        self._unread_prefixes = []
        models, reports, views, dashboards = [], [], [], []
        paths: dict[str, str] = {}
        for obj, path in discovery_items(self._walk(), "folders", label=lambda pair: pair[1]):
            kind = obj.get("type")
            paths[obj["id"]] = path
            if kind in MODEL_TYPES:
                models.append((obj, path))
            elif kind in REPORT_TYPES and self.index_reports:
                reports.append((obj, path))
            elif kind in REPORT_VIEW_TYPES and self.index_reports:
                views.append((obj, path))
            elif kind in DASHBOARD_TYPES and self.index_dashboards:
                dashboards.append((obj, path))

        tables: list[Table] = []
        model_by_id: dict[str, dict[str, Any]] = {}
        pending_packages: list[tuple[dict, str]] = []
        for obj, path in discovery_items(models, "models", label=lambda pair: pair[1]):
            try:
                definition = self._model_definition(obj)
            except IndexingCancelled:
                raise
            except CognosError as exc:
                if exc.status in (403,):
                    continue
                if obj.get("type") == "package" and exc.status in (400, 404, 405, 501):
                    pending_packages.append((obj, path))
                    continue
                logger.warning("Cognos: could not read model %s: %s", path, exc)
                self._unread_prefixes.append(path)
                continue
            model_tables = self._model_tables(obj, path, definition)
            model_by_id[obj["id"]] = {"path": path, "tables": model_tables, "object": obj}
            tables.extend(model_tables)

        # Reports: their own entries, and the source of a package's fields
        # when the server keeps the package's metadata to itself.
        report_specs: dict[str, dict[str, Any]] = {}
        report_tables: dict[str, Table] = {}
        package_use: dict[str, dict[str, dict[str, Any]]] = {}
        search_paths = {str(_field(o, "searchPath")): (o, p) for o, p in models if _field(o, "searchPath")}
        for obj, path in discovery_items(reports, "reports", label=lambda pair: pair[1]):
            spec = self._read_report(obj)
            report_specs[obj["id"]] = spec
            source = self._resolve_model_path(spec.get("model_path"), search_paths, model_by_id, models)
            if source is not None and source[0]["id"] not in model_by_id:
                self._collect_package_items(spec, package_use.setdefault(source[0]["id"], {}))
            table = self._report_table(obj, path, spec, source[1] if source else None)
            report_tables[obj["id"]] = table
            tables.append(table)
        for obj, path in discovery_items(views, "report_views", label=lambda pair: pair[1]):
            base = _field(obj, "base")
            base = base[0] if isinstance(base, list) and base else base
            base_id = base.get("id") if isinstance(base, dict) else None
            tables.append(self._report_view_table(obj, path, report_tables.get(base_id), paths.get(base_id)))

        for obj, path in pending_packages:
            package_tables = self._package_tables_from_reports(obj, path, package_use.get(obj["id"], {}))
            model_by_id[obj["id"]] = {"path": path, "tables": package_tables, "object": obj}
            tables.extend(package_tables)

        for obj, path in discovery_items(dashboards, "dashboards", label=lambda pair: pair[1]):
            tables.append(self._dashboard_table(obj, path, model_by_id))
        self.close()
        return self._unique_table_names(tables)

    @staticmethod
    def _unique_table_names(tables: list[Table]) -> list[Table]:
        """Names are paths, and a path is unique in the content store. The one
        way two entries can share a name is a report saved inside a package
        that has a query subject of the same name: the model table keeps the
        name and the other entry says what it is."""
        taken = {t.name for t in tables if (t.metadata_json or {}).get(NAMESPACE, {}).get("kind") == "table"}
        seen: set = set()
        for table in tables:
            meta = (table.metadata_json or {}).get(NAMESPACE, {})
            kind = meta.get("kind")
            if kind != "table" and table.name in taken or table.name in seen:
                table.name = f"{table.name} ({str(kind).replace('_', ' ')})"
                if table.name in seen:
                    table.name = f"{table.name} [{meta.get('reportId') or meta.get('dashboardId') or meta.get('modelId')}]"
            seen.add(table.name)
        return tables

    # -- models -----------------------------------------------------------

    def _model_definition(self, obj: dict) -> dict:
        """The module definition behind a module, data set, uploaded file or package."""
        object_id = quote(obj["id"], safe="")
        try:
            body = self._get_json(f"/modules/{object_id}/metadata", "Reading model metadata")
        except CognosError as exc:
            if exc.status not in (400, 404, 405) or obj.get("type") == "package":
                raise
            body = self._get_json(f"/modules/{object_id}", "Reading the module")
        if not isinstance(body, dict) or not isinstance(body.get("querySubject"), list):
            raise CognosError("The model definition has no query subjects.", 404)
        return body

    def _model_ref(self, obj: dict) -> str:
        """What a report specification's modelPath says to address this model."""
        if obj.get("type") == "package":
            path = str(_field(obj, "searchPath") or "")
            if path:
                return path if "/model[" in path else path + "/model[@name='model']"
        return f'storeID("{obj["id"]}")'

    def _common_meta(self, obj: dict, path: str) -> dict[str, Any]:
        meta = {
            "path": path,
            "description": _field(obj, "defaultDescription"),
            "owner": _owner_name(obj),
            "modified": obj.get("modificationTime"),
        }
        if _field(obj, "hidden") in (True, "true"):
            meta["hidden"] = True
        return {k: v for k, v in meta.items() if v not in (None, "")}

    def _model_tables(self, obj: dict, path: str, definition: dict) -> list[Table]:
        namespace = definition.get("namespace")
        model_ref = self._model_ref(obj)
        base_meta = {**self._common_meta(obj, path), "model": path, "modelId": obj["id"],
                     "modelType": obj.get("type"), "modelRef": model_ref}
        if not base_meta.get("description") and definition.get("description"):
            base_meta["description"] = definition["description"]

        subjects = [s for s in definition.get("querySubject") or [] if isinstance(s, dict) and s.get("identifier")]
        labels = {s["identifier"]: str(s.get("label") or s["identifier"]) for s in subjects}
        columns_by_subject: dict[str, dict[str, TableColumn]] = {}
        tables: dict[str, Table] = {}
        for subject in subjects:
            sid = subject["identifier"]
            columns: list[TableColumn] = []
            fields: dict[str, dict[str, Any]] = {}
            by_id: dict[str, TableColumn] = {}
            for wrapper in subject.get("item") or []:
                for item in self._flatten_items(wrapper):
                    ident = item.get("identifier")
                    if not ident:
                        continue
                    ref = _ref(*( [namespace] if namespace else [] ), sid, ident)
                    column = self._item_column(item, ref, {c.name for c in columns})
                    columns.append(column)
                    by_id[ident] = column
                    fields[column.name] = {"ref": ref, "role": column.metadata["role"],
                                           "aggregate": column.metadata.get("summarize_by")}
            columns_by_subject[sid] = by_id
            meta = {**base_meta, "kind": "table", "subject": sid, "fields": fields}
            if subject.get("description"):
                meta["subjectDescription"] = subject["description"]
            tables[sid] = Table(
                name=f"{path}/{labels[sid].replace('/', '∕')}",
                description=subject.get("description") or base_meta.get("description"),
                columns=columns, pks=[], fks=[], is_active=True,
                metadata_json={NAMESPACE: meta},
            )

        # Relationships: a foreign key on the "many" side, and a readable line on both.
        for rel in definition.get("relationship") or []:
            try:
                left, right = rel["left"], rel["right"]
                lsub, rsub = left["ref"], right["ref"]
                if lsub not in tables or rsub not in tables:
                    continue
                many_left = str(left.get("maxcard")) == "many" or str(right.get("maxcard")) != "many"
                pairs = []
                for link in rel.get("link") or []:
                    lcol = columns_by_subject[lsub].get(link.get("leftRef"))
                    rcol = columns_by_subject[rsub].get(link.get("rightRef"))
                    if lcol is None or rcol is None:
                        continue
                    pairs.append(f"{labels[lsub]}.{lcol.name} = {labels[rsub]}.{rcol.name}")
                    if many_left:
                        tables[lsub].fks.append(ForeignKey(column=lcol, references_name=tables[rsub].name,
                                                           references_column=rcol))
                    else:
                        tables[rsub].fks.append(ForeignKey(column=rcol, references_name=tables[lsub].name,
                                                           references_column=lcol))
                if pairs:
                    card = f"{left.get('maxcard', '?')}-to-{right.get('maxcard', '?')}"
                    line = f"{' and '.join(pairs)} ({card})"
                    for sid in (lsub, rsub):
                        meta = tables[sid].metadata_json[NAMESPACE]
                        meta["relationships"] = "; ".join(filter(None, [meta.get("relationships"), line]))
            except (KeyError, TypeError):
                continue

        out = list(tables.values())
        extra = self._calculations_table(path, definition, base_meta, namespace)
        if extra is not None:
            out.append(extra)
        return out

    @staticmethod
    def _flatten_items(wrapper) -> list[dict]:
        """Query items of a subject, descending item folders."""
        if not isinstance(wrapper, dict):
            return []
        if isinstance(wrapper.get("queryItem"), dict):
            return [wrapper["queryItem"]]
        out: list[dict] = []
        folder = wrapper.get("folder") or wrapper.get("itemFolder")
        if isinstance(folder, dict):
            for child in folder.get("item") or []:
                out.extend(CognosClient._flatten_items(child))
        if not out and wrapper.get("identifier") and (wrapper.get("usage") or wrapper.get("expression")):
            out.append(wrapper)
        return out

    @staticmethod
    def _item_column(item: dict, ref: str, taken: set, role: str | None = None) -> TableColumn:
        ident = item["identifier"]
        label = str(item.get("label") or ident)
        if label in taken:
            label = f"{label} [{ident}]"
        role = role or _role(item.get("usage"))
        metadata: dict[str, Any] = {"role": role, "unique_name": ref}
        aggregate = item.get("regularAggregate")
        if role == "measure" and aggregate and aggregate not in ("none", "automatic"):
            metadata["summarize_by"] = aggregate
        if item.get("hidden") in (True, "true"):
            metadata["hidden"] = True
        if item.get("screenTip"):
            metadata["contents"] = str(item["screenTip"])
        notes = []
        if item.get("description"):
            notes.append(str(item["description"]))
        expression = str(item.get("expression") or "").strip()
        # A plain column mapping says nothing; a formula is worth reading.
        if expression and (role == "filter" or re.search(r"[\[(+\-*/]", expression)):
            notes.append(f"Expression: {expression}")
        return TableColumn(
            name=label,
            dtype="boolean" if role == "filter" else _dtype(item.get("datatype"), item.get("highlevelDatatype")),
            description=" ".join(notes) or None,
            metadata=metadata,
        )

    def _calculations_table(self, path: str, definition: dict, base_meta: dict,
                            namespace: str | None) -> Table | None:
        columns: list[TableColumn] = []
        fields: dict[str, dict[str, Any]] = {}
        for calc in definition.get("calculation") or []:
            if not isinstance(calc, dict) or not calc.get("identifier"):
                continue
            ref = _ref(*([namespace] if namespace else []), calc["identifier"])
            column = self._item_column(calc, ref, {c.name for c in columns})
            if calc.get("expression"):
                extra = f"Expression: {calc['expression']}"
                if extra not in (column.description or ""):
                    column.description = " ".join(filter(None, [column.description, extra]))
            columns.append(column)
            fields[column.name] = {"ref": ref, "role": column.metadata["role"],
                                   "aggregate": column.metadata.get("summarize_by")}
        for flt in definition.get("filter") or []:
            if not isinstance(flt, dict) or not flt.get("identifier"):
                continue
            ref = _ref(*([namespace] if namespace else []), flt["identifier"])
            column = self._item_column(flt, ref, {c.name for c in columns}, role="filter")
            columns.append(column)
            fields[column.name] = {"ref": ref, "role": "filter", "aggregate": None}
        if not columns:
            return None
        meta = {**base_meta, "kind": "calculations", "fields": fields}
        return Table(
            name=f"{path}/{CALCULATIONS_TABLE}",
            description="Stand-alone calculations and filters defined on the model.",
            columns=columns, pks=[], fks=[], is_active=True, metadata_json={NAMESPACE: meta},
        )

    # -- reports ----------------------------------------------------------

    def _read_report(self, obj: dict) -> dict[str, Any]:
        """A report's parsed specification plus its prompts. Never raises for
        one unreadable report: it is indexed with what could be read."""
        spec: dict[str, Any] = {"model_path": None, "queries": {}, "primary": None, "parameters": [],
                                "containers": [], "prompts": []}
        object_id = quote(obj["id"], safe="")
        try:
            body = self._get_json(f"/content/{object_id}?fields=specification", "Reading a report")
            text = _field(body, "specification")
            if text:
                spec.update(parse_report_specification(str(text)))
        except IndexingCancelled:
            raise
        except Exception as exc:
            logger.info("Cognos: report %s specification not read: %s", obj.get("defaultName"), exc)
        try:
            body = self._get_json(f"/reports/{object_id}/parameters", "Reading report prompts")
            entries = body.get("parameters") if isinstance(body, dict) else body
            spec["prompts"] = [self._prompt(p) for p in entries or [] if isinstance(p, dict) and p.get("name")]
        except IndexingCancelled:
            raise
        except Exception as exc:
            logger.info("Cognos: report %s prompts not read: %s", obj.get("defaultName"), exc)
        known = {p["name"] for p in spec["prompts"]}
        for name in spec.get("parameters") or []:
            if name not in known:
                spec["prompts"].append({"name": name, "required": True, "multi": False})
        return spec

    @staticmethod
    def _prompt(entry: dict) -> dict[str, Any]:
        capabilities = [str(c).lower() for c in _as_list(entry.get("capabilities"))]
        required = entry.get("required")
        if required is None:
            required = "optional" not in capabilities
        multi = entry.get("multiValued")
        if multi is None:
            multi = "multivalued" in capabilities
        out = {"name": str(entry["name"]), "required": bool(required), "multi": bool(multi)}
        dtype = entry.get("dataType") or entry.get("datatype")
        if dtype:
            out["type"] = re.sub(r"^xsd", "", str(dtype)).lower()
        if "boundrange" in capabilities or "unboundedstartrange" in capabilities:
            out["range"] = True
        if entry.get("modelFilterItem"):
            out["filters"] = str(entry["modelFilterItem"])
        return out

    @staticmethod
    def _prompts_text(prompts: list[dict[str, Any]]) -> str | None:
        parts = []
        for prompt in prompts or []:
            notes = ["required" if prompt.get("required") else "optional"]
            if prompt.get("multi"):
                notes.append("multiple values")
            if prompt.get("range"):
                notes.append("range")
            if prompt.get("type"):
                notes.append(prompt["type"])
            if prompt.get("filters"):
                notes.append(f"filters {prompt['filters']}")
            parts.append(f"{prompt['name']} ({', '.join(notes)})")
        return "; ".join(parts) or None

    @staticmethod
    def _resolve_model_path(model_path, search_paths, model_by_id, models):
        """The (object, path) of the model a report's modelPath names."""
        if not model_path:
            return None
        text = str(model_path)
        match = re.search(r'storeID\(\s*"([^"]+)"\s*\)|@storeID\s*=\s*"([^"]+)"', text)
        if match:
            wanted = match.group(1) or match.group(2)
            return next(((o, p) for o, p in models if o["id"] == wanted), None)
        trimmed = re.sub(r"/model\[[^\]]*\]\s*$", "", text.strip())
        if trimmed in search_paths:
            return search_paths[trimmed]
        names = re.findall(r"(\w+)\[@name='((?:[^']|'')*)'\]", trimmed)
        if not names:
            return None
        kind, name = names[-1]
        folders = [n.replace("''", "'") for _, n in names[:-1]]
        candidates = [(o, p) for o, p in models
                      if o.get("type") == kind and str(o.get("defaultName")) == name.replace("''", "'")]
        for candidate in candidates:
            parents = candidate[1].split("/")[:-1]
            if parents[-len(folders):] == folders[-len(parents):] if folders and parents else not folders:
                return candidate
        return candidates[0] if len(candidates) == 1 else None

    @staticmethod
    def _collect_package_items(spec: dict[str, Any], sink: dict[str, dict[str, Any]]) -> None:
        """Remember each ``[namespace].[subject].[item]`` a report uses."""
        for query in (spec.get("queries") or {}).values():
            for item in query.get("items") or []:
                expression = item.get("expression") or ""
                whole = _REF.fullmatch(expression.strip()) is not None
                for ref in _REF.findall(_strip_strings(expression)):
                    if len(_ref_parts(ref)) < 3:
                        continue
                    entry = sink.setdefault(ref, {"measure": False, "aggregate": None})
                    aggregate = item.get("aggregate")
                    if whole and aggregate and aggregate not in ("none", "automatic"):
                        entry["measure"] = True
                        entry["aggregate"] = entry["aggregate"] or aggregate
                    elif re.search(r"\b(total|average|count|minimum|maximum)\s*\(\s*" + re.escape(ref), expression):
                        entry["measure"] = True
            for text in query.get("filters") or []:
                for ref in _REF.findall(_strip_strings(text)):
                    if len(_ref_parts(ref)) >= 3:
                        sink.setdefault(ref, {"measure": False, "aggregate": None})

    def _package_tables_from_reports(self, obj: dict, path: str, used: dict[str, dict[str, Any]]) -> list[Table]:
        base_meta = {**self._common_meta(obj, path), "model": path, "modelId": obj["id"],
                     "modelType": "package", "modelRef": self._model_ref(obj), "recovered": True}
        by_subject: dict[tuple[str, ...], list[tuple[str, dict[str, Any]]]] = {}
        for ref, info in sorted(used.items()):
            parts = _ref_parts(ref)
            by_subject.setdefault(parts[:-1], []).append((ref, info))
        tables = []
        for subject_parts, refs in by_subject.items():
            columns, fields = [], {}
            for ref, info in refs:
                name = _ref_parts(ref)[-1]
                role = "measure" if info["measure"] else "dimension"
                metadata = {"role": role, "unique_name": ref}
                if info.get("aggregate"):
                    metadata["summarize_by"] = info["aggregate"]
                columns.append(TableColumn(name=name, dtype=None, metadata=metadata))
                fields[name] = {"ref": ref, "role": role, "aggregate": info.get("aggregate")}
            subject = subject_parts[-1]
            meta = {**base_meta, "kind": "table", "subject": subject, "fields": fields,
                    "note": "Rebuilt from the query items this package's reports use; "
                            "the package may hold more. Other items can be referenced as "
                            + _ref(*subject_parts, "<item>") + "."}
            tables.append(Table(
                name=f"{path}/{subject.replace('/', '∕')}",
                description=base_meta.get("description"),
                columns=columns, pks=[], fks=[], is_active=True, metadata_json={NAMESPACE: meta},
            ))
        if not tables:
            # A package nothing reports on yet: keep it visible as a query target.
            meta = {**base_meta, "kind": "table", "subject": None, "fields": {},
                    "note": "The server does not expose this package's metadata and no indexed report "
                            "uses it. Reference its items as [namespace].[query subject].[item]."}
            tables.append(Table(name=path, description=base_meta.get("description"), columns=[], pks=[], fks=[],
                                is_active=True, metadata_json={NAMESPACE: meta}))
        return tables

    def _report_table(self, obj: dict, path: str, spec: dict[str, Any], source_path: str | None) -> Table:
        queries = spec.get("queries") or {}
        primary = queries.get(spec.get("primary")) or {"items": [], "filters": []}
        columns: list[TableColumn] = []
        seen = set()
        for item in primary.get("items") or []:
            if item["name"] in seen:
                continue
            seen.add(item["name"])
            aggregate = item.get("aggregate")
            measure = bool(aggregate and aggregate not in ("none", "automatic")) or \
                re.match(r"\s*(total|average|count|minimum|maximum)\s*\(", item.get("expression") or "") is not None
            metadata: dict[str, Any] = {"role": "measure" if measure else "dimension"}
            if measure and aggregate and aggregate not in ("none", "automatic"):
                metadata["summarize_by"] = aggregate
            columns.append(TableColumn(
                name=item["name"], dtype=None,
                description=f"Expression: {item['expression']}" if item.get("expression") else None,
                metadata=metadata,
            ))
        meta = {**self._common_meta(obj, path), "kind": "report", "reportId": obj["id"],
                "reportType": obj.get("type")}
        if source_path:
            meta["sourceModel"] = source_path
        prompts = spec.get("prompts") or []
        if prompts:
            meta["prompts"] = prompts
            meta["parameters"] = self._prompts_text(prompts)
        if primary.get("filters"):
            meta["filters"] = "; ".join(primary["filters"])
        others = {name: [i["name"] for i in q.get("items") or []]
                  for name, q in queries.items() if name != spec.get("primary")}
        if others:
            meta["otherQueries"] = "; ".join(f"{name}: {', '.join(items)}" for name, items in others.items())
        if spec.get("containers"):
            meta["layout"] = ", ".join(sorted({c["type"] for c in spec["containers"]}))
        if not queries:
            meta["note"] = "The report's specification could not be read; it can still be run."
        return Table(
            name=path, description=meta.get("description"),
            columns=columns, pks=[], fks=[], is_active=True, metadata_json={NAMESPACE: meta},
        )

    def _report_view_table(self, obj: dict, path: str, base: Table | None, base_path: str | None) -> Table:
        meta = {**self._common_meta(obj, path), "kind": "report_view", "reportId": obj["id"],
                "reportType": obj.get("type")}
        columns: list[TableColumn] = []
        if base is not None:
            base_meta = (base.metadata_json or {}).get(NAMESPACE) or {}
            columns = [c.model_copy(deep=True) for c in base.columns or []]
            for key in ("sourceModel", "prompts", "parameters", "filters"):
                if base_meta.get(key):
                    meta[key] = base_meta[key]
            meta["baseReport"] = base.name
            if meta.get("parameters"):
                meta["parameters"] += " — the view saves its own prompt values; pass only the ones to override"
        elif base_path:
            meta["baseReport"] = base_path
        return Table(
            name=path, description=meta.get("description"),
            columns=columns, pks=[], fks=[], is_active=True, metadata_json={NAMESPACE: meta},
        )

    # -- dashboards -------------------------------------------------------

    def _dashboard_table(self, obj: dict, path: str, model_by_id: dict[str, dict[str, Any]]) -> Table:
        meta = {**self._common_meta(obj, path), "kind": "dashboard", "dashboardId": obj["id"],
                "dashboardType": obj.get("type")}
        columns: list[TableColumn] = []
        try:
            body = self._get_json(f"/content/{quote(obj['id'], safe='')}?fields=specification",
                                  "Reading a dashboard")
            text = _field(body, "specification")
            parsed = parse_dashboard_specification(text) if text else {"sources": {}, "widgets": []}
        except IndexingCancelled:
            raise
        except Exception as exc:
            logger.info("Cognos: dashboard %s specification not read: %s", obj.get("defaultName"), exc)
            parsed = {"sources": {}, "widgets": []}
            meta["note"] = "The dashboard's specification could not be read."

        source_paths = {}
        for key, source in parsed["sources"].items():
            known = model_by_id.get(source["id"])
            source_paths[key] = known["path"] if known else (source.get("name") or source["id"])
        if source_paths:
            meta["sourceModel"] = ", ".join(dict.fromkeys(source_paths.values()))

        # itemId ("Orders.Revenue") → the indexed column, where the model is indexed.
        refs: dict[str, TableColumn] = {}
        for known in model_by_id.values():
            for table in known["tables"]:
                for column in table.columns or []:
                    parts = _ref_parts((column.metadata or {}).get("unique_name") or "")
                    if parts:
                        refs.setdefault(".".join(parts[-2:]), column)
                        refs.setdefault(".".join(parts), column)

        used: dict[str, dict[str, Any]] = {}
        widget_lines = []
        for widget in parsed["widgets"]:
            title = widget.get("title") or "Untitled"
            labels = []
            for field in widget["fields"]:
                label = str(field.get("label") or field.get("id"))
                labels.append(label)
                entry = used.setdefault(label, {"id": field.get("id"), "aggregate": field.get("aggregate"),
                                                "widgets": []})
                entry["widgets"].append(f"{title} ({widget['type']})" if widget.get("type") else title)
            widget_lines.append(f"{title} [{widget.get('type') or 'visualisation'}]: {', '.join(labels)}")
        if widget_lines:
            meta["widgets"] = "; ".join(widget_lines)
        for label, entry in used.items():
            source_column = refs.get(str(entry.get("id") or ""))
            metadata: dict[str, Any] = {
                "role": (source_column.metadata or {}).get("role") if source_column is not None
                else ("measure" if entry.get("aggregate") else "dimension")}
            if source_column is not None and (source_column.metadata or {}).get("unique_name"):
                metadata["unique_name"] = source_column.metadata["unique_name"]
            if entry.get("aggregate"):
                metadata["summarize_by"] = str(entry["aggregate"])
            columns.append(TableColumn(
                name=label, dtype=source_column.dtype if source_column is not None else None,
                description="Shown in: " + ", ".join(dict.fromkeys(entry["widgets"])),
                metadata=metadata,
            ))
        return Table(
            name=path, description=meta.get("description"),
            columns=columns, pks=[], fks=[], is_active=True, metadata_json={NAMESPACE: meta},
        )

    # ------------------------------------------------------------------
    # Catalog handed over by the platform
    # ------------------------------------------------------------------

    def attach_table_metadata(self, tables: list[dict]) -> None:
        """The agent's enabled tables (name + stored metadata). With it, a
        query resolves names without a metadata round trip, and only enabled
        tables are query targets."""
        self._attached = self._catalog_map(tables)
        self._model_views = {}

    def attach_blocked_table_metadata(self, tables: list[dict]) -> None:
        """Indexed tables that are NOT enabled for the agent: a model query
        may not reach their fields, and their reports may not be run."""
        self._blocked = self._catalog_map(tables)
        self._model_views = {}

    @staticmethod
    def _catalog_map(tables) -> dict[str, dict]:
        mapping: dict[str, dict] = {}
        for entry in tables or []:
            try:
                name = str(entry.get("name") or "").strip()
                meta = (entry.get("metadata_json") or {}).get(NAMESPACE)
                if name and isinstance(meta, dict):
                    mapping[name] = meta
            except AttributeError:
                continue
        return mapping

    def _catalog(self) -> dict[str, dict]:
        """name -> cognos metadata for every table that may be queried."""
        if self._attached is not None:
            return self._attached
        return {t.name: (t.metadata_json or {}).get(NAMESPACE) or {} for t in self.get_schemas()}

    def get_schema(self, table_name: str) -> Table:
        for table in self.get_schemas():
            if table.name == table_name:
                return table
        raise CognosError(f"No Cognos table named '{table_name}'.")

    # ------------------------------------------------------------------
    # Target resolution
    # ------------------------------------------------------------------

    def _find_entry(self, target: str, kinds: tuple[str, ...]) -> tuple[str, dict] | None:
        """A catalog entry by exact name, by its path without the prefix, by
        id, or by a unique trailing name."""
        catalog = self._catalog()
        wanted = str(target or "").strip()
        if not wanted:
            return None
        entries = [(n, m) for n, m in catalog.items() if m.get("kind") in kinds]
        for name, meta in entries:
            if wanted in (name, meta.get("path"), meta.get("reportId"), meta.get("dashboardId")):
                return name, meta
        low = wanted.lower()
        loose = [(n, m) for n, m in entries
                 if n.lower() == low or str(m.get("path") or "").lower() == low
                 or str(m.get("path") or n).lower().endswith("/" + low)]
        if len(loose) == 1:
            return loose[0]
        if len(loose) > 1:
            raise ValueError(f"'{target}' matches several entries: {', '.join(sorted(n for n, _ in loose)[:6])}. "
                             "Use the full name.")
        return None

    def _model_view(self, target: str) -> _ModelView:
        """The model a name refers to: a model path, one of its tables, or its id."""
        catalog = self._catalog()
        wanted = str(target or "").strip()
        if not wanted:
            raise ValueError("A model query needs `model`: the model path shown in the schema "
                             "(a table name works too).")
        model_entries = {n: m for n, m in catalog.items() if m.get("kind") in ("table", "calculations")}
        model_path = None
        if wanted in model_entries:
            model_path = model_entries[wanted]["model"]
        else:
            low = wanted.lower()
            paths = {m["model"] for m in model_entries.values() if m.get("model")}
            ids = {m.get("modelId"): m["model"] for m in model_entries.values() if m.get("model")}
            if wanted in ids:
                model_path = ids[wanted]
            else:
                exact = [p for p in paths if p.lower() == low]
                tail = [p for p in paths if p.lower().endswith("/" + low)]
                by_table = [m["model"] for n, m in model_entries.items()
                            if n.lower() == low or n.lower().endswith("/" + low)]
                matches = exact or tail or list(dict.fromkeys(by_table))
                if len(matches) > 1:
                    raise ValueError(f"'{target}' matches several models: {', '.join(sorted(matches)[:6])}. "
                                     "Use the full model path.")
                model_path = matches[0] if matches else None
        if model_path is None:
            blocked = [n for n, m in self._blocked.items()
                       if m.get("kind") in ("table", "calculations")
                       and (n == wanted or m.get("model") == wanted)]
            if blocked:
                raise PermissionError(f"'{target}' is not enabled for this agent. Ask an agent manager to "
                                      "enable its tables.")
            known = sorted({m["model"] for m in model_entries.values() if m.get("model")})[:8]
            raise ValueError(f"No Cognos model matches '{target}'. Models available: {', '.join(known) or 'none'}.")
        if model_path in self._model_views:
            return self._model_views[model_path]

        members = [(n, m) for n, m in model_entries.items() if m.get("model") == model_path]
        first = members[0][1]
        view = _ModelView(first.get("modelId"), first.get("modelRef") or f'storeID("{first.get("modelId")}")',
                          model_path, complete=not any(m.get("recovered") for _, m in members))
        for name, meta in members:
            subject_label = None if meta.get("kind") == "calculations" else name[len(model_path) + 1:]
            for label, info in (meta.get("fields") or {}).items():
                view.add(info["ref"], label, subject_label, info.get("role") or "dimension",
                         info.get("aggregate"), table=name)
        for name, meta in self._blocked.items():
            if meta.get("model") == model_path and meta.get("kind") == "table":
                for key in (meta.get("subject"), name[len(model_path) + 1:]):
                    if key:
                        view.blocked_subjects[str(key).lower()] = name
        self._model_views[model_path] = view
        return view

    # ------------------------------------------------------------------
    # Query execution
    # ------------------------------------------------------------------

    def execute_query(
        self,
        query: Any = None,
        table_name: str | None = None,
        *,
        model: str | None = None,
        dimensions: list[Any] | None = None,
        measures: list[Any] | None = None,
        filters: dict[str, Any] | None = None,
        where: Any = None,
        having: Any = None,
        sort: Any = None,
        max_rows: int | None = None,
        summarize: bool = True,
        report: str | None = None,
        parameters: dict[str, Any] | None = None,
        fields: list[str] | None = None,
        **_ignored: Any,
    ) -> pd.DataFrame:
        """Run a model query or a saved report; returns a DataFrame.

        Model query::

            execute_query(model="Samples/Models/Sales Analytics",
                          dimensions=["Products.Product line"],
                          measures=["Orders.Revenue"],
                          filters={"Customers.Country": ["Canada", "Japan"]},
                          sort=["-Revenue"], max_rows=100)

        Saved report::

            execute_query(report="Samples/Reports/Orders by Country",
                          parameters={"pCountry": ["Canada"]})

        ``query`` may carry the same keys as a dict (or JSON text), or a
        comma-separated field list with ``table_name`` naming the model.
        """
        spec = self._normalise_call(query, table_name, {
            "model": model, "dimensions": dimensions, "measures": measures, "filters": filters,
            "where": where, "having": having, "sort": sort, "max_rows": max_rows,
            "summarize": summarize, "report": report, "parameters": parameters, "fields": fields,
        })
        limit = self._row_limit(spec.get("max_rows"))
        if spec.get("report"):
            return self._run_saved_report(spec["report"], spec.get("parameters") or {}, limit)
        return self._run_model_query(spec, limit)

    def _row_limit(self, max_rows) -> int:
        if max_rows in (None, ""):
            return self.DEFAULT_MAX_ROWS
        try:
            limit = int(max_rows)
        except (TypeError, ValueError) as exc:
            raise ValueError("max_rows must be a whole number.") from exc
        if limit <= 0:
            raise ValueError("max_rows must be positive.")
        return min(limit, self.HARD_MAX_ROWS)

    def _normalise_call(self, query, table_name, named: dict[str, Any]) -> dict[str, Any]:
        spec = {k: v for k, v in named.items() if v is not None}
        if isinstance(query, str) and query.strip().startswith("{"):
            try:
                query = json.loads(query)
            except ValueError as exc:
                raise ValueError(f"The query is not valid JSON: {exc}") from exc
        if isinstance(query, dict):
            allowed = set(named) | {"table_name"}
            unknown = sorted(set(query) - allowed)
            if unknown:
                raise ValueError(f"Unknown query keys: {', '.join(unknown)}. Allowed: {', '.join(sorted(allowed))}.")
            spec = {**{k: v for k, v in query.items() if v is not None and k != "table_name"}, **{
                k: v for k, v in spec.items() if k != "summarize" or "summarize" not in query}}
            table_name = table_name or query.get("table_name")
            query = None
        if spec.get("report"):
            return spec
        target = spec.get("model") or table_name
        text = str(query).strip() if isinstance(query, str) else ""
        if text and not target:
            # A single positional name: a report, a dashboard or a model.
            target, text = text, ""
        shaped = bool(spec.get("dimensions") or spec.get("measures") or spec.get("fields") or text)
        is_report = bool(target) and self._find_entry(str(target), ("report", "report_view")) is not None \
            and self._find_entry(str(target), ("table", "calculations")) is None
        if is_report and not shaped:
            spec["report"] = target
            return spec
        if is_report:
            raise ValueError(f"'{target}' is a saved report: run it with report=... and parameters=..., "
                             "or query its source model with model=...")
        if target and self._is_dashboard(str(target)):
            entry = self._find_entry(str(target), ("dashboard",))
            source = (entry[1].get("sourceModel") if entry else None) or "its source model"
            raise ValueError(f"'{target}' is a dashboard: it documents which fields are shown, it is not a "
                             f"query target. Query {source} with a model query instead.")
        spec["model"] = target
        if text or spec.get("fields"):
            names = _split_names(text) + [str(f) for f in _as_list(spec.get("fields"))]
            view = self._model_view(str(target or ""))
            for name in names:
                info = view.resolve(name)
                bucket = "measures" if info.get("role") == "measure" else "dimensions"
                spec.setdefault(bucket, [])
                spec[bucket] = list(spec[bucket]) + [name]
        return spec

    def _is_dashboard(self, target: str) -> bool:
        try:
            return self._find_entry(target, ("dashboard",)) is not None and \
                self._find_entry(target, ("table", "calculations")) is None
        except ValueError:
            return False

    # -- model queries ------------------------------------------------------

    def _run_model_query(self, spec: dict[str, Any], limit: int) -> pd.DataFrame:
        if not self.adhoc_queries:
            raise CognosError("Model queries are turned off for this connection; only saved reports can be run. "
                              "An administrator can enable them in the connection settings.")
        view = self._model_view(str(spec.get("model") or ""))
        # With a sort, the limit must cut the SORTED result. Where the server
        # applies its row limit is its own business, so ask for a wide window
        # and cut here, after ordering the rows ourselves.
        sorted_query = bool(_as_list(spec.get("sort")))
        fetch = max(limit, self.SORT_WINDOW_ROWS) if sorted_query else limit
        specification, names, order = self.build_specification(view, spec, fetch)
        frame = self._run_specification(specification, fetch)
        if len(frame.columns) == len(names):
            frame.columns = names
        if order and not frame.empty:
            window_full = len(frame) >= fetch > limit
            frame = frame.sort_values(
                by=[name for name, _ in order], ascending=[direction == "ascending" for _, direction in order],
                kind="stable", na_position="last",
            ).reset_index(drop=True)
            if window_full:
                frame.attrs["cognos_note"] = (
                    f"The sorted result was cut at {fetch} rows on the server; rows beyond that were not ranked.")
        return frame.head(limit) if len(frame) > limit else frame

    def build_specification(self, view: _ModelView, spec: dict[str, Any],
                            limit: int) -> tuple[str, list[str], list[tuple[str, str]]]:
        """Render a model query as a report specification with one list.

        Returns ``(xml, output column names, [(column, direction)])``."""
        items: list[dict[str, Any]] = []
        used_names: set = set()

        def add(entry, measure: bool) -> None:
            if isinstance(entry, dict):
                unknown = sorted(set(entry) - {"field", "expr", "alias", "aggregate", "name"})
                if unknown:
                    raise ValueError(f"Unknown keys in a query field: {', '.join(unknown)}.")
                alias = entry.get("alias") or entry.get("name")
                aggregate = entry.get("aggregate")
                if entry.get("expr"):
                    expression = view.translate(str(entry["expr"]))
                    alias = alias or f"{'Measure' if measure else 'Dimension'} {len(items) + 1}"
                    has_agg = re.search(r"\b(" + "|".join(_AGGREGATES) + r")\s*\(", _strip_strings(expression), re.I)
                    aggregate = aggregate or ("calculated" if has_agg else ("total" if measure else "none"))
                elif entry.get("field"):
                    info = view.resolve(str(entry["field"]))
                    expression = info["ref"]
                    alias = alias or info["label"]
                    aggregate = aggregate or self._default_aggregate(info, measure)
                else:
                    raise ValueError("A query field needs 'field' or 'expr'.")
            else:
                info = view.resolve(str(entry))
                if info.get("role") == "filter":
                    raise ValueError(f"'{entry}' is a model filter: use it in `where`, not as a column.")
                expression, alias = info["ref"], info["label"]
                aggregate = self._default_aggregate(info, measure)
            aggregate = str(aggregate).lower()
            if aggregate not in _AGGREGATES + ("none", "calculated", "automatic", "countdistinct"):
                raise ValueError(f"Unknown aggregate '{aggregate}'. Use one of: {', '.join(_AGGREGATES)}, none.")
            if aggregate == "countdistinct":
                expression, aggregate = f"count(distinct {expression})", "calculated"
            alias = str(alias).strip()
            if not alias or alias in used_names:
                raise ValueError(f"Output column names must be unique and non-empty (got '{alias}'). "
                                 "Give each field its own alias.")
            used_names.add(alias)
            items.append({"name": alias, "expression": expression, "aggregate": aggregate})

        for entry in _as_list(spec.get("dimensions")):
            add(entry, measure=False)
        for entry in _as_list(spec.get("measures")):
            add(entry, measure=True)
        if not items:
            raise ValueError("A model query needs at least one dimension or measure.")

        detail: list[str] = []
        for name, condition in (spec.get("filters") or {}).items():
            info = view.resolve(str(name))
            if info.get("role") == "filter":
                if condition in (True, None):
                    detail.append(info["ref"])
                elif condition is False:
                    detail.append(f"not ({info['ref']})")
                else:
                    raise ValueError(f"'{name}' is a model filter: pass True to apply it.")
                continue
            detail.append(self._condition(info["ref"], condition, str(name)))
        for text in _as_list(spec.get("where")):
            if str(text).strip():
                detail.append(view.translate(str(text)))
        summary = [self._summary_expression(str(t), used_names) for t in _as_list(spec.get("having")) if str(t).strip()]

        sort_items: list[tuple[str, str]] = []
        for entry in _as_list(spec.get("sort")):
            if isinstance(entry, dict):
                name = str(entry.get("field") or entry.get("name") or entry.get("alias") or "")
                descending = bool(entry.get("desc") or str(entry.get("order") or "").lower().startswith("desc"))
            else:
                name = str(entry).strip()
                descending = name.startswith("-")
                name = name.lstrip("+-").strip()
                match = re.fullmatch(r"(.*?)\s+(asc|desc)(?:ending)?", name, re.I)
                if match:
                    name, descending = match.group(1), match.group(2).lower() == "desc"
            target = name if name in used_names else None
            if target is None:
                info = view.lookup(name)
                target = next((i["name"] for i in items if info and i["expression"] == info["ref"]), None)
            if target is None:
                raise ValueError(f"Cannot sort by '{name}': it is not one of the query's columns "
                                 f"({', '.join(sorted(used_names))}).")
            sort_items.append((target, "descending" if descending else "ascending"))

        ns = f"http://developer.cognos.com/schemas/report/{self.report_spec_version}/"
        e = _xml_escape
        attr = lambda value: _xml_escape(str(value), {'"': "&quot;"})  # noqa: E731
        parts = [
            f'<report xmlns="{ns}" expressionLocale="en-us">',
            f"<modelPath>{e(view.model_ref)}</modelPath>",
            '<queries><query name="Query1"><source><model/></source>',
            f'<selection autoSummary="{"true" if _flag(spec.get("summarize"), True) else "false"}">',
        ]
        for item in items:
            parts.append(f'<dataItem name="{attr(item["name"])}" aggregate="{item["aggregate"]}">'
                         f'<expression>{e(item["expression"])}</expression></dataItem>')
        parts.append("</selection>")
        if detail:
            parts.append("<detailFilters>" + "".join(
                f"<detailFilter><filterExpression>{e(text)}</filterExpression></detailFilter>" for text in detail)
                + "</detailFilters>")
        if summary:
            parts.append("<summaryFilters>" + "".join(
                f"<summaryFilter><filterExpression>{e(text)}</filterExpression></summaryFilter>" for text in summary)
                + "</summaryFilters>")
        parts.append(f'<queryHints><maxRowsRetrieved value="{int(limit)}"/></queryHints>')
        parts.append("</query></queries>")
        parts.append('<layouts><layout><reportPages><page name="Page1"><pageBody><contents>'
                     '<list refQuery="Query1" name="List1" horizontalPagination="true">')
        if sort_items:
            parts.append("<sortList>" + "".join(
                f'<sortItem refDataItem="{attr(name)}" sortOrder="{order}"/>' for name, order in sort_items)
                + "</sortList>")
        parts.append("<listColumns>" + "".join(
            f'<listColumn><listColumnTitle><contents><textItem><dataSource><dataItemLabel refDataItem="{attr(i["name"])}"/>'
            f'</dataSource></textItem></contents></listColumnTitle><listColumnBody><contents><textItem><dataSource>'
            f'<dataItemValue refDataItem="{attr(i["name"])}"/></dataSource></textItem></contents></listColumnBody></listColumn>'
            for i in items) + "</listColumns>")
        parts.append("</list></contents></pageBody></page></reportPages></layout></layouts></report>")
        return "".join(parts), [i["name"] for i in items], sort_items

    @staticmethod
    def _default_aggregate(info: dict[str, Any], measure: bool) -> str:
        if not measure:
            return "none"
        aggregate = str(info.get("aggregate") or "").lower()
        return aggregate if aggregate in _AGGREGATES + ("calculated",) else "total"

    @staticmethod
    def _condition(ref: str, condition: Any, name: str) -> str:
        """One ``filters`` entry as a filter expression."""
        if condition is None:
            return f"{ref} is null"
        if isinstance(condition, dict):
            unknown = sorted(set(condition) - {"op", "value", "values", "between", "like", "not_in", "is_null"})
            if unknown:
                raise ValueError(f"Unknown filter keys for '{name}': {', '.join(unknown)}.")
            if "is_null" in condition:
                return f"{ref} is null" if condition["is_null"] else f"{ref} is not null"
            if "between" in condition:
                bounds = _as_list(condition["between"])
                if len(bounds) != 2:
                    raise ValueError(f"'between' for '{name}' needs two values.")
                return f"{ref} between {_literal(bounds[0])} and {_literal(bounds[1])}"
            if "like" in condition:
                return f"{ref} like {_literal(str(condition['like']))}"
            if "not_in" in condition:
                values = _as_list(condition["not_in"])
                if not values:
                    raise ValueError(f"'not_in' for '{name}' needs at least one value.")
                return f"{ref} not in ({', '.join(_literal(v) for v in values)})"
            if "values" in condition:
                return CognosClient._condition(ref, _as_list(condition["values"]), name)
            op = str(condition.get("op") or "=").strip().lower()
            aliases = {"==": "=", "!=": "<>", "eq": "=", "ne": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}
            op = aliases.get(op, op)
            if op not in ("=", "<>", ">", ">=", "<", "<="):
                raise ValueError(f"Unsupported filter operator '{condition.get('op')}' for '{name}'.")
            if "value" not in condition:
                raise ValueError(f"The filter on '{name}' needs a 'value'.")
            return f"{ref} {op} {_literal(condition['value'])}"
        if isinstance(condition, (list, tuple, set)):
            values = list(condition)
            if not values:
                raise ValueError(f"The filter on '{name}' has no values.")
            return f"{ref} in ({', '.join(_literal(v) for v in values)})"
        return f"{ref} = {_literal(condition)}"

    @staticmethod
    def _summary_expression(text: str, names: set) -> str:
        """A ``having`` expression: it may only reference the query's own columns."""
        def check(match):
            token = match.group(0)
            if token.startswith("'"):
                return token
            parts = _ref_parts(token)
            if len(parts) != 1 or parts[0] not in names:
                raise ValueError(f"`having` can only reference the query's output columns "
                                 f"({', '.join(sorted(names))}), not {token}.")
            return token
        return _STRING_OR_REF.sub(check, text)

    def _run_specification(self, specification: str, limit: int) -> pd.DataFrame:
        """Save the specification as a temporary report in My content, run it, delete it."""
        personal = self._personal_root()
        if personal is None:
            raise CognosError("Model queries need a personal folder (My content) to hold a temporary report, "
                              "and this account has none. Saved reports can still be run.")
        name = f"bow-query-{uuid.uuid4().hex[:12]}"
        try:
            resp = self._request(
                "POST", f"/content/{quote(personal['id'], safe='')}/items",
                json={"type": "report", "defaultName": name, "specification": specification},
                what="Saving the temporary report",
            )
        except CognosError as exc:
            if exc.status in (401, 403):
                raise CognosError(
                    "Model queries save a temporary report in your My content, and this account is not allowed "
                    "to save there. Ask a Cognos administrator for write access to My content, or run a saved "
                    "report instead.", exc.status) from exc
            raise
        try:
            created = resp.json()
        except ValueError:
            created = {}
        report_id = created.get("id") if isinstance(created, dict) else None
        if not report_id:
            raise CognosError("The server did not return an id for the temporary report.")
        try:
            return self._run_report(report_id, [], limit)
        finally:
            try:
                self._request("DELETE", f"/content/{quote(report_id, safe='')}?force=true",
                              what="Deleting the temporary report", timeout=30)
            except Exception as exc:
                logger.warning("Cognos: temporary report %s was not deleted: %s", name, exc)

    # -- saved reports ------------------------------------------------------

    def _run_saved_report(self, target: str, parameters: dict[str, Any], limit: int) -> pd.DataFrame:
        entry = self._find_entry(str(target), ("report", "report_view"))
        if entry is None:
            bare = str(target)
            if any(n == target or m.get("path") == bare for n, m in self._blocked.items()
                   if m.get("kind") in ("report", "report_view")):
                raise PermissionError(f"The report '{target}' is not enabled for this agent.")
            if self._attached is not None or not re.fullmatch(r"i[0-9A-Fa-f]{16,}", bare):
                known = sorted(n for n, m in self._catalog().items() if m.get("kind") in ("report", "report_view"))
                raise ValueError(f"No report matches '{target}'. Reports available: {', '.join(known[:8]) or 'none'}.")
            report_id, meta = bare, {}
        else:
            report_id, meta = entry[1].get("reportId"), entry[1]
        if not isinstance(parameters, dict):
            raise ValueError("`parameters` must be a mapping of prompt name to value(s).")
        prompts = {p["name"]: p for p in meta.get("prompts") or []}
        if prompts:
            unknown = sorted(set(parameters) - set(prompts))
            if unknown:
                raise ValueError(f"Unknown prompt(s) for this report: {', '.join(unknown)}. "
                                 f"It takes: {self._prompts_text(list(prompts.values()))}.")
            if meta.get("kind") != "report_view":
                missing = sorted(n for n, p in prompts.items()
                                 if p.get("required") and parameters.get(n) in (None, "", []))
                if missing:
                    raise ValueError(f"This report needs a value for: {', '.join(missing)}. "
                                     f"It takes: {self._prompts_text(list(prompts.values()))}.")
        return self._run_report(report_id, self._parameter_values(parameters), limit)

    @staticmethod
    def _parameter_values(parameters: dict[str, Any]) -> list[dict[str, Any]]:
        def simple(value) -> dict[str, Any]:
            text = value.isoformat() if hasattr(value, "isoformat") else str(value)
            return {"type": "simpleParmValueItem", "use": text, "display": text, "inclusive": True}

        out = []
        for name, value in parameters.items():
            if value in (None, "", []):
                continue
            if isinstance(value, dict) and ({"from", "to"} & set(value) or {"start", "end"} & set(value)):
                low = value.get("from", value.get("start"))
                high = value.get("to", value.get("end"))
                item: dict[str, Any] = {"type": "boundRangeParmValueItem", "inclusive": True}
                if low not in (None, ""):
                    item["start"] = simple(low)
                if high not in (None, ""):
                    item["end"] = simple(high)
                if "start" not in item or "end" not in item:
                    item["type"] = "unboundedEndRangeParmValueItem" if "start" in item else "unboundedStartRangeParmValueItem"
                values = [item]
            else:
                values = [simple(v) for v in _as_list(value)]
            out.append({"name": str(name), "value": values})
        return out

    def _run_report(self, report_id: str, parameter_values: list[dict[str, Any]], limit: int) -> pd.DataFrame:
        """Run a report for its data: synchronously, and in the background
        with polling when it outlasts the synchronous wait. A server without
        the REST execution route is served through the Mashup Service."""
        if self._use_mashup:
            return self._run_report_mashup(report_id, parameter_values, limit)
        path = f"/reports/{quote(report_id, safe='')}/execute"
        sync_wait = min(self.query_timeout_sec, 60)
        body = {
            "parameters": parameter_values,
            "options": [{"name": "outputFormat", "type": "runOptionStringArray", "value": ["XML"]}],
            "timeoutMs": sync_wait * 1000,
        }
        self.connect()
        resp = self._send("POST", path + "?async=false", json=body, timeout=sync_wait + 30,
                          headers={"Accept": "*/*"})
        if resp.status_code == 401:
            self._login()
            resp = self._send("POST", path + "?async=false", json=body, timeout=sync_wait + 30,
                              headers={"Accept": "*/*"})
        if resp.status_code == 200:
            return parse_report_output(resp.content, resp.headers.get("Content-Type", ""), limit)
        if resp.status_code in (405, 501) or (
                resp.status_code == 404 and "report" not in self._message(resp).lower()):
            # No such route: this server (11.x, 12.0.x) runs reports through
            # the Mashup Service only.
            self._use_mashup = True
            return self._run_report_mashup(report_id, parameter_values, limit)
        if resp.status_code not in (408, 504):
            raise CognosError(f"The report run failed (HTTP {resp.status_code}): {self._message(resp)}",
                              resp.status_code)
        return self._run_report_async(path, body, limit)

    def _run_report_async(self, path: str, body: dict[str, Any], limit: int) -> pd.DataFrame:
        body = {k: v for k, v in body.items() if k != "timeoutMs"}
        body["options"] = body["options"] + [{"name": "saveOutput", "type": "runOptionBoolean", "value": True}]
        resp = self._request("POST", path + "?async=true", json=body, ok=(200, 201, 202),
                             what="Starting the report run")
        try:
            event_id = (resp.json() or {}).get("eventID")
        except ValueError:
            event_id = None
        if not event_id:
            raise CognosError("The server accepted the report run but returned no event id to follow.")
        deadline = time.monotonic() + self.query_timeout_sec
        delay = 1.0
        while True:
            status_body = self._get_json(f"/executions/events/{quote(str(event_id), safe='')}",
                                         "Checking the report run")
            status = str((status_body or {}).get("status") or "unknown").lower()
            if status == "succeeded":
                outputs = status_body.get("outputs") or []
                output_id = next((o.get("id") for o in outputs if isinstance(o, dict) and o.get("id")), None)
                if not output_id:
                    raise CognosError("The report run finished but produced no output to read.")
                out = self._request("GET", f"/reports/outputs/{quote(str(output_id), safe='')}/content",
                                    what="Reading the report output", headers={"Accept": "*/*"},
                                    timeout=self.query_timeout_sec)
                return parse_report_output(out.content, out.headers.get("Content-Type", ""), limit)
            if status in ("failed", "cancelled", "terminated", "purged", "unknown"):
                detail = status_body.get("error") or status_body.get("message") or ""
                raise CognosError(f"The report run ended as '{status}'. {detail}".strip())
            if time.monotonic() >= deadline:
                raise CognosError(f"The report was still running after {self.query_timeout_sec}s; it was left to "
                                  "finish on the server. Narrow the query or raise the query timeout.")
            time.sleep(delay)
            delay = min(delay * 1.5, 10.0)

    # -- Mashup Service (servers without the REST execution route) -------

    def _run_report_mashup(self, report_id: str, parameter_values: list[dict[str, Any]], limit: int) -> pd.DataFrame:
        """Run a report through the Mashup Service (report data service).

        First for the report's XML data output, the same typed data set the
        REST route returns. A server that does not hand that format out is
        asked for the DataSet output, which carries the same rows untyped.
        """
        target = quote(report_id, safe="")
        form = {"xmlData": _prompt_answers_xml(parameter_values)} if parameter_values else None
        attempts = (
            (f"/outputFormat/report/{target}/XML", {"async": "MANUAL"}),
            (f"/reportData/report/{target}", {"async": "MANUAL", "fmt": "DataSet", "v": "3",
                                              "rowLimit": str(int(limit))}),
        )
        first: CognosError | None = None
        for path, options in attempts:
            try:
                payload, content_type = self._mashup_fetch(path, options, form)
                return parse_mashup_output(payload, content_type, limit)
            except CognosError as exc:
                first = first or exc
                # Not a matter of output format: asking again would only run
                # the report twice.
                if exc.status in (401, 403, 408):
                    break
        # The service answers a report it cannot find with an RDS error of
        # its own; a bare 404 is a server where nothing lives at that path.
        if first.status == 404 and "RDS-" not in str(first):
            raise CognosError(
                "This Cognos Analytics server offers neither the report execution service "
                "(/reports/{id}/execute) nor the Mashup Service (" + self.mashup_url + "). Running reports and "
                "model queries needs one of them; if the Mashup Service is served under another path, set it in "
                "the connection's advanced settings.", 404)
        raise first

    def _mashup_send(self, method: str, path: str, **kwargs) -> requests.Response:
        kwargs.setdefault("headers", {"Accept": "*/*"})
        # Redirects are followed by hand: an asynchronous run answers with
        # one per poll, and each must stay on the configured server.
        return self._send(method, path, base=self.mashup_url, allow_redirects=False, **kwargs)

    def _mashup_fetch(self, path: str, options: dict[str, str], form: dict[str, str] | None) -> tuple[bytes, str]:
        """Start a run and follow it to its output: (bytes, content type)."""
        self.connect()
        method = "POST" if form else "GET"
        deadline = time.monotonic() + self.query_timeout_sec
        resp = self._mashup_send(method, path, params=options, data=form, timeout=self.query_timeout_sec)
        signed_in_again = False
        delay = 0.5
        while True:
            state, detail = _mashup_state(resp)
            if state == "output":
                return resp.content, resp.headers.get("Content-Type", "")
            if state == "sign_in":
                if signed_in_again:
                    raise CognosError(
                        "The Mashup Service did not accept this sign-in (" + (detail or f"HTTP {resp.status_code}")
                        + "). The account needs access to the report data service.", 403)
                signed_in_again = True
                self._mashup_logon()
                resp = self._mashup_send(method, path, params=options, data=form, timeout=self.query_timeout_sec)
                continue
            if state == "error":
                error = CognosError(f"The report run failed (HTTP {resp.status_code}): {detail}".strip(),
                                    resp.status_code)
                if "RDS-ERR-1031" in (detail or ""):
                    error = CognosError(
                        f"{detail} The account needs Read permission on the report's package to run it "
                        "through the Mashup Service.", resp.status_code)
                raise error
            # Still running: `detail` is where to ask next.
            if not detail:
                raise CognosError("The Mashup Service accepted the report run but did not say where to follow it.")
            if time.monotonic() >= deadline:
                raise CognosError(f"The report was still running after {self.query_timeout_sec}s; it was left to "
                                  "finish on the server. Narrow the query or raise the query timeout.", 408)
            if resp.status_code not in (301, 302, 303, 307, 308):
                time.sleep(delay)
                delay = min(delay * 1.5, 5.0)
            resp = self._mashup_send("GET", detail, timeout=self.query_timeout_sec)

    def _mashup_logon(self) -> None:
        """Sign in to the Mashup Service itself, for a server that does not
        take the REST session there."""
        mode = self.auth_mode
        if mode == "api_key":
            pairs = [("CAMAPILoginKey", self.api_key)]
        elif mode == "password":
            pairs = [("CAMNamespace", self.namespace or ""), ("CAMUsername", self.username or ""),
                     ("CAMPassword", self.password or "")]
        else:
            raise CognosError("The Mashup Service did not accept the single sign-on session of this connection. "
                              "Reports cannot be run on this server with integrated authentication; use a user "
                              "name and password or an API key.", 403)
        credentials = "<credentials>" + "".join(
            f"<credentialElements><name>{_xml_escape(name)}</name>"
            f"<value><actualValue>{_xml_escape(value or '')}</actualValue></value></credentialElements>"
            for name, value in pairs) + "</credentials>"
        resp = self._mashup_send("POST", "/auth/logon", data={"xmlData": credentials})
        text = resp.text or ""
        if resp.status_code != 200 or "accountInfo" not in text:
            detail = _mashup_message(resp) or f"HTTP {resp.status_code}"
            raise CognosError(f"Sign-in to the Mashup Service failed: {detail}",
                              resp.status_code if resp.status_code in (401, 403, 404) else 403)

    # ------------------------------------------------------------------
    # Connection test & prompt
    # ------------------------------------------------------------------

    def test_connection(self) -> dict:
        try:
            self._login()
        except CognosError as exc:
            return {"success": False, "message": str(exc)}
        except Exception as exc:
            return {"success": False, "message": f"Sign-in failed: {exc}"}
        try:
            roots = self._content_roots()
            names = ", ".join(str(r.get("defaultName")) for r in roots) or "none"
            message = f"Connected to Cognos Analytics. Content roots visible: {names}."
            if self.adhoc_queries and self._personal_root() is None:
                message += " This account has no My content folder, so only saved reports can be run."
            return {"success": True, "message": message, "connectivity": True, "schema_access": True,
                    "auth_mode": self.auth_mode}
        except Exception as exc:
            return {"success": False, "connectivity": True,
                    "message": f"Signed in, but the content store could not be listed: {exc}"}
        finally:
            self.close()

    def prompt_schema(self) -> str:
        return ServiceFormatter(self.get_schemas()).table_str

    @property
    def description(self) -> str:
        return "IBM Cognos Analytics (data modules, packages, reports and dashboards).\n\n" + self.system_prompt()

    def system_prompt(self) -> str:
        return """
## IBM Cognos Analytics Query Guide

The schema holds three kinds of entries (see each table's `kind`):

- **Model tables** (`kind=table`, named `<model path>/<query subject>`): the query subjects of a
  data module, data set, uploaded file or package. Columns are tagged `role=dimension` or
  `role=measure`; `unique_name` is the reference to use inside an expression. A
  `<model path>/Calculations` table (`kind=calculations`) lists the model's own calculations
  (`role=measure|dimension`) and reusable filters (`role=filter`).
- **Reports** (`kind=report|report_view`, named by their path): saved reports. Columns are the data
  the report returns; `parameters` lists its prompts.
- **Dashboards** (`kind=dashboard`, named by their path): documentation only. Their columns say
  which fields each visualisation shows and `sourceModel` names the model to query instead.

You do NOT write SQL. There are two ways to query.

### 1. Model query — the default for any question the model's fields can answer

```python
df = db_clients['cognos'].execute_query(
    model="Samples/Models/Sales Analytics",        # the model path (a table name works too)
    dimensions=["Products.Product line", "Customers.Country"],
    measures=["Orders.Revenue", "Orders.Quantity"],
    filters={"Customers.Country": ["Canada", "Japan"]},
    sort=["-Revenue"],
    max_rows=1000,
)
```

- A field is written `Query subject.Item` using the names shown in the schema (the part of the
  table name after the model path, then the column name). Fields from several query subjects of
  the SAME model can be combined: Cognos joins them along the model's relationships.
- `measures` aggregate over the listed `dimensions`, each with its default aggregate
  (`summarize_by`). Override per measure:
  `{"field": "Orders.Revenue", "aggregate": "average", "alias": "Avg revenue"}`
  (aggregates: total, count, countdistinct, average, minimum, maximum).
- A computed column is an expression over `unique_name` references:
  `{"expr": "total([Orders].[Revenue]) / count(distinct [Orders].[Order_ID])", "alias": "Revenue per order"}`.
  The same works in `dimensions`, e.g. `{"expr": "year([Orders].[Order_date])", "alias": "Year"}`.
- `filters` maps a field to: a value (equals), a list (in), `None` (is null), or a dict —
  `{"op": ">=", "value": 10}`, `{"between": ["2024-01-01", "2024-12-31"]}`, `{"like": "A%"}`,
  `{"not_in": [...]}`, `{"is_null": False}`. A model filter (role=filter) is applied with `True`.
- `where` takes raw filter expressions for anything else (and/or, functions):
  `where=["[Orders].[Quantity] >= 10 or [Customers].[Segment] = 'Golf Shop'"]`.
  String literals use single quotes; double a quote inside one.
- `having` filters AFTER aggregation and may only reference output columns: `having=["[Revenue] > 50000"]`.
- `sort` takes output column names, `-` prefix for descending. `max_rows` caps the result
  (default 10000) and cuts AFTER sorting, so `sort` + `max_rows` is a top-N.
- `summarize=False` returns detail rows instead of grouping.
- Query ONE model per call. Fields from two different models cannot be combined in one query;
  run two queries and merge in pandas only on a key both results really share.
- Prefer the model's own measures and calculations over recomputing them.

### 2. Saved report run

```python
df = db_clients['cognos'].execute_query(
    report="Samples/Reports/Orders by Country",
    parameters={"pCountry": ["Canada", "Japan"], "pYear": 2024},
)
```

- Pass every prompt marked `required`; a multi-value prompt takes a list; a range takes
  `{"from": ..., "to": ...}`. Optional prompts may be left out.
- A report returns the data of its main list or crosstab, with the report's own filters and
  business rules applied. Use it when the user asks for "the X report" or when the report encodes
  logic the model does not.
- `max_rows` trims a report's result after it ran; it is not a top-N.

### Rules
- Names are case-insensitive but must match the schema; an unknown field raises an error that
  lists close matches.
- Security is enforced by Cognos for the signed-in identity; do not re-filter for security.
- Do not try to query a dashboard: query its `sourceModel`.
"""
