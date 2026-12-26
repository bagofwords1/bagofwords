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
from app.schemas.agent_execution_trace_schema import AgentExecutionTraceResponse, ConversationTraceResponse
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


async def _trace(db, organization, user, execution_id):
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
        for read in reads:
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
    primary, folders = (await db.execute(select(AgentExecution.starting_folder_id, AgentExecution.starting_folder_ids)
        .where(AgentExecution.id == execution_id))).one()
    if primary:
        rights = await resolve_permissions(db, user.id, organization.id)
        visible = [fid for fid in folders or [primary] if rights.has_resource_permission("folder", fid, "view")]
        names = dict((await db.execute(select(Folder.id, Folder.name).where(Folder.id.in_(visible),
            Folder.organization_id == organization.id, Folder.deleted_at.is_(None)))).all())
        trace.folder_names = [names[fid] for fid in visible if fid in names]
        trace.folder_name = names.get(primary)
        trace.used_agents = list(await db.scalars(select(DataSource.name).join(folder_execution_agents,
            folder_execution_agents.c.agent_id == DataSource.id).where(
                folder_execution_agents.c.execution_id == execution_id,
                DataSource.organization_id == organization.id, DataSource.deleted_at.is_(None)).order_by(DataSource.name)))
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
    return await context_snapshot_service.get_context_snapshot(db, agent_execution_id, id)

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
