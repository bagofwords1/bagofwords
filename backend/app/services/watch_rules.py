"""What a watch's rule means: column types, matching, and when it trips.

Pure functions, no database: `inspect_columns` and `evaluate` read a query's
result, `advance` turns one check into the watch's next state and what to do.

A condition is one column, one operator and one value; the operators depend on
the column's type. All conditions are read on the same row. An empty value
never matches anything, "is not" included.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

import pandas as pd

from app.models.watch import (
    STATUS_ERROR, STATUS_NO_DATA, STATUS_NORMAL, STATUS_TRIPPED,
)

OPERATORS = {
    "number": ("lt", "gt", "eq", "ne"),
    "text": ("eq", "ne", "contains", "not_contains"),
    "date": ("older_than", "before", "after"),
    "bool": ("is_true", "is_false"),
}
ROWS = ("latest", "any", "sum", "avg")
UNITS = ("hours", "days")

# Told once, after this many checks in a row without an answer.
PROBLEM_AFTER = 3
# Matching rows kept with a check, for the alert and the prompt.
SAMPLE_ROWS = 5
SAMPLE_COLUMNS = 12
SAMPLE_CELL = 200

_DATE_RE = re.compile(r"^\d{4}-\d{2}(-\d{2}([ T]\d{2}:\d{2}.*)?)?$")


class RuleError(Exception):
    """The rule cannot be read on this result. `code` is the watch's error code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class Outcome:
    # True / False, or None when there was nothing to compare.
    matched: Optional[bool]
    # {"items": [{"column", "value"}], "matched_rows": n, "total_rows": n, "rows": [...]}
    value: Dict[str, Any] = field(default_factory=dict)


# ── column types ─────────────────────────────────────────────────────────

def column_type(series: pd.Series) -> str:
    """'number', 'date', 'bool' or 'text', from the values themselves: many
    drivers hand back dates as text and decimals as objects."""
    if pd.api.types.is_bool_dtype(series):
        return "bool"
    if pd.api.types.is_numeric_dtype(series):
        return "number"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "date"
    values = [v for v in series.head(1000).tolist() if not _empty(v)][:200]
    if not values:
        return "text"
    if all(isinstance(v, bool) for v in values):
        return "bool"
    if all(isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) for v in values):
        return "number"
    if all(isinstance(v, (date, datetime)) or (isinstance(v, str) and _DATE_RE.match(v.strip())) for v in values):
        return "date"
    return "text"


def inspect_columns(df: pd.DataFrame) -> List[Dict[str, Any]]:
    """Name and type; `empty` when no value tells the type, so it is a guess."""
    out = []
    for i, c in enumerate(df.columns):
        series = df.iloc[:, i]
        out.append({"name": str(c), "type": column_type(series), "empty": all(_empty(v) for v in series.tolist())})
    return out


def default_rows(columns: List[Dict[str, str]]) -> str:
    return "latest" if any(c["type"] == "date" for c in columns) else "any"


def _empty(v: Any) -> bool:
    if v is None:
        return True
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


# ── one value ────────────────────────────────────────────────────────────

def _number(v: Any) -> Optional[float]:
    if _empty(v) or isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(n) else n


def _moment(v: Any) -> Optional[datetime]:
    """A UTC datetime. A value without a timezone is read as UTC."""
    if _empty(v):
        return None
    try:
        ts = pd.to_datetime(v, utc=True)
    except (TypeError, ValueError, OverflowError):
        return None
    return None if _empty(ts) else ts.to_pydatetime()


def _bool(v: Any) -> Optional[bool]:
    if _empty(v):
        return None
    if isinstance(v, str):
        return {"true": True, "t": True, "yes": True, "1": True,
                "false": False, "f": False, "no": False, "0": False}.get(v.strip().lower())
    if v in (0, 1):
        return bool(v)
    return None


def _read(cond: dict, v: Any) -> Any:
    kind = cond["type"]
    if kind == "number":
        return _number(v)
    if kind == "date":
        return _moment(v)
    if kind == "bool":
        return _bool(v)
    return None if _empty(v) else str(v)


def _matches(cond: dict, got: Any, now: datetime) -> bool:
    if got is None:
        return False
    op, kind, want = cond["op"], cond["type"], cond.get("value")
    if kind == "bool":
        return got is (op == "is_true")
    if kind == "number":
        want = float(want)
        if op == "lt":
            return got < want
        if op == "gt":
            return got > want
        same = math.isclose(got, want, rel_tol=1e-9, abs_tol=1e-9)
        return same if op == "eq" else not same
    if kind == "date":
        if op == "older_than":
            return got < now - timedelta(**{cond.get("unit") or "days": float(want)})
        day = _moment(want)
        if op == "before":
            return got < day
        # "after the 10th" starts when the 10th is over.
        return got >= day + timedelta(days=1) if len(str(want)) == 10 else got > day
    a, b = got.casefold().strip(), str(want).casefold().strip()
    if op == "contains":
        return b in a
    if op == "not_contains":
        return b not in a
    return (a == b) if op == "eq" else (a != b)


def _show(v: Any) -> Any:
    """A JSON value to keep and show."""
    if _empty(v):
        return None
    if isinstance(v, bool):
        return v
    if hasattr(v, "item"):  # a numpy scalar
        v = v.item()
    if isinstance(v, (bool, int)):
        return v
    if isinstance(v, (float, Decimal)):
        f = float(v)
        return int(f) if f.is_integer() and abs(f) < 1e15 else round(f, 6)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v)[:SAMPLE_CELL]


# ── the rule on a result ─────────────────────────────────────────────────

def evaluate(rule: dict, df: pd.DataFrame, now: Optional[datetime] = None) -> Outcome:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    total = int(len(df))
    if rule.get("has_rows"):
        return Outcome(total > 0, _value([], total, total, _sample(df, range(min(total, SAMPLE_ROWS)))))

    names = [str(c) for c in df.columns]
    conditions = rule["conditions"]
    positions = {}
    for c in conditions:
        if c["column"] not in names:
            raise RuleError("column_missing", f"The query no longer returns the column \"{c['column']}\".")
        positions[c["column"]] = names.index(c["column"])
    if total == 0:
        return Outcome(None, _value([], 0, 0, []))

    read = {}
    for i, c in enumerate(conditions):
        raw = df.iloc[:, positions[c["column"]]].tolist()
        read[i] = [_read(c, v) for v in raw]
        if all(v is None for v in read[i]) and any(not _empty(v) for v in raw):
            raise RuleError("column_type", f"The column \"{c['column']}\" no longer holds a {c['type']}.")

    every = rule.get("match", "all") == "all"

    def verdict(values: List[Any]) -> bool:
        hits = [_matches(c, v, now) for c, v in zip(conditions, values)]
        return all(hits) if every else any(hits)

    rows = rule.get("rows") or "any"
    if rows in ("sum", "avg"):
        totals = []
        for i in range(len(conditions)):
            numbers = [v for v in read[i] if v is not None]
            totals.append(None if not numbers else
                          (math.fsum(numbers) if rows == "sum" else math.fsum(numbers) / len(numbers)))
        items = [{"column": c["column"], "value": _show(v)} for c, v in zip(conditions, totals)]
        if all(v is None for v in totals):
            return Outcome(None, _value(items, 0, total, []))
        matched = verdict(totals)
        return Outcome(matched, _value(items, total if matched else 0, total, []))

    if rows == "latest":
        at = _latest_row(df)
        values = [read[i][at] for i in range(len(conditions))]
        items = [{"column": c["column"], "value": _show(df.iat[at, positions[c["column"]]])} for c in conditions]
        if all(v is None for v in values):
            return Outcome(None, _value(items, 0, total, []))
        matched = verdict(values)
        return Outcome(matched, _value(items, 1 if matched else 0, total, _sample(df, [at])))

    if all(v is None for i in read for v in read[i]):
        return Outcome(None, _value([], 0, total, []))
    hits = [r for r in range(total) if verdict([read[i][r] for i in range(len(conditions))])]
    at = hits[0] if hits else _closest_row(conditions[0], read[0])
    items = [{"column": c["column"], "value": _show(df.iat[at, positions[c["column"]]])} for c in conditions]
    return Outcome(bool(hits), _value(items, len(hits), total, _sample(df, hits[:SAMPLE_ROWS])))


def _latest_row(df: pd.DataFrame) -> int:
    """The row with the newest date in the first date column, else the last row."""
    for i in range(len(df.columns)):
        if column_type(df.iloc[:, i]) == "date":
            best, at = None, len(df) - 1
            for r, v in enumerate(df.iloc[:, i].tolist()):
                m = _moment(v)
                if m is not None and (best is None or m >= best):
                    best, at = m, r
            return at
    return len(df) - 1


def _closest_row(cond: dict, values: List[Any]) -> int:
    """With no row matching, the one nearest to it: the lowest for "is below"
    or an old date, the highest for "is above"."""
    known = [(v, r) for r, v in enumerate(values) if v is not None]
    if not known or cond["type"] in ("text", "bool"):
        return known[0][1] if known else 0
    pick = max if cond["op"] in ("gt", "after") else min
    return pick(known, key=lambda t: t[0])[1]


def _sample(df: pd.DataFrame, at) -> List[dict]:
    names = [str(c) for c in df.columns][:SAMPLE_COLUMNS]
    return [{n: _show(df.iat[r, i]) for i, n in enumerate(names)} for r in at]


def _value(items, matched_rows, total_rows, rows) -> dict:
    return {"items": items, "matched_rows": int(matched_rows), "total_rows": int(total_rows), "rows": rows}


# ── from one check to the next state ─────────────────────────────────────

EVENT_TRIPPED = "tripped"
EVENT_REMINDER = "reminder"
EVENT_NORMAL = "normal"
EVENT_PROBLEM = "problem"


@dataclass
class State:
    status: str
    match_streak: int = 0
    failure_streak: int = 0
    tripped_at: Optional[datetime] = None
    last_notified_at: Optional[datetime] = None


def advance(state: State, outcome: Optional[Outcome], now: datetime, *,
            trip_after: int = 1, remind_every_hours: Optional[int] = None):
    """(next state, event or None). `outcome` None = the check failed.

    A trip is one episode: it opens when the rule has matched `trip_after`
    checks in a row and closes on the first check that does not match. No data
    and failed checks neither open nor close it."""
    if outcome is None or outcome.matched is None:
        failures = state.failure_streak + 1
        nxt = State(STATUS_ERROR if outcome is None else STATUS_NO_DATA, 0, failures,
                    state.tripped_at, state.last_notified_at)
        return nxt, (EVENT_PROBLEM if failures == PROBLEM_AFTER else None)

    if not outcome.matched:
        closed = state.tripped_at is not None
        return State(STATUS_NORMAL), (EVENT_NORMAL if closed else None)

    streak = state.match_streak + 1
    if state.tripped_at is not None:
        since = state.last_notified_at or state.tripped_at
        due = bool(remind_every_hours) and now - since >= timedelta(hours=remind_every_hours)
        return (State(STATUS_TRIPPED, streak, 0, state.tripped_at, now if due else state.last_notified_at),
                EVENT_REMINDER if due else None)
    if streak >= max(1, trip_after):
        return State(STATUS_TRIPPED, streak, 0, now, now), EVENT_TRIPPED
    return State(STATUS_NORMAL, streak, 0), None


# ── can this query be watched ────────────────────────────────────────────

_LITERAL_DATE = re.compile(
    r"\b(?:19|20)\d{2}[-/](?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])\b"
    r"|\b(?:0?[1-9]|[12]\d|3[01])[/.](?:0?[1-9]|[12]\d|3[01])[/.](?:19|20)\d{2}\b"
    r"|\b(?:date|datetime|Timestamp|DATE)\s*\(\s*(?:19|20)\d{2}\s*,\s*\d{1,2}\s*,\s*\d{1,2}"
)
# Bounds written to mean "since ever" or "no end": the result still moves.
_SENTINELS = ("1900-01-01", "1970-01-01", "2000-01-01")


def fixed_dates(code: str, params: Optional[dict] = None) -> List[str]:
    """Literal dates in the code or its values, which keep a query on the same days."""
    lines = [line for line in (code or "").splitlines() if not line.lstrip().startswith(("#", "--"))]
    found = [m.group(0) for m in _LITERAL_DATE.finditer("\n".join(lines))]
    for v in _flat((params or {}).values()):
        found += [m.group(0) for m in _LITERAL_DATE.finditer(str(v))]
    return list(dict.fromkeys(d for d in found if d not in _SENTINELS))[:10]


def _flat(values):
    for v in values:
        if isinstance(v, dict):
            yield from _flat(v.values())
        elif isinstance(v, (list, tuple)):
            yield from _flat(v)
        else:
            yield v
