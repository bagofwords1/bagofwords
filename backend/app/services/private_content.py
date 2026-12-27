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

SETTING_KEY = "allow_admin_private_content"
# Org setting: every personal connector is "metadata", whatever its own level
# says, and that level cannot be changed while the setting is on.
ENFORCE_KEY = "enforce_private_connectors"
# Tools that describe a connection (its configuration, status and tools)
# without reading anything through it: naming a private connection in one of
# them does not make a run private.
DESCRIBING_TOOLS = frozenset({"get_connection", "list_connections"})

AUDIT_REVEALED = "monitoring.private_content_revealed"
AUDIT_REVEAL_DENIED = "monitoring.private_content_reveal_denied"
AUDIT_LEVEL_CHANGED = "connection.monitoring_level_changed"
AUDIT_SETTING_CHANGED = "settings.admin_private_content_changed"
AUDIT_ENFORCE_CHANGED = "settings.private_connectors_enforced_changed"


# ---------------------------------------------------------------------------
# Connection level
# ---------------------------------------------------------------------------

def is_personal_connector(conn_type: Optional[str], auth_policy: Optional[str]) -> bool:
    """A live line into each person's own account: a connector type
    (app/services/data_source_kind.py — mailboxes, chats, personal drives,
    MCP presets) that every person signs in to themselves.

    The same type behind one shared account is the organization's source, and
    a database or BI model with per-user sign-in (Power BI, a warehouse with
    row-level security) is data the organization owns: neither is personal.
    """
    if (auth_policy or "system_only") != "user_required":
        return False
    from app.services.data_source_kind import connector_types

    return (conn_type or "") in connector_types()


def default_monitoring_level(conn_type: Optional[str], auth_policy: Optional[str]) -> str:
    """The level a connection starts at when a full admin did not choose one."""
    return MONITORING_METADATA if is_personal_connector(conn_type, auth_policy) else MONITORING_FULL


def effective_level(level: Optional[str], conn_type: Optional[str], auth_policy: Optional[str], enforced: bool) -> str:
    """The level in force for a connection: its own, unless the organization
    enforces private personal connectors and it is one."""
    if enforced and is_personal_connector(conn_type, auth_policy):
        return MONITORING_METADATA
    return MONITORING_METADATA if level == MONITORING_METADATA else MONITORING_FULL


def connection_level(connection: Any, enforced: bool) -> str:
    return effective_level(getattr(connection, "monitoring_level", None), getattr(connection, "type", None),
                           getattr(connection, "auth_policy", None), enforced)


async def require_level_change(
    db: AsyncSession, organization, user, conn_type: Optional[str], auth_policy: Optional[str], level: str,
) -> None:
    """Refuse a monitoring-level choice the caller may not make: only a full
    admin chooses a level, and nobody opens a personal connector while the
    organization enforces private ones."""
    if user is None or not await is_full_admin(db, user, organization):
        raise HTTPException(status_code=403, detail="Only a full admin can change a connection's monitoring level")
    if (level != MONITORING_METADATA and is_personal_connector(conn_type, auth_policy)
            and await connectors_enforced(db, organization.id)):
        raise HTTPException(
            status_code=409,
            detail="Private monitoring is enforced for personal connectors in this organization",
        )


class _Enforcement:
    """The enforce setting per organization, read once per call."""

    def __init__(self, db: AsyncSession):
        self._db = db
        self._by_org: Dict[str, bool] = {}

    async def of(self, organization_id) -> bool:
        key = str(organization_id) if organization_id else ""
        if key not in self._by_org:
            self._by_org[key] = await connectors_enforced(self._db, key) if key else False
        return self._by_org[key]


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
        if outcome.get("tool_name") in DESCRIBING_TOOLS:
            continue
        args = _as_dict(outcome.get("tool_input")) or {}
        output = _as_dict(outcome.get("tool_output")) or {}
        # Connection ids are read from what the call asked for, not from what
        # it returned: a result may list connections it never read. A tool that
        # picks its connection itself reports it through used_connection_ids.
        _walk_references(args, named, [_MAX_NODES])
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

    enforcement = _Enforcement(db)
    rows = []
    private: Set[str] = set()
    if agent_ids:
        found = (await db.execute(
            select(Connection.id, Connection.name, Connection.monitoring_level, DataSource.id, DataSource.name,
                   Connection.type, Connection.auth_policy, Connection.organization_id)
            .join(links, links.c.connection_id == Connection.id)
            .join(DataSource, DataSource.id == links.c.data_source_id)
            .where(links.c.data_source_id.in_(agent_ids))
        )).all()
        for cid, cname, level, aid, aname, ctype, policy, org_id in found:
            rows.append((cid, cname, level, aid, aname))
            if effective_level(level, ctype, policy, await enforcement.of(org_id)) == MONITORING_METADATA:
                private.add(str(cid))
    # A connection reached directly (execute_mcp accepts any connection of the
    # run's scope by id) may sit outside the joined set: look those up too.
    direct = (used | named) - {str(cid) for cid, *_ in rows}
    if direct:
        for cid, level, ctype, policy, org_id in (await db.execute(
            select(Connection.id, Connection.monitoring_level, Connection.type, Connection.auth_policy,
                   Connection.organization_id).where(Connection.id.in_(direct))
        )).all():
            if effective_level(level, ctype, policy, await enforcement.of(org_id)) == MONITORING_METADATA:
                private.add(str(cid))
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
    enforcement = _Enforcement(db)
    found = False
    for level, ctype, policy, org_id in (await db.execute(
        select(Connection.monitoring_level, Connection.type, Connection.auth_policy, Connection.organization_id)
        .join(links, links.c.connection_id == Connection.id)
        .join(pins, pins.c.data_source_id == links.c.data_source_id)
        .where(pins.c.report_id == str(report_id))
    )).all():
        if effective_level(level, ctype, policy, await enforcement.of(org_id)) == MONITORING_METADATA:
            found = True
            break
    if not found:
        return False
    await mark_private(db, execution_id, commit=commit)
    return True


# ---------------------------------------------------------------------------
# Past runs (a connection became private after they ran)
# ---------------------------------------------------------------------------

async def backfill_private_runs(
    db: AsyncSession, organization_id, connection_ids: Optional[Iterable[str]] = None, *, commit: bool = True,
) -> int:
    """Stamp the organization's past runs that used a connection now in force
    at ``metadata``; ``connection_ids`` narrows it to those connections.

    A run is found by what its tool calls were asked for: the connection's id,
    or the id of an agent whose connections are all private. Then the runs
    that delegated it and every later run of the same report are stamped too,
    as they would have been at the time. Only ever stamps; returns how many
    runs it stamped. A run that reached the connection without naming it
    (a file tool left to pick its own connection) is not found.
    """
    from sqlalchemy import String, cast, func

    from app.models.connection import Connection
    from app.models.domain_connection import domain_connection as links
    from app.models.tool_execution import ToolExecution as TE

    org_id = str(organization_id)
    enforced = await connectors_enforced(db, org_id)
    wanted = {str(c) for c in connection_ids or () if c}
    private: Set[str] = set()
    for cid, level, ctype, policy in (await db.execute(
        select(Connection.id, Connection.monitoring_level, Connection.type, Connection.auth_policy)
        .where(Connection.organization_id == org_id)
    )).all():
        if effective_level(level, ctype, policy, enforced) == MONITORING_METADATA:
            private.add(str(cid))
    targets = (private & wanted) if wanted else private
    if not targets:
        return 0
    # Agents that are nothing but private connections: a call that names the
    # agent (a query, a table lookup) read one of them.
    by_agent: Dict[str, Set[str]] = {}
    for agent_id, cid in (await db.execute(
        select(links.c.data_source_id, links.c.connection_id)
        .join(Connection, Connection.id == links.c.connection_id)
        .where(Connection.organization_id == org_id)
    )).all():
        by_agent.setdefault(str(agent_id), set()).add(str(cid))
    needles = set(targets) | {a for a, conns in by_agent.items() if conns <= private and conns & targets}

    seeds: Set[str] = set()
    args = cast(TE.arguments_json, String)
    for needle in sorted(needles):
        seeds.update(str(r) for r in (await db.execute(
            select(TE.agent_execution_id).join(AE, AE.id == TE.agent_execution_id)
            .where(AE.organization_id == org_id, AE.content_private.is_(False),
                   TE.tool_name.notin_(DESCRIBING_TOOLS), args.like(f"%{needle}%"))
            .distinct()
        )).scalars().all())
    if not seeds:
        return 0

    stamp: Set[str] = set(seeds)
    frontier = set(seeds)
    for _ in range(16):  # the runs that delegated them
        parents = {str(p) for p in (await db.execute(
            select(AE.parent_agent_execution_id).where(
                AE.id.in_(frontier), AE.parent_agent_execution_id.is_not(None))
        )).scalars().all()} - stamp
        if not parents:
            break
        stamp |= parents
        frontier = parents
    # Every later run of the same report: its context carries what was read.
    firsts = (await db.execute(
        select(AE.report_id, func.min(AE.created_at)).where(AE.id.in_(stamp), AE.report_id.is_not(None))
        .group_by(AE.report_id)
    )).all()
    for report_id, first_at in firsts:
        stamp.update(str(r) for r in (await db.execute(
            select(AE.id).where(AE.report_id == report_id, AE.created_at >= first_at, AE.content_private.is_(False))
        )).scalars().all())

    ids = sorted(stamp)
    stamped = 0
    for start in range(0, len(ids), 500):
        result = await db.execute(
            update(AE).where(AE.id.in_(ids[start:start + 500]), AE.content_private.is_(False))
            .values(content_private=True).execution_options(synchronize_session=False)
        )
        stamped += int(result.rowcount or 0)
    if commit:
        await db.commit()
    return stamped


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


async def report_is_private(db: AsyncSession, report_id) -> bool:
    """Whether any run of this report is private in Monitoring, whoever asks."""
    if not report_id:
        return False
    return (await db.scalar(
        select(AE.id).where(AE.report_id == str(report_id), AE.content_private.is_(True)).limit(1)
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

async def _setting_on(db: AsyncSession, organization_id, key: str) -> bool:
    from app.models.organization_settings import OrganizationSettings

    settings = (await db.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == str(organization_id))
    )).scalar_one_or_none()
    if settings is None:
        return False
    cfg = settings.get_config(key)
    if cfg is None:
        return False
    if hasattr(cfg, "value"):
        value = cfg.value
    elif isinstance(cfg, dict):
        value = cfg.get("value", False)
    else:
        value = cfg
    return value is True


async def admins_may_reveal(db: AsyncSession, organization_id) -> bool:
    """The org setting. Off unless an admin turned it on."""
    return await _setting_on(db, organization_id, SETTING_KEY)


async def connectors_enforced(db: AsyncSession, organization_id) -> bool:
    """The org setting that makes every personal connector "metadata"."""
    return await _setting_on(db, organization_id, ENFORCE_KEY)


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
    enforcement = _Enforcement(db)
    private = set()
    for agent_id, level, ctype, policy, org_id in (await db.execute(
        select(links.c.data_source_id, Connection.monitoring_level, Connection.type, Connection.auth_policy,
               Connection.organization_id)
        .join(Connection, Connection.id == links.c.connection_id)
        .where(links.c.data_source_id.in_(ids))
    )).all():
        if effective_level(level, ctype, policy, await enforcement.of(org_id)) == MONITORING_METADATA:
            private.add(str(agent_id))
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
    # The run's error can quote a tool result, and the feedback text is the
    # owner's words about the answer.
    execution = trace.agent_execution.model_copy(update={"config_json": None, "error_json": None})
    feedback = trace.latest_feedback
    if feedback is not None and getattr(feedback, "message", None):
        feedback = feedback.model_copy(update={"message": None})
    return trace.model_copy(update={
        "agent_execution": execution,
        "latest_feedback": feedback,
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
