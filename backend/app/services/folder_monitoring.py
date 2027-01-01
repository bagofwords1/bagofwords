"""Agent attribution for runs (exposure, observed use) and the monitoring visibility
rules built on it. Detailed console reads recheck content access."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.models.agent_execution import AgentExecution as AE, folder_execution_agents as used
from app.models.report import Report, folder_report_knowledge as knowledge, folder_report_sources as roster
from app.models.data_source import DataSource  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (column_stats, connection, data_source, datasource_table …)


async def record_used_agents(db, execution_id, agents, outcomes, resolved_file_agents):
    from app.ai.llm.header_injection import agent_ids_from_tool_input, agent_ids_from_tool_output
    from app.services.step_outcome import saved_query_agent_ids

    ids = set(resolved_file_agents or ())
    from_saved_queries = set()
    connections = set()
    for outcome in outcomes:
        observation = outcome.get("observation") or {}
        if (
            outcome.get("skipped")
            or outcome.get("error")
            or observation.get("error")
            or observation.get("success") is False
        ):
            continue
        output = outcome.get("tool_output") or {}
        if isinstance(output, dict) and (output.get("error") or output.get("success") is False):
            continue
        tool = outcome.get("tool_name")
        args = outcome.get("tool_input") or {}
        via = output.get("via_agent") if isinstance(output, dict) else None
        if tool == "execute_mcp" and isinstance(via, dict) and via.get("id"):
            # The call names the agent it went through, also on a connection
            # several of the run's agents share. Unsettled: any of them could
            # have made it, so the run is credited with none.
            if not via.get("unsettled"):
                ids.add(str(via["id"]))
        elif tool == "execute_mcp" and isinstance(args, dict) and args.get("connection_id"):
            connections.add(args["connection_id"])
        ids.update(agent_ids_from_tool_input(tool, args))
        ids.update(agent_ids_from_tool_output(tool, output))
        from_saved_queries.update(saved_query_agent_ids(output))
    allowed = {str(a.id) for a in agents}
    if connections:
        from app.models.domain_connection import domain_connection as links

        pairs = await db.execute(
            select(links.c.connection_id, links.c.data_source_id).where(
                links.c.connection_id.in_(connections), links.c.data_source_id.in_(allowed)
            )
        )
        # Shared connections alone cannot identify which agent performed the operation.
        by_connection = {}
        for connection_id, agent_id in pairs:
            by_connection.setdefault(connection_id, set()).add(agent_id)
        for candidates in by_connection.values():
            if len(candidates) == 1:
                ids.update(candidates)
    ids.intersection_update(allowed)
    # A saved query may belong to an agent the run was not given (one the user
    # can open, mentioned or found by name). Its rows are in the run all the
    # same, so that agent also joins the run's exposure.
    if from_saved_queries - allowed:
        await record_exposed_agents(db, execution_id, from_saved_queries - allowed)
    ids |= from_saved_queries
    if ids:
        insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
        await db.execute(
            insert(used)
            .values([{"execution_id": execution_id, "agent_id": a} for a in sorted(ids)])
            .on_conflict_do_nothing()
        )


async def record_exposed_agents(db, execution_id, agent_ids):
    """Add agents to a run's exposure (idempotent; the set only grows).

    Commits on its own, like the other run-tracking writes, so the row survives
    a run that fails afterwards — a run whose exposure is missing is hidden from
    scoped managers, never shown with too little attribution.
    """
    from app.models.agent_execution import execution_exposed_agents as exposed

    ids = sorted({str(a) for a in agent_ids or () if a and not str(a).startswith("builtin:")})
    if not execution_id or not ids:
        return
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    await db.execute(
        insert(exposed)
        .values([{"execution_id": str(execution_id), "agent_id": a} for a in ids])
        .on_conflict_do_nothing()
    )
    await db.commit()


def historic_folder_reports():
    return select(knowledge.c.report_id).union(
        select(roster.c.report_id),
        select(Report.id).where(Report.agent_folder_id.is_not(None)),
        select(AE.report_id).where(AE.starting_folder_id.is_not(None), AE.report_id.is_not(None)),
    )


async def can_open(db, report, user, org, managed):
    """Whether ``user`` may open folder ``report`` in monitoring. The rules
    live in ``_openable`` (shared with ``readable_reports``, which applies
    them to the org's whole folder history at once)."""
    if user is not None and report.user_id and str(report.user_id) == str(user.id):
        # A conversation's author saw every turn of it when it ran: their own
        # report stays theirs whatever folder or agent access changed since.
        return True
    from app.core.permission_resolver import resolve_permissions

    rights = await resolve_permissions(db, str(user.id), str(org.id))
    return report.id in await _openable(db, [report], user, org, managed, rights)


def agent_links(include_exposure=False):
    """Agents attributed to reports for monitoring (explicit pins and observed
    use; with ``include_exposure``, also every agent a run was given)."""
    from app.models.agent_execution import execution_exposed_agents as exposed
    from app.models.report_data_source_association import report_data_source_association as pins

    from sqlalchemy import union

    parts = [
        select(pins.c.report_id, pins.c.data_source_id),
        select(AE.report_id, used.c.agent_id).join(used, used.c.execution_id == AE.id),
    ]
    if include_exposure:
        parts.append(select(AE.report_id, exposed.c.agent_id).join(exposed, exposed.c.execution_id == AE.id))
    return union(*parts).subquery()


# ---------------------------------------------------------------------------
# Scoped-manager visibility (see app.core.console_access).
#
# A run's EXPOSURE is every agent it was given (execution_exposed_agents) plus
# every agent it used. A scoped manager may see a run when:
#
#   * its exposure is non-empty and every agent in it is one they manage, AND
#   * the same holds for every EARLIER run in the same report — a run's context
#     replays the conversation so far (prompts, answers, query results), so a
#     turn that touched an unmanaged agent taints every turn after it.
#
# Runs recorded before exposure existed fall back to the old attribution: the
# report's pinned agents and observed use. An Auto run from back then has
# neither and stays hidden, exactly as before.
# ---------------------------------------------------------------------------

class ScopeIds(list):
    """A scoped manager's agent ids that also names the manager.

    A list everywhere it is used as one; ``owner_id`` is the user the scope
    was resolved for, so the scope rules below can let people always see
    their own conversations (a conversation's author saw every turn of it
    when it ran, whatever agents it reached)."""

    def __init__(self, ids=(), owner_id=None):
        super().__init__(ids)
        self.owner_id = str(owner_id) if owner_id else None


def scope_owner(scope_ids):
    return getattr(scope_ids, "owner_id", None)


def _owned_reports(owner_id):
    from sqlalchemy.orm import aliased
    own = aliased(Report)
    return select(own.id).where(own.user_id == str(owner_id)).correlate(None)


def out_of_scope_runs(scope_ids):
    """Runs that, on their own, reach an agent outside ``scope_ids`` or are
    attributable to no agent at all.

    Every helper here uses its own aliases and never correlates: they are
    embedded in queries that already select from agent_executions / reports,
    and auto-correlation would silently bind them to the outer row instead.
    """
    from sqlalchemy import and_, or_, union
    from sqlalchemy.orm import aliased
    from app.models.agent_execution import execution_exposed_agents as exposed
    from app.models.report_data_source_association import report_data_source_association as pins

    scope_ids = [str(s) for s in scope_ids]
    run = aliased(AE)
    recorded = select(exposed.c.execution_id).correlate(None)
    legacy = select(run.id).where(
        run.id.not_in(recorded),
        or_(
            run.report_id.is_(None),
            run.report_id.in_(select(pins.c.report_id).where(pins.c.data_source_id.not_in(scope_ids)).correlate(None)),
            and_(
                run.report_id.not_in(select(pins.c.report_id).correlate(None)),
                run.id.not_in(select(used.c.execution_id).correlate(None)),
            ),
        ),
    ).correlate(None)
    return union(
        select(exposed.c.execution_id).where(exposed.c.agent_id.not_in(scope_ids)).correlate(None),
        select(used.c.execution_id).where(used.c.agent_id.not_in(scope_ids)).correlate(None),
        legacy,
    )


def visible_runs(scope_ids):
    """Runs a manager of ``scope_ids`` may see: in scope themselves and with no
    out-of-scope run at or before them in the same report. None = org-wide."""
    if scope_ids is None:
        return None
    from sqlalchemy import exists, or_
    from sqlalchemy.orm import aliased

    run, earlier = aliased(AE), aliased(AE)
    tainted = exists().where(
        earlier.report_id == run.report_id,
        earlier.created_at <= run.created_at,
        earlier.id.in_(out_of_scope_runs(scope_ids)),
    ).correlate(run)
    owner = scope_owner(scope_ids)
    admitted = or_(~tainted, run.report_id.in_(_owned_reports(owner))) if owner else ~tainted
    return select(run.id).where(run.report_id.is_not(None), admitted).correlate(None)


def reports_in_scope(scope_ids):
    """Reports a manager of ``scope_ids`` may see IN FULL — every run visible.

    Used by report-level aggregates (messages, usage, cost, feedback) and
    drill-downs that list every run, which cannot show part of a report. A
    report counts once something attributes it (a run or a pinned agent), and a
    pin outside scope still excludes it, as before. None = org-wide.
    """
    if scope_ids is None:
        return None
    from sqlalchemy.orm import aliased
    from app.models.report_data_source_association import report_data_source_association as pins

    scope_ids = [str(s) for s in scope_ids]
    run, report = aliased(AE), aliased(Report)
    attributed = select(run.report_id).where(run.report_id.is_not(None)).correlate(None).union(
        select(pins.c.report_id).correlate(None))
    tainted = select(run.report_id).where(
        run.report_id.is_not(None), run.id.in_(out_of_scope_runs(scope_ids))).correlate(None)
    outside_pin = select(pins.c.report_id).where(pins.c.data_source_id.not_in(scope_ids)).correlate(None)
    from sqlalchemy import and_, or_
    in_scope = and_(
        report.id.in_(attributed),
        report.id.not_in(tainted),
        report.id.not_in(outside_pin),
    )
    owner = scope_owner(scope_ids)
    # The author's own conversations are always theirs to see.
    return select(report.id).where(or_(in_scope, report.user_id == owner) if owner else in_scope).correlate(None)


def execution_links():
    """Pinned agents for ordinary runs and observed agents for folder runs."""
    from app.models.report_data_source_association import report_data_source_association as pins

    return (
        select(AE.id.label("execution_id"), pins.c.data_source_id)
        .join(pins, pins.c.report_id == AE.report_id)
        .where(AE.starting_folder_id.is_(None))
        .union(select(used.c.execution_id, used.c.agent_id))
        .subquery()
    )


def detail_condition(report_id, readable):
    from sqlalchemy import or_, true

    if readable is None:
        return true()
    return or_(report_id.is_(None), report_id.not_in(historic_folder_reports()), report_id.in_(readable))


async def readable_reports(db, org, user, managed):
    """The folder reports ``user`` may open, for every monitoring request:
    exactly the reports ``can_open`` accepts (None = all of them), decided
    for all candidates together in a fixed number of queries instead of
    several per report. The org's whole folder history is a candidate, so a
    per-report check made every request slower as conversations piled up."""
    from app.core.permission_resolver import resolve_permissions, FULL_ADMIN

    rights = await resolve_permissions(db, str(user.id), str(org.id))
    if managed is None and FULL_ADMIN in rights.org_permissions:
        # can_open is always true for a full admin (every folder view, every
        # knowledge item, no agent scope): the answer is "all of them".
        return None
    candidates = select(Report).where(Report.organization_id == org.id, Report.id.in_(historic_folder_reports()))
    if managed is not None:
        from sqlalchemy import or_
        links = agent_links()
        candidates = candidates.where(or_(
            Report.id.in_(
                select(links.c.report_id)
                .where(links.c.data_source_id.in_(managed))
                .union(select(roster.c.report_id).where(roster.c.agent_id.in_(managed)))
            ),
            Report.user_id == str(user.id),
        ))
    from sqlalchemy.orm import lazyload, load_only

    # Only what the rules read: history can be long and reports are wide.
    # These partial objects must not leave this function (only ids are
    # returned): reading any other column on them later would fail.
    reports = (await db.scalars(candidates.options(
        lazyload("*"), load_only(Report.id, Report.user_id, Report.agent_folder_id, Report.mode)))).all()
    me = str(user.id)
    # A conversation's author always keeps it (the first rule of can_open).
    own = {r.id for r in reports if r.user_id and str(r.user_id) == me}
    allowed = await _openable(db, [r for r in reports if r.id not in own], user, org, managed, rights)
    readable = [r.id for r in reports if r.id in allowed or r.id in own]
    if managed is None and len(readable) == len(reports):
        return None
    return readable


_CHUNK = 500


async def _openable(db, reports, user, org, managed, rights):
    """The reports among ``reports`` (none of them ``user``'s own) that
    ``user`` may open, each stage loaded for all of them at once:

    1. every folder the report ran in (its folders now and the ones each run
       started from) must still be viewable;
    2. every folder file and rule it was answered with must still be
       readable (folder_knowledge.can_read_knowledge_scope);
    3. a scoped manager (``managed`` set) must manage every agent it used,
       pinned or had on its roster, and it must have at least one.
    """
    from collections import defaultdict
    from app.models.report import ReportAdditionalFolder as extra
    from app.models.report_data_source_association import report_data_source_association as pins
    from app.services.folder_knowledge import can_read_knowledge_scope, preload_knowledge

    async def grouped(of, query_for):
        """Rows of ``query_for`` for the reports ``of``, by report id (first column)."""
        out = defaultdict(list)
        ids = [r.id for r in of]
        for i in range(0, len(ids), _CHUNK):
            for row in await db.execute(query_for(ids[i:i + _CHUNK])):
                out[row[0]].append(row)
        return out

    starts = await grouped(reports, lambda ids: select(AE.report_id, AE.starting_folder_id, AE.starting_folder_ids)
                           .where(AE.report_id.in_(ids), AE.starting_folder_id.is_not(None)))
    extras = await grouped(reports, lambda ids: select(extra.report_id, extra.folder_id).where(extra.report_id.in_(ids)))

    passed = []
    for report in reports:
        folders = ([report.agent_folder_id, *(row.folder_id for row in extras[report.id])]
                   if report.agent_folder_id else [])
        origins = {fid for _, primary, many in starts[report.id] for fid in many or [primary]}
        origins.update(folders)
        if all(rights.has_resource_permission("folder", fid, "view") for fid in origins):
            passed.append((report, set(folders)))

    known = await grouped([report for report, _ in passed], lambda ids: select(knowledge.c.report_id, knowledge.c.folder_id, knowledge.c.kind,
                                             knowledge.c.item_id).where(knowledge.c.report_id.in_(ids)))
    cache = {}
    await preload_knowledge(db, org, user, [row for rows in known.values() for row in rows], cache)
    kept = []
    for report, selected in passed:
        # No recorded knowledge: nothing to recheck (the check would loop over nothing).
        if not known[report.id] or await can_read_knowledge_scope(
                db, report, org, user, rights, rows=known[report.id], selected=selected, cache=cache):
            kept.append(report)
    if managed is None:
        return {r.id for r in kept}

    required = defaultdict(set)
    for query_for in (
        lambda ids: select(AE.report_id, used.c.agent_id).join(AE, AE.id == used.c.execution_id)
        .where(AE.report_id.in_(ids)),
        lambda ids: select(pins.c.report_id, pins.c.data_source_id).where(pins.c.report_id.in_(ids)),
        # The stored trace includes the planner roster and context snapshots
        # even for agents that never received a tool call.
        lambda ids: select(roster.c.report_id, roster.c.agent_id).where(roster.c.report_id.in_(ids)),
    ):
        for rid, rows in (await grouped(kept, query_for)).items():
            required[rid].update(row[1] for row in rows)
    scope = set(managed)
    return {r.id for r in kept if required[r.id] and required[r.id] <= scope}
