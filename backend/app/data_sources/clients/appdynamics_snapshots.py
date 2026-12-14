"""Inside one AppDynamics transaction snapshot: its exit calls, its call
graph, and the methods and calls where the time went.

Two sources, kept apart because they are not equally dependable:

- Exit calls come from the documented REST API (`request-snapshots` with
  `need-exit-calls=true`). The docs name the parameter but not the shape of
  an exit call, so every field is read defensively.
- The call graph has no documented API. It is read from the route the
  Controller UI itself uses (`restui/snapshot/getCallGraphRoot`), which can
  change between Controller versions or refuse an API identity. A failure
  there is reported as that, never as "this snapshot has no call graph".

This module is the shaping only: it never makes a request.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional

CALL_GRAPH_PATH = "restui/snapshot/getCallGraphRoot"

# A call graph can be hundreds of levels deep and very wide; both walks below
# are iterative and stop at this many nodes per segment.
MAX_GRAPH_NODES = 20_000
# The window sent with a call-graph request: the segment's start, this many
# minutes either side (the UI does the same).
GRAPH_WINDOW_MINS = 30
# How many segments / snapshots one query may open (one request each).
MAX_SEGMENTS = 10
MAX_HOTSPOT_SNAPSHOTS = 20
DEFAULT_HOTSPOT_SNAPSHOTS = 5
DETAIL_CHARS = 2_000

EXIT_CALL_COLUMNS = (
    "application_name", "requestGUID", "segment_id", "exit_type", "detail",
    "time_ms", "count", "error_count", "calling_method", "to_component",
)
CALL_GRAPH_COLUMNS = (
    "application_name", "requestGUID", "segment_id", "node", "parent", "depth",
    "type", "class_name", "method_name", "line_number", "total_ms", "self_ms",
    "wait_ms", "block_ms", "cpu_ms", "exit_calls", "exit_ms", "exit_detail",
)
HOTSPOT_COLUMNS = (
    "application_name", "kind", "name", "self_ms", "calls", "snapshots", "slowest_ms",
)


def _num(value: object) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _first(source: dict, *keys: str):
    for key in keys:
        if source.get(key) is not None:
            return source[key]
    return None


def _text(value: object) -> Optional[str]:
    if value is None:
        return None
    return str(value)[:DETAIL_CHARS]


def graph_time_range(server_start_ms: object) -> str:
    """The `timeRange` a call-graph request needs: end first, then start,
    then the length in minutes."""
    start = _num(server_start_ms)
    if start is None:
        raise ValueError("the snapshot has no serverStartTime to look its call graph up by")
    half = GRAPH_WINDOW_MINS * 60_000
    return f"Custom_Time_Range.BETWEEN_TIMES.{int(start) + half}.{int(start) - half}.{GRAPH_WINDOW_MINS * 2}"


def exit_call_rows(snapshot: dict, application_name: Optional[str]) -> List[dict]:
    """One row per exit call a snapshot segment carries."""
    calls = _first(snapshot, "snapshotExitCalls", "exitCalls")
    if not isinstance(calls, list):
        return []
    rows = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        rows.append({
            "application_name": application_name,
            "requestGUID": snapshot.get("requestGUID"),
            "segment_id": snapshot.get("id"),
            "exit_type": _first(call, "exitPointName", "type"),
            "detail": _text(call.get("detailString")),
            "time_ms": _num(_first(call, "timeTakenInMillis", "timeTakenInMilliSecs")),
            "count": _num(call.get("count")),
            "error_count": _num(call.get("errorCount")),
            "calling_method": call.get("callingMethod"),
            "to_component": _text(call.get("toComponentId")),
        })
    return rows


def _node_exits(node: dict) -> List[dict]:
    calls = node.get("exitCalls")
    return [c for c in calls if isinstance(c, dict)] if isinstance(calls, list) else []


def call_graph_rows(payload: object, snapshot: dict, application_name: Optional[str]) -> tuple:
    """The call graph of one segment as rows in call order → (rows, cut).

    `payload` is the route's reply: a list whose first element is the root
    (a bare root object is accepted too). `self_ms` is a node's time minus
    its children's. `cut` is True when the graph had more nodes than
    MAX_GRAPH_NODES. Raises ValueError when the reply is not a call graph.
    """
    root = payload[0] if isinstance(payload, list) and payload else payload
    if not isinstance(root, dict) or not any(k in root for k in ("children", "methodName", "name", "className")):
        raise ValueError("not a call graph")
    rows: List[dict] = []
    stack = [(root, None, 0)]
    cut = False
    while stack:
        node, parent, depth = stack.pop()
        if len(rows) >= MAX_GRAPH_NODES:
            cut = True
            break
        children = [c for c in (node.get("children") or []) if isinstance(c, dict)] \
            if isinstance(node.get("children"), list) else []
        total = _num(node.get("timeSpentInMilliSec"))
        child_total = sum(_num(c.get("timeSpentInMilliSec")) or 0 for c in children)
        exits = _node_exits(node)
        index = len(rows)
        rows.append({
            "application_name": application_name,
            "requestGUID": snapshot.get("requestGUID"),
            "segment_id": snapshot.get("id"),
            "node": index,
            "parent": parent,
            "depth": depth,
            "type": node.get("type"),
            "class_name": node.get("className"),
            "method_name": _first(node, "methodName", "name"),
            "line_number": node.get("lineNumber"),
            "total_ms": total,
            "self_ms": None if total is None else max(total - child_total, 0),
            "wait_ms": _num(node.get("waitTime")),
            "block_ms": _num(node.get("blockTime")),
            "cpu_ms": _num(node.get("cpuTime")),
            "exit_calls": len(exits),
            "exit_ms": sum(_num(e.get("timeTakenInMillis")) or 0 for e in exits) if exits else None,
            "exit_detail": _text(" | ".join(str(e["detailString"]) for e in exits if e.get("detailString")) or None),
        })
        # Reversed so the first child is walked first: rows stay in call order.
        for child in reversed(children):
            stack.append((child, index, depth + 1))
    return rows, cut


def _method_name(row: dict) -> str:
    cls, method = row.get("class_name"), row.get("method_name")
    name = f"{cls}.{method}" if cls and method else (method or cls or "(unnamed)")
    return f"{name}:{row['line_number']}" if row.get("line_number") not in (None, 0, "0") else name


def hotspot_rows(graphs: Iterable[List[dict]], application_name: Optional[str]) -> List[dict]:
    """Where the time went across several call graphs, slowest first.

    A `method` is ranked by its own time (children excluded, so a caller is
    not charged for what it calls); an `exit_call` (SQL, HTTP, ...) by the
    time spent in the call. Each graph is one snapshot segment.
    """
    totals: Dict[tuple, dict] = {}

    def add(kind: str, name: str, ms: Optional[float], graph_index: int) -> None:
        if ms is None:
            return
        entry = totals.setdefault((kind, name), {"self_ms": 0.0, "calls": 0, "graphs": set(), "slowest_ms": 0.0})
        entry["self_ms"] += ms
        entry["calls"] += 1
        entry["graphs"].add(graph_index)
        entry["slowest_ms"] = max(entry["slowest_ms"], ms)

    for index, rows in enumerate(graphs):
        for row in rows:
            # A node that only wraps an exit call is the call, not a method.
            exit_ms = row.get("exit_ms") or 0
            if row.get("exit_calls"):
                add("exit_call", row.get("exit_detail") or _method_name(row), exit_ms, index)
            own = row.get("self_ms")
            if own is not None:
                add("method", _method_name(row), max(own - exit_ms, 0), index)

    ranked = sorted(totals.items(), key=lambda item: (-item[1]["self_ms"], item[0]))
    return [
        {"application_name": application_name, "kind": kind, "name": name,
         "self_ms": round(entry["self_ms"], 3), "calls": entry["calls"],
         "snapshots": len(entry["graphs"]), "slowest_ms": round(entry["slowest_ms"], 3)}
        for (kind, name), entry in ranked if entry["self_ms"] > 0
    ]
