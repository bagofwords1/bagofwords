"""Mobile RUM crash and health views, built from Analytics events.

AppDynamics keeps crash detail in the Events Service, not in the Controller
metric tree, so these are ADQL queries over the documented Mobile event
types and need Analytics enabled on the connection:

    mobile_crash_reports     one event per crash
    mobile_session_records   one event per session
    mobile_snapshots         one event per network request

Field names are the ones the vendor's ADQL reference lists for each type.
This module builds the query text and shapes the replies; it sends nothing.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Tuple

CRASHES, SESSIONS, REQUESTS = "mobile_crash_reports", "mobile_session_records", "mobile_snapshots"

# Dimensions a crash breakdown can use → the same dimension on sessions, when
# sessions carry it (the denominator of a crash rate). The reference lists
# no platform on sessions, and names the manufacturer differently there.
BREAKDOWNS: Dict[str, Optional[str]] = {
    "mobileappversion": "mobileappversion",
    "devicemodel": "devicemodel",
    "devicemanufacturer": "devicename",
    "osversion": "osversion",
    "carrier": "carrier",
    "connectiontype": "connectiontype",
    "geocountry": "geocountry",
    "platform": None,
}

CRASH_GROUP_COLUMNS = (
    "groupid", "crashfunction", "mobileappname", "platform", "crashes",
)
BREAKDOWN_COLUMNS = ("dimension", "value", "crashes", "sessions", "crashes_per_session")
SCORECARD_COLUMNS = (
    "mobileappname", "platform", "requests", "avg_request_time_ms", "http_errors",
    "http_error_rate", "crashes", "coverage",
)

_SAFE_VALUE = re.compile(r"[^'\"`\\;\x00-\x1f]{1,200}\Z")


def scope_clause(spec: dict) -> str:
    """` WHERE ...` for the app the query is about, or '' for every app.

    `app_key` is the EUM app key; `mobile_app_name` the app's name. Values go
    into the query text, so anything that could close the literal is refused.
    """
    parts = []
    for key, column in (("app_key", "appkey"), ("mobile_app_name", "mobileappname")):
        value = spec.get(key)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or not _SAFE_VALUE.match(value):
            raise ValueError(
                f'"{key}" must be plain text without quotes, backslashes or semicolons.'
            )
        parts.append(f"{column} = '{value}'")
    return f" WHERE {' AND '.join(parts)}" if parts else ""


def crash_groups_query(spec: dict) -> str:
    return (f"SELECT groupid, crashfunction, mobileappname, platform, count(*) "
            f"FROM {CRASHES}{scope_clause(spec)}")


def breakdown_dimension(spec: dict) -> str:
    dimension = spec.get("by") or "mobileappversion"
    if dimension not in BREAKDOWNS:
        raise ValueError(f'"by" must be one of: {", ".join(BREAKDOWNS)}.')
    return dimension


def breakdown_queries(spec: dict) -> Tuple[str, Optional[str]]:
    """(crashes by dimension, sessions by the same dimension or None)."""
    dimension = breakdown_dimension(spec)
    where = scope_clause(spec)
    on_sessions = BREAKDOWNS[dimension]
    # Sessions have no appkey filter problem: both types carry appkey and
    # mobileappname, so the same scope applies.
    return (
        f"SELECT {dimension}, count(*) FROM {CRASHES}{where}",
        f"SELECT {on_sessions}, count(*) FROM {SESSIONS}{where}" if on_sessions else None,
    )


def scorecard_queries(spec: dict) -> Dict[str, str]:
    where = scope_clause(spec)
    errors = f"{where} AND httpstatuscode >= 400" if where else " WHERE httpstatuscode >= 400"
    return {
        "requests": f"SELECT mobileappname, platform, count(*), avg(networkrequesttime) FROM {REQUESTS}{where}",
        "http_errors": f"SELECT mobileappname, platform, count(*) FROM {REQUESTS}{errors}",
        "crashes": f"SELECT mobileappname, platform, count(*) FROM {CRASHES}{where}",
    }


def _number(value: object) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _count(value: object) -> int:
    number = _number(value)
    return int(number) if number is not None else 0


def crash_group_rows(rows: Iterable[list]) -> List[dict]:
    """Crash groups, most frequent first. A group is one crash signature."""
    out = [
        {"groupid": r[0], "crashfunction": r[1], "mobileappname": r[2], "platform": r[3],
         "crashes": _count(r[4])}
        for r in rows if len(r) >= 5
    ]
    return sorted(out, key=lambda r: (-r["crashes"], str(r["groupid"])))


def breakdown_rows(dimension: str, crashes: Iterable[list], sessions: Optional[Iterable[list]]) -> List[dict]:
    """Crashes per value of `dimension`, with sessions and crashes per session
    where sessions could be counted on the same dimension. `sessions=None`
    means they could not: the rate is then unknown, not zero."""
    by_value = {r[0]: _count(r[1]) for r in crashes if len(r) >= 2}
    session_counts = None if sessions is None else {r[0]: _count(r[1]) for r in sessions if len(r) >= 2}
    out = []
    for value, count in by_value.items():
        had = None if session_counts is None else session_counts.get(value)
        out.append({
            "dimension": dimension, "value": value, "crashes": count, "sessions": had,
            "crashes_per_session": round(count / had, 6) if had else None,
        })
    return sorted(out, key=lambda r: (-r["crashes"], str(r["value"])))


def scorecard_rows(parts: Dict[str, Optional[List[list]]]) -> List[dict]:
    """One row per app and platform. A part that could not be read (None)
    leaves its columns empty and marks every row `partial`."""
    apps: Dict[tuple, dict] = {}

    def row(name, platform) -> dict:
        return apps.setdefault((name, platform), {
            "mobileappname": name, "platform": platform, "requests": None,
            "avg_request_time_ms": None, "http_errors": None, "http_error_rate": None, "crashes": None,
        })

    known = {name: rows for name, rows in parts.items() if rows is not None}
    for r in known.get("requests", []):
        if len(r) >= 4:
            entry = row(r[0], r[1])
            entry["requests"] = _count(r[2])
            entry["avg_request_time_ms"] = _number(r[3])
    for r in known.get("http_errors", []):
        if len(r) >= 3:
            row(r[0], r[1])["http_errors"] = _count(r[2])
    for r in known.get("crashes", []):
        if len(r) >= 3:
            row(r[0], r[1])["crashes"] = _count(r[2])

    coverage = "complete" if len(known) == len(parts) else "partial"
    out = []
    for entry in apps.values():
        # A part that was read and has no row for this app counted nothing.
        for name, column in (("requests", "requests"), ("http_errors", "http_errors"), ("crashes", "crashes")):
            if name in known and entry[column] is None:
                entry[column] = 0
        if entry["requests"] and entry["http_errors"] is not None:
            entry["http_error_rate"] = round(entry["http_errors"] / entry["requests"], 6)
        out.append({**entry, "coverage": coverage})
    return sorted(out, key=lambda r: (str(r["mobileappname"]), str(r["platform"])))
