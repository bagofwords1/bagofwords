"""What a tool call actually returned: ok, empty or error.

``ToolExecution.status`` / ``success`` record only whether the call itself
failed. A call can "succeed" and still bring nothing back: an MCP server that
answers ``{"status": "error", ...}`` without setting ``isError``, a query with
zero rows, a tool whose result says ``success: false``. Monitoring counted
those as successes, so every "what failed?" answer built on it was wrong.

``classify`` reads the finished row (status, success, error message, result)
and returns one of:

- ``error``: the call failed, or its result says it failed.
- ``empty``: the call worked and returned no rows/records.
- ``ok``: anything else, including tools that return no data at all.

It only reads what the row already holds, so it works for every tool and for
historical rows (the backfill). It never changes ``status``/``success``: the
agent's own context reads those, and changing them would change the agent.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

OK, EMPTY, ERROR = "ok", "empty", "error"
OUTCOMES = (OK, EMPTY, ERROR)

# Terminal statuses that carry a result to classify. ``background`` and
# ``in_progress`` are not finished; ``stopped``/``interrupted`` were cut off.
_FAILED_STATUSES = {"error", "stopped", "interrupted", "sigkill"}
_DONE_STATUSES = {"success", "completed"} | _FAILED_STATUSES

_ERROR_STATUS_WORDS = {"error", "failed", "failure", "fail", "fatal", "exception"}
_ENVELOPE_KEYS = {
    "status", "state", "result_status", "code", "error_code", "errorCode", "message", "detail",
    "details", "reason", "error", "errors", "trace_id", "request_id", "timestamp", "retry_after", "result",
}
# Where a tool puts the remote system's own payload.
_BODY_KEYS = ("preview", "content", "contents", "result", "response", "body", "data", "output")
_ROW_LIST_KEYS = ("records", "rows", "items", "results", "data", "values", "hits")
_COUNT_KEYS = ("row_count", "rowCount", "total", "total_count", "count", "num_rows")


# A truncated JSON body cannot be parsed; its opening still says what it is.
_TRUNCATED_ERROR = re.compile(
    r'^\s*\{\s*"(?:status|state|result_status)"\s*:\s*"(?:' + "|".join(sorted(_ERROR_STATUS_WORDS)) + r')"'
    r'|^\s*\{\s*"(?:isError|is_error)"\s*:\s*true|^\s*\{\s*"(?:success|ok)"\s*:\s*false', re.I)


def _body(value: Any) -> Any:
    """A body as a structure: a tool stores a remote payload it received as
    text (text content, or JSON too large to inline) as a string."""
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in "{[":
            try:
                return json.loads(text)
            except ValueError:
                return value
    return value


def _truthy_error(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict)):
        return len(value) > 0
    return bool(value)


def _says_failed(payload: Any, depth: int = 0) -> bool:
    """True when a result payload states that it failed.

    Signals, in the common conventions remote systems use: ``isError`` /
    ``is_error`` true, ``success``/``ok`` false, a non-empty ``error`` /
    ``errors``, or a ``status``/``state`` field naming a failure.
    """
    if depth > 3 or not isinstance(payload, dict):
        return False
    for key in ("isError", "is_error"):
        if payload.get(key) is True:
            return True
    for key in ("success", "ok"):
        if payload.get(key) is False:
            return True
    # An error field beside data that came back is a warning on that data
    # ("column truncated"), not a failed call.
    if any(_truthy_error(payload.get(k)) for k in ("error", "errors", "error_message", "errorMessage")):
        if not (_row_count(payload) or 0) > 0:
            return True
    # A status word counts only on an envelope, not on a record: an order
    # whose own ``status`` is "failed" is data, not a failed call.
    if set(payload) <= _ENVELOPE_KEYS:
        for key in ("status", "state", "result_status"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip().lower() in _ERROR_STATUS_WORDS:
                return True
    for key in _BODY_KEYS:
        value = _body(payload.get(key))
        if isinstance(value, dict) and _says_failed(value, depth + 1):
            return True
        if isinstance(value, str) and _TRUNCATED_ERROR.match(value):
            return True
    return False


def _list_rows(items: list, depth: int) -> int:
    """Rows in a list: its length, unless every item is itself a result that
    holds rows (a tool that ran several reads), then the sum of theirs."""
    if items and all(isinstance(i, dict) for i in items):
        inner = [_row_count(i, depth + 1) for i in items]
        if all(n is not None for n in inner):
            return sum(inner)
    return len(items)


def _row_count(payload: Any, depth: int = 0) -> Optional[int]:
    """Rows the result holds, when it says; None when it carries no rows."""
    if depth > 3:
        return None
    if isinstance(payload, list):
        return _list_rows(payload, depth)
    if not isinstance(payload, dict):
        return None
    for key in _COUNT_KEYS:
        value = payload.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    for key in _ROW_LIST_KEYS:
        value = payload.get(key)
        if isinstance(value, list):
            return _list_rows(value, depth)
    for key in _BODY_KEYS:
        value = _body(payload.get(key))
        if isinstance(value, (dict, list)):
            found = _row_count(value, depth + 1)
            if found is not None:
                return found
    return None


def classify(status: Optional[str], success: Optional[bool], result_json: Any = None,
             error_message: Optional[str] = None) -> Optional[str]:
    """The step's outcome, or None while it is not finished."""
    state = (status or "").lower()
    if state not in _DONE_STATUSES:
        return None
    if state in _FAILED_STATUSES or success is False:
        return ERROR
    if _truthy_error(error_message):
        return ERROR
    if _says_failed(result_json):
        return ERROR
    if isinstance(result_json, dict):
        # A tool that ran several reads reports each one (read_query).
        items = result_json.get("results")
        if isinstance(items, list) and items and all(isinstance(i, dict) for i in items):
            if all(_says_failed(i) for i in items):
                return ERROR
    rows = _row_count(result_json)
    if rows == 0:
        return EMPTY
    return OK


def returned_rows(outcome: Optional[str], result_json: Any) -> Optional[int]:
    """Rows a finished call brought back, when its result says; None for an
    error, an unfinished call, or a result that carries no rows."""
    if outcome not in (OK, EMPTY):
        return None
    return _row_count(result_json)


def classify_row(row: Any) -> Optional[str]:
    """classify() for a ToolExecution (or anything with the same fields)."""
    return classify(
        getattr(row, "status", None),
        getattr(row, "success", None),
        getattr(row, "result_json", None),
        getattr(row, "error_message", None),
    )


def owner_queries(connection_id, agent_execution_id):
    """Two selects: the agents that own an MCP connection, and those of them
    attached to the run's conversation."""
    from sqlalchemy import select
    from app.models.agent_execution import AgentExecution
    from app.models.domain_connection import domain_connection
    from app.models.report_data_source_association import report_data_source_association as rds

    owners = select(domain_connection.c.data_source_id).where(domain_connection.c.connection_id == str(connection_id))
    report = select(AgentExecution.report_id).where(AgentExecution.id == str(agent_execution_id or "")).scalar_subquery()
    in_run = owners.where(domain_connection.c.data_source_id.in_(
        select(rds.c.data_source_id).where(rds.c.report_id == report)))
    return owners, in_run


def pick_owner(owners, in_run) -> list:
    """The one agent a failed MCP call can be put on, or none.

    A connection often belongs to more than one agent (an "X MCP" agent and
    the agent built on it). When so, keep the owner the conversation had
    attached; when that is still ambiguous, attribute nothing.
    """
    owners = {str(o) for o in owners if o}
    if len(owners) == 1:
        return list(owners)
    attached = {str(o) for o in in_run if o} & owners
    return list(attached) if len(attached) == 1 else []


def saved_query_agent_ids(result: Any) -> list:
    """The agents behind the saved queries a call read: ``describe_entity``
    reports its own, code that called ``load_entity`` lists each one it read.
    The call names no table of theirs, so nothing else tells."""
    if not isinstance(result, dict):
        return []
    ids = list(result.get("agent_ids") or []) if result.get("entity_id") else []
    for query in result.get("saved_queries") or []:
        if isinstance(query, dict):
            ids += query.get("agent_ids") or []
    return [str(i) for i in dict.fromkeys(ids) if i]


def step_agent_ids(row: Any, connection=None) -> list:
    """The agents (data source ids) one call worked on, failed calls included.

    From the call's own input and result: the tables it named
    (``tables_by_source``), the agents of a saved query it read, the agent an MCP call went through (``via_agent``,
    present on success), and for an MCP call without it the agent its
    connection belongs to (see ``pick_owner``).
    ``connection`` is a sync DB connection (the ORM event's); without it the
    connection lookup is skipped.
    """
    from app.ai.llm.header_injection import agent_ids_from_tool_input, agent_ids_from_tool_output

    tool = getattr(row, "tool_name", None) or ""
    args = getattr(row, "arguments_json", None) or {}
    result = getattr(row, "result_json", None)
    ids: list = []
    try:
        ids += agent_ids_from_tool_input(tool, args)
        ids += agent_ids_from_tool_output(tool, result)
        ids += saved_query_agent_ids(result)
    except Exception:
        pass
    via = result.get("via_agent") if isinstance(result, dict) else None
    if isinstance(via, dict) and via.get("id"):
        ids.append(str(via["id"]))
    conn_id = args.get("connection_id") if isinstance(args, dict) else None
    if not ids and conn_id and connection is not None:
        owners, in_run = (connection.execute(q).scalars().all()
                          for q in owner_queries(conn_id, getattr(row, "agent_execution_id", None)))
        ids += pick_owner(owners, in_run)
    seen, out = set(), []
    for i in ids:
        if i and i not in seen:
            seen.add(i)
            out.append(i)
    return out


async def backfill_recent(db, *, days: int = 30, batch_size: int = 500, organization_id: Optional[str] = None,
                          now=None, pause_seconds: float = 0.0) -> dict:
    """Classify the finished calls of the last ``days`` days that have no outcome.

    Writes outcome / agent_ids with outcome_source='backfill' (so the trace
    keeps the mark those calls always had), then re-rolls up their runs so the
    run outcome and step counts follow. Idempotent: rows that already have an
    outcome are skipped. Returns {"calls": n, "runs": m}.
    """
    import datetime as _dt
    from sqlalchemy import select, update
    from app.models.agent_execution import AgentExecution
    from app.models.tool_execution import ToolExecution
    from app.services.diagnosis.rollup import refresh_rollups_bulk

    since = (now or _dt.datetime.utcnow()) - _dt.timedelta(days=days)
    calls = 0
    runs: set = set()
    last_id = ""
    while True:
        stmt = (select(ToolExecution)
                .where(ToolExecution.created_at >= since, ToolExecution.outcome.is_(None),
                       ToolExecution.status.in_(sorted(_DONE_STATUSES)), ToolExecution.id > last_id)
                .order_by(ToolExecution.id).limit(batch_size))
        if organization_id:
            stmt = stmt.join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id).where(
                AgentExecution.organization_id == str(organization_id))
        rows = (await db.execute(stmt)).scalars().all()
        if not rows:
            break
        for row in rows:
            last_id = str(row.id)
            outcome = classify_row(row)
            if outcome is None:
                continue
            ids = step_agent_ids(row)
            conn_id = (row.arguments_json or {}).get("connection_id") if isinstance(row.arguments_json, dict) else None
            if not ids and conn_id:
                owners, in_run = [(await db.execute(q)).scalars().all()
                                  for q in owner_queries(conn_id, row.agent_execution_id)]
                ids = pick_owner(owners, in_run)
            await db.execute(update(ToolExecution).where(ToolExecution.id == row.id).values(
                outcome=outcome, outcome_source="backfill", agent_ids=ids or None,
                returned_rows=returned_rows(outcome, row.result_json)))
            calls += 1
            runs.add(str(row.agent_execution_id))
        await db.commit()
        db.expunge_all()
        if pause_seconds:
            import asyncio
            await asyncio.sleep(pause_seconds)
    # Runs of the window with no outcome yet, calls or not.
    pending = select(AgentExecution.id).where(AgentExecution.created_at >= since, AgentExecution.outcome.is_(None),
                                              AgentExecution.status != "in_progress")
    if organization_id:
        pending = pending.where(AgentExecution.organization_id == str(organization_id))
    runs.update(str(r) for r in (await db.execute(pending)).scalars().all())
    run_ids = sorted(runs)
    for i in range(0, len(run_ids), batch_size):
        await refresh_rollups_bulk(db, run_ids[i:i + batch_size])
        await db.commit()
        if pause_seconds:
            import asyncio
            await asyncio.sleep(pause_seconds)
    return {"calls": calls, "runs": len(run_ids)}
