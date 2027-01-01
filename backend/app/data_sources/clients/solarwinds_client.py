"""SolarWinds Platform (Orion) data source client.

Talks to the SolarWinds Information Service (SWIS) REST endpoint of a
self-hosted SolarWinds Platform server (`https://<host>:17774/SolarWinds/
InformationService/v3/Json/Query`). The query language is **SWQL**: read-only,
SQL-like, over entities (`Orion.Nodes`) rather than tables, with navigation
properties (`n.Interfaces.Caption`) that join related entities by themselves.

SWIS writes only through other endpoints (Invoke, Create, Update, Delete). This
client knows a single URL, the Query one, so it has no way to change anything.
It also sees only what the SolarWinds account sees: SWIS applies that account's
limitations to every query.

Schema discovery reads SWIS's own metadata (`Metadata.Entity`, `.Property`,
`.Relationship`), so it covers whichever products are installed, and their
custom properties, without a list of versions here:

  1. Every readable entity is a candidate (a full install has about 2,000).
  2. Entities that hold no rows are left out, except the ones an investigation
     starts from (`_CORE`): no active alert today is an answer, not an absence.
  3. Columns carry the server's own summary, unit and allowed values;
     relationships give primary keys, foreign keys and navigation properties.
  4. Numeric codes are explained with the server's own lookups: status names,
     event types, audit actions, installed products, custom property values.

Entities left out stay queryable: the prompt tells the agent how to find any of
them in `Metadata.Entity`.

One table is this client's own: `timeline` merges events, alerts, the audit log
and configuration diffs on one UTC clock.
"""
import difflib
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import pandas as pd
import requests

from app.ai.code_execution.sql_guard import ReadOnlyViolation
from app.ai.prompt_formatters import ForeignKey, ServiceFormatter, Table, TableColumn
from app.core.egress import is_certificate_error, pinned_session, verify_ssl_flag
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import discovery_items, discovery_progress

logger = logging.getLogger(__name__)

DEFAULT_PORT = 17774            # 17778 on Orion Platform 2022.4 and earlier
QUERY_PATH = "/SolarWinds/InformationService/v3/Json/Query"
MAX_ROWS = 50_000               # hard cap per execute_query
MAX_RESPONSE_BYTES = 200 * 1024 * 1024
HTTP_TIMEOUT = 180              # seconds per query
PROBE_TIMEOUT = 15              # seconds to learn whether an entity holds rows
PROBE_BUDGET = 240              # seconds for all of those probes together
PROBE_WORKERS = 8
PROPERTY_CHUNK = 40             # entities per Metadata.Property query
DEFAULT_MAX_ENTITIES = 500
MAX_ALERT_TABLES = 300
MAX_TIMELINE_ROWS = 2000        # per source
MAX_TIMELINE_CONFIGS = 25
MAX_CONFIG_LINES = 60
MAX_LINKS_SHOWN = 25
MAX_CODES_SHOWN = 80
MAX_VALUES_SHOWN = 12
MAX_CUSTOM_PROPERTIES = 25
ALERT_PREFIX = "alert::"

# Where an investigation starts: always in the catalog when the server has the
# entity, rows or not, and listed first. The note adds what the server's own
# metadata does not say.
_CORE: Dict[str, str] = {
    "Orion.Nodes": "Every monitored device and server, with its current status, latency, packet loss, CPU and memory.",
    "Orion.NodesCustomProperties": "Site-specific fields of a node (site, owner, environment). Reach them as n.CustomProperties.<name>.",
    "Orion.NodeIPAddresses": "All addresses of a node. Use it to find the node behind an IP in a log or an error.",
    "Orion.AlertActive": "Alerts firing now. Join AlertObjects for the object, and through it AlertConfigurations for the name and severity.",
    "Orion.AlertHistory": "What happened to each alert. EventType is usually 0 triggered, 1 reset, 2 acknowledged.",
    "Orion.AlertObjects": "The object an alert is about, linking active alerts and history to alert definitions and nodes.",
    "Orion.AlertConfigurations": "Alert definitions.",
    "Orion.AlertSuppression": "Objects whose alerts are muted for a period: the reason an outage raised no alert.",
    "Orion.Events": "Platform event log: status changes, reboots, interface flaps, alerts. The timeline of an incident.",
    "Orion.EventTypes": "Names of the EventType codes.",
    "Orion.AuditingEvents": "Who changed what in SolarWinds (unmanaged a node, edited an alert).",
    "Orion.AuditingActionTypes": "Names of the ActionTypeID codes.",
    "Orion.NetObjectDowntime": "Periods an object was down, with start and end.",
    "Orion.StatusInfo": "Names of the Status codes.",
    "Orion.ResponseTime": "History of node latency, packet loss and availability.",
    "Orion.CPULoad": "History of node CPU and memory.",
    "Orion.Volumes": "Disks and memory volumes, with current usage.",
    "Orion.VolumeUsageHistory": "History of volume space: shows when a disk filled up.",
    "Orion.VolumePerformanceHistory": "History of disk queue length, reads and writes.",
    "Orion.NPM.Interfaces": "Network interfaces, with status, traffic, utilisation and errors.",
    "Orion.NPM.InterfaceTraffic": "History of interface traffic and utilisation.",
    "Orion.NPM.InterfaceErrors": "History of interface errors and discards.",
    "Orion.TopologyConnections": "Layer 2 and 3 links between nodes: what sits upstream of a failing device.",
    "Orion.Dependencies": "Parent and child objects: a child is reported unreachable, not down, when its parent fails.",
    "Orion.Container": "Groups (business services, sites) with a rolled-up status.",
    "Orion.ContainerMembers": "Members of each group.",
    "Orion.Engines": "Polling engines. A stalled engine makes healthy nodes look silent.",
    "Orion.Thresholds": "Warning and critical thresholds with the current value of each.",
    "Orion.InstalledModule": "Installed SolarWinds products and versions.",
    "Orion.APM.Application": "Monitored applications (SAM), with their status.",
    "Orion.APM.Component": "Components of an application: a process, service, port or script.",
    "Orion.APM.CurrentStatistics": "Latest measurement and error message of each component.",
    "Orion.APM.CurrentComponentStatus": "Latest status and error of each component.",
    "Orion.APM.ComponentStatus": "History of component availability.",
    "Orion.APM.ApplicationTcpConnection": "Observed connections between applications: which service calls which.",
    "Orion.HardwareHealth.HardwareItem": "Fans, power supplies, temperature and other hardware sensors.",
    "Orion.VIM.VirtualMachines": "Virtual machines, with host, CPU ready, latency and snapshots.",
    "Orion.VIM.Hosts": "Virtualization hosts.",
    "Orion.VIM.Clusters": "Virtualization clusters.",
    "Orion.VIM.Datastores": "Datastores, with free space, IOPS and latency.",
    "Orion.OLM.LogEntry": "Collected syslog, traps and Windows events.",
    "Orion.OLM.LogEntryType": "Log source types.",
    "NCM.ConfigArchive": "Downloaded device configurations: compare the last two of a device to see what changed.",
    "NCM.Nodes": "Devices under configuration management. CoreNodeID is Orion.Nodes.NodeID.",
    "Metadata.Entity": "Every entity of this server, including those not listed here. Search it by FullName or Summary.",
    "Metadata.Property": "Every property of every entity: filter by EntityName before querying an entity not listed here.",
    "Metadata.Relationship": "Every relationship between entities, with the key columns on each side.",
}

# Presentation-only properties: still queryable, not worth a column.
_UI_PROPERTIES = frozenset({
    "Image", "StatusLED", "StatusIcon", "StatusIconHint", "ModernIcon", "Icon", "VendorIcon",
    "AncestorDetailsUrls", "InstanceType", "InstanceSiteId", "OrionIdPrefix", "OrionIdColumn",
    "GroupStatus", "VolumeTypeIcon", "InterfaceIcon", "AdminStatusLED", "OperStatusLED",
})
_NOISE_ENTITY = re.compile(r"(WebUri|\.Dashboard|Dashboard|_Anomalies|Indication)$")

# SWIS returns device credentials (SNMP community strings, login passwords) as
# plain properties. They answer no question asked of a data tool.
_SECRET_PROPERTY = re.compile(
    r"^(RW|RO)?Community(ReadWrite|ReadOnly|String)?$"
    r"|(Password|Passphrase|EncryptPass|AuthPass|SharedSecret|PrivateKey|PrivKey|AuthKey|LicenseKey)$",
    re.IGNORECASE,
)
_COMMENT_OR_LITERAL = re.compile(r"(--[^\n]*|/\*.*?\*/)|'(?:[^']|'')*'", re.S)
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")

_DTYPES = {
    "System.String": "str", "System.Char": "str", "System.Guid": "str", "System.Uri": "str", "System.Type": "str",
    "System.Boolean": "bool", "System.DateTime": "datetime",
    "System.Byte": "int", "System.SByte": "int", "System.Int16": "int", "System.UInt16": "int",
    "System.Int32": "int", "System.UInt32": "int", "System.Int64": "int", "System.UInt64": "int",
    "System.Single": "float", "System.Double": "float", "System.Decimal": "float",
}
# Times SolarWinds keeps in UTC. Converting one again gives a plausible time that is hours off.
_UTC_CONVERTED_AGAIN = re.compile(
    r"\bTOUTC\s*\(\s*(?:\w+\.)*(TriggeredDateTime|AcknowledgedDateTime|LastTriggeredDateTime|\w+Utc)\s*\)", re.I)
_ALERT_HISTORY_TIME = re.compile(r"\bTOUTC\s*\(\s*(?:\w+\.)*TimeStamp\s*\)", re.I)
_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})?")
_COMMON_STATUSES = frozenset({
    "Unknown", "Up", "Down", "Warning", "Shutdown", "Testing", "Unmanaged", "Unplugged",
    "Unreachable", "Critical", "Undefined", "Disabled", "External",
})


# Secrets inside a downloaded device configuration, whatever column carries it.
_CONFIG_SECRET = re.compile(
    r"(\b(?:password|passwd|secret|community|passphrase|pre-shared-key|key-string|md5|sha|"
    r"(?:server-)?key(?=\s+\d+\s))\s+(?:(?:encrypted|hash|cipher|plaintext|\d+)\s+)*)(\S+)", re.IGNORECASE)
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
_TIMELINE_AGO = re.compile(r"-(\d+)\s*(m|h|d)", re.IGNORECASE)

_TIMELINE_TABLE = Table(
    name="timeline",
    description=(
        "START HERE for an outage or \"what changed\": events, alerts, the audit log (who did what) and the lines "
        "each device configuration gained or lost, merged for ALL devices in UTC. Not SWQL: "
        'execute_query({"timeline": {"start": "-6h"}}) or {"timeline": {"start": "2026-01-31T10:00:00Z", '
        '"end": "2026-01-31T12:00:00Z"}}, times in UTC. Read all of it, from before the first symptom, '
        "before testing any hypothesis."),
    columns=[
        TableColumn(name="TimeUtc", dtype="datetime"),
        TableColumn(name="Source", dtype="str", description="event, alert, audit or config. "
                    "'not readable' names a source this server or account does not offer."),
        TableColumn(name="Device", dtype="str"), TableColumn(name="Who", dtype="str", description="Account, when known."),
        TableColumn(name="What", dtype="str"),
        TableColumn(name="Detail", dtype="str", description="Message, or the changed configuration lines (+ added, - removed)."),
    ],
    pks=[], fks=[], metadata_json={"solarwinds": {"kind": "timeline"}},
)


class SwisError(RuntimeError):
    """A SWIS call failed. `status` is the HTTP status, None when the server
    could not be reached."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


class SolarWindsClient(DataSourceClient):

    # SWQL writes a string in single quotes and doubles a quote inside it.
    sql_literal_style = "standard"
    relative_date_hint = (
        "SWQL: GETUTCDATE() or GETDATE() with ADDHOUR(-3, GETUTCDATE()), ADDMINUTE(-30, ...), ADDDAY(-7, ...)"
    )

    unindexed_table_prefix_separator = "::"

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        username: Optional[str] = None,
        password: Optional[str] = None,
        verify_ssl: bool = True,
        max_entities: int = DEFAULT_MAX_ENTITIES,
    ):
        self.base_url = self._normalize_host(host, port)
        self.username = username or None
        self.password = password or None
        self.verify_ssl = verify_ssl_flag(verify_ssl)
        self.max_entities = DEFAULT_MAX_ENTITIES if max_entities is None else int(max_entities)
        self._session: Optional[requests.Session] = None
        self._unread: Dict[str, str] = {}      # kind of object → why the last crawl missed it

    @staticmethod
    def _normalize_host(host: str, port: int) -> str:
        """Accept a host name, host:port, or any URL of the server. The web
        console's own port is not SWIS's, so only a port given here or in the
        port field is used."""
        raw = (host or "").strip()
        if not raw:
            raise ValueError("SolarWinds server is required, e.g. orion.acme.com")
        parts = urlsplit(raw if "://" in raw else f"//{raw}")
        if parts.username or parts.password:
            raise ValueError("Put the SolarWinds username and password in their own fields, not in the server name.")
        if not parts.hostname:
            raise ValueError(f"'{host}' is not a server name.")
        name = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        # SWIS speaks HTTPS only.
        return f"https://{name}:{parts.port or int(port or DEFAULT_PORT)}"

    @property
    def description(self):
        return (
            "SolarWinds Platform (Orion) client: query nodes, interfaces, applications, alerts, events, "
            "topology, configuration changes and metric history with SWQL.\n\n" + self.system_prompt()
        )

    # ── transport ─────────────────────────────────────────────────────────────

    def _http(self) -> requests.Session:
        if self._session is None:
            self._session = pinned_session()
        return self._session

    def _swql(self, swql: str, parameters: Optional[dict] = None, *,
              timeout: float = HTTP_TIMEOUT) -> List[Dict[str, Any]]:
        """Rows of one SWQL query. The only call this client makes."""
        body: Dict[str, Any] = {"query": swql}
        if parameters:
            body["parameters"] = parameters
        if not self.username:
            raise SwisError("SolarWinds requires a username and password.", status=401)
        try:
            with self._http().post(
                f"{self.base_url}{QUERY_PATH}", json=body, auth=(self.username, self.password or ""),
                verify=self.verify_ssl, timeout=timeout, allow_redirects=False, stream=True,
            ) as resp:
                content = self._read(resp)
        except requests.exceptions.RequestException as e:
            if is_certificate_error(e):
                raise SwisError(
                    f"The TLS certificate of {self.base_url} could not be verified. SolarWinds installs a "
                    "self-signed certificate by default: add it (or the authority that signed yours) to the "
                    "server's trust store, or turn off Verify SSL on this connection."
                ) from None
            if isinstance(e, requests.exceptions.ReadTimeout):
                raise SwisError(f"SolarWinds did not answer within {timeout:.0f} seconds. Narrow the time "
                                "range, aggregate, or add TOP.") from None
            raise SwisError(
                f"Could not reach SolarWinds at {self.base_url} ({type(e).__name__}). Check the server name "
                "and that the API port is open: 17774, or 17778 on 2022.4 and earlier."
            ) from None
        if resp.status_code == 401:
            raise SwisError(f"SolarWinds refused the login for '{self.username}' (401). Windows accounts are "
                            "written DOMAIN\\user.", status=401)
        if resp.status_code == 403:
            raise SwisError(f"SolarWinds does not allow '{self.username}' to run this query (403): "
                            f"{_error_message(content)}", status=403)
        if resp.status_code == 404:
            raise SwisError(f"No SolarWinds API at {self.base_url} (404). Check the port: 17774, or 17778 on "
                            "2022.4 and earlier.", status=404)
        if resp.status_code != 200:
            raise SwisError(f"SolarWinds rejected the query ({resp.status_code}): {_error_message(content)}",
                            status=resp.status_code)
        try:
            rows = json.loads(content)["results"]
        except (ValueError, KeyError, TypeError):
            raise SwisError(f"{self.base_url} did not answer like a SolarWinds API. Check the server name and port.")
        return [row for row in rows if isinstance(row, dict)]

    @staticmethod
    def _read(resp: requests.Response) -> bytes:
        """The body, up to a cap: a query without TOP can return a whole
        history table, which SWIS sends without complaint."""
        chunks, size = [], 0
        for chunk in resp.iter_content(1024 * 1024):
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise SwisError(f"The result is over {MAX_RESPONSE_BYTES // 1024 // 1024} MB. Add a time "
                                "filter or TOP, or aggregate with GROUP BY.")
            chunks.append(chunk)
        return b"".join(chunks)

    # ── connection test ───────────────────────────────────────────────────────

    def test_connection(self):
        try:
            nodes = self._swql("SELECT COUNT(NodeID) AS Total FROM Orion.Nodes")
            total = int((nodes[0].get("Total") if nodes else 0) or 0)
            version = self._server_version()
            label = f"SolarWinds Platform {version}".strip()
            if not total:
                return {"success": True, "message": (
                    f"Connected to {label}, but this account sees 0 nodes, so most queries will come back "
                    "empty. Check the account's limitations in SolarWinds.")}
            return {"success": True, "message": f"Connected to {label} ({total:,} nodes visible)."}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def _server_version(self) -> str:
        try:
            rows = self._swql("SELECT TOP 1 EngineVersion FROM Orion.Engines ORDER BY EngineID")
        except SwisError:
            return ""
        return str((rows[0].get("EngineVersion") if rows else "") or "")

    # ── querying ──────────────────────────────────────────────────────────────

    def execute_query(self, query) -> pd.DataFrame:
        """Run a SWQL query and return a DataFrame.

        `query` is a SWQL string, or a JSON object (string or dict):
            {"swql": "SELECT TOP 10 Caption FROM Orion.Nodes WHERE Vendor = @v",
             "parameters": {"v": "Cisco"}, "limit": 1000}
        or {"timeline": {"start": "-6h", "end": "2026-01-31T12:00:00Z"}}, see `_timeline`.
        """
        window = _timeline_window(query)
        if window:
            return self._timeline(*window)
        swql, parameters, limit = self._parse_query(query)
        self._check(swql)
        rows = self._swql(swql, parameters)[:limit]
        # SWIS names no columns when nothing matched; "no rows" must not look like a broken query.
        frame = pd.DataFrame(rows) if rows else pd.DataFrame(columns=_selected_columns(swql))
        secrets = [c for c in frame.columns if _SECRET_PROPERTY.search(str(c))]
        return _without_config_secrets(_typed(frame.drop(columns=secrets)))

    def _timeline(self, start: datetime, end: datetime) -> pd.DataFrame:
        """Everything that happened in a window, on one UTC clock: events, alert
        activity, the audit log, and what each downloaded device configuration
        changed. SolarWinds keeps these apart, on two clocks, and joins them nowhere."""
        clock = self._swql("SELECT TOP 1 GETDATE() AS LocalTime, GETUTCDATE() AS UtcTime FROM Orion.Engines")
        offset = timedelta(hours=(_offset_hours(clock[0]) if clock else None) or 0)
        utc = {"s": start.isoformat(), "e": end.isoformat()}
        local = {"s": (start + offset).isoformat(), "e": (end + offset).isoformat()}
        top = f"SELECT TOP {MAX_TIMELINE_ROWS}"
        rows: List[tuple] = []

        def events():
            for r in self._swql(
                    f"{top} e.EventTime, t.Name AS Kind, n.Caption, e.Message FROM Orion.Events e "
                    "LEFT JOIN Orion.EventTypes t ON t.EventType = e.EventType "
                    "LEFT JOIN Orion.Nodes n ON n.NodeID = e.NetworkNode "
                    "WHERE e.EventTime >= @s AND e.EventTime <= @e ORDER BY e.EventTime DESC", local):
                yield _naive(r.get("EventTime"), offset), "event", r.get("Caption"), None, r.get("Kind"), r.get("Message")

        def alerts():
            for r in self._swql(
                    f"{top} h.TimeStamp, h.EventType, h.Message, h.AccountID, o.EntityCaption, o.RelatedNodeCaption, "
                    "c.Name FROM Orion.AlertHistory h INNER JOIN Orion.AlertObjects o ON o.AlertObjectID = h.AlertObjectID "
                    "LEFT JOIN Orion.AlertConfigurations c ON c.AlertID = o.AlertID "
                    "WHERE h.TimeStamp >= @s AND h.TimeStamp <= @e ORDER BY h.TimeStamp DESC", utc):
                action = {0: "triggered", 1: "reset", 2: "acknowledged"}.get(r.get("EventType"), f"event {r.get('EventType')}")
                yield (_naive(r.get("TimeStamp")), "alert", r.get("RelatedNodeCaption") or r.get("EntityCaption"),
                       r.get("AccountID"), f"Alert {action}: {r.get('Name')}", r.get("Message"))

        def audit():
            for r in self._swql(
                    f"{top} a.TimeLoggedUtc, a.AccountID, a.AuditEventMessage, t.ActionTypeDisplayName AS Kind, n.Caption "
                    "FROM Orion.AuditingEvents a LEFT JOIN Orion.AuditingActionTypes t ON t.ActionTypeID = a.ActionTypeID "
                    "LEFT JOIN Orion.Nodes n ON n.NodeID = a.NetworkNode "
                    "WHERE a.TimeLoggedUtc >= @s AND a.TimeLoggedUtc <= @e ORDER BY a.TimeLoggedUtc DESC", utc):
                yield (_naive(r.get("TimeLoggedUtc")), "audit", r.get("Caption"), r.get("AccountID"), r.get("Kind"),
                       r.get("AuditEventMessage"))

        def configs():
            for r in self._swql(
                    f"SELECT TOP {MAX_TIMELINE_CONFIGS} c.NodeID, c.ConfigType, c.DownloadTime, c.Config, n.NodeCaption "
                    "FROM NCM.ConfigArchive c INNER JOIN NCM.Nodes n ON n.NodeID = c.NodeID "
                    "WHERE c.DownloadTime >= @s AND c.DownloadTime <= @e AND c.IsBinary = FALSE "
                    "ORDER BY c.DownloadTime DESC", local):
                before = self._swql(
                    "SELECT TOP 1 c.Config FROM NCM.ConfigArchive c WHERE c.NodeID = @n AND c.ConfigType = @t "
                    "AND c.DownloadTime < @d ORDER BY c.DownloadTime DESC",
                    {"n": r.get("NodeID"), "t": r.get("ConfigType"), "d": r.get("DownloadTime")})
                change = _config_change(before[0].get("Config"), r.get("Config")) if before else "No earlier copy to compare."
                yield (_naive(r.get("DownloadTime"), offset), "config", r.get("NodeCaption"), None,
                       f"{r.get('ConfigType')} configuration downloaded", change or "Same as the copy before it.")

        for source in (events, alerts, audit, configs):
            try:
                found = list(source())
            except SwisError as e:
                # A module that is not installed, or no right to it: said in the result, not hidden.
                if e.status not in (400, 403):
                    raise
                found = [(None, "not readable", None, None, source.__name__, str(e)[:300])]
            rows += found
        frame = pd.DataFrame(rows, columns=["TimeUtc", "Source", "Device", "Who", "What", "Detail"])
        frame["TimeUtc"] = pd.to_datetime(frame["TimeUtc"])
        return frame.sort_values("TimeUtc", kind="stable").reset_index(drop=True)

    @staticmethod
    def _parse_query(query) -> Tuple[str, Optional[dict], int]:
        if isinstance(query, dict):
            spec = query
        else:
            text = str(query or "").strip()
            if text.startswith("{"):
                try:
                    spec = json.loads(text)
                except json.JSONDecodeError as e:
                    raise ValueError(f"SolarWinds query is not valid JSON: {e}. Plain SWQL needs no JSON.")
            else:
                spec = {"swql": text}
        unknown = sorted(set(spec) - {"swql", "query", "parameters", "limit"})
        if unknown:
            raise ValueError(f"Unknown SolarWinds query key(s): {', '.join(unknown)}. "
                             'Allowed: "swql", "parameters", "limit".')
        swql = str(spec.get("swql") or spec.get("query") or "").strip().rstrip(";").strip()
        if not swql:
            raise ValueError('A SolarWinds query needs SWQL, e.g. "SELECT TOP 10 Caption, Status FROM Orion.Nodes".')
        parameters = spec.get("parameters")
        if parameters is not None and not isinstance(parameters, dict):
            raise ValueError('"parameters" must be an object, e.g. {"v": "Cisco"} for @v.')
        try:
            limit = MAX_ROWS if spec.get("limit") is None else int(spec["limit"])
        except (TypeError, ValueError):
            raise ValueError(f"limit must be a whole number, got {spec['limit']!r}.")
        if limit < 1:
            raise ValueError("limit must be at least 1.")
        return swql, parameters, min(limit, MAX_ROWS)

    @staticmethod
    def _check(swql: str) -> None:
        # Text inside a string is data. A comment is still searched for names:
        # hiding one there gains nothing, so nothing depends on how SWIS reads it.
        first = _IDENTIFIER.search(_COMMENT_OR_LITERAL.sub(" ", swql))
        if not first or first.group().upper() != "SELECT":
            raise ReadOnlyViolation("Only SWQL SELECT queries can run on a SolarWinds connection.")
        code = _COMMENT_OR_LITERAL.sub(lambda m: m.group(1) or " ", swql)
        secret = next((w for w in _IDENTIFIER.findall(code) if _SECRET_PROPERTY.search(w)), None)
        if secret:
            raise ValueError(f"'{secret}' holds a device credential and is not readable through this connection.")
        twice = _UTC_CONVERTED_AGAIN.search(code)
        if twice or (_ALERT_HISTORY_TIME.search(code) and "ORION.ALERTHISTORY" in code.upper()):
            name = twice.group(1) if twice else "TimeStamp"
            raise ValueError(f"{name} is already UTC: TOUTC would shift it by the server's offset a second time. "
                             f"Select {name} as it is, and filter it against GETUTCDATE().")

    # ── schema discovery ──────────────────────────────────────────────────────

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> List[Table]:
        self._unread = {}
        supported = self._metadata_columns()
        entities = self._entities(supported)
        chosen = self._choose(entities)
        properties = self._properties(chosen, supported)
        links = self._relationships(chosen, properties)
        notes = self._live_notes(entities, properties)
        tables = [self._entity_table(name, entities, properties.get(name, []), links.get(name, []), notes)
                  for name in chosen if properties.get(name)]
        return [_described(t) for t in (_TIMELINE_TABLE, *tables, *self._alert_tables(entities))]

    def unindexed_table_prefixes(self) -> List[str]:
        """Kinds of object the last crawl could not read: a refresh keeps the
        tables an earlier one published for them, and refreshes the rest."""
        return sorted(self._unread)

    def index_stats(self) -> dict:
        unreadable = [{"datasetName": kind, "reason": reason} for kind, reason in sorted(self._unread.items())]
        return {"unreadable_datasets": unreadable, "unreadable_dataset_count": len(unreadable)} if unreadable else {}

    def get_schema(self, table_name: str) -> Table:
        if table_name == _TIMELINE_TABLE.name:
            return _described(_TIMELINE_TABLE)
        if table_name.startswith(ALERT_PREFIX):
            for table in self._alert_tables({"Orion.AlertConfigurations": {}}):
                if table.name == table_name:
                    return _described(table)
            raise ValueError(f"SolarWinds has no enabled alert '{table_name.removeprefix(ALERT_PREFIX)}'.")
        if not re.fullmatch(r"[\w.]+", table_name or ""):
            raise ValueError(f"'{table_name}' is not a SolarWinds entity name.")
        supported = self._metadata_columns()
        entities = self._entities(supported)
        properties = self._properties([table_name], supported)
        if not properties.get(table_name):
            raise ValueError(f"Unknown SolarWinds entity '{table_name}'.")
        links = self._relationships([table_name], properties)
        notes = self._live_notes({table_name: entities.get(table_name, {})}, properties)
        return _described(
            self._entity_table(table_name, entities, properties[table_name], links.get(table_name, []), notes))

    def _metadata_columns(self) -> Dict[str, Set[str]]:
        """Which optional metadata this server has: older versions lack summaries."""
        rows = self._swql(
            "SELECT EntityName, Name FROM Metadata.Property "
            "WHERE EntityName IN ('Metadata.Entity', 'Metadata.Property')")
        found: Dict[str, Set[str]] = {"Metadata.Entity": set(), "Metadata.Property": set()}
        for row in rows:
            found.setdefault(row.get("EntityName"), set()).add(row.get("Name"))
        return found

    def _entities(self, supported: Dict[str, Set[str]]) -> Dict[str, dict]:
        optional = [c for c in ("Summary", "CanRead", "IsObsolete", "IsInternal")
                    if c in supported["Metadata.Entity"]]
        rows = self._swql(
            f"SELECT {', '.join(['FullName', 'BaseType', 'IsAbstract', *optional])} FROM Metadata.Entity")
        # The names go into later queries, so nothing but a plain dotted name is taken.
        return {row["FullName"]: row for row in rows if re.fullmatch(r"[\w.]+", str(row.get("FullName") or ""))}

    @staticmethod
    def _derives_from(name: Optional[str], base: str, entities: Dict[str, dict]) -> bool:
        seen = set()
        while name and name not in seen:
            if name == base:
                return True
            seen.add(name)
            name = (entities.get(name) or {}).get("BaseType")
        return False

    def _choose(self, entities: Dict[str, dict]) -> List[str]:
        """Core entities first, then the others that hold rows, up to the cap."""
        core = [name for name in _CORE if name in entities and entities[name].get("CanRead") is not False]
        room = max(0, self.max_entities - len(core))
        others = [
            name for name, e in sorted(entities.items(), key=lambda kv: (not kv[0].startswith("Orion."), kv[0]))
            if name not in _CORE and not e.get("IsAbstract") and e.get("CanRead") is not False
            and not e.get("IsObsolete") and not e.get("IsInternal")
            and not name.startswith(("Metadata.", "System.")) and not _NOISE_ENTITY.search(name)
            and not self._derives_from(name, "System.Indication", entities)
        ]
        if not room:
            return core
        populated = self._populated(others)
        if len(populated) > room:
            logger.info("SolarWinds: %d entities hold rows, %d fit the limit", len(populated) + len(core),
                        self.max_entities)
        return core + populated[:room]

    def _populated(self, names: List[str]) -> List[str]:
        """The entities that hold at least one row. One this cannot establish
        (slow, or out of time) is kept: dropping it would hide real data."""
        deadline = time.monotonic() + PROBE_BUDGET

        def probe(name: str) -> bool:
            if time.monotonic() > deadline:
                return True
            try:
                return bool(self._swql(f"SELECT TOP 1 1 AS Found FROM {name}", timeout=PROBE_TIMEOUT))
            except SwisError as e:
                # An answered refusal: the entity needs a filter, or a right
                # this account lacks. No answer says nothing about the rows.
                return e.status is None

        with ThreadPoolExecutor(max_workers=PROBE_WORKERS) as pool:
            results = pool.map(probe, names)
            return [name for name, found in zip(discovery_items(names, "entities", label=str), results) if found]

    def _properties(self, names: List[str], supported: Dict[str, Set[str]]) -> Dict[str, List[dict]]:
        optional = [c for c in ("Summary", "Units", "Values", "IsMetric", "IsObsolete", "CanRead")
                    if c in supported["Metadata.Property"]]
        columns = ", ".join(["EntityName", "Name", "Type", "IsNavigable", "IsKey", *optional])
        found: Dict[str, List[dict]] = {}
        chunks = [names[i:i + PROPERTY_CHUNK] for i in range(0, len(names), PROPERTY_CHUNK)]
        for chunk in discovery_items(chunks, "properties"):
            wanted = ", ".join(f"'{name}'" for name in chunk)
            for row in self._swql(f"SELECT {columns} FROM Metadata.Property WHERE EntityName IN ({wanted})"):
                found.setdefault(row.get("EntityName"), []).append(row)
        return found

    def _relationships(self, names: List[str], properties: Dict[str, List[dict]]) -> Dict[str, List[dict]]:
        """Links from each entity: the navigation property, the entity it leads
        to, and the key columns behind it. Best effort: older servers have no
        such metadata, and the entities are useful without it."""
        try:
            rows = self._swql(
                "SELECT SourceType, TargetType, SourcePropertyName, TargetPropertyName, "
                "SourcePrimaryKeyNames, SourceForeignKeyNames, TargetPrimaryKeyNames, TargetForeignKeyNames "
                "FROM Metadata.Relationship")
        except SwisError as e:
            logger.info("SolarWinds relationships are not available: %s", e)
            return {}
        wanted = set(names)
        columns = {name: {p.get("Name") for p in props} for name, props in properties.items()}
        links: Dict[str, List[dict]] = {}

        def add(entity, other, via, fk, pk) -> None:
            if entity not in wanted or not via:
                return
            fk, pk = _names(fk), _names(pk)
            single = len(fk) == len(pk) == 1 and fk[0] in columns.get(entity, ())
            links.setdefault(entity, []).append({
                "via": via, "to": other, "column": fk[0] if single else None, "references": pk[0] if single else None})

        for r in rows:
            source, target = r.get("SourceType"), r.get("TargetType")
            add(source, target, r.get("SourcePropertyName"), r.get("SourceForeignKeyNames"), r.get("TargetPrimaryKeyNames"))
            add(target, source, r.get("TargetPropertyName"), r.get("TargetForeignKeyNames"), r.get("SourcePrimaryKeyNames"))
        return links

    # what the codes mean on this server ---------------------------------------

    def _lookup(self, swql: str) -> List[dict]:
        """Rows used only to explain a catalog entry: absent, the entry stays."""
        try:
            return self._swql(swql, timeout=PROBE_TIMEOUT)
        except SwisError as e:
            logger.info("SolarWinds lookup skipped (%s): %s", swql[:80], e)
            return []

    def _live_notes(self, entities: Dict[str, dict], properties: Dict[str, List[dict]]) -> Dict[str, Any]:
        """Table notes by entity and column notes by (entity, column)."""
        tables: Dict[str, str] = {}
        columns: Dict[Tuple[str, str], str] = {}
        notes = {"tables": tables, "columns": columns, "status": ""}
        statuses = self._lookup("SELECT StatusId, StatusName FROM Orion.StatusInfo ORDER BY StatusId")
        notes["status"] = _codes([s for s in statuses if s.get("StatusName") in _COMMON_STATUSES],
                                 "StatusId", "StatusName")
        columns[("Orion.StatusInfo", "StatusId")] = _codes(statuses, "StatusId", "StatusName")
        if "Orion.Events" in entities or "Orion.EventTypes" in entities:
            codes = _codes(self._lookup("SELECT EventType, Name FROM Orion.EventTypes ORDER BY EventType"),
                           "EventType", "Name")
            columns[("Orion.Events", "EventType")] = codes
            columns[("Orion.EventTypes", "EventType")] = codes
        if "Orion.AuditingEvents" in entities:
            columns[("Orion.AuditingEvents", "ActionTypeID")] = _codes(self._lookup(
                "SELECT ActionTypeID, ActionType FROM Orion.AuditingActionTypes ORDER BY ActionTypeID"),
                "ActionTypeID", "ActionType")
        if "Orion.InstalledModule" in entities:
            modules = self._lookup("SELECT Name, Version FROM Orion.InstalledModule ORDER BY Name")
            if modules:
                tables["Orion.InstalledModule"] = "Installed: " + ", ".join(
                    f"{m.get('Name')} {m.get('Version') or ''}".strip() for m in modules) + "."
        if "Orion.Nodes" in entities:
            vendors = self._lookup("SELECT TOP 10 Vendor, COUNT(NodeID) AS Total FROM Orion.Nodes "
                                   "GROUP BY Vendor ORDER BY COUNT(NodeID) DESC")
            if vendors:
                tables["Orion.Nodes"] = "Nodes by vendor: " + ", ".join(
                    f"{v.get('Vendor') or 'unknown'} {v.get('Total')}" for v in vendors) + "."
        if "Orion.Container" in entities:
            groups = self._lookup("SELECT TOP 40 Name FROM Orion.Container ORDER BY Name")
            if groups:
                tables["Orion.Container"] = "Groups: " + ", ".join(str(g.get("Name")) for g in groups) + "."
        if "Orion.AlertActive" in entities:
            tables["Orion.AlertActive"] = "Every row is active now, no status filter needed."
        if "Orion.Events" in entities:
            clock = self._lookup("SELECT TOP 1 GETDATE() AS LocalTime, GETUTCDATE() AS UtcTime FROM Orion.Engines")
            offset = _offset_hours(clock[0]) if clock else None
            if offset is not None:
                zone = f"The server's local time was UTC{offset:+g} when this was indexed."
                tables["Orion.Events"] = zone
                columns[("Orion.Events", "EventTime")] = (
                    f"Server LOCAL time, not UTC. {zone} Select TOUTC(EventTime) AS EventTimeUtc.")
                for entity, column in (("Orion.AlertActive", "TriggeredDateTime"), ("Orion.AlertHistory", "TimeStamp")):
                    columns[(entity, column)] = "Usually already UTC: no TOUTC."
            columns[("Orion.Events", "Message")] = (
                "Names the object. To find an object's events filter Message LIKE '%name%' or its NetworkNode.")
            if "NetObjectType" in {p["Name"] for p in properties.get("Orion.Events", [])}:
                kinds = self._lookup("SELECT TOP 40 e.NetObjectType, COUNT(e.EventID) AS Total FROM Orion.Events e "
                                     "WHERE e.EventTime > ADDDAY(-7, GETDATE()) GROUP BY e.NetObjectType")
                seen = ", ".join(sorted(str(k["NetObjectType"]) for k in kinds if k.get("NetObjectType")))
                columns[("Orion.Events", "NetObjectType")] = (
                    "A short code, not an entity name (N is a node, I an interface)."
                    + (f" Codes seen: {seen}." if seen else ""))
                columns[("Orion.Events", "NetObjectID")] = "Unique only within one NetObjectType."
        for prop in self._custom_text_properties(properties.get("Orion.NodesCustomProperties", [])):
            # One past the cap tells a short list of values from a long one.
            rows = self._lookup(f"SELECT TOP {MAX_VALUES_SHOWN + 1} {prop} AS Val, COUNT(NodeID) AS Total "
                                f"FROM Orion.NodesCustomProperties WHERE {prop} IS NOT NULL AND {prop} <> '' "
                                f"GROUP BY {prop}")
            values = sorted(str(r.get("Val")) for r in rows)
            if values and len(values) <= MAX_VALUES_SHOWN:
                columns[("Orion.NodesCustomProperties", prop)] = "Values: " + ", ".join(v[:60] for v in values)
        return notes

    @staticmethod
    def _custom_text_properties(props: List[dict]) -> List[str]:
        inherited = {"DisplayName", "Description", "Uri", "InstanceType"}
        return [p["Name"] for p in props
                if p.get("Type") == "System.String" and not p.get("IsNavigable") and p["Name"] not in inherited
                and re.fullmatch(r"\w+", p["Name"]) and not _SECRET_PROPERTY.search(p["Name"])][:MAX_CUSTOM_PROPERTIES]

    # building tables -----------------------------------------------------------

    def _entity_table(self, name: str, entities: Dict[str, dict], props: List[dict], links: List[dict],
                      notes: Dict[str, Any]) -> Table:
        managed = self._derives_from(name, "System.ManagedEntity", entities)
        columns: List[TableColumn] = []
        for p in props:
            column = p.get("Name")
            if (not column or p.get("IsNavigable") or p.get("IsObsolete") or p.get("CanRead") is False
                    or column in _UI_PROPERTIES or _SECRET_PROPERTY.search(column)):
                continue
            # The same sentence on every entity.
            text = ["" if column == "Uri" else _summary(p.get("Summary"))]
            if p.get("Units"):
                text.append(f"Unit: {p['Units']}")
            if _names(p.get("Values")):
                text.append("Allowed: " + ", ".join(_names(p["Values"])[:MAX_VALUES_SHOWN]))
            text.append(notes["columns"].get((name, column)))
            if column == "Status" and managed and notes["status"]:
                text.append(notes["status"])
            columns.append(TableColumn(
                name=column, dtype=_DTYPES.get(p.get("Type"), "str"),
                description=". ".join(t.rstrip(". ") for t in text if t) or None,
                metadata={"metric": True} if p.get("IsMetric") else None))
        by_name = {c.name: c for c in columns}
        keys = [by_name[p["Name"]] for p in props if p.get("IsKey") and p.get("Name") in by_name]
        fks, seen = [], set()
        for link in links:
            itself = link["to"] == name and link["references"] == link["column"]
            if link["column"] in by_name and not itself and (link["column"], link["to"]) not in seen:
                seen.add((link["column"], link["to"]))
                fks.append(ForeignKey(column=by_name[link["column"]], references_name=link["to"],
                                      references_column=TableColumn(name=link["references"], dtype=None)))
        desc = [_CORE.get(name) or _summary((entities.get(name) or {}).get("Summary")), notes["tables"].get(name)]
        # Links to the entities an investigation uses come first; the rest are
        # in Metadata.Relationship.
        shown = sorted({(link["via"], link["to"]) for link in links if not _NOISE_ENTITY.search(link["to"] or "")},
                       key=lambda pair: (pair[1] not in _CORE, pair[0]))
        if shown:
            more = f" (+{len(shown) - MAX_LINKS_SHOWN} more)" if len(shown) > MAX_LINKS_SHOWN else ""
            desc.append("Navigation: " + ", ".join(f"{via} → {to}" for via, to in shown[:MAX_LINKS_SHOWN]) + more + ".")
        return Table(name=name, description=" ".join(d for d in desc if d) or None, columns=columns, pks=keys, fks=fks,
                     metadata_json={"solarwinds": {"kind": "entity", "base": (entities.get(name) or {}).get("BaseType")}})

    def _alert_tables(self, entities: Dict[str, dict]) -> List[Table]:
        """One entry per enabled alert definition: what the team considers wrong."""
        if "Orion.AlertConfigurations" not in entities:
            return []
        try:
            rows = self._swql(
                f"SELECT TOP {MAX_ALERT_TABLES} AlertID, Name, Description, ObjectType, Severity, AlertMessage "
                "FROM Orion.AlertConfigurations WHERE Enabled = TRUE ORDER BY Name")
        except SwisError as e:
            if e.status in (400, 403):
                logger.info("SolarWinds alert definitions are not readable: %s", e)
            else:
                self._unread[ALERT_PREFIX.removesuffix("::")] = str(e)
            return []
        tables = []
        for r in rows:
            text = [f"Alert definition on {r.get('ObjectType') or 'an object'}, severity {r.get('Severity')}.",
                    _summary(r.get("Description")),
                    f"Message: {_summary(r.get('AlertMessage'))}" if r.get("AlertMessage") else "",
                    "Its triggers: SELECT h.TimeStamp, h.EventType, h.AlertObjects.EntityCaption, h.Message "
                    f"FROM Orion.AlertHistory h WHERE h.AlertObjects.AlertID = {r.get('AlertID')}."]
            tables.append(Table(name=f"{ALERT_PREFIX}{r.get('Name')}", description=" ".join(t for t in text if t),
                                columns=[], pks=[], fks=[],
                                metadata_json={"solarwinds": {"kind": "alert", "alert_id": r.get("AlertID"),
                                                              "severity": r.get("Severity")}}))
        return tables

    # ── prompts ───────────────────────────────────────────────────────────────

    def prompt_schema(self):
        return ServiceFormatter(self.get_schemas()).table_str

    def system_prompt(self):
        return """
        ## SolarWinds Platform (Orion) Integration
        `execute_query(query)` takes a SWQL SELECT, or {"swql": ..., "parameters": {"v": ...}} with @v.

        ```sql
        SELECT TOP 50 n.Caption, n.IP_Address, n.Status, n.Vendor, i.Caption AS Interface
        FROM Orion.Nodes n INNER JOIN Orion.NPM.Interfaces i ON i.NodeID = n.NodeID
        WHERE i.Status = 2 ORDER BY n.Caption
        ```

        SWQL IS NOT T-SQL
        - Read-only SELECT. No `SELECT *`: name every column. No CTE (WITH ... AS), window function,
          CAST/CONVERT or temp table. Subqueries, CASE, GROUP BY, HAVING, UNION and JOIN work.
        - Navigation properties join for you: `n.Interfaces.Caption`, `h.AlertObjects.EntityCaption`.
          Each table lists its own under "Navigation". Always alias the entity to use them.
        - Row limits: `TOP n`, or `ORDER BY x WITH ROWS 1 TO 100`. Always bound a history entity by time.
        - Time: GETUTCDATE(), GETDATE(), ADDHOUR(-3, d), ADDMINUTE(n, d), ADDDAY(n, d), TOLOCAL(d),
          TOUTC(d), DATETRUNC('hour', d), MINUTEDIFF(a, b), HOURDIFF(a, b), DAYDIFF(a, b).
        - Text: CONCAT(a, b), SUBSTRING, TOUPPER, TOLOWER, LIKE '%x%'. ISNULL(a, b) for a default.
        - Booleans are TRUE / FALSE. Strings take single quotes, doubled inside.

        TIME ZONES: Orion.Events.EventTime is the server's LOCAL time. Always select it as
        TOUTC(e.EventTime) AS EventTimeUtc and filter it against GETDATE(). Unconverted, it is hours off
        the alerts and audit log, and searching those around it finds nothing. Names ending in Utc, alert
        times (TriggeredDateTime, AlertHistory.TimeStamp) and ObservationTimestamp are usually UTC: filter
        them against GETUTCDATE() and do NOT wrap them in TOUTC, which would shift them twice. The DateTime
        of older history entities is usually local. If unsure, compare the entity's MAX(time) with
        SELECT TOP 1 GETDATE() AS LocalTime, GETUTCDATE() AS UtcTime FROM Orion.Engines.

        CODES: `Status` 1 is Up and 2 is Down; the rest are on the Status columns and in Orion.StatusInfo.
        Status 12 (Unreachable) means the PARENT failed, so the node itself is a symptom.

        ANYTHING NOT LISTED: the catalog holds the entities that have data. Find others with
        SELECT FullName, Summary FROM Metadata.Entity WHERE FullName LIKE '%Vpn%', then their columns with
        SELECT Name, Type, Summary FROM Metadata.Property WHERE EntityName = '...' AND IsNavigable = FALSE.

        ROOT CAUSE ANALYSIS
        Begin with df = client.execute_query({"timeline": {"start": "-6h"}}): events, alerts, who changed
        what, and configuration diffs of all devices, already in UTC. Then:
        1. Scope: active alerts with their object, and nodes, interfaces, volumes and applications whose
           Status is not 1.
        2. Order: ALL Orion.Events and Orion.AlertHistory around the onset, oldest first, not only those
           that name the failing object. The earliest status change is the lead; later ones are usually
           its effects.
        3. Direction: walk UP from the failing object, one hop at a time, until nothing above it is
           faulty: application -> its node -> the servers it calls (Orion.APM.ApplicationTcpConnection)
           -> their parent (Orion.Dependencies, matched by NodeID) -> the parent's own neighbours
           (Orion.TopologyConnections). The first device to go down is often not the cause: check the
           interfaces of its neighbours too.
        4. Evidence: history of the suspect (CPULoad, VolumeUsageHistory, InterfaceTraffic, InterfaceErrors,
           ResponseTime) from before the onset, to show the metric moved first.
        5. Changes: on EVERY device of that path, not only the one that failed. An event says only that a
           change happened. Who: Orion.AuditingEvents. What: compare the last two NCM.ConfigArchive.Config
           texts of the device. Also reboots. A change just before the onset on a neighbour is a suspect
           until its content rules it out; say so when time or object does not fit.
        6. Monitoring gaps: unmanaged or muted objects (UnManaged, Orion.AlertSuppression) and a stalled
           polling engine (Orion.Engines.KeepAlive) look like silence or false outages.

        ```python
        df = client.execute_query('''SELECT a.TriggeredDateTime, a.TriggeredMessage, o.EntityCaption, o.RelatedNodeCaption,
            c.Name, c.Severity FROM Orion.AlertActive a
            INNER JOIN Orion.AlertObjects o ON o.AlertObjectID = a.AlertObjectID
            INNER JOIN Orion.AlertConfigurations c ON c.AlertID = o.AlertID ORDER BY a.TriggeredDateTime''')
        df = client.execute_query('''SELECT TOP 500 TOUTC(e.EventTime) AS EventTimeUtc, e.Message, e.EventTypeProperties.Name AS Type, e.Nodes.Caption
            FROM Orion.Events e WHERE e.EventTime > ADDHOUR(-6, GETDATE()) ORDER BY e.EventTime''')
        ```
        """


# ── parsing helpers ───────────────────────────────────────────────────────────

def _error_message(content: bytes) -> str:
    """SWIS answers a rejected query with {"Message": ..., "ExceptionType": ...}."""
    try:
        message = json.loads(content).get("Message")
    except (ValueError, AttributeError):
        message = None
    return " ".join(str(message or content[:300].decode("utf-8", "replace")).split())[:600]


def _names(value: Any) -> List[str]:
    """A System.String[] value: a JSON list, or a delimited string."""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v not in (None, "")]
    return [v.strip() for v in re.split(r"[,;|]", str(value)) if v.strip()] if value else []


def _summary(text: Any) -> str:
    """Published summaries use "ToDo" for "not written"."""
    text = " ".join(str(text or "").split())
    return "" if text.lower() in ("todo", "to do", "tbd") else text[:300]


def _codes(rows: Iterable[dict], code: str, label: str) -> str:
    pairs = [f"{r[code]} {r[label]}" for r in rows if r.get(code) is not None and r.get(label)]
    more = f" (+{len(pairs) - MAX_CODES_SHOWN} more)" if len(pairs) > MAX_CODES_SHOWN else ""
    return ", ".join(pairs[:MAX_CODES_SHOWN]) + more


def _offset_hours(row: dict) -> Optional[float]:
    local, utc = (pd.to_datetime(str(row.get(k) or "").rstrip("Z")[:19], errors="coerce")
                  for k in ("LocalTime", "UtcTime"))
    if pd.isna(local) or pd.isna(utc):
        return None
    return round((local - utc).total_seconds() / 900) / 4


def _described(table: Table) -> Table:
    """The catalog keeps a table's metadata but not its description."""
    own = {**(table.metadata_json or {}).get("solarwinds", {}), "description": table.description}
    return table.model_copy(update={"metadata_json": {"solarwinds": own}})


def _naive(value: Any, offset: timedelta = timedelta(0)) -> Optional[pd.Timestamp]:
    """A SWIS time as UTC without a zone; `offset` is the server's, for its local times."""
    stamp = pd.to_datetime(str(value or "").rstrip("Z")[:23] or None, errors="coerce")
    return None if pd.isna(stamp) else stamp - offset


def _timeline_window(query: Any) -> Optional[Tuple[datetime, datetime]]:
    """The UTC window of a {"timeline": ...} query, None for any other query."""
    if isinstance(query, str) and query.lstrip().startswith("{"):
        try:
            query = json.loads(query)
        except json.JSONDecodeError:
            return None
    if not isinstance(query, dict) or "timeline" not in query:
        return None
    spec = query["timeline"]
    spec = {"start": spec} if isinstance(spec, str) else spec
    if len(query) > 1 or not isinstance(spec, dict) or not spec.get("start") or set(spec) - {"start", "end"}:
        raise ValueError('A timeline takes {"timeline": {"start": "-6h", "end": "2026-01-31T12:00:00Z"}}, "end" optional.')
    now = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)

    def moment(value: Any) -> datetime:
        ago = _TIMELINE_AGO.fullmatch(str(value).strip())
        if ago:
            unit = {"m": "minutes", "h": "hours", "d": "days"}[ago.group(2).lower()]
            return now - timedelta(**{unit: int(ago.group(1))})
        try:
            return pd.to_datetime(value, utc=True).tz_localize(None).to_pydatetime()
        except (ValueError, TypeError, AttributeError):
            raise ValueError(f"Could not read the time {value!r}. Use UTC such as 2026-01-31T10:00:00Z, or -6h.") from None

    start, end = moment(spec["start"]), moment(spec["end"]) if spec.get("end") else now
    if start >= end:
        raise ValueError(f"The timeline start ({start}) must be before its end ({end}).")
    return start, end


def _redact_config(text: str) -> str:
    return _CONFIG_SECRET.sub(r"\1[removed]", _PRIVATE_KEY.sub("[private key removed]", text))


def _without_config_secrets(frame: pd.DataFrame) -> pd.DataFrame:
    """Device configurations are multi-line text; anything else is left alone."""
    for column in frame.columns:
        if frame[column].dtype == object:
            frame[column] = frame[column].map(
                lambda v: _redact_config(v) if isinstance(v, str) and "\n" in v else v)
    return frame


def _config_change(before: Any, after: Any) -> str:
    """Added and removed lines with the section each belongs to, secrets out."""
    # Compared before redaction, so a changed password still shows as a change.
    old, new = str(before or "").splitlines(), str(after or "").splitlines()
    lines, section = [], ""
    for line in difflib.unified_diff(old, new, lineterm="", n=len(old) + len(new)):
        if line.startswith(("---", "+++", "@@")):
            continue
        mark, text = line[:1], line[1:]
        if text and not text[0].isspace():
            section = text
        if mark in "+-":
            head = f" [{section}]" if section and section != text else ""
            lines.append(_redact_config(f"{mark} {text.strip()}") + _redact_config(head))
    more = f"\n(+{len(lines) - MAX_CONFIG_LINES} more changed lines)" if len(lines) > MAX_CONFIG_LINES else ""
    return "\n".join(lines[:MAX_CONFIG_LINES]) + more


def _selected_columns(swql: str) -> List[str]:
    """Result column names read off the SELECT list; [] when it cannot be read."""
    head = re.match(r"\s*SELECT\s+(?:DISTINCT\s+)?(?:TOP\s+\d+\s+)?", swql, re.I)
    items, depth, quoted, item = [], 0, False, ""
    for token in re.findall(r"'|\w+|\s+|.", swql[head.end():] if head else "", re.S):
        quoted ^= token == "'"
        if not quoted and not depth and token.upper() == "FROM":
            items.append(item)
            break
        if not quoted and not depth and token == ",":
            items.append(item)
            item = ""
            continue
        if not quoted:
            depth += (token == "(") - (token == ")")
        item += token
    else:
        return []
    names = [re.search(r"(\w+)\]?\s*$", i) for i in items]
    # An unaliased expression has no name to read.
    return list(dict.fromkeys(m.group(1) if m else f"Column{n}" for n, m in enumerate(names, 1)))


def _typed(frame: pd.DataFrame) -> pd.DataFrame:
    """SWIS sends times as ISO text; everything else is already typed."""
    for column in frame.columns:
        values = frame[column].dropna()
        if len(values) and all(isinstance(v, str) and _ISO_TIME.fullmatch(v) for v in values):
            frame[column] = pd.to_datetime(frame[column], utc=True, format="ISO8601").dt.tz_localize(None)
    return frame
