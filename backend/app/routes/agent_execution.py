from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.dependencies import get_async_db, get_current_organization
from app.services.agent.context_snapshot_service import ContextSnapshotService
from app.models.agent_execution import AgentExecution
from app.models.report import Report
from app.models.user import User
from app.models.organization import Organization
from app.core.auth import current_user
from app.core.console_access import ConsoleScope, console_identity, trace_identity
from app.schemas.agent_execution_schema import ContextSnapshotSchema
from app.schemas.agent_execution_trace_schema import (
    AgentExecutionTraceResponse, ConversationTraceResponse, RevealedRunResponse,
)
from app.services import private_content
from app.services.console_service import ConsoleService
from app.services.viewer_data_policy import org_has_company_policy
from app.services.diagnosis.service import diagnosis_service

import logging

logger = logging.getLogger(__name__)

router = APIRouter(tags=["agent_execution"])
context_snapshot_service = ContextSnapshotService()
console_service = ConsoleService()


async def _assert_execution_visible(
    db: AsyncSession, organization: Organization, scope: ConsoleScope, agent_execution_id: str
) -> None:
    """Gate an execution-level drill-down by the report it belongs to.

    Org-wide callers short-circuit; a scoped agent manager may only open a run
    that reached only agents they manage, with no earlier turn of its report
    that reached another one (ConsoleScope.assert_run_visible).
    """
    report_id = (await db.execute(
        select(AgentExecution.report_id).where(
            AgentExecution.id == agent_execution_id,
            AgentExecution.organization_id == organization.id,
        )
    )).scalar_one_or_none()
    if not report_id:
        raise HTTPException(status_code=404, detail="Agent execution not found")
    await scope.assert_run_visible(db, agent_execution_id, str(report_id))


async def _trace(db, organization, user, execution_id, *, revealed: bool = False):
    """A run's trace for this viewer. A run that used a private connection and
    belongs to someone else comes back with its content withheld, unless an
    audited reveal opened it for this request (``revealed``)."""
    run = (await db.execute(select(AgentExecution.content_private, AgentExecution.user_id).where(
        AgentExecution.id == str(execution_id), AgentExecution.organization_id == organization.id))).first()
    withheld = bool(run) and not revealed and private_content.is_hidden(run.content_private, run.user_id, str(user.id))
    trace = await _full_trace(db, organization, user, execution_id, sql_blocks=not withheld)
    if withheld:
        return private_content.withhold_trace(
            trace, can_reveal_run=await private_content.can_reveal(db, organization, user))
    snapshot = trace.head_context_snapshot
    if snapshot is not None and not (run and run.user_id and str(run.user_id) == str(user.id)):
        # Someone else's run: a personal drive's file names stay out of the
        # context view even when the run never called a tool on it.
        view = await private_content.redact_private_catalog(db, snapshot.context_view_json)
        if view is not snapshot.context_view_json:
            from app.schemas.agent_execution_schema import ContextSnapshotSchema
            trace.head_context_snapshot = ContextSnapshotSchema.model_validate(snapshot).model_copy(
                update={"context_view_json": view})
    return trace


async def _full_trace(db, organization, user, execution_id, *, sql_blocks: bool = True):
    from app.core.decision_visibility import allow_decision_detail_for
    from app.core.permission_resolver import resolve_permissions
    await allow_decision_detail_for(db, user, organization)
    from app.models.folder import Folder
    from app.models.data_source import DataSource
    from app.models.agent_execution import folder_execution_agents

    if await org_has_company_policy(db, organization.id):
        from app.core.code_visibility import can_view_code
        from app.models.query_execution import QueryExecution
        from app.schemas.agent_execution_schema import AgentExecutionSchema
        from app.schemas.completion_v2_schema import CompletionBlockV2Schema

        execution = await db.get(AgentExecution, execution_id)
        rights = await resolve_permissions(db, user.id, organization.id)
        reads = (await db.scalars(select(QueryExecution).where(
            QueryExecution.organization_id == organization.id, QueryExecution.agent_execution_id == execution_id,
            QueryExecution.policy_version.is_not(None), QueryExecution.status == "success",
        ).order_by(QueryExecution.created_at, QueryExecution.id))).all()
        blocks = []
        for read in (reads if sql_blocks else []):
            if (not can_view_code(rights) or not read.query_text or (str(read.user_id) != str(user.id) and
                    not rights.has_resource_permission("connection", read.connection_id, "manage_connection"))):
                continue
            # The trace viewer already renders Markdown code. Indenting each
            # line keeps authored SQL literal, including any Markdown in it.
            blocks.append(CompletionBlockV2Schema(
                id=read.id, completion_id=execution.completion_id, agent_execution_id=execution.id,
                block_index=len(blocks), loop_index=None, title="SQL", status="completed", icon=None,
                content="\n".join("    " + line for line in read.query_text.splitlines()), reasoning=None,
                started_at=read.started_at, completed_at=read.ended_at, duration_ms=read.duration_ms,
                created_at=read.created_at, updated_at=read.updated_at))
        meta = AgentExecutionSchema(id=execution.id, completion_id=execution.completion_id,
            organization_id=organization.id, report_id=execution.report_id, status=execution.status,
            latest_seq=execution.latest_seq, created_at=execution.created_at, updated_at=execution.updated_at)
        return AgentExecutionTraceResponse(agent_execution=meta, completion_blocks=blocks)
    trace = await console_service.get_agent_execution_trace(db, organization, execution_id)
    trace.agents = (await diagnosis_service.agents_for_runs(db, [execution_id])).get(str(execution_id), [])
    primary, folders, focus_start, focus_end = (await db.execute(select(
        AgentExecution.starting_folder_id, AgentExecution.starting_folder_ids,
        AgentExecution.focus_start_ids, AgentExecution.focus_end_ids,
    ).where(AgentExecution.id == execution_id))).one()
    if focus_start or focus_end:
        # Agents deleted since are named too: the run was on them.
        focused = dict((await db.execute(select(DataSource.id, DataSource.name).where(
            DataSource.id.in_({*(focus_start or []), *(focus_end or [])}),
            DataSource.organization_id == organization.id))).all())
    else:
        focused = {}
    trace.focus_start, trace.focus_end = (
        None if ids is None else [focused[i] for i in ids if i in focused] for ids in (focus_start, focus_end))
    trace.used_agents = list(await db.scalars(select(DataSource.name).join(folder_execution_agents,
        folder_execution_agents.c.agent_id == DataSource.id).where(
            folder_execution_agents.c.execution_id == execution_id,
            DataSource.organization_id == organization.id, DataSource.deleted_at.is_(None)).order_by(DataSource.name)))
    if primary:
        rights = await resolve_permissions(db, user.id, organization.id)
        visible = [fid for fid in folders or [primary] if rights.has_resource_permission("folder", fid, "view")]
        names = dict((await db.execute(select(Folder.id, Folder.name).where(Folder.id.in_(visible),
            Folder.organization_id == organization.id, Folder.deleted_at.is_(None)))).all())
        trace.folder_names = [names[fid] for fid in visible if fid in names]
        trace.folder_name = names.get(primary)
    return trace


@router.get("/console/agent_executions/{agent_execution_id}/context_snapshot/{id}", response_model=ContextSnapshotSchema)
async def get_context_snapshot(
    agent_execution_id: str,
    id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    scope: ConsoleScope = Depends(console_identity)
):
    """Get context snapshot for an agent execution"""
    await _assert_execution_visible(db, organization, scope, agent_execution_id)
    if await org_has_company_policy(db, organization.id):
        raise HTTPException(status_code=404, detail="Stored context unavailable")
    run = (await db.execute(select(AgentExecution.content_private, AgentExecution.user_id).where(
        AgentExecution.id == agent_execution_id, AgentExecution.organization_id == organization.id))).first()
    if run and private_content.is_hidden(run.content_private, run.user_id, str(current_user.id)):
        # The context is the conversation so far; a private run's is its owner's.
        raise HTTPException(status_code=403, detail="This run's content is private")
    # get_snapshot reads by id alone: the snapshot must belong to the run the
    # caller was just admitted to.
    snapshot = await context_snapshot_service.get_snapshot(db, id)
    if snapshot is None or str(snapshot.agent_execution_id) != str(agent_execution_id):
        raise HTTPException(status_code=404, detail="Context snapshot not found")
    if not (run and run.user_id and str(run.user_id) == str(current_user.id)):
        view = await private_content.redact_private_catalog(db, snapshot.context_view_json)
        if view is not snapshot.context_view_json:
            snapshot = ContextSnapshotSchema.model_validate(snapshot).model_copy(update={"context_view_json": view})
    return snapshot

@router.get("/console/agent_executions/{agent_execution_id}", response_model=AgentExecutionTraceResponse)
async def get_agent_execution_trace(
    agent_execution_id: str,
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(trace_identity)
):
    """Get agent execution with completion blocks and minimal metadata for the trace modal."""
    await _assert_execution_visible(db, organization, scope, agent_execution_id)
    return await _trace(db, organization, current_user, agent_execution_id)

@router.post("/console/agent_executions/{agent_execution_id}/reveal", response_model=RevealedRunResponse)
async def reveal_private_run(
    agent_execution_id: str,
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(trace_identity)
):
    """Show one private run's content to a full admin, once, for this request.

    Allowed only while the organization lets full admins view private content
    (``allow_admin_private_content``). The audit entry is written before any
    content is read; nothing about the reveal is remembered afterwards.
    """
    await _assert_execution_visible(db, organization, scope, agent_execution_id)
    execution = (await db.execute(select(AgentExecution).where(
        AgentExecution.id == agent_execution_id, AgentExecution.organization_id == organization.id,
    ))).scalar_one_or_none()
    if execution is None:
        raise HTTPException(status_code=404, detail="Agent execution not found")
    if not private_content.is_hidden(execution.content_private, execution.user_id, str(current_user.id)):
        raise HTTPException(status_code=400, detail="This run's content is not withheld from you")
    await private_content.reveal(db, organization, current_user, execution)
    trace = await _trace(db, organization, current_user, agent_execution_id, revealed=True)
    turn = None
    if execution.report_id and not await org_has_company_policy(db, organization.id):
        conv = await console_service.get_report_conversation(
            db, organization, str(execution.report_id), viewer_id=str(current_user.id),
            visible_run_ids={str(execution.id)}, revealed_run_ids={str(execution.id)},
        )
        turn = next((t for t in conv.turns if t.agent_execution_id == str(execution.id)), None)
    return RevealedRunResponse(turn=turn, trace=trace)

@router.get("/console/agent_executions/by-completion/{completion_id}", response_model=AgentExecutionTraceResponse)
async def get_agent_execution_trace_by_completion(
    completion_id: str,
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(trace_identity)
):
    """Get agent execution trace for the latest execution attached to a completion."""
    ae_id = (await db.execute(
        select(AgentExecution.id).where(
            AgentExecution.completion_id == completion_id,
            AgentExecution.organization_id == organization.id,
        ).order_by(AgentExecution.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    if not ae_id:
        raise HTTPException(status_code=404, detail="Agent execution not found for completion")
    await _assert_execution_visible(db, organization, scope, str(ae_id))
    return await _trace(db, organization, current_user, ae_id)

@router.get("/console/reports/{report_id}/conversation", response_model=ConversationTraceResponse)
async def get_report_conversation(
    report_id: str,
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    scope: ConsoleScope = Depends(trace_identity)
):
    """Get the whole report conversation as ordered turns for the trace modal."""
    runs = await scope.assert_report_partly_visible(db, report_id)
    from app.core.decision_visibility import allow_decision_detail_for
    await allow_decision_detail_for(db, current_user, organization)
    if await org_has_company_policy(db, organization.id):
        from app.schemas.agent_execution_trace_schema import ConversationTurnSchema
        stmt = select(AgentExecution).where(AgentExecution.report_id == report_id,
                                             AgentExecution.organization_id == organization.id)
        if runs is not None:
            stmt = stmt.where(AgentExecution.id.in_(runs))
        executions = (await db.scalars(stmt.order_by(AgentExecution.created_at))).all()
        turns = [ConversationTurnSchema(completion_id=e.completion_id, agent_execution_id=e.id,
                                         status=e.status, created_at=e.created_at) for e in executions]
        conv = ConversationTraceResponse(report_id=report_id, total_turns=len(turns), turns=turns)
    else:
        conv = await console_service.get_report_conversation(
            db, organization, report_id, viewer_id=str(current_user.id), visible_run_ids=runs
        )
    conv.viewer_can_read_queries = await _viewer_can_read_queries(
        db, organization, current_user, report_id)
    if conv.private_turns or any(t.content_withheld for t in conv.turns):
        conv.can_reveal_private = await private_content.can_reveal(db, organization, current_user)
    return conv


async def _viewer_can_read_queries(db, organization, user, report_id: str) -> bool:
    """Whether the trace's query editor may open this report's queries.

    Seeing a run in the console does not make its report readable: an agent
    manager sees runs of reports they cannot open, and the query routes answer
    404 there. Reading uses the query routes' own rule (``_can_read_query``):
    the report's owner, a full admin, or whoever its visibility admits.
    """
    from app.services.file_access_service import user_can_view_report, CONVERSATION_OR_ARTIFACT

    report = (await db.execute(select(Report).where(
        Report.id == str(report_id), Report.organization_id == str(organization.id)))).scalar_one_or_none()
    if report is None:
        return False
    if report.user_id and str(report.user_id) == str(user.id):
        return True
    return bool(await user_can_view_report(db, user, organization, report, CONVERSATION_OR_ARTIFACT))
