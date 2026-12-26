import base64
import json
import logging
import math
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Union

import pandas as pd
import requests

from app.ai.prompt_formatters import ServiceFormatter, Table, TableColumn
from app.core.egress import pinned_session
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import IndexingCancelled, ProgressCallback, discovery_progress

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 20
MAX_LIMIT = 1_000
DEFAULT_SPANS_PER_TRACE = 20
# Tempo's own default for max_spans_per_span_set: a higher number is an error there.
MAX_SPANS_PER_TRACE = 100
DEFAULT_TEXT_CHARS = 2_000
MAX_TEXT_CHARS = 100_000
DEFAULT_WINDOW = timedelta(hours=1)
DEFAULT_LOOKBACK_HOURS = 24
ATTRIBUTE_WINDOW = timedelta(hours=1)
MAX_TABLES = 1_000

_SERVICE_TAG = "resource.service.name"
_INTRINSICS = [
    ("name", "string"), ("duration", "duration"), ("status", "string"), ("kind", "string"),
    ("rootServiceName", "string"), ("rootName", "string"), ("traceDuration", "duration"),
]
_SEARCH_COLUMNS = [
    "trace_id", "span_id", "name", "start_time", "duration_ms",
    "root_service", "root_name", "trace_duration_ms", "matched_spans",
]
_TRACE_COLUMNS = [
    "trace_id", "span_id", "parent_span_id", "name", "start_time", "duration_ms",
    "kind", "status", "status_message", "events",
]

_TRACE_ID = re.compile(r"[0-9a-fA-F]{1,32}")
_STRING_LITERAL = re.compile(r'"(?:\\.|[^"\\])*"|`[^`]*`')
_METRICS_STAGE = re.compile(r"\|\s*(?:rate|compare|\w+_over_time)\s*\(")

TimeInput = Union[str, int, float, datetime]


class TempoClient(DataSourceClient):
    """Grafana Tempo tracing client (TraceQL over the HTTP API).

    Each service that sends traces is a table, whose columns are the span
    fields and attributes TraceQL can filter on, written as TraceQL writes
    them (``span.http.route``).

    ``execute_query`` takes one of three things and picks the endpoint: a
    TraceQL search (one row per matched span), a TraceQL metrics query (one
    row per sample), or a trace ID (one row per span of that trace). Long text
    such as a SQL statement or a stack trace is cut, and says so.
    """

    # No quoting rule is established for TraceQL, so query parameters are refused.
    sql_literal_style = None

    relative_date_hint = (
        "Relative dates (TraceQL): a query has no time filter of its own. Compute "
        "execute_query's start/end from datetime.now(timezone.utc) (e.g. end - "
        "timedelta(hours=1)); never hard-code a date literal."
    )

    def __init__(
        self,
        base_url: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        token: Optional[str] = None,
        verify_ssl: bool = True,
        org_id: Optional[str] = None,
        discovery_lookback_hours: Optional[float] = None,
        timeout: Optional[int] = None,
    ):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.username = username
        self.password = password
        self.token = token
        self.verify_ssl = verify_ssl
        self.org_id = org_id
        self.discovery_lookback = timedelta(
            hours=self._positive(discovery_lookback_hours, float, DEFAULT_LOOKBACK_HOURS)
        )
        self.timeout = self._positive(timeout, int, 60)

    @staticmethod
    def _positive(value, cast, default):
        """An optional number from the connect form, which sends "" for blank."""
        try:
            number = cast(value)
        except (TypeError, ValueError):
            return default
        return number if number > 0 else default

    # ── HTTP plumbing ────────────────────────────────────────────────────────

    @contextmanager
    def connect(self):
        session = pinned_session()
        session.headers.update({"Accept": "application/json"})
        if self.token:
            session.headers["Authorization"] = f"Bearer {self.token}"
        elif self.username:
            session.auth = (self.username, self.password or "")
        if self.org_id:
            session.headers["X-Scope-OrgID"] = self.org_id
        session.verify = self.verify_ssl
        try:
            yield session
        finally:
            session.close()

    def _get(self, session: requests.Session, path: str, params: Optional[dict] = None) -> dict:
        """GET a Tempo endpoint and return its JSON body.

        Tempo answers a bad query with a plain-text reason, so an error carries
        that text: the agent needs it to correct the TraceQL.
        """
        resp = session.get(f"{self.base_url}{path}", params=params or {}, timeout=self.timeout)
        if resp.status_code >= 400:
            reason = (resp.text or "").strip()[:1000] or "no reason given"
            hint = ""
            if resp.status_code == 401 and "no org id" in reason.lower():
                hint = " Set the Tenant / Org ID on the connection."
            raise RuntimeError(f"Tempo API error ({resp.status_code}): {reason}{hint}")
        try:
            return resp.json()
        except ValueError:
            raise RuntimeError(f"Non-JSON response from {path}: {(resp.text or '')[:300]}") from None

    # ── Discovery ────────────────────────────────────────────────────────────

    def _services(self, session: requests.Session, window: dict) -> List[str]:
        data = self._get(session, f"/api/v2/search/tag/{_SERVICE_TAG}/values", window)
        return sorted({v["value"] for v in data.get("tagValues") or [] if v.get("value")})

    def _attributes(self, session: requests.Session, selector: str, window: dict) -> List[str]:
        scopes = self._get(session, "/api/v2/search/tags", {**window, "q": selector}).get("scopes") or []
        return sorted(
            f"{scope['name']}.{tag}"
            for scope in scopes if scope.get("name") != "intrinsic"
            for tag in scope.get("tags") or []
        )

    def get_tables(self, progress_callback: Optional[ProgressCallback] = None) -> List[Table]:
        """One table per service that sent traces in the discovery window."""
        end = datetime.now(timezone.utc)
        full = _window(end - self.discovery_lookback, end)
        recent = _window(end - min(self.discovery_lookback, ATTRIBUTE_WINDOW), end)
        with self.connect() as session:
            services = self._services(session, full)
            if len(services) > MAX_TABLES:
                logger.warning("Tempo has %d services; indexing the first %d", len(services), MAX_TABLES)
                services = services[:MAX_TABLES]

            tables: List[Table] = []
            for done, service in enumerate(services, start=1):
                selector = f"{{{_SERVICE_TAG}={json.dumps(service, ensure_ascii=False)}}}"
                try:
                    attributes = self._attributes(session, selector, recent)
                    if not attributes and recent != full:
                        attributes = self._attributes(session, selector, full)
                except (RuntimeError, requests.exceptions.RequestException) as e:
                    self.mark_discovery_incomplete(f"tempo attributes of {service}", e)
                    logger.warning("Tempo attribute discovery failed for %s: %s", selector, e)
                    continue
                tables.append(Table(
                    name=service,
                    description=f"Spans of {selector}",
                    columns=[TableColumn(name=n, dtype=d) for n, d in _INTRINSICS]
                    + [TableColumn(name=a, dtype="attribute") for a in attributes],
                    pks=[],
                    fks=[],
                    metadata_json={"source": "tempo"},
                ))
                if progress_callback:
                    try:
                        progress_callback("services", service, done, len(services))
                    except IndexingCancelled:
                        raise
                    except Exception:
                        pass
            return tables

    @discovery_progress
    def get_schemas(self, progress_callback: Optional[ProgressCallback] = None):
        return self.get_tables(progress_callback=progress_callback)

    def get_schema(self, table_name: str) -> Table:
        raise NotImplementedError("get_schema() is obsolete. Use get_schemas() instead.")

    def prompt_schema(self) -> str:
        return ServiceFormatter(self.get_schemas()).table_str

    # ── Querying ─────────────────────────────────────────────────────────────

    def execute_query(
        self,
        query: str,
        start: Optional[TimeInput] = None,
        end: Optional[TimeInput] = None,
        limit: int = DEFAULT_LIMIT,
        spans_per_trace: int = DEFAULT_SPANS_PER_TRACE,
        step: Optional[str] = None,
        instant: bool = False,
        max_text_chars: int = DEFAULT_TEXT_CHARS,
    ) -> pd.DataFrame:
        """Run a TraceQL query, or fetch one trace by its ID.

        ``end`` defaults to now and ``start`` to one hour before ``end``; both
        take a datetime, RFC3339 text or unix seconds. ``limit`` (traces, at
        most 1,000) and ``spans_per_trace`` (at most 100) apply to a search,
        ``step`` and ``instant`` to a metrics query. A trace ID needs no time.
        ``df.attrs["truncated"]`` is True when Tempo may hold more than the
        result shows.
        """
        text = (query or "").strip()
        if not text:
            raise ValueError("a TraceQL query or a trace ID is required")
        text_chars = max(1, min(int(max_text_chars), MAX_TEXT_CHARS))
        end_at = _to_datetime(end) if end is not None else datetime.now(timezone.utc)
        start_at = _to_datetime(start) if start is not None else end_at - DEFAULT_WINDOW
        if start_at >= end_at:
            raise ValueError(f"start ({start_at.isoformat()}) must be before end ({end_at.isoformat()})")

        with self.connect() as session:
            if _TRACE_ID.fullmatch(text):
                window = _window(start_at, end_at) if start is not None else {}
                return self._trace(self._get(session, f"/api/v2/traces/{text}", window), text_chars)

            params: Dict[str, Any] = {"q": text, **_window(start_at, end_at)}
            # Tempo answers a metrics query on the search endpoint with plain
            # traces and no error, so the endpoint has to follow the query.
            if _METRICS_STAGE.search(_STRING_LITERAL.sub('""', text)):
                if step and not instant:
                    params["step"] = step
                path = "/api/metrics/query" if instant else "/api/metrics/query_range"
                return self._samples(self._get(session, path, params), text_chars)

            if instant:
                raise ValueError("instant=True needs a metrics query, such as {...} | count_over_time()")
            params["limit"] = max(1, min(int(limit), MAX_LIMIT))
            params["spss"] = max(1, min(int(spans_per_trace), MAX_SPANS_PER_TRACE))
            return self._search(self._get(session, "/api/search", params), params["limit"], text_chars)

    @staticmethod
    def _search(data: dict, limit: int, text_chars: int) -> pd.DataFrame:
        """Search results as one row per matched span."""
        traces = data.get("traces") or []
        rows: List[dict] = []
        truncated = len(traces) >= limit
        for trace in traces:
            span_sets = trace.get("spanSets") or ([trace["spanSet"]] if trace.get("spanSet") else [])
            for span_set in span_sets:
                spans = span_set.get("spans") or []
                matched = int(span_set.get("matched") or len(spans))
                truncated = truncated or matched > len(spans)
                for span in spans:
                    rows.append({
                        **_attribute_columns(span_set.get("attributes"), _SEARCH_COLUMNS, text_chars),
                        **_attribute_columns(span.get("attributes"), _SEARCH_COLUMNS, text_chars),
                        "trace_id": str(trace.get("traceID") or "").zfill(32),
                        "span_id": str(span.get("spanID") or "").zfill(16),
                        "name": span.get("name"),
                        "start_time": int(span.get("startTimeUnixNano") or 0),
                        "duration_ms": int(span.get("durationNanos") or 0) / 1e6,
                        "root_service": trace.get("rootServiceName"),
                        "root_name": trace.get("rootTraceName"),
                        "trace_duration_ms": trace.get("durationMs") or 0,
                        "matched_spans": matched,
                    })
        df = _frame(rows, _SEARCH_COLUMNS)
        df.attrs["truncated"] = truncated
        return df

    @staticmethod
    def _trace(data: dict, text_chars: int) -> pd.DataFrame:
        """A whole trace as one row per span, in start order."""
        rows: List[dict] = []
        for resource_spans in (data.get("trace") or {}).get("resourceSpans") or []:
            resource = _attribute_columns(
                (resource_spans.get("resource") or {}).get("attributes"), _TRACE_COLUMNS, text_chars
            )
            for scope_spans in resource_spans.get("scopeSpans") or []:
                for span in scope_spans.get("spans") or []:
                    start_ns = int(span.get("startTimeUnixNano") or 0)
                    status = span.get("status") or {}
                    events = [
                        {"name": e.get("name"), **_attribute_columns(e.get("attributes"), ["name"], text_chars)}
                        for e in span.get("events") or []
                    ]
                    rows.append({
                        **resource,
                        **_attribute_columns(span.get("attributes"), _TRACE_COLUMNS, text_chars),
                        "trace_id": _hex_id(span.get("traceId")),
                        "span_id": _hex_id(span.get("spanId")),
                        "parent_span_id": _hex_id(span.get("parentSpanId")),
                        "name": span.get("name"),
                        "start_time": start_ns,
                        "duration_ms": (int(span.get("endTimeUnixNano") or start_ns) - start_ns) / 1e6,
                        "kind": _enum(span.get("kind"), "SPAN_KIND_"),
                        "status": _enum(status.get("code"), "STATUS_CODE_"),
                        "status_message": _shorten(status.get("message"), text_chars),
                        "events": json.dumps(events, ensure_ascii=False) if events else None,
                    })
        df = _frame(rows, _TRACE_COLUMNS)
        df.attrs["truncated"] = data.get("status") == "PARTIAL"
        if not df.empty:
            df = df.sort_values("start_time", kind="stable", ignore_index=True)
        return df

    @staticmethod
    def _samples(data: dict, text_chars: int) -> pd.DataFrame:
        """Metrics series as one row per sample, or per series when instant."""
        rows: List[dict] = []
        for series in data.get("series") or []:
            labels = _attribute_columns(series.get("labels"), ["timestamp", "value"], text_chars)
            # Tempo leaves out a value of zero.
            if "samples" not in series:
                rows.append({**labels, "value": series.get("value", 0)})
            for sample in series.get("samples") or []:
                rows.append({**labels, "timestamp": int(sample["timestampMs"]), "value": sample.get("value", 0)})
        fixed = ["timestamp", "value"] if any("timestamp" in r for r in rows) else ["value"]
        df = pd.DataFrame(rows, columns=sorted({k for r in rows for k in r} - set(fixed)) + fixed)
        if "timestamp" in df:
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df.attrs["truncated"] = data.get("status") == "PARTIAL"
        return df

    # ── Connection test ──────────────────────────────────────────────────────

    def test_connection(self) -> dict:
        try:
            with self.connect() as session:
                # Reads through auth and the tenant header, which /ready does not.
                self._services(session, {})
                version = None
                try:
                    version = self._get(session, "/api/status/buildinfo").get("version")
                except Exception:
                    logger.debug("Tempo build info is not available", exc_info=True)
            return {"success": True, "message": f"Successfully connected to Tempo {version or ''}".strip()}
        except requests.exceptions.RequestException as e:
            return {"success": False, "message": f"Connection error: {e}"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    # ── Agent-facing description / system prompt ─────────────────────────────

    def system_prompt(self) -> str:
        return """
## Grafana Tempo (TraceQL) Integration

This connector reads distributed traces with **TraceQL** (NOT SQL). Each "table"
is one service; its description gives the selector to start from. Its columns
are the fields and attributes you can filter on, written as TraceQL needs them.

### How to query
```python
from datetime import datetime, timedelta, timezone
end = datetime.now(timezone.utc)
start = end - timedelta(hours=1)

# Search: one row per matched span. Name every field you want back in select().
df = client.execute_query(
    '{resource.service.name="checkout" && kind=server && duration>5s} '
    '| select(name, status, span.http.route)',
    start=start, end=end, limit=50)

# One whole trace by its ID: one row per span, with parent_span_id, status and events
spans = client.execute_query(df["trace_id"].iloc[0])

# Metrics over time: one row per series and step
df = client.execute_query(
    '{resource.service.name="checkout" && status=error} | rate() by(name)',
    start=start, end=end, step="5m")

# One number per series over the whole range
df = client.execute_query('{kind=server} | quantile_over_time(duration, .95) by(resource.service.name)',
    start=start, end=end, instant=True)
```

### Rules
- Without start/end a query reads the last hour. Tempo limits the range, by
  default to 7 days for a search and 3 hours for metrics: split a longer range.
- A search returns the traces Tempo finds first, NOT the slowest or the newest.
  To find the slowest, raise the `duration` filter until
  `df.attrs["truncated"]` is False, then sort.
- `df.attrs["truncated"]` is True when `limit` was filled or a trace matched more
  spans than `spans_per_trace` returned. `matched_spans` is the real count.
- `name` is empty in a search unless the query uses or selects it.
- Result columns have no scope: `span.http.route` comes back as `http.route`.
- An empty result for a trace ID means that Tempo does not hold that trace.
- To find what made a trace slow, fetch it by ID. A parent's `duration_ms`
  includes its children, so compare it with theirs before you blame it.
- Metrics may read recent data only. If a metrics query gives 0 for an older
  range, check with a search before you say that nothing happened.
- `duration` in a metrics result is in seconds; `duration_ms` is milliseconds.
- Text over 2,000 characters is cut and ends with `[truncated, N chars]`. Pass
  `max_text_chars` when you need the full text.
"""

    @property
    def description(self) -> str:
        return f"Grafana Tempo traces at {self.base_url}.\n\n" + self.system_prompt()


def _to_datetime(value: TimeInput) -> datetime:
    if isinstance(value, bool):
        raise ValueError("a time must be a datetime, RFC3339 text or unix seconds")
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        text = value.strip()
        try:
            return datetime.fromtimestamp(float(text), tz=timezone.utc)
        except ValueError:
            value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _window(start: datetime, end: datetime) -> Dict[str, int]:
    """Tempo takes whole seconds; round outwards so that no edge is lost."""
    return {"start": math.floor(start.timestamp()), "end": math.ceil(end.timestamp())}


def _shorten(text: Any, limit: int) -> Any:
    if not isinstance(text, str) or len(text) <= limit:
        return text
    return f"{text[:limit]}… [truncated, {len(text)} chars]"


def _plain(value: Any) -> Any:
    """An OTLP attribute value as a Python value."""
    if not isinstance(value, dict) or not value:
        return None
    kind, inner = next(iter(value.items()))
    if kind == "intValue":
        return int(inner)
    if kind == "arrayValue":
        return [_plain(v) for v in inner.get("values") or []]
    if kind == "kvlistValue":
        return {v.get("key"): _plain(v.get("value")) for v in inner.get("values") or []}
    return inner


def _attribute_columns(attributes: Optional[list], reserved: List[str], text_chars: int) -> dict:
    """Attributes as columns; one named like a result column gets a prefix."""
    out = {}
    for attribute in attributes or []:
        key, value = attribute.get("key"), _plain(attribute.get("value"))
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        out[f"attr_{key}" if key in reserved else key] = _shorten(value, text_chars)
    return out


def _hex_id(value: Optional[str]) -> Optional[str]:
    return base64.b64decode(value).hex() if value else None


def _enum(value: Any, prefix: str) -> str:
    """An OTLP enum name as TraceQL spells it: SPAN_KIND_SERVER is server."""
    return str(value).removeprefix(prefix).lower() if value else "unset"


def _frame(rows: List[dict], fixed: List[str]) -> pd.DataFrame:
    attributes = sorted({k for r in rows for k in r} - set(fixed))
    df = pd.DataFrame(rows, columns=fixed + attributes)
    for name in attributes:
        values = [r.get(name) for r in rows]
        # A span without the attribute would turn a column of whole numbers into
        # floats, which changes large IDs.
        if None in values and all(v is None or type(v) is int for v in values):
            df[name] = pd.array(values, dtype="Int64")
    if not df.empty:
        df["start_time"] = pd.to_datetime(df["start_time"], unit="ns")
    return df
