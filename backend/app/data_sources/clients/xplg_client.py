"""XPLG (XpoLog) data source client.

Talks to the XPLG 8 web server (`http(s)://<host>:30303|30443/logeye`). There is
no SQL endpoint: queries are **XPLG searches** (`error in log.payments | count |
interval 5 minute`), and the product's own objects (monitors, saved searches,
dashboards, folders, AppTags) are read from its REST API.

Two search endpoints are used, because neither does both jobs:
  - `POST /rest/search/execute` (JSON) returns each event with its source log and
    epoch-millisecond time, but only takes a *named* range (`last24Hours`) and
    silently ignores an absolute one.
  - `GET /view/api/widgetAPI.jsp` (CSV inside XML) takes an absolute range, in
    the **server's** time zone.

Behaviour of the live 8.2 server this client guards against:
  - An unknown range name is not an error: the server quietly searches the last
    15 minutes. `last6Months`, although documented, is one of them. Names are
    therefore checked here, and that one is sent as an absolute range.
  - A search that cannot run (bad syntax, no such log) answers `success: true`
    with `events: null`, and so does an aggregation over a window that holds no
    data. The two are told apart before anything is reported.
  - A result over the size limit answers `success: true` with a text message in
    place of the rows.
  - With security on, the JSON endpoints refuse a logged-in session but accept
    HTTP Basic, which also keeps the password out of every URL (the documented
    `autoLogin` form puts it there).
  - Accounts lock after a few wrong passwords, so a refused login is never retried.

Schema discovery: one `log::<path>` table per log, with columns read from the
log's parsing pattern and enriched by a small event sample, the catalog tables
below, and one table per monitor, saved search and dashboard carrying its search.
"""
import csv
import io
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from app.ai.prompt_formatters import ForeignKey, ServiceFormatter, Table, TableColumn
from app.core.egress import is_certificate_error, pinned_session, verify_ssl_flag
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import IndexingCancelled, discovery_items, discovery_progress

logger = logging.getLogger(__name__)

MAX_ROWS = 50_000             # hard cap per execute_query
DEFAULT_LIMIT = 1_000         # when the query spec omits `limit`
MAX_RESULT_MB = 100           # server-side cap on one JSON result
HTTP_TIMEOUT = 180            # seconds per request (searches can be slow)
METADATA_TIMEOUT = 60
DEFAULT_RANGE = "last24Hours"
SAMPLE_EVENTS = 200           # events sampled per log for field discovery
SAMPLE_WINDOW = "last7Days"
DEFAULT_MAX_SAMPLED = 50      # busiest logs that get a sample
MAX_KNOWLEDGE_OBJECTS = 300   # cap per kind (monitors, saved searches, dashboards)
SEARCH_DESC_MAX = 400
MAX_VALUES_SHOWN = 12

LOG_PREFIX = "log::"
MONITOR_PREFIX = "monitor::"
SAVED_SEARCH_PREFIX = "saved_search::"
DASHBOARD_PREFIX = "dashboard::"

# Named ranges the server honours (each checked against a live server).
_NAMED_RANGES = (
    "last15Minutes", "last30Minutes", "last60Minutes", "last3Hours", "last12Hours",
    "last24Hours", "last7Days", "last14Days", "last1Months",
    "currentDay", "previousDay", "currentWeek", "previousWeek", "allData",
)
_RANGE_BY_LOWER = {name.lower(): name for name in _NAMED_RANGES}
# Documented, but answered with the last 15 minutes: sent as an absolute range.
_COMPUTED_RANGES = {"last6months": timedelta(days=183)}

_RELATIVE = re.compile(r"-(\d+)\s*(m|h|d|w)", re.IGNORECASE)
_RELATIVE_UNIT = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
_SPEC_KEYS = frozenset({
    "search", "query", "range", "start", "end", "limit",
    "table", "saved_search", "monitor", "dashboard", "pipe",
})

# The pattern language names a column inside a typed field: {text:Host},
# {priority:Level,,DEBUG;INFO}, {date:Date,yyyy-MM-dd HH:mm:ss}. `{string}` with
# no name becomes "Text <position>"; layout fields have no column at all.
# `in log.a OR log.b`: a scope whose second name is joined by a word instead of a comma.
_SCOPE = r"(?:log|folder|apptag|host)\.[^,|()]+?"
_SCOPE_JOINED_BY_WORD = re.compile(
    rf"\bin\s+({_SCOPE}(?:\s*,\s*{_SCOPE})*)\s+(?:or|and)\s+((?:log|folder|apptag|host)\.[^\s,|()]+)", re.IGNORECASE)
_AGGREGATE = re.compile(r"\|\s*(count|max|min|avg|sum)\b", re.IGNORECASE)
_GROUP_BY = re.compile(r"\|\s*group\s+by\s+([^|]+)", re.IGNORECASE)
_PATTERN_FIELD = re.compile(r"\{(\w+)(?::([^{}]*))?\}")
_LAYOUT_FIELDS = frozenset({"tab", "eoe", "eol", "space", "newline", "blank"})
_FIELD_DTYPE = {"date": "datetime", "number": "float"}

_TIME_FORMAT = "%m/%d/%Y %H:%M:%S"
_EVENT_DATE = re.compile(r"\w{3} (\w{3} \d{2} \d{2}:\d{2}:\d{2}) \S+ (\d{4})")

# name → (description, [(column, dtype, description)], [(column, table, column)])
_CATALOG: Dict[str, Tuple[str, list, list]] = {
    "logs": (
        "Every log XPLG holds: where it lives, how it is parsed, which files feed it. Start here "
        "to find the logs of a service. Search one with `in log.<name>`.",
        [("name", "str", "Name used in a search: in log.<name>"), ("id", "str", None),
         ("path", "str", "Folder path / log name"), ("folder", "str", "Parent folder path"),
         ("description", "str", None), ("apptags", "str", "AppTags the log belongs to"),
         ("collection_policy", "str", None), ("pattern", "str", "Parsing pattern: defines the columns"),
         ("files", "str", "Source files"), ("account", "str", "Remote account the log is read through"),
         ("timezone", "str", "Time zone the log is written in"),
         ("filter_query", "str", "Events dropped at collection: they can never be found")],
        [("folder", "folders", "path")]),
    "log_columns": (
        "Every parsed column of every log. Use it to find which logs carry a field (a trace id, a "
        "host, a user) and so can be joined on it.",
        [("log", "str", None), ("path", "str", None), ("column", "str", "Name used in a search: <column>=value"),
         ("type", "str", "Pattern field type"), ("position", "int", None)],
        [("path", "logs", "path")]),
    "folders": (
        "Folder tree that groups logs, usually by application or environment. Search a whole folder "
        "with `in folder.<name>`.",
        [("path", "str", None), ("name", "str", "Name used in a search: in folder.<name>"),
         ("id", "str", None), ("description", "str", None), ("logs", "int", "Logs directly inside")], []),
    "apptags": (
        "AppTags: labels that group the logs of one application across folders. Search one with "
        "`in apptag.<name>`.",
        [("name", "str", None), ("id", "str", None), ("description", "str", None)], []),
    "hosts": (
        "Servers logs are collected from. Search one with `in host.<name>`.",
        [("name", "str", None), ("id", "str", None)], []),
    "monitors": (
        "Monitors: the searches the team alerts on, with their schedule and last status. Their "
        "history is searchable as the logs '<monitor> Monitor Alerts' and '<monitor> Monitor Executions'.",
        [("name", "str", None), ("id", "str", None), ("type", "str", None), ("group", "str", "Monitor group path"),
         ("search", "str", "The search the monitor runs"), ("schedule", "str", None),
         ("apptags", "str", None), ("last_status", "str", "Last status and when it ran")], []),
    "saved_searches": (
        "Searches the team saved, with their time range.",
        [("name", "str", None), ("id", "str", None), ("description", "str", None),
         ("search", "str", None), ("time_range", "str", None)], []),
    "dashboards": (
        "Dashboards of every XPLG application.",
        [("app", "str", None), ("dashboard", "str", None), ("title", "str", None),
         ("app_id", "str", None), ("dashboard_id", "str", None)], []),
    "dashboard_widgets": (
        "Widgets of every dashboard, with the search each runs where the server returns it.",
        [("app", "str", None), ("dashboard", "str", None), ("widget", "str", None),
         ("type", "str", None), ("search", "str", None), ("range", "str", None)],
        [("dashboard", "dashboards", "dashboard")]),
    "collection_status": (
        "Per folder, how many logs received data in the last 24 hours. Check it before concluding "
        "that silence in a log means health: uncollected logs look empty too.",
        [("folder", "str", None), ("total_logs", "int", None), ("collected_logs", "int", None),
         ("uncollected_logs", "str", "Logs with no data in the window")],
        [("folder", "folders", "path")]),
    "system_health": (
        "Health of the XPLG server itself (its tasks, listeners and storage).",
        [("name", "str", None), ("severity", "str", None), ("last_updated", "str", None)], []),
}


class XplgError(RuntimeError):
    """An XPLG call failed. `status` is the HTTP status, None when the server
    could not be reached."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class XplgClient(DataSourceClient):

    # XPLG search quotes a value with double quotes and documents no escape for
    # a quote inside one, so no string-literal rule is established.
    sql_literal_style = None
    relative_date_hint = (
        'Pass the window in the JSON spec, not in the search text: "range": "last24Hours", or a '
        'relative "start"/"end" such as {"start": "-3h", "end": "now"}'
    )

    unindexed_table_prefix_separator = "::"

    def __init__(
        self,
        url: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        verify_ssl: bool = True,
        server_timezone: Optional[str] = "UTC",
        max_sampled_logs: int = DEFAULT_MAX_SAMPLED,
    ):
        self.base_url = self._normalize_url(url)
        self.username = username or None
        self.password = password or None
        self.verify_ssl = verify_ssl_flag(verify_ssl)
        self.server_timezone = (server_timezone or "UTC").strip() or "UTC"
        try:
            self._tz = ZoneInfo(self.server_timezone)
        except Exception:
            raise ValueError(
                f"Unknown server time zone '{self.server_timezone}'. Use an IANA name such as "
                "UTC, Europe/Berlin or America/New_York."
            )
        self.max_sampled_logs = DEFAULT_MAX_SAMPLED if max_sampled_logs is None else int(max_sampled_logs)
        self._session: Optional[requests.Session] = None
        self._login_checked = False
        self._unread: Dict[str, str] = {}      # kind of object → why the last crawl missed it

    @staticmethod
    def _normalize_url(url: str) -> str:
        """Accept a host, a host:port, the web console's URL or the `/logeye`
        root itself; return the `/logeye` root."""
        raw = (url or "").strip()
        if not raw:
            raise ValueError("XPLG URL is required, e.g. https://xplg.acme.com:30443")
        if "://" not in raw:
            raw = f"https://{raw}"
        parts = urlsplit(raw)
        if parts.username or parts.password:
            raise ValueError("Put the XPLG username and password in their own fields, not in the URL.")
        head, found, _ = parts.path.partition("/logeye")
        root = f"{head}/logeye" if found else f"{parts.path.rstrip('/')}/logeye"
        return urlunsplit((parts.scheme, parts.netloc, root, "", ""))

    @property
    def description(self):
        return (
            "XPLG (XpoLog) client: search and aggregate logs, and read the monitors, saved searches "
            "and dashboards built on them.\n\n" + self.system_prompt()
        )

    # ── transport ─────────────────────────────────────────────────────────────

    def _http(self) -> requests.Session:
        if self._session is None:
            self._session = pinned_session()
        return self._session

    def _request(self, method: str, path: str, *, params: Optional[dict] = None,
                 body: Optional[dict] = None, timeout: float = HTTP_TIMEOUT) -> requests.Response:
        url = f"{self.base_url}{path}"
        auth = (self.username, self.password or "") if self.username else None
        try:
            # Redirects are not followed: with security on, XPLG answers an
            # unauthenticated call with a redirect to its login page (HTTP 200).
            resp = self._http().request(method, url, params=params, json=body, auth=auth,
                                        verify=self.verify_ssl, timeout=timeout, allow_redirects=False)
        except requests.exceptions.RequestException as e:
            if is_certificate_error(e):
                raise XplgError(
                    f"XPLG's TLS certificate at {self.base_url} could not be verified. Add the "
                    "certificate authority that signed it to the server's trust store, or turn off "
                    "Verify SSL on this connection."
                ) from None
            # The message of a requests error repeats the URL, with the search
            # in it; the type says enough.
            raise XplgError(
                f"Could not reach XPLG at {self.base_url} ({type(e).__name__}). Check the URL and "
                "port (30303 for http, 30443 for https by default)."
            ) from None
        return self._checked(resp, path)

    def _checked(self, resp: requests.Response, path: str) -> requests.Response:
        status = resp.status_code
        if 300 <= status < 400:
            target = resp.headers.get("Location") or ""
            if "security" in target or "login" in target.lower():
                raise XplgError(self._auth_message(), status=401)
            raise XplgError(
                f"XPLG redirected to {target.split('?')[0]}. Use that address as the connection URL.",
                status=status)
        if status in (401, 403):
            raise XplgError(self._auth_message(status), status=status)
        if status == 404 or (status == 400 and "404" in resp.text[:60]):
            raise XplgError(
                f"XPLG has no {path} at {self.base_url}. Check the URL; this connector needs XPLG 8.",
                status=404)
        if status >= 400:
            raise XplgError(f"XPLG answered HTTP {status} for {path}: {self._error_text(resp)}", status=status)
        return resp

    def _auth_message(self, status: int = 401) -> str:
        if not self.username:
            return "XPLG requires a login: add a username and password to this connection."
        return (
            f"XPLG refused the login for '{self.username}' (HTTP {status}). Check the username and "
            "password, and that the user may see this data. XPLG locks an account after a few wrong "
            "passwords."
        )

    @staticmethod
    def _error_text(resp: requests.Response) -> str:
        try:
            return str(resp.json().get("errorMessage") or "")[:300]
        except (ValueError, AttributeError):
            return resp.text[:200]

    def _rest(self, method: str, path: str, *, params: Optional[dict] = None,
              body: Optional[dict] = None, timeout: float = METADATA_TIMEOUT) -> Any:
        """One REST call, unwrapped from XPLG's `{success, errorMessage, response}`."""
        resp = self._request(method, path, params=params, body=body, timeout=timeout)
        try:
            payload = resp.json()
        except ValueError:
            raise XplgError(
                f"XPLG answered {path} with something other than JSON. Check that the URL points at "
                "the XPLG server.", status=resp.status_code)
        if not isinstance(payload, dict):
            raise XplgError(f"XPLG answered {path} with an unexpected shape.", status=resp.status_code)
        if payload.get("success") is False:
            raise XplgError(f"XPLG refused {path}: {payload.get('errorMessage') or 'no reason given'}",
                            status=payload.get("httpStatusCode") or resp.status_code)
        return payload.get("response")

    def _check_login(self) -> str:
        """The server version, read once. Also the login check: the log
        configuration call answers a refused login with a plain server error,
        this one with 401 or 403."""
        about = self._rest("GET", "/rest/general/about") or {}
        self._login_checked = True
        return about.get("installedVersion") or ""

    # ── connection test ───────────────────────────────────────────────────────

    def test_connection(self):
        try:
            label = f"XPLG {self._check_login()}".strip()
            logs = self._logs()
            if not logs:
                return {"success": True, "message": (
                    f"Connected to {label}, but no logs are visible to this login, so every search will "
                    "come back empty. Give the user access to the folders it should read.")}
            message = f"Connected to {label} ({len(logs)} logs visible)."
            warning = self._timezone_warning()
            return {"success": True, "message": f"{message} {warning}".strip()}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def _timezone_warning(self) -> str:
        """XPLG reads absolute times in its own time zone and never says which.
        An event carries both its epoch time and that time as the server prints
        it, so a wrong setting shows as a difference between the two."""
        try:
            events = self._events("* in folder.* | first 1", DEFAULT_RANGE, 1)
        except (XplgError, ValueError):
            return ""
        for event in events or []:
            epoch = (event.get("ext") or {}).get("time")
            printed = _parse_event_date(event.get("Date"))
            if epoch is None or printed is None:
                continue
            utc = datetime.fromtimestamp(int(epoch) / 1000, tz=timezone.utc).replace(microsecond=0)
            if utc.astimezone(self._tz).replace(tzinfo=None) == printed:
                return ""
            hours = (printed - utc.replace(tzinfo=None)).total_seconds() / 3600
            return (f"Warning: the server prints times at UTC{hours:+g}, which is not the configured "
                    f"server time zone ({self.server_timezone}). Searches with a start and end will look "
                    "at the wrong hours until it is corrected.")
        return ""

    # ── search ────────────────────────────────────────────────────────────────

    def _events(self, search: str, named_range: str, limit: int,
                timeout: float = HTTP_TIMEOUT) -> Optional[List[dict]]:
        """Rows of a search over a named range; None when the server could not
        run it or found no data at all in the window."""
        payload = self._rest("POST", "/rest/search/execute", timeout=timeout, body={
            "searchQuery": search, "fixedInterval": named_range,
            "maxNumOfRecords": limit, "maxSizeInMb": MAX_RESULT_MB, "params": {}})
        if isinstance(payload, str):
            raise XplgError(f"XPLG: {payload.strip(' ;')}. Shorten the window, lower the limit, or "
                            "aggregate with `| count | group by ...`.")
        if not isinstance(payload, dict):
            return None
        return payload.get("events")

    def _csv_rows(self, search: str, start: datetime, end: datetime,
                  limit: int) -> Optional[Tuple[List[str], List[List[str]]]]:
        """Header and rows of a search over an absolute range; None as in `_events`."""
        text = self._request("GET", "/view/api/widgetAPI.jsp", params={
            "widgetId": "searchAPI", "searchQuery": search, "resultFormat": "csv",
            "maxNumOfRecords": limit,
            "startTimeFullStr": start.astimezone(self._tz).strftime(_TIME_FORMAT),
            "endTimeFullStr": end.astimezone(self._tz).strftime(_TIME_FORMAT)}).text
        state = re.search(r'<Status state="([^"]*)" token="[^"]*" numberOfResults="([^"]*)"', text)
        if not state:
            raise XplgError("XPLG's search API answered with something other than a result.")
        if state.group(1) != "OK":
            message = unescape((re.search(r"<Message>(.*?)</Message>", text, re.S) or [None, ""])[1])
            if "No result was found" in message:
                return None
            raise XplgError(f"XPLG could not run the search: {message.strip() or state.group(1)}")
        # Not parsed as XML: the rows are raw log text in one CDATA section, and
        # a log line holding "]]>" ends that section early.
        rest = text.partition("<Data><![CDATA[")[2]
        data = rest.rpartition("]]></Data>")[0]
        rows = list(csv.reader(io.StringIO(data)))
        rows = [r for r in rows if r]
        if not rows:
            if int(state.group(2) or 0) > 0:
                raise XplgError("The result is too large for XPLG to return. Shorten the window, lower "
                                "the limit, or aggregate with `| count | group by ...`.")
            return [], []
        return rows[0], rows[1:]

    def _run(self, search: str, window: "tuple", limit: int) -> pd.DataFrame:
        kind, start, end = window
        if kind == "named":
            events = self._events(search, start, limit)
            frame = None if events is None else self._events_frame(events)
        else:
            result = self._csv_rows(search, start, end, limit)
            frame = None if result is None else self._csv_frame(*result)
        if frame is None:
            self._explain_no_result(search)
            frame = pd.DataFrame()
        return frame.head(limit) if len(frame.columns) else pd.DataFrame(columns=_empty_columns(search))

    @staticmethod
    def _check_scope(search: str) -> None:
        """XPLG runs `ERROR in log.a OR log.b` as "ERROR in a, or the text log.b", so b's events
        silently go missing."""
        found = _SCOPE_JOINED_BY_WORD.search(re.sub(r'"[^"]*"', '""', search))
        if found:
            raise ValueError(
                f"`{found.group(0).strip()}` searches only {found.group(1)}: XPLG reads the second name as "
                f"text. Separate scopes with commas: `in {found.group(1)}, {found.group(2)}`. "
                "For the literal text, put it in double quotes.")

    def _explain_no_result(self, search: str) -> None:
        """Raise unless `search` is valid and the window was just empty."""
        try:
            runs = self._events(search, "allData", 1, timeout=METADATA_TIMEOUT) is not None
            if not runs and "|" in search:
                # An aggregate over nothing answers like a broken search. Its terms alone do not.
                terms = re.match(r'(?:"[^"]*"|[^"|])*', search).group(0).strip()
                runs = self._events(terms, "allData", 1, timeout=METADATA_TIMEOUT) == []
        except XplgError as e:
            raise XplgError(f"XPLG returned no result for `{search}` and could not say why ({e}).") from None
        if runs:
            return
        raise ValueError(
            f"XPLG could not run this search: {search}\n"
            "It gives no reason. Usual causes: a log, folder or AppTag name that does not exist (check "
            'the {"table": "logs"} list), `group by log` instead of `group by ext.log`, or a pipe stage '
            "XPLG does not have."
        )

    def _events_frame(self, events: Iterable[dict]) -> pd.DataFrame:
        rows, aggregated = [], False
        for event in events:
            if set(event) == {"event"}:
                aggregated = True
                rows.append(dict(event["event"] or {}))
                continue
            ext = event.get("ext") or {}
            row = {"time": ext.get("time"), "log": ext.get("log")}
            row.update((k, v) for k, v in event.items() if k not in ("ext", "Date"))
            rows.append(row)
        frame = pd.DataFrame(rows)
        if aggregated:
            return self._aggregate_frame(frame)
        if "time" in frame:
            frame["time"] = pd.to_datetime(pd.to_numeric(frame["time"], errors="coerce"), unit="ms")
        return frame

    def _csv_frame(self, header: List[str], rows: List[List[str]]) -> pd.DataFrame:
        width = len(header)
        frame = pd.DataFrame([(r + [""] * width)[:width] for r in rows], columns=header)
        # An event listing always carries its source; an aggregation never does.
        if "Log" not in header:
            return self._aggregate_frame(frame)
        dates = frame.pop("Date").map(self._event_time) if "Date" in frame else None
        frame = frame.rename(columns={"Log": "log", "Server": "server", "AppTags": "apptags"})
        if dates is not None:
            frame.insert(0, "time", pd.to_datetime(dates))
        return frame

    def _aggregate_frame(self, frame: pd.DataFrame) -> pd.DataFrame:
        frame = frame.rename(columns={"ext.log": "log", "ext.host": "server", "ext.apptag": "apptag"})
        for column in frame.columns:
            if column == "Time":
                stamps = pd.to_datetime(frame[column], format=_TIME_FORMAT, errors="coerce")
                if stamps.notna().all():
                    frame[column] = stamps.map(self._to_utc)
                continue
            numbers = pd.to_numeric(frame[column], errors="coerce")
            if len(frame) and numbers.notna().all():
                frame[column] = numbers
        return frame

    def _to_utc(self, local: datetime) -> datetime:
        return pd.Timestamp(local).to_pydatetime().replace(tzinfo=self._tz).astimezone(
            timezone.utc).replace(tzinfo=None)

    def _event_time(self, printed: str) -> Optional[datetime]:
        local = _parse_event_date(printed)
        return self._to_utc(local) if local else None

    # ── query dispatch ────────────────────────────────────────────────────────

    def execute_query(self, query) -> pd.DataFrame:
        """Run an XPLG search, or read a catalog table, and return a DataFrame.

        `query` is a bare search, or a JSON object (string or dict):
            {"search": "ERROR in log.payments | count | interval 5 minute",
             "range": "last3Hours" | "start": "2026-01-31T10:00:00Z", "end": "-10m",
             "limit": 1000}
            {"table": "monitors"}                       a catalog table
            {"monitor": "<name>", "start": "-1h"}       the search a monitor runs
            {"saved_search": "<name>", "range": "..."}  a saved search
            {"dashboard": "<app>/<dashboard>"}          a dashboard's widgets
        """
        spec = self._parse_spec(query)
        limit = self._limit(spec.get("limit"))
        if spec.get("table"):
            return self._catalog_frame(str(spec["table"]).strip()).head(limit)
        if spec.get("dashboard"):
            return self._dashboard_frame(str(spec["dashboard"])).head(limit)
        search = str(self._search_text(spec)).strip()
        if spec.get("pipe"):
            search = f"{search} | {str(spec['pipe']).strip().lstrip('|').strip()}"
        self._check_scope(search)
        return self._run(search, self._window(spec), limit)

    @staticmethod
    def _parse_spec(query) -> dict:
        if isinstance(query, dict):
            spec = query
        else:
            text = str(query or "").strip()
            if not text.startswith("{"):
                spec = {"search": text}
            else:
                try:
                    spec = json.loads(text)
                except json.JSONDecodeError as e:
                    raise ValueError(f"XPLG query is not valid JSON: {e}. A bare search needs no JSON.")
        unknown = sorted(set(spec) - _SPEC_KEYS)
        if unknown:
            raise ValueError(f"Unknown XPLG query key(s): {', '.join(unknown)}. Allowed: "
                             f"{', '.join(sorted(_SPEC_KEYS))}.")
        targets = [k for k in ("search", "query", "table", "saved_search", "monitor", "dashboard") if spec.get(k)]
        if len(targets) != 1:
            raise ValueError('An XPLG query needs exactly one of "search", "table", "monitor", '
                             '"saved_search" or "dashboard".')
        return spec

    @staticmethod
    def _limit(value) -> int:
        if value is None:
            return DEFAULT_LIMIT
        try:
            limit = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"limit must be a whole number, got {value!r}.")
        if limit < 1:
            raise ValueError("limit must be at least 1.")
        return min(limit, MAX_ROWS)

    def _search_text(self, spec: dict) -> str:
        inline = spec.get("search") or spec.get("query")
        if inline:
            return inline
        kind, rows = (("monitor", self._monitors) if spec.get("monitor") else ("saved_search", self._saved_searches))
        prefix = MONITOR_PREFIX if kind == "monitor" else SAVED_SEARCH_PREFIX
        wanted = str(spec[kind]).removeprefix(prefix).strip()
        found = [r for r in rows() if r["name"] == wanted]
        if not found or not found[0]["search"]:
            raise ValueError(f"XPLG has no {kind.replace('_', ' ')} named '{wanted}' with a search.")
        return found[0]["search"]

    def _window(self, spec: dict) -> tuple:
        """("named", range, None) or ("absolute", start, end) in aware datetimes."""
        named = spec.get("range")
        if named and (spec.get("start") or spec.get("end")):
            raise ValueError('Give either "range" or "start"/"end", not both.')
        now = datetime.now(timezone.utc)
        if spec.get("start") or spec.get("end"):
            if not spec.get("start"):
                raise ValueError('"end" needs a "start".')
            start = self._moment(spec["start"], now)
            end = self._moment(spec.get("end") or "now", now)
            if start >= end:
                raise ValueError(f"start ({start.isoformat()}) must be before end ({end.isoformat()}).")
            return "absolute", start, end
        key = str(named or DEFAULT_RANGE).strip().lower()
        if key in _COMPUTED_RANGES:
            return "absolute", now - _COMPUTED_RANGES[key], now
        if key not in _RANGE_BY_LOWER:
            raise ValueError(
                f"Unknown range '{named}'. Use one of {', '.join(_NAMED_RANGES)}, or a "
                '"start" such as "-2h" with an optional "end".')
        return "named", _RANGE_BY_LOWER[key], None

    @staticmethod
    def _moment(value, now: datetime) -> datetime:
        """now, -<n>m/h/d/w, epoch milliseconds, or ISO 8601 (UTC when it names no zone)."""
        text = str(value).strip()
        if text.lower() == "now":
            return now
        relative = _RELATIVE.fullmatch(text)
        if relative:
            return now - timedelta(**{_RELATIVE_UNIT[relative.group(2).lower()]: int(relative.group(1))})
        if re.fullmatch(r"\d{12,}", text):
            return datetime.fromtimestamp(int(text) / 1000, tz=timezone.utc)
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"Could not read the time '{value}'. Use ISO 8601 (2026-01-31T10:00:00Z), "
                             '"now", or an offset such as "-3h".')
        return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)

    # ── catalog objects ───────────────────────────────────────────────────────

    def _logs(self) -> List[dict]:
        """One request describes every log: path, parsing pattern, files."""
        if not self._login_checked:
            self._check_login()
        text = self._request("GET", "/restapi/logs-configuration",
                             params={"sourceQuery": "folder.*"}, timeout=METADATA_TIMEOUT).text
        logs = []
        for line in text.splitlines():
            if not line.startswith("Log | "):
                continue
            # The pattern can itself contain " | ", so fields are taken from
            # both ends and the middle is what is left.
            parts = line.split(" | ")
            if len(parts) < 13:
                continue
            head, tail = parts[1:7], parts[-5:]
            clean = [None if v.strip() in ("", "null") else v.strip() for v in (*head, *tail)]
            log_id, name, desc, path, apptags, policy, files, account, _charset, zone, drop = clean
            path = (path or name or "").removeprefix("ROOT->").replace("->", "/")
            logs.append({
                "name": name, "id": log_id, "path": path, "folder": path.rpartition("/")[0],
                "description": desc, "apptags": apptags, "collection_policy": policy,
                "pattern": " | ".join(parts[7:-5]).strip() or None, "files": files, "account": account,
                "timezone": zone, "filter_query": drop,
            })
        return logs

    def _log_columns(self) -> List[dict]:
        return [{"log": log["name"], "path": log["path"], "column": name, "type": kind, "position": i}
                for log in self._logs() for i, (name, kind, _) in enumerate(_pattern_columns(log["pattern"]))]

    def _folders(self) -> List[dict]:
        tree = self._rest("GET", "/restapi/folders-and-logs-configuration", params={"sourceQuery": "folder.*"})
        rows: List[dict] = []

        def walk(node: dict, path: str) -> None:
            for child in node.get("children") or []:
                if child.get("type") != "Module":
                    continue
                here = f"{path}/{child.get('name')}" if path else str(child.get("name"))
                rows.append({"path": here, "name": child.get("name"), "id": child.get("id"),
                             "description": child.get("description") or None,
                             "logs": sum(1 for c in child.get("children") or [] if c.get("type") == "Log")})
                walk(child, here)

        walk(tree or {}, "")
        return rows

    def _apptags(self) -> List[dict]:
        rows = _table_rows(self._rest("GET", "/rest/apptags", params={"viewType": "table"}))
        return [{"name": r.get("name"), "id": r["id"], "description": r.get("description") or None} for r in rows]

    def _hosts(self) -> List[dict]:
        payload = self._rest("GET", "/rest/admin/hosts") or {}
        return [{"name": i.get("name"), "id": i.get("id")} for i in payload.get("items") or []]

    def _saved_searches(self) -> List[dict]:
        return [{"name": r.get("name"), "id": r["id"], "description": r.get("description") or None,
                 "search": r.get("searchTerm") or None, "time_range": r.get("timeRange") or None}
                for r in _table_rows(self._rest("GET", "/rest/saved-search"))]

    def _monitors(self) -> List[dict]:
        payload = self._rest("GET", "/rest/monitors", params={"viewType": "tableTree", "detailed": "true"}) or {}
        fields = [h.get("fieldName") for h in payload.get("headers") or []]
        rows: List[dict] = []

        def walk(node: dict, group: str) -> None:
            for child in node.get("children") or []:
                data = child.get("data") or {}
                if data.get("type") == "monitorGroup" or child.get("children"):
                    walk(child, f"{group}/{data.get('name')}".strip("/"))
                    continue
                cells = _cells(fields, data.get("cells"))
                rows.append({"name": data.get("name"), "id": child.get("id"), "type": data.get("type"),
                             "group": group or None, "search": cells.get("details") or None,
                             "schedule": cells.get("schedule") or None, "apptags": cells.get("apptags") or None,
                             "last_status": cells.get("lastExecution") or None})

        walk(payload.get("data") or {}, "")
        return rows

    def _apps(self) -> List[dict]:
        payload = self._rest("GET", "/rest/applications/get-data/get-apps-list") or {}
        return payload.get("appsList") or []

    def _dashboards(self) -> List[dict]:
        rows = []
        for app in self._apps():
            detail = self._rest("POST", "/rest/applications/get-data/get-app-details",
                                body={"appId": app["id"], "appDeployId": app["id"]}) or {}
            for board in (detail.get("app") or {}).get("dashboards") or []:
                rows.append({"app": app.get("name"), "dashboard": board.get("name"), "title": board.get("title"),
                             "app_id": app["id"], "dashboard_id": board.get("id")})
        return rows

    def _widgets(self, board: dict) -> List[dict]:
        detail = self._rest("POST", "/rest/applications/get-data/get-dashboard-details", body={
            "appId": board["app_id"], "appDeployId": board["app_id"],
            "dashboardId": board["dashboard_id"]}) or {}
        rows = []
        for column in detail.get("columns") or []:
            for gadget in column.get("gadgets") or []:
                header = gadget.get("header") or {}
                rows.append({"app": board["app"], "dashboard": board["dashboard"],
                             "widget": header.get("xplg_title") or gadget.get("id"),
                             "type": gadget.get("gadgetType"), "search": _find_search(gadget),
                             "range": header.get("timeinfo")})
        return rows

    def _dashboard_widgets(self) -> List[dict]:
        return [row for board in self._dashboards()[:MAX_KNOWLEDGE_OBJECTS] for row in self._widgets(board)]

    def _collection_status(self) -> List[dict]:
        resp = self._request("GET", "/message/messageJsonApi.jsp", timeout=METADATA_TIMEOUT, params={
            "api": "collectedDataInfo", "type": "Folders", "timeFrame": "last24Hours", "detailsLevel": "Detailed"})
        try:
            data = (resp.json().get("data") or {}).get("collectionData") or []
        except (ValueError, AttributeError):
            raise XplgError("XPLG's collection report was not readable.")
        return [{"folder": str(r.get("Folders") or "").replace(",", "/"), "total_logs": r.get("totalLogs"),
                 "collected_logs": r.get("collectedLogs"),
                 "uncollected_logs": "; ".join(str(u.get("path") or "").replace(",", "/")
                                               for u in r.get("unCollectedLogsData") or []) or None}
                for r in data]

    def _system_health(self) -> List[dict]:
        payload = self._rest("GET", "/rest/admin/overview/systemhealth") or {}
        rows = [{"name": s.get("name"), "severity": s.get("severityDisplayName"), "last_updated": s.get("lut")}
                for s in payload.get("statuses") or []]
        if payload.get("storageSeverity"):
            rows.append({"name": f"Storage ({payload.get('storageUsedMsg')}, {payload.get('storageFreeMsg')} free)",
                         "severity": payload["storageSeverity"], "last_updated": None})
        return rows

    def _catalog_frame(self, name: str) -> pd.DataFrame:
        if name.startswith(LOG_PREFIX):
            raise ValueError(f"'{name}' is a log: search it with `* in log.{name.rpartition('/')[2] or name}`.")
        if name not in _CATALOG:
            raise ValueError(f"Unknown XPLG table '{name}'. Available: {', '.join(_CATALOG)}.")
        rows = getattr(self, f"_{name}")()
        return pd.DataFrame(rows, columns=[c for c, _, _ in _CATALOG[name][1]])

    def _dashboard_frame(self, ref: str) -> pd.DataFrame:
        app, _, name = ref.removeprefix(DASHBOARD_PREFIX).partition("/")
        for board in self._dashboards():
            if (board["app"], board["dashboard"]) == (app, name):
                return pd.DataFrame(self._widgets(board), columns=[c for c, _, _ in _CATALOG["dashboard_widgets"][1]])
        raise ValueError(f"XPLG has no dashboard '{ref}'. Names are <app>/<dashboard>.")

    # ── schema discovery ──────────────────────────────────────────────────────

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> List[Table]:
        self._unread = {}
        logs = self._logs()
        volumes = self._volumes()
        # Two logs can share a name; a search by name then reads both.
        shared = {n for n in (log["name"] for log in logs) if sum(1 for o in logs if o["name"] == n) > 1}
        ranked = sorted(logs, key=lambda log: -volumes.get(log["name"], 0))
        tables = [self._catalog_table(name) for name in _CATALOG]
        for i, log in enumerate(discovery_items(ranked, "logs", label=lambda item: item["path"])):
            volume = volumes.get(log["name"], 0)
            sample = self._sample(log["name"]) if volume and i < max(0, self.max_sampled_logs) else []
            tables.append(self._log_table(log, volume, sample, log["name"] in shared))
        tables += self._knowledge(MONITOR_PREFIX, self._monitor_tables)
        tables += self._knowledge(SAVED_SEARCH_PREFIX, self._saved_search_tables)
        tables += self._knowledge(DASHBOARD_PREFIX, self._dashboard_tables)
        return tables

    def _knowledge(self, prefix: str, build) -> List[Table]:
        """Tables of one kind of object. A login that may not read it simply
        has none; any other failure is reported as a part left unread."""
        kind = prefix.removesuffix("::")
        try:
            return build()
        except IndexingCancelled:
            raise
        except XplgError as e:
            if e.status in (401, 403, 404):
                logger.info("XPLG %s objects are not readable by this login: %s", kind, e)
                return []
            reason = str(e)
        except Exception as e:             # an answer in a shape not seen before
            logger.warning("XPLG %s objects could not be read", kind, exc_info=True)
            reason = f"unexpected answer ({type(e).__name__})"
        self._unread[kind] = reason
        return []

    def unindexed_table_prefixes(self) -> List[str]:
        """Kinds of object the last crawl could not read: a refresh keeps the
        tables an earlier one published for them, and refreshes the rest."""
        return sorted(self._unread)

    def index_stats(self) -> dict:
        unreadable = [{"datasetName": kind, "reason": reason} for kind, reason in sorted(self._unread.items())]
        return {"unreadable_datasets": unreadable, "unreadable_dataset_count": len(unreadable)} if unreadable else {}

    def _volumes(self) -> Dict[str, int]:
        """Events per log in the sample window: ranks which logs to sample."""
        try:
            events = self._events("* in folder.* | count | group by ext.log", SAMPLE_WINDOW, MAX_ROWS) or []
            return {e["event"]["ext.log"]: int(float(e["event"]["Count"])) for e in events
                    if isinstance(e.get("event"), dict) and e["event"].get("ext.log")}
        except (XplgError, KeyError, TypeError, ValueError) as e:
            logger.warning("XPLG log volumes are unavailable, logs will not be sampled: %s", e)
            return {}

    def _sample(self, log_name: str) -> List[dict]:
        try:
            events = self._events(f"* in log.{log_name} | last {SAMPLE_EVENTS}", SAMPLE_WINDOW, SAMPLE_EVENTS)
        except XplgError as e:
            logger.info("XPLG sample of %s failed: %s", log_name, e)
            return []
        return [e for e in events or [] if set(e) != {"event"}]

    def get_schema(self, table_name: str) -> Table:
        if table_name in _CATALOG:
            return self._catalog_table(table_name)
        if table_name.startswith(LOG_PREFIX):
            logs = self._logs()
            for log in logs:
                if f"{LOG_PREFIX}{log['path']}" == table_name:
                    shared = sum(1 for o in logs if o["name"] == log["name"]) > 1
                    return self._log_table(log, None, self._sample(log["name"]), shared)
        for prefix, build in ((MONITOR_PREFIX, self._monitor_tables), (SAVED_SEARCH_PREFIX, self._saved_search_tables),
                              (DASHBOARD_PREFIX, self._dashboard_tables)):
            if table_name.startswith(prefix):
                for table in build():
                    if table.name == table_name:
                        return table
        raise ValueError(f"Unknown XPLG table '{table_name}'.")

    @staticmethod
    def _catalog_table(name: str) -> Table:
        desc, columns, fks = _CATALOG[name]
        built = [TableColumn(name=c, dtype=t, description=d) for c, t, d in columns]
        by_name = {c.name: c for c in built}
        text = f'{desc} Read with {{"table": "{name}"}}.'
        return Table(
            name=name, description=text, columns=built, metadata_json={"xplg": {"kind": "catalog", "description": text}},
            pks=[by_name["id"]] if "id" in by_name else [],
            fks=[ForeignKey(column=by_name[c], references_name=t,
                            references_column=TableColumn(name=rc, dtype="str")) for c, t, rc in fks])

    @staticmethod
    def _log_table(log: dict, volume: Optional[int], sample: List[dict], shared: bool) -> Table:
        columns = [
            TableColumn(name="time", dtype="datetime", description="Event time, in UTC"),
            TableColumn(name="log", dtype="str", description="Source log; group by it as ext.log"),
        ]
        known = set()
        for name, kind, values in _pattern_columns(log["pattern"]):
            known.add(name)
            if kind == "date":
                continue          # returned as `time`
            columns.append(TableColumn(name=name, dtype=_FIELD_DTYPE.get(kind, "str"),
                                       description=_column_note(name, values, sample)))
        # Fields XPLG extracts from JSON or key=value content are in no pattern.
        extra = sorted({k for e in sample for k in e if k not in ("ext", "Date") and k not in known})
        columns += [TableColumn(name=n, dtype="str", description=_column_note(n, [], sample)) for n in extra]
        desc = [f"Log '{log['name']}' in folder '{log['folder'] or '/'}'. Search with `in log.{log['name']}`."]
        if log["description"]:
            desc.append(f"{log['description']}.")
        if volume is not None:
            desc.append(f"{volume:,} events in the last 7 days." if volume else "No events in the last 7 days.")
        if log["apptags"]:
            desc.append(f"AppTags: {log['apptags']}.")
        if log["files"]:
            desc.append(f"Files: {log['files'][:200]}.")
        if log["filter_query"]:
            desc.append(f"Events matching `{log['filter_query']}` are filtered at collection.")
        if shared:
            desc.append("Another log has the same name, and `in log.` reads both: narrow by folder.")
        # The catalog keeps a table's metadata but not its description.
        text = " ".join(desc)
        return Table(name=f"{LOG_PREFIX}{log['path']}", description=text, columns=columns, pks=[], fks=[],
                     metadata_json={"xplg": {"kind": "log", "description": text, "name": log["name"],
                                             "path": log["path"], "pattern": log["pattern"], "events_7d": volume}})

    @staticmethod
    def _object_table(prefix: str, name: str, desc: str, meta: dict, columns: Optional[list] = None) -> Table:
        return Table(name=f"{prefix}{name}", description=desc, columns=columns or [], pks=[], fks=[],
                     metadata_json={"xplg": {**meta, "description": desc}})

    def _monitor_tables(self) -> List[Table]:
        tables = []
        for m in self._monitors()[:MAX_KNOWLEDGE_OBJECTS]:
            if not m["search"]:
                continue
            desc = (f"Monitor the team alerts on. Search: `{_shorten(m['search'])}`."
                    + (f" Runs {m['schedule'].lower()}." if m["schedule"] else "")
                    + f' Run it with {{"monitor": "{m["name"]}", "start": ..., "end": ...}}; its alert history '
                      f"is `* in log.{m['name']} Monitor Alerts`.")
            tables.append(self._object_table(MONITOR_PREFIX, m["name"], desc, {"kind": "monitor", **m}))
        return tables

    def _saved_search_tables(self) -> List[Table]:
        tables = []
        for s in self._saved_searches()[:MAX_KNOWLEDGE_OBJECTS]:
            if not s["search"]:
                continue
            desc = ((f"{s['description']}. " if s["description"] else "")
                    + f"Saved search: `{_shorten(s['search'])}`. Run it with "
                      f'{{"saved_search": "{s["name"]}", "start": ..., "end": ...}}, adding "pipe" to aggregate.')
            tables.append(self._object_table(SAVED_SEARCH_PREFIX, s["name"], desc, {"kind": "saved_search", **s}))
        return tables

    def _dashboard_tables(self) -> List[Table]:
        tables = []
        for board in discovery_items(self._dashboards()[:MAX_KNOWLEDGE_OBJECTS], "dashboards",
                                     label=lambda item: item["dashboard"]):
            widgets = self._widgets(board)
            columns = [TableColumn(name=str(w["widget"]), dtype=w["type"],
                                   description=f"Search: {_shorten(w['search'])}" if w["search"] else None)
                       for w in widgets]
            title = f" {board['title']}" if board["title"] and board["title"] != board["dashboard"] else ""
            ref = f"{board['app']}/{board['dashboard']}"
            tables.append(self._object_table(
                DASHBOARD_PREFIX, ref,
                f"Dashboard of the '{board['app']}' application.{title} Columns are its widgets. "
                f'List them with {{"dashboard": "{ref}"}}.', {"kind": "dashboard", **board}, columns))
        return tables

    # ── prompts ───────────────────────────────────────────────────────────────

    def prompt_schema(self):
        return ServiceFormatter(self.get_schemas()).table_str

    def system_prompt(self):
        return """
        ## XPLG (XpoLog) Integration
        `execute_query(query)` takes an XPLG search, alone or in a JSON object that sets the window:

        ```json
        {"search": "ERROR in log.payments | count | group by Host", "range": "last3Hours", "limit": 1000}
        {"search": "timeout in folder.shop", "start": "2026-01-31T10:00:00Z", "end": "2026-01-31T10:30:00Z"}
        ```

        TIME
        - `range`: last15Minutes, last30Minutes, last60Minutes, last3Hours, last12Hours, last24Hours
          (default), last7Days, last14Days, last1Months, last6Months, currentDay, previousDay,
          currentWeek, previousWeek, allData.
        - or `start` with optional `end`: ISO 8601 (UTC unless it names an offset), "now", or an offset
          such as "-90m", "-3h", "-2d". Never write a time inside the search text.
        - The `time` column, and `Time` in an interval, come back as datetimes in UTC.

        SEARCH: `<terms> in <scope> | <function> | <group> | <view>`
        - Terms: words, AND / OR / NOT with parentheses, wildcards * and ?, "double quotes" for an exact
          phrase or a value holding any of ( ) = and or not in * ?. `*` alone matches everything.
        - Column terms: `Level=ERROR`, `Message contains timeout`. Column names come from the table.
        - Scope: `in log.<name>`, `in folder.<name>`, `in apptag.<name>`, `in host.<name>`; `*` works in
          a name (`log.pay*`). Use the log's NAME, never the `log::` table name. Always give a scope.
          Several scopes take COMMAS, `in log.a, log.b`, never OR.
        - Functions: `| count`, `| max COL`, `| min COL`, `| avg COL`, `| sum COL`. One per search.
        - Groups: `| group by COL1,COL2` and `| interval 5 minute` (minute, hour, day, week, month).
          Group by source with `ext.log` or `ext.server`; plain `log` is not a column and fails.
        - Views: `| order by Count DESC`, `| first 20`, `| last 20`, `| display only COL1,COL2`.
        - Do not pipe after `in search.<name>`: XPLG ignores the pipe. Use {"saved_search": ..., "pipe": ...}.

        ROWS
        - Events come back OLDEST first, at most `limit` (default 1000, max 50000). If
          `len(df) == limit` there is more: aggregate, narrow the window, or use `| last N`.
        - Event columns are strings: convert with pd.to_numeric. Aggregates are already numbers, named
          Count, Max, Min, Avg, Sum. Many values sit inside the message text: extract them in pandas.

        OTHER QUERIES
        - {"table": "logs"}, also log_columns, folders, apptags, hosts, monitors, saved_searches,
          dashboards, dashboard_widgets, collection_status, system_health.
        - {"monitor": "<name>"}, {"saved_search": "<name>"} run that object's search; add a window and
          optionally "pipe": "count | interval 5 minute". {"dashboard": "<app>/<name>"} lists widgets.

        ROOT CAUSE ANALYSIS
        1. Onset: count errors in the widest relevant folder, `| interval 1 minute | group by ext.log`.
           The log whose errors start FIRST is upstream; the loudest log is usually a symptom.
        2. Read the first errors of that log, then everything in it (`*`, not only errors) for a few
           minutes before: warnings that precede the first error often name the cause.
        3. Follow an id shared by the logs (`<trace id> in folder.<name>`) to confirm the direction, and
           look for the dependency an error message names.
        4. Look for changes (deploy, restart, config) before the onset, and check that their timing and
           their component fit before blaming one. Say so when they do not.
        5. Check when the errors stopped and what happened just before: a fix confirms the cause.
        6. An empty log is not a healthy log: check collection_status.

        ```python
        df = client.execute_query({"search": "(ERROR or FATAL) in folder.shop | count | interval 1 minute | group by ext.log", "start": "-3h"})
        df = client.execute_query({"search": "* in log.orders-db", "start": "2026-01-31T10:00:00Z", "end": "2026-01-31T10:10:00Z"})
        df = client.execute_query({"table": "monitors"})
        ```
        """


# ── parsing helpers ───────────────────────────────────────────────────────────

def _empty_columns(search: str) -> List[str]:
    """The columns `search` returns when it matches something."""
    search = re.sub(r'"[^"]*"', '""', search)
    function, group = _AGGREGATE.search(search), _GROUP_BY.search(search)
    if not function:
        return ["time", "log"]
    groups = [g.strip().removeprefix("ext.") for g in group.group(1).split(",")] if group else []
    time = ["Time"] if re.search(r"\|\s*interval\b", search, re.IGNORECASE) else []
    return time + groups + [function.group(1).capitalize()]


def _parse_event_date(printed) -> Optional[datetime]:
    """`Thu Dec 31 21:20:00 UTC 2026` as the wall-clock time it prints."""
    match = _EVENT_DATE.fullmatch(str(printed or "").strip())
    if not match:
        return None
    try:
        return datetime.strptime(f"{match.group(2)} {match.group(1)}", "%Y %b %d %H:%M:%S")
    except ValueError:
        return None


def _pattern_columns(pattern: Optional[str]) -> List[Tuple[str, str, List[str]]]:
    """(name, field type, listed values) of each column a parsing pattern defines."""
    columns: List[Tuple[str, str, List[str]]] = []
    position = 0
    for kind, spec in _PATTERN_FIELD.findall(pattern or ""):
        if kind.lower() in _LAYOUT_FIELDS:
            continue
        position += 1
        name, _, options = (spec or "").partition(",")
        name = name.strip() or f"Text {position}"
        values = []
        if kind.lower() == "priority":
            values = [v for v in options.rpartition(",")[2].split(";") if v]
        if name not in (c[0] for c in columns):
            columns.append((name, kind.lower(), values))
    return columns


def _column_note(name: str, listed: List[str], sample: List[dict]) -> Optional[str]:
    """The values a column takes, when they are few enough to be a category."""
    seen = [str(e[name]) for e in sample if e.get(name) not in (None, "")]
    distinct = sorted(set(seen))
    notes = []
    if listed:
        notes.append("Values: " + ", ".join(listed[:MAX_VALUES_SHOWN]))
    if distinct and len(distinct) <= MAX_VALUES_SHOWN and len(seen) >= 2 * len(distinct) \
            and all(len(v) <= 60 for v in distinct):
        notes.append("Recent values: " + ", ".join(distinct))
    return ". ".join(notes) or None


def _cells(fields: List[Optional[str]], cells: Optional[list]) -> Dict[str, Any]:
    """One row of an XPLG UI table, by field name."""
    row = {}
    for field, cell in zip(fields, cells or []):
        value = (cell or {}).get("value")
        row[field] = ", ".join(str(v) for v in value) if isinstance(value, list) else value
    return row


def _table_rows(payload: Optional[dict]) -> List[dict]:
    payload = payload or {}
    fields = [h.get("fieldName") for h in payload.get("headers") or []]
    return [{**_cells(fields, row.get("cells")), "id": row.get("id")} for row in payload.get("data") or []]


def _find_search(node: Any) -> Optional[str]:
    """The search a widget runs, wherever its type keeps it."""
    if isinstance(node, dict):
        for key in ("searchQuery", "searchTerm", "query"):
            value = node.get(key)
            if isinstance(value, dict):
                value = value.get("value")
            if isinstance(value, str) and value.strip():
                return value.strip()
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            found = _find_search(item) if isinstance(item, (dict, list)) else None
            if found:
                return found
    return None


def _shorten(text: Optional[str]) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= SEARCH_DESC_MAX else text[:SEARCH_DESC_MAX] + "…"
