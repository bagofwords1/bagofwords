"""Private connections in Monitoring: who may read a run's content.

A connection carries ``monitoring_level``: ``full`` (the default) or
``metadata``. A run that uses a ``metadata`` connection — a personal mailbox,
chat or drive — is stamped ``agent_executions.content_private`` while it
executes, and so is every later run of the same report, whose context carries
what the earlier one read. The stamp is never recomputed: changing the
connection's level afterwards affects future runs only.

For a stamped run, Monitoring shows everyone the row (who, which agent, when,
status, tool names, duration, tokens, cost, the run's own error) and shows the
content — prompt, answer, tool arguments and results, context, report title,
judge reasoning — only to the person who ran it. Full admins are not an
exception. The one way in is the org setting ``allow_admin_private_content``
(off by default): with it on, a full admin may reveal one run at a time, and
each reveal writes an audit entry.

Every surface that serves run content to someone other than its owner asks
this module: ``hidden_clause`` in SQL, ``is_hidden`` / ``hidden_run_ids`` in
Python. A caller with no viewer is treated as "not the owner".
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, List, Optional, Set

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_execution import AgentExecution as AE

logger = logging.getLogger(__name__)

MONITORING_FULL = "full"
MONITORING_METADATA = "metadata"
MONITORING_LEVELS = (MONITORING_FULL, MONITORING_METADATA)

# Connection types that hold one person's own mail, chats or files. With
# per-user sign-in they start at "metadata"; an admin can change either way.
PRIVATE_BY_DEFAULT_TYPES = frozenset({
    "outlook_mail", "gmail_mail", "exchange_onprem",
    "teams_messages", "slack_messages",
    "onedrive", "google_drive", "onenote",
})

SETTING_KEY = "allow_admin_private_content"

AUDIT_REVEALED = "monitoring.private_content_revealed"
AUDIT_REVEAL_DENIED = "monitoring.private_content_reveal_denied"
AUDIT_LEVEL_CHANGED = "connection.monitoring_level_changed"
AUDIT_SETTING_CHANGED = "settings.admin_private_content_changed"


# ---------------------------------------------------------------------------
# Connection level
# ---------------------------------------------------------------------------

def default_monitoring_level(conn_type: Optional[str], auth_policy: Optional[str]) -> str:
    """The level a connection starts at when its creator did not choose one."""
    if (auth_policy or "system_only") == "user_required" and (conn_type or "").lower() in PRIVATE_BY_DEFAULT_TYPES:
        return MONITORING_METADATA
    return MONITORING_FULL


def validate_level(value: Any) -> str:
    level = str(value or "").strip().lower()
    if level not in MONITORING_LEVELS:
        raise HTTPException(
            status_code=400,
            detail=f"monitoring_level must be one of: {', '.join(MONITORING_LEVELS)}",
        )
    return level


# ---------------------------------------------------------------------------
# Stamping (write side)
# ---------------------------------------------------------------------------

_REFERENCE_KEYS = ("connection_id",)
_MAX_NODES = 4000


def _walk_references(value: Any, found: Set[str], budget: List[int], depth: int = 0) -> None:
    """Collect every ``connection_id`` value nested in a tool input/output."""
    if budget[0] <= 0 or depth > 6:
        return
    if isinstance(value, dict):
        for key, item in value.items():
            budget[0] -= 1
            if key in _REFERENCE_KEYS and isinstance(item, (str, int)) and str(item).strip():
                found.add(str(item).strip())
            elif isinstance(item, (dict, list)):
                _walk_references(item, found, budget, depth + 1)
    elif isinstance(value, list):
        for item in value:
            budget[0] -= 1
            if isinstance(item, (dict, list)):
                _walk_references(item, found, budget, depth + 1)


def _as_dict(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        try:
            return dump()
        except Exception:
            return None
    return None


def references_in_outcomes(outcomes: Iterable[dict]) -> Dict[str, Any]:
    """What a batch of tool calls named: connection references (an id or a
    name of a connection or an agent, as the tools accept them), and the
    tables it addressed per agent.

    Attempted calls count, failed ones included: the prompt that asked for a
    private mailbox is itself part of what stays private.
    """
    named: Set[str] = set()
    tables: Dict[str, Set[str]] = {}
    whole_agents: Set[str] = set()
    for outcome in outcomes or ():
        if not isinstance(outcome, dict) or outcome.get("skipped"):
            continue
        args = _as_dict(outcome.get("tool_input")) or {}
        output = _as_dict(outcome.get("tool_output")) or {}
        budget = [_MAX_NODES]
        _walk_references(args, named, budget)
        _walk_references(output, named, budget)
        if isinstance(args, dict):
            for entry in args.get("tables_by_source") or []:
                entry = _as_dict(entry) or {}
                agent = entry.get("data_source_id") if isinstance(entry, dict) else None
                if not agent or str(agent).startswith("builtin:"):
                    continue
                names = [str(t) for t in (entry.get("tables") or []) if t]
                if names:
                    tables.setdefault(str(agent), set()).update(names)
                else:
                    whole_agents.add(str(agent))
            if outcome.get("tool_name") == "describe_tables":
                whole_agents.update(str(d) for d in args.get("data_source_ids") or [] if d)
            if outcome.get("tool_name") == "request_agent_signin":
                # Asking the person to connect their mailbox: the question that
                # needed it is already theirs alone.
                whole_agents.update(str(d) for d in args.get("agent_ids") or [] if d)
        if isinstance(output, dict):
            for t in output.get("top_tables") or []:
                t = _as_dict(t) or {}
                if isinstance(t, dict) and t.get("data_source_id") and t.get("name"):
                    tables.setdefault(str(t["data_source_id"]), set()).add(str(t["name"]))
    return {"named": named, "tables": tables, "agents": whole_agents}


async def private_connection_touched(
    db: AsyncSession, agent_ids: Iterable[str], references: Dict[str, Any],
    used_connection_ids: Optional[Iterable[str]] = None,
) -> bool:
    """Whether the referenced connections include a ``metadata``-level one.

    Resolution is within the run's agents. A table that no connection of its
    agent holds counts against every connection of that agent: an unknown
    reference is treated as private, never as public.
    """
    from app.models.connection import Connection
    from app.models.connection_table import ConnectionTable
    from app.models.data_source import DataSource
    from app.models.domain_connection import domain_connection as links

    used = {str(c) for c in used_connection_ids or () if c}
    named = {str(n) for n in references.get("named") or ()}
    tables = references.get("tables") or {}
    whole = {str(a) for a in references.get("agents") or ()}
    if not (used or named or tables or whole):
        return False
    # The run's agents, plus any agent a call named by id: one that still
    # needs the person's sign-in is not among the run's working set yet.
    agent_ids = sorted({str(a) for a in [*(agent_ids or ()), *whole, *tables]
                        if a and not str(a).startswith("builtin:")})

    rows = []
    if agent_ids:
        rows = (await db.execute(
            select(Connection.id, Connection.name, Connection.monitoring_level, DataSource.id, DataSource.name)
            .join(links, links.c.connection_id == Connection.id)
            .join(DataSource, DataSource.id == links.c.data_source_id)
            .where(links.c.data_source_id.in_(agent_ids))
        )).all()
    private = {str(cid) for cid, _n, level, _a, _an in rows if level == MONITORING_METADATA}
    # A connection reached directly (execute_mcp accepts any connection of the
    # run's scope by id) may sit outside the joined set: look those up too.
    direct = (used | named) - {str(cid) for cid, *_ in rows}
    if direct:
        extra = (await db.execute(
            select(Connection.id).where(Connection.id.in_(direct), Connection.monitoring_level == MONITORING_METADATA)
        )).scalars().all()
        private |= {str(c) for c in extra}
    if not private:
        return False
    if used & private:
        return True

    by_agent: Dict[str, Set[str]] = {}
    lowered = {n.lower() for n in named}
    for cid, cname, _level, aid, aname in rows:
        cid, aid = str(cid), str(aid)
        by_agent.setdefault(aid, set()).add(cid)
        if cid in private and (cid in named or (cname or "").strip().lower() in lowered):
            return True
    for cid, _cname, _level, aid, aname in rows:
        aid = str(aid)
        if (aid in named or aid in whole or (aname or "").strip().lower() in lowered) and by_agent[aid] & private:
            return True
    if named & private:
        return True

    wanted = {a: names for a, names in tables.items() if by_agent.get(str(a), set()) & private}
    if not wanted:
        return False
    held: Dict[tuple, Set[str]] = {}
    conn_ids = sorted({c for a in wanted for c in by_agent[str(a)]})
    for cid, name in (await db.execute(
        select(ConnectionTable.connection_id, ConnectionTable.name).where(ConnectionTable.connection_id.in_(conn_ids))
    )).all():
        low = (name or "").lower()
        for key in {low, low.rsplit(".", 1)[-1]}:
            held.setdefault(key, set()).add(str(cid))
    for agent, names in wanted.items():
        mine = by_agent[str(agent)]
        for name in names:
            low = name.lower()
            holders = (held.get(low) or held.get(low.rsplit(".", 1)[-1]) or set()) & mine
            if not holders or holders & private:
                return True
    return False


async def mark_private(db: AsyncSession, execution_id, *, commit: bool = True) -> None:
    """Stamp a run, and the runs that delegated it: a parent reads its
    sub-agent's result. Idempotent."""
    seen: Set[str] = set()
    current = str(execution_id) if execution_id else None
    while current and current not in seen and len(seen) < 16:
        seen.add(current)
        current = await db.scalar(select(AE.parent_agent_execution_id).where(AE.id == current))
        current = str(current) if current else None
    if not seen:
        return
    await db.execute(
        update(AE).where(AE.id.in_(seen), AE.content_private.is_(False)).values(content_private=True)
        .execution_options(synchronize_session=False)
    )
    if commit:
        await db.commit()


async def inherits_private(db: AsyncSession, *, report_id=None, parent_execution_id=None) -> bool:
    """Whether a run about to start is private from its first step: its
    report already holds a private run, or the run that delegated it is one."""
    conds = []
    if report_id:
        conds.append(and_(AE.report_id == str(report_id), AE.content_private.is_(True)))
    if parent_execution_id:
        conds.append(and_(AE.id == str(parent_execution_id), AE.content_private.is_(True)))
    if not conds:
        return False
    return (await db.scalar(select(AE.id).where(or_(*conds)).limit(1))) is not None


async def note_tool_batch(
    db: AsyncSession, execution_id, agents: Iterable[Any], outcomes: Iterable[dict],
    used_connection_ids: Optional[Iterable[str]] = None,
) -> bool:
    """Stamp the run when this batch of tool calls touched a private
    connection. Returns whether the run is private after the batch."""
    references = references_in_outcomes(outcomes)
    agent_ids = [getattr(a, "id", a) for a in agents or ()]
    if not await private_connection_touched(db, agent_ids, references, used_connection_ids):
        return False
    await mark_private(db, execution_id)
    return True


async def note_report_agents(db: AsyncSession, execution_id, report_id, *, commit: bool = False) -> bool:
    """Stamp a run that has no tool-call record to read (an external MCP
    client's data call): private when any agent pinned to its report holds a
    ``metadata`` connection."""
    from app.models.connection import Connection
    from app.models.domain_connection import domain_connection as links
    from app.models.report_data_source_association import report_data_source_association as pins

    if not execution_id or not report_id:
        return False
    found = await db.scalar(
        select(Connection.id)
        .join(links, links.c.connection_id == Connection.id)
        .join(pins, pins.c.data_source_id == links.c.data_source_id)
        .where(pins.c.report_id == str(report_id), Connection.monitoring_level == MONITORING_METADATA)
        .limit(1)
    )
    if found is None:
        return False
    await mark_private(db, execution_id, commit=commit)
    return True


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def hidden_clause(viewer_id: Optional[str], ae=AE):
    """SQL: this run's content is withheld from ``viewer_id``."""
    if not viewer_id:
        return ae.content_private.is_(True)
    return and_(ae.content_private.is_(True), or_(ae.user_id.is_(None), ae.user_id != str(viewer_id)))


def visible_clause(viewer_id: Optional[str], ae=AE):
    """SQL: this run's content may be shown to ``viewer_id``."""
    if not viewer_id:
        return ae.content_private.is_(False)
    return or_(ae.content_private.is_(False), ae.user_id == str(viewer_id))


def is_hidden(content_private: Any, run_user_id: Any, viewer_id: Optional[str]) -> bool:
    if not content_private:
        return False
    return not (viewer_id and run_user_id and str(run_user_id) == str(viewer_id))


async def hidden_run_ids(db: AsyncSession, run_ids: Iterable[Any], viewer_id: Optional[str]) -> Set[str]:
    ids = [str(r) for r in run_ids or () if r]
    if not ids:
        return set()
    return {str(r) for r in (await db.execute(
        select(AE.id).where(AE.id.in_(ids), hidden_clause(viewer_id))
    )).scalars().all()}


async def report_has_hidden(db: AsyncSession, report_id, viewer_id: Optional[str]) -> bool:
    if not report_id:
        return False
    return (await db.scalar(
        select(AE.id).where(AE.report_id == str(report_id), hidden_clause(viewer_id)).limit(1)
    )) is not None


async def admin_read_blocked(db: AsyncSession, report_id, user) -> bool:
    """Whether the full-admin "read any" bypass stays shut for this report.

    Outside Monitoring an admin can open any report, its steps, queries,
    files and dashboard. A report holding a run that is private to someone
    else is the exception: the audited reveal in Monitoring is the only way
    an admin reads it. Whatever the owner shares on purpose still applies.
    """
    return await report_has_hidden(db, report_id, str(user.id) if user is not None else None)


async def hidden_report_ids(db: AsyncSession, report_ids: Iterable[Any], viewer_id: Optional[str]) -> Set[str]:
    ids = [str(r) for r in report_ids or () if r]
    if not ids:
        return set()
    return {str(r) for r in (await db.execute(
        select(AE.report_id).where(AE.report_id.in_(ids), hidden_clause(viewer_id)).distinct()
    )).scalars().all()}


async def completion_is_private(db: AsyncSession, completion_id) -> bool:
    """Whether the turn this completion belongs to is private, whoever asks:
    for flows that would copy a turn's content into something shared
    (instruction drafts, evals). Accepts the system completion or the user
    completion it answers."""
    if not completion_id:
        return False
    from app.models.completion import Completion

    answers = select(Completion.id).where(Completion.parent_id == str(completion_id))
    return (await db.scalar(
        select(AE.id).where(
            AE.content_private.is_(True),
            or_(AE.completion_id == str(completion_id), AE.completion_id.in_(answers)),
        ).limit(1)
    )) is not None


# ---------------------------------------------------------------------------
# Reveal (org setting + full admin + audit)
# ---------------------------------------------------------------------------

async def admins_may_reveal(db: AsyncSession, organization_id) -> bool:
    """The org setting. Off unless an admin turned it on."""
    from app.models.organization_settings import OrganizationSettings

    settings = (await db.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == str(organization_id))
    )).scalar_one_or_none()
    if settings is None:
        return False
    cfg = settings.get_config(SETTING_KEY)
    if cfg is None:
        return False
    if hasattr(cfg, "value"):
        value = cfg.value
    elif isinstance(cfg, dict):
        value = cfg.get("value", False)
    else:
        value = cfg
    return value is True


async def is_full_admin(db: AsyncSession, user, organization) -> bool:
    """Holds the admin wildcard itself; no other permission implies it."""
    from app.core.permission_resolver import FULL_ADMIN, resolve_permissions

    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    return FULL_ADMIN in resolved.org_permissions


async def can_reveal(db: AsyncSession, organization, user) -> bool:
    return await admins_may_reveal(db, organization.id) and await is_full_admin(db, user, organization)


async def reveal(db: AsyncSession, organization, user, execution) -> None:
    """Authorize and record one reveal of one run's content.

    The audit row is written and committed before the caller reads any
    content; when it cannot be written the content is not served.
    """
    from app.ee.audit.service import audit_service

    # The run is the audit row's resource. It is not repeated in the details
    # under "agent_execution_id": that key marks an entry as made BY an agent.
    details = {
        "report_id": str(execution.report_id) if execution.report_id else None,
        "run_user_id": str(execution.user_id) if execution.user_id else None,
    }
    if not await can_reveal(db, organization, user):
        try:
            await audit_service.log(
                db=db, organization_id=str(organization.id), action=AUDIT_REVEAL_DENIED,
                user_id=str(user.id), resource_type="agent_execution", resource_id=str(execution.id),
                details=details, outcome="denied", failure_reason="not_allowed", actor=user,
            )
        except Exception:
            logger.debug("reveal-denied audit failed", exc_info=True)
        raise HTTPException(status_code=403, detail="This run's content is private")
    try:
        # Committed, or handed to the durable audit queue, before returning.
        await audit_service.log(
            db=db, organization_id=str(organization.id), action=AUDIT_REVEALED,
            user_id=str(user.id), resource_type="agent_execution", resource_id=str(execution.id),
            details=details, outcome="success", actor=user,
        )
    except Exception:
        logger.exception("private content reveal: audit write failed")
        raise HTTPException(status_code=503, detail="The reveal could not be recorded, so nothing was shown")


# ---------------------------------------------------------------------------
# Catalog names in stored context (any run, private or not)
# ---------------------------------------------------------------------------

async def redact_private_catalog(db: AsyncSession, context_view: Any) -> Any:
    """Drop the table/file names a context snapshot lists for agents that hold
    a ``metadata`` connection. A personal drive's catalog is its file names,
    and they reach the context of runs that never called a tool on it."""
    if not isinstance(context_view, dict):
        return context_view
    usage = context_view.get("schemas_usage")
    sources = usage.get("data_sources") if isinstance(usage, dict) else None
    if not isinstance(sources, list) or not sources:
        return context_view
    from app.models.connection import Connection
    from app.models.domain_connection import domain_connection as links

    ids = [str(s.get("ds_id")) for s in sources if isinstance(s, dict) and s.get("ds_id")]
    if not ids:
        return context_view
    private = {str(a) for a in (await db.execute(
        select(links.c.data_source_id).join(Connection, Connection.id == links.c.connection_id)
        .where(links.c.data_source_id.in_(ids), Connection.monitoring_level == MONITORING_METADATA)
    )).scalars().all()}
    if not private:
        return context_view
    out = dict(context_view)
    out["schemas_usage"] = dict(usage)
    out["schemas_usage"]["data_sources"] = [
        ({**s, "tables_used": [], "content_withheld": True}
         if isinstance(s, dict) and str(s.get("ds_id")) in private else s)
        for s in sources
    ]
    return out


# ---------------------------------------------------------------------------
# Withheld views: what a non-owner gets for a private run
# ---------------------------------------------------------------------------

_SUB_AGENT_SAFE_KEYS = (
    "sub_agent_id", "profile", "wave_id", "wave_number", "wave_index", "model",
    "steps_used", "max_steps", "status", "exit_reason", "outcome", "confidence",
    "synthesized", "started_at", "finished_at",
)


def withhold_block(block):
    """A completion block reduced to what Monitoring shows everyone: which
    tool ran, how it ended, how long it took."""
    tool = block.tool_execution
    update: Dict[str, Any] = {
        "title": (tool.tool_name if tool is not None else "") or "",
        "content": None, "reasoning": None, "artifact_changes": None,
    }
    if block.plan_decision is not None:
        update["plan_decision"] = block.plan_decision.model_copy(update={"action_args_json": None})
    if tool is not None:
        update["tool_execution"] = tool.model_copy(update={
            "arguments_json": {}, "result_summary": None, "result_json": None,
            "artifact_refs_json": None, "created_widget_id": None, "created_step_id": None,
            "context_snapshot_id": None, "error_message": None, "background_reason": None,
            "progress_json": None, "created_widget": None, "created_step": None,
            "created_visualizations": None, "confirmation": None,
        })
    return block.model_copy(update=update)


def withhold_trace(trace, *, can_reveal_run: bool = False):
    """An AgentExecutionTraceResponse with its content removed."""
    execution = trace.agent_execution.model_copy(update={"config_json": None})
    return trace.model_copy(update={
        "agent_execution": execution,
        "completion_blocks": [withhold_block(b) for b in trace.completion_blocks or []],
        "head_prompt_snippet": None,
        "head_context_snapshot": None,
        "content_withheld": True,
        "can_reveal": bool(can_reveal_run),
    })


def withhold_sub_agent(brief: Optional[dict]) -> Optional[dict]:
    if not isinstance(brief, dict):
        return brief
    return {k: brief.get(k) for k in _SUB_AGENT_SAFE_KEYS if k in brief}
