"""AppDynamics Analytics Events Service client (ADQL).

Analytics lives on a different service from the Controller: its own origin,
its own account identifier (the *global* account name, which often differs
from the Controller account) and its own secret (an Analytics API key). This
client is therefore deliberately separate from `AppDynamicsClient`'s
Controller transport — its own pinned session, its own headers — so a
Controller password, token or cookie can never ride along to the Events
Service, and the Analytics key can never reach the Controller.

One call is one read-only query:

    POST {origin}/events/query?start=<ms>&end=<ms>&limit=<n>
    X-Events-API-AccountName / X-Events-API-Key
    Content-Type: application/vnd.appd.events+text;v=2
    <the ADQL text>

Work is bounded (row limit, response bytes, time range, one attempt) and a
failure is a category, not the upstream body: an error reply can quote event
data or the request back, and none of that belongs in a message a user or an
agent reads.

The reply's shape was taken from the public Analytics Events API reference
and is exercised here with synthetic fixtures only; see
docs/feedback-loops/2026-12-13-appdynamics-eum-discovery-adql.md.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import List, Optional
from urllib.parse import urlsplit

import requests

from app.core.egress import pinned_session

HTTP_TIMEOUT = 60                    # seconds; one query, no retry
# The Events API returns at most 1,000 results for a single query (10,000 is
# the ceiling for its multi-query form, which this client never sends).
MAX_QUERY_LIMIT = 1_000
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_RANGE_MS = 90 * 24 * 3600 * 1000
MAX_QUERY_CHARS = 10_000
MAX_NESTING = 8

# The event types the connection test probes and the catalog describes. They
# are examples, not a limit: a query may read any event type the account has
# (transactions, logs, sessions, custom events, ...), and the Events Service
# is what answers for one that does not exist or that the key may not read.
EVENT_TYPES = ("browser_records", "mobile_snapshots")

CONTENT_TYPE = "application/vnd.appd.events+text;v=2"
ACCEPT = "application/vnd.appd.events+json;v=2"


class AnalyticsError(RuntimeError):
    """An Events Service failure. `category` is stable; the message never
    contains the upstream body or a credential."""

    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


@dataclass
class EventsResult:
    columns: List[str]
    rows: List[list]
    truncated: bool
    # The reply's own description of each column, in order: what
    # `describe_event_type` reports (names and types, never values).
    fields: List[dict] = field(default_factory=list)


def normalize_events_url(value: object) -> str:
    """The configured Events Service URL as `scheme://host[:port][/prefix]`.

    Accepts a bare host and a pasted `/events` or `/events/query` suffix.
    Anything that is not a plain http(s) origin is refused: credentials in
    the URL, a query string or a fragment have no business here.
    """
    text = str(value or "").strip()
    if text and "://" not in text and not text.lower().startswith(("javascript:", "data:", "file:")):
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        parts, port = None, None
    if (parts is None or parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username or parts.password or parts.query or parts.fragment):
        raise ValueError(
            "Events Service URL must be an http(s) address such as "
            "https://analytics.api.appdynamics.com or https://events.example.com:9080 "
            "(no credentials, query string or fragment)."
        )
    path = parts.path.rstrip("/")
    for suffix in ("/events/query", "/events"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    return f"{parts.scheme}://{host}{f':{port}' if port else ''}{path}"


def events_origin(value: object) -> Optional[str]:
    """Scheme + host + port of an Events Service URL, or None if unusable.
    Two URLs with the same origin are the same destination for a key."""
    try:
        parts = urlsplit(normalize_events_url(value))
    except ValueError:
        return None
    return f"{parts.scheme}://{parts.netloc}".lower()


# ── query text ────────────────────────────────────────────────────────────────

# Quoted runs: '...' and "..." string literals and `...` quoted field names,
# each with backslash escapes. They are blanked before the text is examined so
# a keyword inside a literal cannot pass for (or hide) a clause.
_QUOTED = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`(?:[^`\\]|\\.)*`", re.S)
_TIME_CLAUSE = re.compile(r"\b(SINCE|UNTIL)\b", re.I)


def validate_adql(query: object) -> str:
    """One read-only `SELECT` statement, as text to send unchanged. Raises
    ValueError otherwise. What follows the SELECT (which event types exist,
    whether the FROM clause is well formed) is the Events Service's to say."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError(
            'An ADQL query needs "query": one SELECT statement, e.g. '
            '"SELECT appkey, count(*) FROM browser_records".'
        )
    if len(query) > MAX_QUERY_CHARS:
        raise ValueError(f"ADQL query is too long (over {MAX_QUERY_CHARS} characters).")
    bare = _QUOTED.sub(lambda m: " " * len(m.group(0)), query)
    if any(q in bare for q in ("'", '"', "`")):
        raise ValueError("ADQL query has an unterminated quoted string or field name.")
    if ";" in bare:
        raise ValueError("Only one ADQL statement per query: remove the ';'.")
    if not re.match(r"\s*SELECT\b", bare, re.I):
        raise ValueError("Only read-only ADQL is supported: the query must start with SELECT.")
    if _TIME_CLAUSE.search(bare):
        raise ValueError(
            "Set the time window with start_time/end_time (epoch milliseconds) or "
            "duration_in_mins in the query spec, not with SINCE/UNTIL in the ADQL text."
        )
    return query


def resolve_window(spec: dict, now_s: float, default_minutes: int) -> tuple:
    """(start_ms, end_ms) from the spec: explicit `start_time` + `end_time`,
    or the `duration_in_mins` before now. Bounded to MAX_RANGE_MS."""
    start, end = spec.get("start_time"), spec.get("end_time")
    try:
        if start is None and end is None:
            minutes = spec.get("duration_in_mins")
            minutes = default_minutes if minutes is None else int(minutes)
            if isinstance(spec.get("duration_in_mins"), bool) or minutes <= 0:
                raise ValueError
            end_ms = int(now_s * 1000)
            start_ms = end_ms - minutes * 60_000
        elif start is None or end is None or isinstance(start, bool) or isinstance(end, bool):
            raise ValueError
        else:
            start_ms, end_ms = int(start), int(end)
    except (TypeError, ValueError):
        raise ValueError(
            "ADQL time window: give both start_time and end_time in epoch milliseconds, "
            "or a positive duration_in_mins."
        )
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("ADQL time window: end_time must be after start_time.")
    if end_ms - start_ms > MAX_RANGE_MS:
        raise ValueError(
            f"ADQL time window is too wide: at most {MAX_RANGE_MS // 86_400_000} days per query. "
            "Narrow the range or aggregate over several queries."
        )
    return start_ms, end_ms


# ── response decoding ─────────────────────────────────────────────────────────

def _malformed(what: str) -> AnalyticsError:
    return AnalyticsError("malformed", f"AppDynamics Analytics returned an unexpected reply ({what}).")


def _label(spec: object, position: int) -> str:
    if isinstance(spec, dict):
        for key in ("label", "field"):
            if isinstance(spec.get(key), str) and spec[key]:
                return spec[key]
    return f"column_{position + 1}"


def _columns(fields: list, depth: int = 0) -> List[str]:
    if depth > MAX_NESTING:
        raise _malformed("fields nested too deep")
    out: List[str] = []
    for i, spec in enumerate(fields):
        out.append(_label(spec, len(out)))
        nested = spec.get("fields") if isinstance(spec, dict) else None
        if nested is not None:
            if not isinstance(nested, list) or not nested or i != len(fields) - 1:
                raise _malformed("a nested field group must be a non-empty list in the last position")
            out.extend(_columns(nested, depth + 1))
    return out


def _flatten(fields: list, rows: object, prefix: list, out: List[list], budget: int) -> None:
    """Rows of `fields`, depth first. A field that carries nested `fields`
    holds a group: its cell is `[value, [sub-rows...]]`' second half — the
    group's rows under that value."""
    if not isinstance(rows, list):
        raise _malformed("results is not a list of rows")
    width = len(fields)
    last = fields[-1] if fields else None
    nested = last.get("fields") if isinstance(last, dict) else None
    for row in rows:
        if len(out) >= budget:
            return
        if not isinstance(row, list):
            raise _malformed("a result row is not a list")
        if nested is None:
            if len(row) != width:
                raise _malformed("a result row does not match the field list")
            out.append(prefix + row)
        else:
            # [v1, ..., vN, [sub-rows]]: the group value(s), then its rows.
            if len(row) != width + 1:
                raise _malformed("a grouped result row does not match the field list")
            _flatten(nested, row[-1], prefix + row[:-1], out, budget)


def decode_response(payload: object, limit: int) -> EventsResult:
    """The JSON v2 reply as ordered columns + rows.

    The reply to one query is one result object (sent bare or as a
    one-element list): `fields` in SELECT order, `results` as rows. Anything
    else — an error object, several results, a row that does not fit the
    fields — is an error, never "no rows".
    """
    if isinstance(payload, list):
        if len(payload) != 1:
            raise _malformed(f"{len(payload)} result objects for one query")
        payload = payload[0]
    if not isinstance(payload, dict):
        raise _malformed("not a result object")
    if "fields" not in payload or "results" not in payload:
        if any(k in payload for k in ("error", "message", "statusCode", "code")):
            raise AnalyticsError("query_error", "AppDynamics Analytics reported an error for this query.")
        raise _malformed("no fields/results")
    fields = payload["fields"]
    if not isinstance(fields, list) or not fields:
        raise _malformed("no fields")
    columns = _columns(fields)
    rows: List[list] = []
    _flatten(fields, payload["results"], [], rows, limit + 1)
    # A full page may be a capped one: without `moreData` there is no way to
    # tell "exactly `limit` results" from "the first `limit` of more", so a
    # full page is reported as possibly cut short rather than as complete.
    truncated = bool(payload.get("moreData")) or len(rows) >= limit
    return EventsResult(columns=columns, rows=rows[:limit], truncated=truncated,
                        fields=_field_specs(fields))


def _field_specs(fields: list, depth: int = 0) -> List[dict]:
    """`fields` as flat {field, label, type} entries, nested groups included."""
    out: List[dict] = []
    for position, spec in enumerate(fields):
        if not isinstance(spec, dict):
            out.append({"field": _label(spec, position), "label": _label(spec, position), "type": None})
            continue
        name = spec.get("field") if isinstance(spec.get("field"), str) and spec["field"] else _label(spec, position)
        kind = spec.get("type") if isinstance(spec.get("type"), str) else None
        out.append({"field": name, "label": _label(spec, position), "type": kind})
        if isinstance(spec.get("fields"), list) and depth < MAX_NESTING:
            out.extend(_field_specs(spec["fields"], depth + 1))
    return out


# ── event types and their fields ──────────────────────────────────────────────

# The event types the vendor's ADQL reference documents: (internal name, name
# in the AppDynamics UI, the field that scopes it to one app or source, note).
# Advisory and not exhaustive: an account may lack some (licence, key
# permissions) and has its own custom event names besides.
EVENT_TYPE_CATALOG = (
    ("transactions", "Transactions", "application", ""),
    ("logs", "Logs", "sourceType", ""),
    ("browser_records", "Browser Requests", "appkey", ""),
    ("session_records", "Browser Sessions", "appkey",
     "One reference page names this type web_session_records: try that if this one is rejected."),
    ("browser_error_records", "Browser Errors", "appkey", ""),
    ("browser_resource_records", "Browser Resources", "appkey", ""),
    ("browser_core_web_vitals_record", "Browser Core Web Vitals", "appkey", ""),
    ("mobile_snapshots", "Mobile Requests", "appkey", ""),
    ("mobile_session_records", "Mobile Sessions", "appkey", ""),
    ("mobile_crash_reports", "Mobile Crash Reports", "appkey", ""),
    ("mobile_non_fatal_issue_records", "Mobile Non-Fatal Issues (ANRs, handled errors)", "appkey", ""),
    ("synth_session_records", "Synthetic Sessions", "scheduleName", ""),
    ("iot_records", "Connected Devices", "appkey", ""),
)
EVENT_TYPE_COLUMNS = ("event_type", "ui_name", "scope_field", "note")
EVENT_FIELD_COLUMNS = ("event_type", "field", "label", "type")

_EVENT_TYPE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def event_type_rows() -> List[dict]:
    return [dict(zip(EVENT_TYPE_COLUMNS, entry)) for entry in EVENT_TYPE_CATALOG]


def describe_query(event_type: object) -> str:
    """The one-row query whose reply lists an event type's fields."""
    if not isinstance(event_type, str) or not _EVENT_TYPE_NAME.match(event_type.strip()):
        raise ValueError(
            'Give "event_type": one event type name (letters, digits, underscores), '
            'e.g. "transactions". {"table": "analytics_event_types"} lists the documented ones.'
        )
    return f"SELECT * FROM {event_type.strip()}"


# ── transport ─────────────────────────────────────────────────────────────────

class AppDynamicsEventsClient:
    """One Events Service destination with one account + key."""

    def __init__(self, events_service_url: str, account_name: str, api_key: str, verify_ssl: bool = True):
        self.base_url = normalize_events_url(events_service_url)
        self.account_name = account_name
        self._api_key = api_key
        self.verify_ssl = verify_ssl
        self._session: Optional[requests.Session] = None

    def _http(self) -> requests.Session:
        # Its own session: nothing (cookies, auth, pooled connections) is
        # shared with the Controller transport.
        if self._session is None:
            self._session = pinned_session()
        return self._session

    def _clean(self, text: str) -> str:
        """An upstream-provided phrase made safe to show: single line, capped,
        with this client's own secret and account masked."""
        text = re.sub(r"<[^>]*>", " ", str(text))
        text = re.sub(r"\s+", " ", text).strip()[:200]
        for secret in (self._api_key, self.account_name):
            if secret:
                text = text.replace(secret, "***")
        return text

    def query(self, adql: str, start_ms: int, end_ms: int, limit: int) -> EventsResult:
        limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
        url = f"{self.base_url}/events/query"
        try:
            resp = self._http().post(
                url,
                params={"start": int(start_ms), "end": int(end_ms), "limit": limit},
                data=adql.encode("utf-8"),
                headers={
                    "X-Events-API-AccountName": self.account_name,
                    "X-Events-API-Key": self._api_key,
                    "Content-Type": CONTENT_TYPE,
                    "Accept": ACCEPT,
                },
                verify=self.verify_ssl,
                timeout=HTTP_TIMEOUT,
                # A redirect would replay the key to wherever it points.
                allow_redirects=False,
                stream=True,
            )
        except requests.exceptions.SSLError:
            raise AnalyticsError(
                "unavailable",
                "AppDynamics Analytics is unavailable: the Events Service TLS certificate could not be verified.",
            )
        except requests.exceptions.RequestException as e:
            raise AnalyticsError(
                "unavailable",
                f"AppDynamics Analytics is unavailable: no answer from the Events Service ({type(e).__name__}).",
            )
        try:
            return self._read(resp, limit)
        finally:
            close = getattr(resp, "close", None)
            if close:
                close()

    def _read(self, resp, limit: int) -> EventsResult:
        status = resp.status_code
        if 300 <= status < 400:
            raise AnalyticsError(
                "redirect",
                "AppDynamics Analytics answered with a redirect, which is not followed "
                "(the API key is only sent to the configured Events Service URL). Check that URL.",
            )
        if status == 401:
            raise AnalyticsError(
                "authentication",
                "AppDynamics Analytics authentication failed (401): check the Analytics API Key "
                "and the Global Account Name.",
            )
        if status == 403:
            raise AnalyticsError(
                "authorization",
                "AppDynamics Analytics authorization failed (403): the API key is not permitted "
                "to query this event type.",
            )
        if status == 429:
            raise AnalyticsError(
                "rate_limited",
                "AppDynamics Analytics rate limit reached (429). Narrow the time window or retry later.",
            )
        if status >= 500:
            raise AnalyticsError("unavailable", f"AppDynamics Analytics is unavailable ({status}).")

        body = bytearray()
        for chunk in resp.iter_content(chunk_size=65536):
            body.extend(chunk)
            if len(body) > MAX_RESPONSE_BYTES:
                raise AnalyticsError(
                    "too_large",
                    "AppDynamics Analytics reply is too large. Select fewer fields, aggregate, "
                    "lower the limit or narrow the time window.",
                )
        try:
            payload = json.loads(bytes(body).decode("utf-8"))
        except ValueError:
            payload = None

        if status != 200:
            # A 4xx is the service refusing the query itself. Its `message`
            # is the one upstream phrase worth passing on (it says what is
            # wrong with the ADQL) — cleaned, capped and masked.
            reason = ""
            if isinstance(payload, dict) and isinstance(payload.get("message"), str):
                reason = self._clean(payload["message"])
            raise AnalyticsError(
                "invalid_query",
                f"AppDynamics Analytics rejected the query ({status})" + (f": {reason}" if reason else "."),
            )
        if payload is None:
            raise _malformed("not JSON")
        return decode_response(payload, limit)
