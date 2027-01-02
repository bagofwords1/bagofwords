"""MCP tasks (protocol 2025-11-25) for runs started by run_completion.

A task is a run: its taskId is the run's system completion id and its state
is the Completion row, so any worker can answer for any task and nothing new
is stored. Only the caller who owns the run's report can see it; every other
id answers "not found" (JSON-RPC -32602), like an unknown one.

The route (routes/mcp.py) maps the JSON-RPC methods onto these functions:
tasks/get, tasks/result, tasks/cancel and tasks/list.
"""

import json
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp import completion_runs as runs
from app.models.completion import Completion
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User

RELATED_TASK_META = "io.modelcontextprotocol/related-task"
LIST_PAGE_SIZE = 50


class TaskError(Exception):
    """A tasks/* request that fails with a JSON-RPC error."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _not_found(task_id: Any) -> TaskError:
    return TaskError(-32602, f"Task not found: {task_id}")


def _task_id(params: Optional[dict]) -> str:
    task_id = (params or {}).get("taskId")
    if not isinstance(task_id, str) or not task_id:
        raise TaskError(-32602, "Missing taskId")
    return task_id


async def get_task(db: AsyncSession, params: Optional[dict], user: User, organization: Organization) -> Dict[str, Any]:
    task_id = _task_id(params)
    row = await runs.load_run(db, task_id, user, organization)
    if row is None:
        raise _not_found(task_id)
    status = runs.effective_status(row)
    last, pending = await runs.settled_run(db, row)
    if pending and runs.is_finished(row):
        # Its first turn ended by launching sub-agents: the task is not done.
        task = runs.task_object(row, status_message="Sub-agents are working")
        task["status"] = "working"
        return task
    if runs.is_finished(row):
        status = runs.effective_status(last)
    if not runs.is_finished(row):
        message = await runs.latest_step(db, task_id) or "Planning the next step"
    elif status == "error":
        message = runs.error_text(last) or "The run failed"
    else:
        message = {"success": "Finished", "stopped": "Stopped"}.get(status, status)
    task = runs.task_object(row, status_message=message)
    if runs.is_finished(row):
        task["status"] = runs.task_status(last)      # the task keeps its id; its state is the last turn's
    return task


def call_tool_result(result: Dict[str, Any], task_id: str) -> Dict[str, Any]:
    """The run's tool result, as tools/call would have returned it."""
    text = json.dumps(result, default=str)
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": json.loads(text),
        "isError": result.get("status") == "error",
        "_meta": {RELATED_TASK_META: {"taskId": task_id}},
    }


async def task_result(session_factory, params: Optional[dict], user: User, organization: Organization) -> Dict[str, Any]:
    """Block until the run ends, then return its tool result.

    Polls with short sessions, so waiting holds no database connection.
    """
    task_id = _task_id(params)
    row = await runs.wait_until_finished(session_factory, task_id, user, organization, timeout=None, poll=1.0)
    if row is None:
        raise _not_found(task_id)
    async with session_factory() as session:
        # The turn the run ended on: after sub-agents, that is a later turn
        # than the one the task is named after.
        row, _pending = await runs.load_settled_run(session, task_id, user, organization)
        if row is None:
            raise _not_found(task_id)
        result = await runs.run_result(session, row, user, organization)
    return call_tool_result(result, task_id)


async def cancel_task(db: AsyncSession, params: Optional[dict], user: User, organization: Organization) -> Dict[str, Any]:
    task_id = _task_id(params)
    row = await runs.load_run(db, task_id, user, organization)
    if row is None:
        raise _not_found(task_id)
    if runs.is_finished(row):
        raise TaskError(-32602, f"Cannot cancel task: already in terminal status '{runs.task_status(row)}'")
    from app.ai.tools.mcp.run_completion import stop_run
    await stop_run(db, task_id, user, organization)
    row = await runs.load_run(db, task_id, user, organization)
    return runs.task_object(row, status_message="Cancelled by the client")


async def list_tasks(db: AsyncSession, params: Optional[dict], user: User, organization: Organization) -> Dict[str, Any]:
    """The caller's runs started over MCP, newest first (cursor = offset)."""
    cursor = (params or {}).get("cursor")
    try:
        offset = max(0, int(cursor)) if cursor is not None else 0
    except (TypeError, ValueError):
        raise TaskError(-32602, "Invalid cursor")
    rows = (await db.execute(
        select(Completion)
        .join(Report, Report.id == Completion.report_id)
        .where(
            Completion.role == "system",
            Completion.model != "mcp",
            Completion.external_platform == "mcp",
            Report.organization_id == str(organization.id),
            Report.user_id == str(user.id),
        )
        .order_by(Completion.created_at.desc())
        .offset(offset)
        .limit(LIST_PAGE_SIZE + 1)
    )).scalars().all()
    page = rows[:LIST_PAGE_SIZE]
    out: Dict[str, Any] = {"tasks": [runs.task_object(r) for r in page]}
    if len(rows) > LIST_PAGE_SIZE:
        out["nextCursor"] = str(offset + LIST_PAGE_SIZE)
    return out
