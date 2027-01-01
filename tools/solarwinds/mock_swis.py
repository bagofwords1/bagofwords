"""Mock SolarWinds Information Service (SWIS) — the one endpoint `SolarWindsClient`
uses, over a synthetic estate with a known incident.

A real server cannot run here (Windows installer, SQL Server, a license), so, like
tools/aria_operations/mock_suite_api.py, this simulates the supported surface. It is
NOT evidence of compatibility with a deployed version.

  POST /SolarWinds/InformationService/v3/Json/Query   {"query": ..., "parameters": {...}}

What is real: `schema.json` holds entity, property and navigation names taken from
the public 2026.2 schema documentation (solarwinds.github.io/OrionSDK), so a query
naming a property SolarWinds does not have fails here too. What is simulated: the
SWQL engine, which translates a subset (SELECT, JOIN, navigation properties,
GROUP BY, TOP, WITH ROWS, date functions) to SQLite, and the wording of errors.

Enforced on purpose:
  - HTTP Basic on every call, else 401.
  - `SELECT *`, an unknown entity or an unknown property is a 400 with {"Message": ...}.
  - Server local time is UTC+2, and Orion.Events, like the metric history, is in it,
    while alert times and audit times are UTC: mixing them up moves the timeline.
  - NCM and Orion nodes carry credential properties with recognisable fake values
    (SECRET-...), so a leak is easy to spot.

The incident (T0 = SWIS_MOCK_T0 epoch seconds, default 90 minutes before start):
  T0-2m   ACME\\jlee saves dc1-core-sw01: Te1/0/49 duplex auto -> half.
  T0      CRC errors climb on Te1/0/49 (uplink to dc1-dist-sw02) and packet loss
          appears on everything behind it.
  T0+4m   dc1-dist-sw02 is down for the poller; app01, app02 and db01 behind it
          turn Unreachable (their parent failed, they did not).
  T0+6m   the Checkout application on web01 goes down: it cannot reach app01.
  Still open. Red herrings: ny-edge-rt01 rebooted at T0-25m (another site) and
  reports01 has run at 96% CPU for days.

    cd backend && uv run python ../tools/solarwinds/mock_swis.py --port 17774
    # user svc_bow / SwisMock!1 ; HTTPS with a self-signed certificate
"""
import argparse
import base64
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import sqlglot
from sqlglot import exp
from sqlglot.dialects.tsql import TSQL

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = "/SolarWinds/InformationService/v3/Json/Query"
USER, PASSWORD = "svc_bow", "SwisMock!1"
LOCAL_OFFSET = timedelta(hours=2)

# Join columns of navigation properties whose two sides use different names:
# (source entity, navigation) -> [(source column, target column)].
LINKS = {
    ("Orion.AlertObjects", "Node"): ("RelatedNodeId", "NodeID"),
    ("Orion.Nodes", "AlertObjects"): ("NodeID", "RelatedNodeId"),
    ("Orion.Events", "Nodes"): ("NetworkNode", "NodeID"),
    ("Orion.Nodes", "Events"): ("NodeID", "NetworkNode"),
    ("Orion.NetObjectDowntime", "Node"): ("NodeId", "NodeID"),
    ("Orion.Nodes", "NodeDowntimeHistory"): ("NodeID", "NodeId"),
    ("Orion.APM.ApplicationTcpConnection", "ClientNode"): ("ClientNodeID", "NodeID"),
    ("Orion.APM.ApplicationTcpConnection", "ServerNode"): ("ServerNodeID", "NodeID"),
    ("Orion.Nodes", "OutApplicationTcpConnections"): ("NodeID", "ClientNodeID"),
    ("Orion.Nodes", "InApplicationTcpConnections"): ("NodeID", "ServerNodeID"),
    ("Orion.NPM.Interfaces", "StatusInfo"): ("Status", "StatusId"),
    ("Orion.Volumes", "StatusInfo"): ("Status", "StatusId"),
    ("Orion.VIM.VirtualMachines", "StatusInfo"): ("Status", "StatusId"),
    ("Orion.AuditingEvents", "Account"): ("AccountID", "AccountID"),
    ("Metadata.Property", "Entity"): ("EntityName", "FullName"),
    ("Metadata.Entity", "Properties"): ("FullName", "EntityName"),
}
# In the product (inherited, or added by the site) but not on the entity's page.
EXTRA = {
    "Metadata.Property": [("EntityName", "String")],
    "Orion.Events": [("NetworkNode", "Int32"), ("NetObjectID", "Int32"), ("NetObjectType", "String")],
    "Orion.NodesCustomProperties": [("City", "String"), ("Environment", "String"), ("Owner", "String")],
}


class SwqlError(Exception):
    pass


class _Swql(TSQL):
    """T-SQL grammar with every function left as written: SWQL's date functions
    share names with T-SQL's but not arguments."""
    class Parser(TSQL.Parser):
        FUNCTIONS = {k: v for k, v in TSQL.Parser.FUNCTIONS.items()
                     if k in ("COUNT", "SUM", "MIN", "MAX", "AVG", "COALESCE")}


# ── functions ─────────────────────────────────────────────────────────────────

def _dt(value):
    return None if value is None else datetime.fromisoformat(str(value).replace(" ", "T").rstrip("Z"))


def _iso(value):
    return None if value is None else value.isoformat(timespec="seconds")


def _add(unit):
    return lambda n, d: None if d is None or n is None else _iso(_dt(d) + timedelta(**{unit: float(n)}))


def _diff(seconds):
    return lambda a, b: None if a is None or b is None else int((_dt(b) - _dt(a)).total_seconds() // seconds)


def _trunc(unit, value):
    d = _dt(value)
    if d is None:
        return None
    unit = str(unit).lower()
    zero = {"minute": {}, "hour": {"minute": 0}, "day": {"minute": 0, "hour": 0},
            "month": {"minute": 0, "hour": 0, "day": 1}}
    if unit not in zero:
        raise SwqlError(f"Unknown DateTrunc unit '{unit}'")
    return _iso(d.replace(second=0, microsecond=0, **zero[unit]))


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


FUNCTIONS = {
    "GETUTCDATE": (0, lambda: _iso(_utcnow())),
    "GETDATE": (0, lambda: _iso(_utcnow() + LOCAL_OFFSET)),
    "ADDSECOND": (2, _add("seconds")), "ADDMINUTE": (2, _add("minutes")), "ADDHOUR": (2, _add("hours")),
    "ADDDAY": (2, _add("days")), "ADDWEEK": (2, _add("weeks")),
    "SECONDDIFF": (2, _diff(1)), "MINUTEDIFF": (2, _diff(60)), "HOURDIFF": (2, _diff(3600)), "DAYDIFF": (2, _diff(86400)),
    "TOLOCAL": (1, lambda d: d and _iso(_dt(d) + LOCAL_OFFSET)),
    "TOUTC": (1, lambda d: d and _iso(_dt(d) - LOCAL_OFFSET)),
    "DATETRUNC": (2, _trunc), "DATETIME": (1, lambda d: _iso(_dt(d))),
    "YEAR": (1, lambda d: d and _dt(d).year), "MONTH": (1, lambda d: d and _dt(d).month),
    "DAY": (1, lambda d: d and _dt(d).day), "HOUR": (1, lambda d: d and _dt(d).hour),
    "MINUTE": (1, lambda d: d and _dt(d).minute),
    "ISNULL": (2, lambda a, b: b if a is None else a), "TOUPPER": (1, lambda s: s and s.upper()),
    "TOLOWER": (1, lambda s: s and s.lower()), "TOSTRING": (1, lambda v: None if v is None else str(v)),
    "CONCAT": (-1, lambda *a: "".join("" if v is None else str(v) for v in a)),
    "FLOOR": (1, lambda v: None if v is None else int(v // 1)), "CEILING": (1, lambda v: None if v is None else int(-(-v // 1))),
}
BUILTIN = {"COUNT", "SUM", "MIN", "MAX", "AVG", "ROUND", "ABS", "SUBSTRING", "LENGTH", "REPLACE", "COALESCE"}


class Swis:
    def __init__(self, t0=None):
        self.now = _utcnow()
        self.t0 = t0 or self.now - timedelta(minutes=90)
        with open(os.path.join(HERE, "schema.json"), encoding="utf-8") as f:
            self.schema = json.load(f)
        self.props = {}        # entity -> {lower name: (name, type, summary, own)}
        for name in self.schema:
            props = {}
            entity = name
            while entity in self.schema:
                for p, t, s in self.schema[entity]["properties"]:
                    props.setdefault(p.lower(), (p, t, s, entity == name))
                entity = self.schema[entity]["base"]
            for p, t in EXTRA.get(name, []):
                props.setdefault(p.lower(), (p, t, "", True))
            self.props[name] = props
        self.names = {n.lower(): n for n in self.schema}
        self.lock = threading.Lock()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        for fn, (arity, impl) in FUNCTIONS.items():
            self.db.create_function(fn, arity, impl)
        for name, props in self.props.items():
            columns = ", ".join(f'"{p[0]}" COLLATE NOCASE' for p in props.values())
            self.db.execute(f'CREATE TABLE "{name}" ({columns or "_none"})')
        self._seed_metadata()
        self._seed_estate()

    def link(self, source, nav):
        """(target entity, source column, target column) of a navigation property."""
        entity = source
        while entity in self.schema:
            for name, target in self.schema[entity]["links"]:
                if name.lower() != nav.lower() or target not in self.schema:
                    continue
                if (source, name) in LINKS:
                    return (target, *LINKS[(source, name)])
                for key in (self.schema[target].get("key"), self.schema[source].get("key")):
                    if key and key.lower() in self.props[source] and key.lower() in self.props[target]:
                        return target, self.props[source][key.lower()][0], self.props[target][key.lower()][0]
                return None
            entity = self.schema[entity]["base"]
        return None

    # ── SWQL → SQLite ─────────────────────────────────────────────────────────

    def query(self, swql, parameters=None):
        swql = re.sub(r"\bWITH\s+TOTALROWS\b", "", swql, flags=re.I)
        rows = re.search(r"\bWITH\s+ROWS\s+(\d+)\s+TO\s+(\d+)\s*$", swql, re.I)
        if rows:
            swql = swql[:rows.start()]
        for name, value in sorted((parameters or {}).items(), key=lambda kv: -len(kv[0])):
            literal = str(value) if isinstance(value, (int, float)) else "'" + str(value).replace("'", "''") + "'"
            swql = re.sub(rf"@{re.escape(name)}\b", lambda _: literal, swql)
        try:
            tree = sqlglot.parse_one(swql, read=_Swql)
        except sqlglot.errors.SqlglotError as e:
            raise SwqlError(f"mismatched input: {str(e).splitlines()[0]}")
        if not isinstance(tree, exp.Query) or tree.args.get("with") or tree.args.get("with_"):
            raise SwqlError("mismatched input: only SELECT statements are supported")
        if list(tree.find_all(exp.Cast, exp.Convert, exp.Window)):
            raise SwqlError("no viable alternative at input: CAST, CONVERT and window functions are not SWQL")
        selects = list(tree.find_all(exp.Select))
        kinds = {}
        for select in selects:
            self._resolve(select, kinds if select is selects[0] else {})
        for literal in tree.find_all(exp.Literal):
            if literal.is_string and re.fullmatch(r"\d{4}-\d\d-\d\d( \d\d:\d\d(:\d\d)?)?", literal.this):
                literal.set("this", _iso(_dt(literal.this)))
        for call in tree.find_all(exp.Anonymous):
            if call.name.upper() not in FUNCTIONS and call.name.upper() not in BUILTIN:
                raise SwqlError(f"Unknown function '{call.name}'")
        if rows:
            low, high = int(rows.group(1)), int(rows.group(2))
            tree = tree.limit(high - low + 1).offset(low - 1)
        sql = tree.sql(dialect="sqlite", identify=True)
        with self.lock:
            try:
                fetched = [dict(r) for r in self.db.execute(sql).fetchall()]
            except sqlite3.Error as e:
                raise SwqlError(f"Query failed: {e}")
        for row in fetched:
            for column, kind in kinds.items():
                if row.get(column) is not None:
                    row[column] = bool(row[column]) if kind == "Boolean" else json.loads(row[column])
        return fetched

    def _resolve(self, select, kinds):
        """Check every name of one SELECT and turn navigation into joins."""
        scope, derived = {}, False      # alias (lower) -> (alias, entity)
        tables = [t for t in select.find_all(exp.Table) if t.parent_select is select]
        for table in tables:
            full = ".".join(p.name for p in table.parts)
            entity = self.names.get(full.lower())
            if not entity:
                raise SwqlError(f"Source entity [{full}] not found in catalog")
            alias = table.alias or f"_e{len(scope)}"
            scope[alias.lower()] = (alias, entity)
            table.replace(exp.alias_(exp.Table(this=exp.to_identifier(entity, quoted=True)), alias, table=True))
        derived = any(s.parent_select is select for s in select.find_all(exp.Subquery) if s.alias)
        for star in select.expressions:
            if isinstance(star, exp.Star):
                raise SwqlError("mismatched input '*' expecting an expression list")
        outer, parent = dict(scope), select.parent_select
        while parent is not None:       # correlated subqueries see the outer aliases
            for t in parent.find_all(exp.Table):
                if t.parent_select is parent and t.alias and t.this.name in self.schema:
                    outer.setdefault(t.alias.lower(), (t.alias, t.this.name))
            parent = parent.parent_select
        joined = {}
        aliases = {e.alias.lower() for e in select.expressions if e.alias}
        nodes = [n for n in select.find_all(exp.Dot, exp.Column) if n.parent_select is select
                 and not isinstance(n.parent, exp.Dot)]
        for node in nodes:
            parts = [i.name for i in node.find_all(exp.Identifier, bfs=False)]
            if isinstance(node, exp.Column):
                parts = [p.name for p in node.parts]
            if len(parts) == 1:
                hits = [(a, e) for a, e in scope.values() if parts[0].lower() in self.props[e]]
                if not hits:
                    if parts[0].lower() in aliases or derived:
                        continue
                    raise SwqlError(f"Cannot resolve property {parts[0]}")
                alias, entity = hits[0]
            elif parts[0].lower() in outer:
                alias, entity = outer[parts[0].lower()]
                for nav in parts[1:-1]:
                    link = self.link(entity, nav)
                    if not link:
                        raise SwqlError(f"Cannot resolve property {nav}")
                    key = (alias, nav.lower())
                    if key not in joined:
                        joined[key] = f"_n{id(select) % 9973}_{len(joined)}"
                        select.join(exp.Table(this=exp.to_identifier(link[0], quoted=True)), join_type="left", copy=False,
                                    join_alias=joined[key], on=exp.EQ(this=exp.column(link[1], alias),
                                                                      expression=exp.column(link[2], joined[key])))
                    alias, entity = joined[key], link[0]
            else:
                if derived:
                    continue
                raise SwqlError(f"Cannot resolve property {'.'.join(parts)}")
            prop = self.props[entity].get(parts[-1].lower())
            if not prop:
                raise SwqlError(f"Cannot resolve property {parts[-1]}")
            column = exp.column(prop[0], alias)
            top = node.parent is select and node.arg_key == "expressions"
            if isinstance(node.parent, exp.Alias) and node.parent.parent is select:
                if prop[1] in ("Boolean", "String[]"):
                    kinds[node.parent.alias] = prop[1]
            elif top:
                if prop[1] in ("Boolean", "String[]"):
                    kinds[parts[-1]] = prop[1]
                column = exp.alias_(column, parts[-1])
            node.replace(column)

    # ── data ──────────────────────────────────────────────────────────────────

    def add(self, entity, **values):
        known = {p[0] for p in self.props[entity].values()}
        unknown = set(values) - known
        assert not unknown, f"{entity} has no {unknown}"
        row = {k: _iso(v) if isinstance(v, datetime) else json.dumps(v) if isinstance(v, list) else v for k, v in values.items()}
        self.db.execute(f'INSERT INTO "{entity}" ({", ".join(chr(34) + k + chr(34) for k in row)}) '
                        f'VALUES ({", ".join("?" * len(row))})', list(row.values()))

    def _seed_metadata(self):
        for name, e in self.schema.items():
            self.add("Metadata.Entity", FullName=name, Name=name.rpartition(".")[2], Namespace=name.rpartition(".")[0],
                     Type="System.Entity", BaseType=e["base"], IsAbstract=name.startswith("System."), CanRead=True,
                     IsObsolete=False, IsInternal=False, Summary=e["summary"])
            for prop, kind, summary, own in self.props[name].values():
                self.add("Metadata.Property", EntityName=name, Name=prop, Type=f"System.{kind}", IsNavigable=False,
                         IsKey=prop == e.get("key"), IsInherited=not own, IsMetric=False, CanRead=True, IsObsolete=False,
                         IsInternal=False, Values=[], Summary=summary or "ToDo")
            for nav, target in e["links"]:
                self.add("Metadata.Property", EntityName=name, Name=nav, Type=target, IsNavigable=True, IsKey=False,
                         IsInherited=False, CanRead=True, IsObsolete=False, IsInternal=False, Values=[])
                link = self.link(name, nav)
                if link:
                    back = next((n for n, t in self.schema[target]["links"] if t == name), None)
                    key = self.schema[target].get("key") == link[2]
                    self.add("Metadata.Relationship", Name=f"{name}{nav}", BaseType="System.Reference", SourceType=name,
                             TargetType=target, SourcePropertyName=nav, TargetPropertyName=back,
                             SourcePrimaryKeyNames=[] if key else [link[1]], SourceForeignKeyNames=[link[1]] if key else [],
                             TargetPrimaryKeyNames=[link[2]] if key else [], TargetForeignKeyNames=[] if key else [link[2]],
                             IsObsolete=False, IsInternal=False)

    def _seed_estate(self):
        add, t0, now = self.add, self.t0, self.now
        local = lambda t: t + LOCAL_OFFSET                                       # noqa: E731
        m = lambda n: t0 + timedelta(minutes=n)                                  # noqa: E731
        for code, name in ((0, "Unknown"), (1, "Up"), (2, "Down"), (3, "Warning"), (4, "Shutdown"), (5, "Testing"),
                           (6, "Dormant"), (9, "Unmanaged"), (10, "Unplugged"), (12, "Unreachable"), (14, "Critical")):
            add("Orion.StatusInfo", StatusId=code, StatusName=name, ShortDescription=name)
        types = {1: "Node Down", 5: "Node Up", 10: "Interface Down", 14: "Node Rebooted", 520: "Application Down",
                 5000: "Alert Triggered", 5001: "Alert Reset", 8: "Node Unreachable", 700: "Configuration Changed"}
        for code, name in types.items():
            add("Orion.EventTypes", EventType=code, Name=name)
        add("Orion.Engines", EngineID=1, ServerName="ORION01", IP="10.0.0.5", ServerType="Primary", KeepAlive=now,
            EngineVersion="2026.2.0", Nodes=9, LicenseKey="SECRET-LICENSE", MinutesSinceKeepAlive=0)
        for name in ("NPM", "NCM", "SAM"):
            add("Orion.InstalledModule", Name=name, Version="2026.2", IsEval=False, IsExpired=False)
        # id, name, ip, vendor, machine, status, parent-link loss, cpu, city, role owner
        nodes = [
            (1, "dc1-core-sw01", "10.1.0.1", "Cisco", "Catalyst 9500", 1, 0, 22, "Frankfurt", "Network"),
            (2, "dc1-dist-sw02", "10.1.0.2", "Cisco", "Catalyst 9300", 2, 100, 18, "Frankfurt", "Network"),
            (3, "web01", "10.1.10.11", "net-snmp", "Linux", 1, 0, 31, "Frankfurt", "Shop"),
            (4, "app01", "10.1.20.21", "net-snmp", "Linux", 12, 100, 28, "Frankfurt", "Shop"),
            (5, "app02", "10.1.20.22", "net-snmp", "Linux", 12, 100, 27, "Frankfurt", "Shop"),
            (6, "db01", "10.1.20.31", "Windows", "Windows 2022 Server", 12, 100, 41, "Frankfurt", "DBA"),
            (7, "reports01", "10.1.10.40", "Windows", "Windows 2022 Server", 14, 0, 96, "Frankfurt", "Finance"),
            (8, "ny-edge-rt01", "10.2.0.1", "Cisco", "ISR 4431", 1, 0, 12, "New York", "Network"),
            (9, "ny-files01", "10.2.10.5", "Windows", "Windows 2022 Server", 1, 0, 9, "New York", "IT"),
        ]
        behind = {2, 4, 5, 6}
        for i, name, ip, vendor, machine, status, loss, cpu, city, owner in nodes:
            boot = m(-25) if i == 8 else now - timedelta(days=40 + i)
            add("Orion.Nodes", NodeID=i, Caption=name, IPAddress=ip, IP_Address=ip, IP=ip, DNS=f"{name}.acme.example",
                SysName=name, Vendor=vendor, MachineType=machine, Status=status, EngineID=1, PercentLoss=loss,
                StatusDescription="Node status is " + {1: "Up", 2: "Down", 12: "Unreachable", 14: "Critical"}[status] + ".",
                LastSync=local(m(88)), ResponseTime=-1 if loss else 2, AvgResponseTime=2, CPULoad=cpu, PercentMemoryUsed=50 + i, LastBoot=local(boot),
                UnManaged=False, External=False, Community="SECRET-RO", RWCommunity="SECRET-RW", DisplayName=name,
                DetailsUrl=f"/Orion/NetPerfMon/NodeDetails.aspx?NetObject=N:{i}", IsServer=i in (3, 4, 5, 6, 7, 9))
            add("Orion.NodesCustomProperties", NodeID=i, City=city, Environment="Production", Owner=owner)
            add("Orion.NodeIPAddresses", NodeID=i, IPAddress=ip, IPAddressType="IPv4", InterfaceIndex=1)
            for step in range(0, 6 * 60 + 1, 5):                                 # last six hours
                at = now - timedelta(minutes=6 * 60 - step)
                bad = i in behind and at >= t0
                lost = 0 if not bad else 100 if at >= m(4) else 35
                add("Orion.ResponseTime", NodeID=i, DateTime=local(at), Archive=0, PercentLoss=lost, Availability=100 - lost,
                    AvgResponseTime=2 if not lost else 180 if lost < 100 else None)
                if lost < 100:
                    add("Orion.CPULoad", NodeID=i, DateTime=local(at), Archive=0, AvgLoad=cpu, MaxLoad=min(100, cpu + 3),
                        MinLoad=cpu - 2, AvgPercentMemoryUsed=50 + i)
        # id, node, name, alias, status
        interfaces = [(11, 1, "TenGigabitEthernet1/0/49", "uplink to dc1-dist-sw02", 3), (12, 1, "TenGigabitEthernet1/0/50", "to web01 / reports01", 1),
                      (21, 2, "TenGigabitEthernet1/1/1", "uplink to dc1-core-sw01", 0), (81, 8, "GigabitEthernet0/0/0", "WAN", 1)]
        for i, node, name, alias, status in interfaces:
            hurt = i == 11
            add("Orion.NPM.Interfaces", InterfaceID=i, NodeID=node, Name=name, Caption=f"{name} · {alias}", Alias=alias, Status=status,
                AdminStatus=1, OperStatus=1, Speed=1e10, DuplexMode=2 if hurt else 3, InErrorsToday=918400 if hurt else 0,
                CRCAlignErrorsToday=911000 if hurt else 0, InPercentUtil=4.0, OutPercentUtil=6.0, UnManaged=False)
            for step in range(0, 6 * 60 + 1, 5):
                at = now - timedelta(minutes=6 * 60 - step)
                bad = hurt and at >= t0
                add("Orion.NPM.InterfaceErrors", NodeID=node, InterfaceID=i, DateTime=local(at), Archive=0, InErrors=48000 if bad else 0,
                    CRCAlignErrors=47600 if bad else 0, OutErrors=0, InDiscards=0, OutDiscards=9000 if bad else 0)
                add("Orion.NPM.InterfaceTraffic", NodeID=node, InterfaceID=i, DateTime=local(at), Archive=0,
                    InAveragebps=2e6 if bad else 4.1e8, OutAveragebps=1e6 if bad else 6.0e8, PercentUtil=0.1 if bad else 5.0)
        for i, node, name, used in ((1, 6, "D:\\ Data", 71), (2, 7, "C:\\", 64), (3, 3, "/", 38)):
            add("Orion.Volumes", VolumeID=i, NodeID=node, Caption=name, VolumePercentUsed=used, VolumeType="Fixed Disk", Status=1,
                VolumeSize=5e11, VolumeSpaceUsed=5e9 * used)
            for hour in range(24):
                add("Orion.VolumeUsageHistory", NodeID=node, VolumeID=i, DateTime=local(now - timedelta(hours=hour)), DiskSize=5e11,
                    AvgDiskUsed=5e9 * used, PercentDiskUsed=used)
        for a, ai, b, bi in ((1, 11, 2, 21), (1, 12, 3, 0), (1, 12, 7, 0), (2, 0, 4, 0), (2, 0, 5, 0), (2, 0, 6, 0), (8, 0, 9, 0)):
            add("Orion.TopologyConnections", SrcNodeID=a, SrcInterfaceID=ai, DestNodeID=b, DestInterfaceID=bi, SrcOrionNodeID=a,
                DestOrionNodeID=b, LayerType="L2", LastUpdateUtc=now - timedelta(hours=3))
        for i, child, name in ((1, 4, "app01"), (2, 5, "app02"), (3, 6, "db01")):
            add("Orion.Dependencies", DependencyId=i, Name=f"dc1-dist-sw02 -> {name}", ParentUri="swis://orion01/Orion/Orion.Nodes/NodeID=2",
                ChildUri=f"swis://orion01/Orion/Orion.Nodes/NodeID={child}", ParentEntityType="Orion.Nodes", ParentNetObjectID=2,
                ChildEntityType="Orion.Nodes", ChildNetObjectID=child, AutoManaged=True)
        add("Orion.Container", ContainerID=1, Name="Online Shop", Status=2)
        for node, name, status in ((3, "web01", 1), (4, "app01", 12), (5, "app02", 12), (6, "db01", 12)):
            add("Orion.ContainerMembers", ContainerID=1, MemberPrimaryID=node, MemberEntityType="Orion.Nodes", Name=name, Status=status)
        # applications
        for i, node, name, status in ((1, 3, "Checkout", 2), (2, 4, "Order Service", 12), (3, 7, "Finance Reports", 1)):
            add("Orion.APM.Application", ApplicationID=i, ID=i, NodeID=node, Name=name, DisplayName=name, Status=status, UnManaged=False)
            add("Orion.APM.Component", ComponentID=i * 10, ApplicationID=i, Name=f"{name} HTTP check", Status=status, Disabled=False)
            error = "Unable to connect to app01.acme.example:8443: connection timed out" if i == 1 else None
            add("Orion.APM.CurrentStatistics", NodeID=node, ApplicationID=i, ComponentID=i * 10, ComponentName=f"{name} HTTP check",
                ErrorMessage=error, ComponentResponseTime=None if i < 3 else 45)
            add("Orion.APM.CurrentComponentStatus", ComponentID=i * 10, ApplicationID=i, TimeStamp=now, ErrorMessage=error,
                LastTimeUp=m(6) if i == 1 else now)
        add("Orion.APM.ApplicationTcpConnection", ID=1, ClientNodeID=3, ServerNodeID=4, ClientProcessName="nginx", ServerProcessName="orders",
            ServerPort=8443, ClientApplicationID=1, ServerApplicationID=2, Status=2, LastSeenTimeStamp=m(3))
        # alerts: (id, name, severity, object type)
        for i, name, severity, kind in ((1, "Node is down", 2, "Node"), (2, "High interface errors", 1, "Interface"),
                                        (3, "Application is down", 2, "APM: Application"), (4, "High CPU", 1, "Node")):
            add("Orion.AlertConfigurations", AlertID=i, Name=name, Severity=severity, ObjectType=kind, Enabled=True,
                AlertMessage=f"{name}: ${{N=SwisEntity;M=Caption}}", Description=f"Fires when: {name.lower()}.")
        for i, alert, caption, node, node_name, at, message in (
                (1, 4, "reports01", 7, "reports01", now - timedelta(days=3), "High CPU: reports01 at 96%"),
                (2, 2, "TenGigabitEthernet1/0/49", 1, "dc1-core-sw01", m(2), "High interface errors: dc1-core-sw01 TenGigabitEthernet1/0/49, CRC errors rising"),
                (3, 1, "dc1-dist-sw02", 2, "dc1-dist-sw02", m(4), "Node is down: dc1-dist-sw02"),
                (4, 3, "Checkout", 3, "web01", m(6), "Application is down: Checkout on web01")):
            add("Orion.AlertObjects", AlertObjectID=i, AlertID=alert, EntityCaption=caption, RelatedNodeId=node, RelatedNodeCaption=node_name,
                LastTriggeredDateTime=at, TriggeredCount=1, IsActiveAlert=True, EntityType="Orion.Nodes" if alert in (1, 4) else None)
            add("Orion.AlertActive", AlertActiveID=i, AlertObjectID=i, TriggeredDateTime=at, TriggeredMessage=message, Acknowledged=None)
            add("Orion.AlertHistory", AlertHistoryID=i, AlertObjectID=i, AlertActiveID=i, EventType=0, TimeStamp=at, Message=message)
        events = [(m(-25), 14, 8, "ny-edge-rt01 rebooted"), (m(-1), 700, 1, "Configuration change detected on dc1-core-sw01"),
                  (m(4), 1, 2, "dc1-dist-sw02 has stopped responding (Request Timed Out)"), (m(4.5), 8, 4, "app01 is unreachable: parent dc1-dist-sw02 is down"),
                  (m(4.5), 8, 5, "app02 is unreachable: parent dc1-dist-sw02 is down"), (m(4.6), 8, 6, "db01 is unreachable: parent dc1-dist-sw02 is down"),
                  (m(6), 520, 3, "Application Checkout on web01 is down")]
        for i, (at, kind, node, message) in enumerate(events, 1):
            add("Orion.Events", EventID=i, EventTime=local(at), EventType=kind, NetworkNode=node,
                NetObjectID=1 if kind == 520 else node, NetObjectType="AA" if kind == 520 else "N",
                NetObjectValue="Checkout" if kind == 520 else None,
                EngineID=1, Message=message, Acknowledged=0)
        for node, start, state in ((2, m(4), 2), (4, m(4.5), 12), (5, m(4.5), 12), (6, m(4.6), 12)):
            add("Orion.NetObjectDowntime", EntityId=node, NodeId=node, DateTimeFrom=local(start), DateTimeUntil=None, State=state,
                EntityType="Orion.Nodes")
        # changes
        add("Orion.Accounts", AccountID="ACME\\jlee", Enabled="Y")
        for code, name in ((1, "Orion.UserLoggedIn"), (52, "NCM.ConfigChanged")):
            add("Orion.AuditingActionTypes", ActionTypeID=code, ActionType=name, ActionTypeDisplayName=name)
        add("Orion.AuditingEvents", AuditEventID=1, TimeLoggedUtc=m(-9), AccountID="ACME\\jlee", ActionTypeID=1, AuditEventMessage="User ACME\\jlee logged in")
        add("Orion.AuditingEvents", AuditEventID=2, TimeLoggedUtc=m(-2), AccountID="ACME\\jlee", ActionTypeID=52, NetworkNode=1,
            AuditEventMessage="User ACME\\jlee executed script 'std-port-template' on dc1-core-sw01")
        config = ("hostname dc1-core-sw01\n!\ninterface TenGigabitEthernet1/0/49\n description uplink to dc1-dist-sw02\n"
                  " switchport mode trunk\n{duplex}!\ninterface TenGigabitEthernet1/0/50\n switchport mode trunk\n!\nend\n")
        for node, core, name in (("a1", 1, "dc1-core-sw01"), ("a2", 2, "dc1-dist-sw02"), ("a8", 8, "ny-edge-rt01")):
            add("NCM.Nodes", NodeID=node, CoreNodeID=core, NodeCaption=name, Vendor="Cisco", Community="SECRET-RO", Password="SECRET-PW",
                EnablePassword="SECRET-EN", Username="ncm")
            if "NCM.NodeProperties" in self.schema:
                add("NCM.NodeProperties", NodeID=node, CoreNodeID=core)
        for i, node, at, text in (("c1", "a1", now - timedelta(days=1), config.format(duplex=" duplex auto\n")),
                                  ("c2", "a1", m(-1), config.format(duplex=" duplex half\n")),
                                  ("c3", "a8", now - timedelta(days=1), "hostname ny-edge-rt01\nend\n")):
            add("NCM.ConfigArchive", ConfigID=i, NodeID=node, ConfigTitle=f"{i} Running", DownloadTime=local(at), ModifiedTime=local(at),
                ConfigType="Running", Config=text, Baseline=False, IsBinary=False)
        if "Orion.OLM.LogEntry" in self.schema:
            for i, (at, message) in enumerate(((m(-2), "%SYS-5-CONFIG_I: Configured from console by jlee on vty0"),
                                               (m(0), "%CDP-4-DUPLEX_MISMATCH: duplex mismatch discovered on TenGigabitEthernet1/0/49 (not half duplex)"),
                                               (m(1), "%CDP-4-DUPLEX_MISMATCH: duplex mismatch discovered on TenGigabitEthernet1/0/49 (not half duplex)")), 1):
                add("Orion.OLM.LogEntry", LogEntryID=i, LogEntryTypeID=1, NodeID=1, DateTime=at, MessageDateTime=at, Message=message, Level="Warning")
            add("Orion.OLM.LogEntryType", LogEntryTypeID=1, Name="Syslog", Type="Orion.Syslog")
        self.db.commit()


def make_server(host="127.0.0.1", port=17774, t0=None, certfile=None, keyfile=None):
    """A server ready for serve_forever(); `server.queries` records what it was sent."""
    swis = Swis(t0)
    token = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path != PATH:
                return self._send(404, {"Message": "Endpoint not found."})
            if self.headers.get("Authorization") != token:
                return self._send(401, {"Message": "Unauthorized"})
            request = json.loads(body)
            self.server.queries.append(request.get("query"))
            try:
                self._send(200, {"results": swis.query(request.get("query") or "", request.get("parameters"))})
            except (SwqlError, sqlglot.errors.SqlglotError) as e:
                self._send(400, {"Message": str(e), "ExceptionType": "System.ServiceModel.FaultException", "FullException": str(e)})

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.queries, server.swis = [], swis
    if certfile:
        import ssl
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile, keyfile)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def self_signed(directory, host="localhost"):
    """Write a throwaway certificate and key for `host`; return their paths."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, host)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False).sign(key, hashes.SHA256()))
    paths = os.path.join(directory, "cert.pem"), os.path.join(directory, "key.pem")
    with open(paths[0], "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(paths[1], "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return paths


if __name__ == "__main__":
    import tempfile
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=17774)
    args = parser.parse_args()
    start = os.environ.get("SWIS_MOCK_T0")
    t0 = datetime.fromtimestamp(float(start), timezone.utc).replace(tzinfo=None) if start else None
    # SWIS speaks HTTPS only, with a self-signed certificate until it is replaced.
    cert, key = self_signed(tempfile.mkdtemp(prefix="swis-mock-"))
    httpd = make_server(args.host, args.port, t0, cert, key)
    print(f"mock SWIS on https://{args.host}:{args.port}  user={USER} password={PASSWORD}  T0={httpd.swis.t0.isoformat()}Z", flush=True)
    httpd.serve_forever()
