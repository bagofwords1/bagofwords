import json
import logging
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

_TIMESTAMP_COL = "timestamp"
_LINE_COL = "line"
_VALUE_COL = "value"

DEFAULT_LIMIT = 100
# Loki's own default for max_entries_limit_per_query: a higher limit is an error there.
MAX_LIMIT = 5_000
DEFAULT_TEXT_CHARS = 2_000
MAX_TEXT_CHARS = 100_000
DEFAULT_WINDOW = timedelta(hours=1)
DEFAULT_LOOKBACK_HOURS = 24
MAX_TABLES = 1_000

# Labels that usually name the thing that logs, in the order they are tried.
STREAM_LABEL_CANDIDATES = (
    "service_name", "service", "app", "app_kubernetes_io_name", "job", "container", "namespace",
)

TimeInput = Union[str, int, float, datetime]


class LokiClient(DataSourceClient):
    """Grafana Loki log client (LogQL over the HTTP API).

    Loki stores log lines in streams, and a stream is a set of labels. Each
    value of one label (``service_name`` unless configured) is a table, whose
    columns are the labels its streams carry plus ``timestamp`` and ``line``.

    ``execute_query`` takes LogQL. A log query returns one row per line, a
    metric query one row per sample. Rows are capped, and long text is cut in
    the line and in every label: ``| json`` turns each field of a line into a
    label, so a stack trace would otherwise arrive twice.
    """

    # LogQL has backslash escapes in "..." and none in `...`; no renderer is
    # established for it, so query parameters are refused.
    sql_literal_style = None

    relative_date_hint = (
        "Relative dates (LogQL): windows inside a metric query are relative already "
        "— count_over_time({...}[5m]). For the range a query reads, compute "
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
        stream_label: Optional[str] = None,
        discovery_lookback_hours: Optional[float] = None,
        timeout: Optional[int] = None,
    ):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.username = username
        self.password = password
        self.token = token
        self.verify_ssl = verify_ssl
        self.org_id = org_id
        self.stream_label = (stream_label or "").strip() or None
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

    def _get(self, session: requests.Session, path: str, params: Optional[dict] = None) -> Any:
        """GET a Loki endpoint and return its JSON body.

        Loki answers a bad query with a plain-text reason, so an error carries
        that text: the agent needs it to correct the LogQL.
        """
        resp = session.get(f"{self.base_url}{path}", params=params or {}, timeout=self.timeout)
        if resp.status_code >= 400:
            reason = (resp.text or "").strip()[:1000] or "no reason given"
            hint = ""
            if resp.status_code == 401 and "no org id" in reason.lower():
                hint = " Set the Tenant / Org ID on the connection."
            raise RuntimeError(f"Loki API error ({resp.status_code}): {reason}{hint}")
        try:
            return resp.json()
        except ValueError:
            raise RuntimeError(f"Non-JSON response from {path}: {(resp.text or '')[:300]}") from None

    # ── Discovery ────────────────────────────────────────────────────────────

    def _discovery_window(self) -> Dict[str, str]:
        end = datetime.now(timezone.utc)
        return {"start": _to_ns(end - self.discovery_lookback), "end": _to_ns(end)}

    def _labels(self, session: requests.Session, window: dict, selector: Optional[str] = None) -> List[str]:
        params = {**window, "query": selector} if selector else window
        names = self._get(session, "/loki/api/v1/labels", params).get("data") or []
        return sorted(n for n in names if n != "__name__")

    def _label_values(self, session: requests.Session, label: str, window: dict) -> List[str]:
        return sorted(self._get(session, f"/loki/api/v1/label/{label}/values", window).get("data") or [])

    def _pick_stream_label(self, available: List[str]) -> Optional[str]:
        if self.stream_label:
            if available and self.stream_label not in available:
                raise RuntimeError(
                    f"Loki has no label '{self.stream_label}' in the discovery window. "
                    f"Labels found: {', '.join(available[:50])}"
                )
            return self.stream_label
        return next((c for c in STREAM_LABEL_CANDIDATES if c in available), available[0] if available else None)

    def get_tables(self, progress_callback: Optional[ProgressCallback] = None) -> List[Table]:
        """One table per value of the stream label."""
        with self.connect() as session:
            window = self._discovery_window()
            label = self._pick_stream_label(self._labels(session, window))
            if label is None:
                return []
            values = self._label_values(session, label, window)
            if len(values) > MAX_TABLES:
                logger.warning("Loki label %s has %d values; indexing the first %d", label, len(values), MAX_TABLES)
                values = values[:MAX_TABLES]

            tables: List[Table] = []
            for done, value in enumerate(values, start=1):
                selector = f"{{{label}={json.dumps(value, ensure_ascii=False)}}}"
                try:
                    columns = self._labels(session, window, selector)
                except (RuntimeError, requests.exceptions.RequestException) as e:
                    self.mark_discovery_incomplete(f"loki labels of {value}", e)
                    logger.warning("Loki label discovery failed for %s: %s", selector, e)
                    continue
                tables.append(Table(
                    name=value,
                    description=f"Log streams {selector}",
                    columns=[TableColumn(name=c, dtype="label") for c in columns]
                    + [TableColumn(name=_TIMESTAMP_COL, dtype="datetime"), TableColumn(name=_LINE_COL, dtype="string")],
                    pks=[],
                    fks=[],
                    metadata_json={"source": "loki", "stream_label": label},
                ))
                if progress_callback:
                    try:
                        progress_callback("log streams", value, done, len(values))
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
        direction: str = "backward",
        step: Optional[str] = None,
        instant: bool = False,
        max_text_chars: int = DEFAULT_TEXT_CHARS,
    ) -> pd.DataFrame:
        """Run a LogQL query and return a DataFrame.

        ``end`` defaults to now and ``start`` to one hour before ``end``; both
        take a datetime, RFC3339 text or unix seconds. ``limit`` (at most
        5,000) and ``direction`` apply to log queries, ``step`` to metric
        queries. ``instant=True`` evaluates a metric query once, at ``end``.
        ``df.attrs["truncated"]`` is True when a log query filled its limit.
        """
        if direction not in ("backward", "forward"):
            raise ValueError("direction must be 'backward' (newest first) or 'forward' (oldest first)")
        limit = max(1, min(int(limit), MAX_LIMIT))
        text_chars = max(1, min(int(max_text_chars), MAX_TEXT_CHARS))
        end_at = _to_datetime(end) if end is not None else datetime.now(timezone.utc)
        params: Dict[str, Any] = {"query": query, "limit": limit, "direction": direction}
        if instant:
            path = "/loki/api/v1/query"
            params["time"] = _to_ns(end_at)
        else:
            path = "/loki/api/v1/query_range"
            start_at = _to_datetime(start) if start is not None else end_at - DEFAULT_WINDOW
            if start_at >= end_at:
                raise ValueError(f"start ({start_at.isoformat()}) must be before end ({end_at.isoformat()})")
            params.update(start=_to_ns(start_at), end=_to_ns(end_at))
            if step:
                params["step"] = step
        with self.connect() as session:
            data = self._get(session, path, params).get("data") or {}
        df = self._flatten(data, text_chars)
        df.attrs["truncated"] = data.get("resultType") == "streams" and len(df) >= limit
        if data.get("resultType") == "streams" and not df.empty:
            df = df.sort_values(_TIMESTAMP_COL, ascending=direction == "forward", kind="stable", ignore_index=True)
        return df

    @staticmethod
    def _flatten(data: dict, text_chars: int) -> pd.DataFrame:
        """Loki's streams, matrix, vector or scalar result as one row per line or sample."""
        kind = data.get("resultType")
        result = data.get("result") or []
        last = _LINE_COL if kind == "streams" else _VALUE_COL
        rows: List[dict] = []

        def add(labels: dict, ts, value):
            rows.append({**labels, _TIMESTAMP_COL: ts, last: value})

        if kind == "streams":
            for stream in result:
                labels = _label_columns(stream.get("stream") or {}, last, text_chars)
                for entry in stream.get("values") or []:
                    add(labels, int(entry[0]), _shorten(entry[1], text_chars))
        elif kind == "matrix":
            for series in result:
                labels = _label_columns(series.get("metric") or {}, last, text_chars)
                for ts, value in series.get("values") or []:
                    add(labels, ts, value)
        elif kind == "vector":
            for series in result:
                add(_label_columns(series.get("metric") or {}, last, text_chars), *series["value"])
        elif kind == "scalar":
            add({}, *result)
        else:
            raise RuntimeError(f"Unexpected Loki resultType: {kind!r}")

        labels = sorted({k for row in rows for k in row} - {_TIMESTAMP_COL, last})
        df = pd.DataFrame(rows, columns=labels + [_TIMESTAMP_COL, last])
        if not df.empty:
            # Log entries carry integer nanoseconds, samples float seconds.
            df[_TIMESTAMP_COL] = pd.to_datetime(df[_TIMESTAMP_COL], unit="ns" if kind == "streams" else "s")
            if last == _VALUE_COL:
                df[_VALUE_COL] = pd.to_numeric(df[_VALUE_COL], errors="coerce")
        return df

    # ── Connection test ──────────────────────────────────────────────────────

    def test_connection(self) -> dict:
        try:
            with self.connect() as session:
                # Reads through auth and the tenant header, which /ready does not.
                self._get(session, "/loki/api/v1/labels")
                version = None
                try:
                    version = self._get(session, "/loki/api/v1/status/buildinfo").get("version")
                except Exception:
                    logger.debug("Loki build info is not available", exc_info=True)
            return {"success": True, "message": f"Successfully connected to Loki {version or ''}".strip()}
        except requests.exceptions.RequestException as e:
            return {"success": False, "message": f"Connection error: {e}"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    # ── Agent-facing description / system prompt ─────────────────────────────

    def system_prompt(self) -> str:
        return """
## Grafana Loki (LogQL) Integration

This connector reads logs with **LogQL** (NOT SQL). Each "table" is one log
source; its description gives the stream selector to start from. Its columns
are stream labels plus `timestamp` and `line`.

### How to query
```python
from datetime import datetime, timedelta, timezone
end = datetime.now(timezone.utc)
start = end - timedelta(hours=2)

# Log lines: one row per line, newest first
df = client.execute_query('{service_name="checkout"} |= "timeout"', start=start, end=end, limit=200)

# JSON logs: parse, filter on a field, keep only what you need
df = client.execute_query(
    '{service_name="checkout"} | json | level="ERROR" | line_format `{{.message}}` | keep pod, level',
    start=start, end=end)

# Metric query: one row per series and step
df = client.execute_query(
    'sum by (level) (count_over_time({service_name="checkout"} | json [5m]))',
    start=start, end=end, step='5m')

# One number per series, over the last hour before `end`
df = client.execute_query('topk(10, sum by (service_name) (count_over_time({service_name=~".+"}[1h])))', instant=True)
```

### Rules
- A query needs a selector with at least one label that must match, e.g.
  `{service_name="checkout"}`. `{}` is an error.
- The cost is the data the selector and the time range cover. Filter on labels
  first and keep the range short. Without start/end a query reads the last hour.
- Put line filters (`|=`, `!=`, `|~`) before a parser (`| json`, `| logfmt`).
- To count lines, use `count_over_time`, never the number of rows: a log query
  returns 100 rows by default and 5,000 at most. `df.attrs["truncated"]` is True
  when there may be more.
- Text over 2,000 characters is cut and ends with `[truncated, N chars]`. Do not
  parse such a line in Python: extract the field with `| json` in the query, or
  pass `max_text_chars` when you need the full text.
"""

    @property
    def description(self) -> str:
        return f"Grafana Loki logs at {self.base_url}.\n\n" + self.system_prompt()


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


def _to_ns(value: datetime) -> str:
    delta = value - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return str((delta.days * 86_400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1_000)


def _shorten(text: Any, limit: int) -> Any:
    if not isinstance(text, str) or len(text) <= limit:
        return text
    return f"{text[:limit]}… [truncated, {len(text)} chars]"


def _label_columns(labels: dict, last: str, text_chars: int) -> dict:
    """Labels as columns; one named like the time or line column gets a prefix."""
    return {
        (f"label_{k}" if k in (_TIMESTAMP_COL, last) else k): _shorten(v, text_chars)
        for k, v in labels.items()
    }
