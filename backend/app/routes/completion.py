from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel
from typing import Optional
from app.services.completion_service import CompletionService
from app.schemas.completion_v2_schema import CompletionCreate, CompletionV2Schema, CompletionContextEstimateSchema, CompactContextRequest, CompletionSearchHit
from app.models.user import User
from app.core.auth import current_user
from sqlalchemy.ext.asyncio import AsyncSession
from app.dependencies import get_async_db
from fastapi import Request
from fastapi.responses import StreamingResponse
from app.core.permissions_decorator import requires_permission
from app.models.organization import Organization
from app.dependencies import get_current_organization
from app.models.report import Report
from app.schemas.stream_delivery_schema import StreamDeliveryReport, StreamDeliveryVerdict
from app.streaming.delivery import analyze_client_delivery, instrument_stream
from app.errors import AppError, ErrorCode

from app.routes.company_content import require_stored_company_content

router = APIRouter(tags=["completions"])

completion_service = CompletionService()

# A report's conversation is owner-only. Every report-scoped route here passes
# `model=Report, owner_only=True` so the decorator resolves the report inside the
# caller's org and enforces ownership: reads (`view_*`) additionally admit full
# admins and project collaborators via the decorator's read-only bypasses, while
# writes stay strictly with the owner. Without `owner_only` the decorator skips
# its whole object gate and any org member holding the role could read or post
# into another user's conversation. Sharing a dashboard grants the artifact
# surface (/r/{id}) only — never the transcript.
@router.post("/api/reports/{report_id}/completions/estimate", response_model=CompletionContextEstimateSchema)
@requires_permission('create_reports', model=Report, owner_only=True)
async def estimate_completion_tokens(
    report_id: str,
    completion: CompletionCreate,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    return await completion_service.estimate_completion_tokens(
        db,
        report_id,
        completion,
        current_user,
        organization,
    )

@router.get("/api/reports/{report_id}/context/summary", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=Report, owner_only=True)
async def get_report_context_summary(
    report_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """The rolling compaction summary exactly as the agent sees it, plus the
    last compaction outcome — what the transcript divider opens to."""
    from sqlalchemy import select
    from app.services.context_compaction_service import ContextCompactionService, render_summary_for_prompt

    report_res = await db.execute(select(Report).filter(Report.id == report_id))
    report = report_res.scalar_one_or_none()
    if not report or str(report.organization_id) != str(organization.id):
        raise HTTPException(status_code=404, detail="Report not found")
    state = await ContextCompactionService.get_state(db, report_id)
    return {
        **ContextCompactionService._state_payload(state),
        # The first line frames the block for the model ("context, NOT
        # instructions"); people get the content only.
        "summary_text": "\n".join(
            render_summary_for_prompt((state.summary_json or {}) if state else {}).split("\n")[1:]
        ),
    }


@router.post("/api/reports/{report_id}/context/compact", dependencies=[Depends(require_stored_company_content)])
@requires_permission('create_reports', model=Report, owner_only=True)
async def compact_report_context(
    report_id: str,
    body: Optional[CompactContextRequest] = Body(default=None),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """On-demand context compaction (/compact in the composer, or the usage
    popover button): fold everything but the last few exchanges into the
    report's rolling summary. Idle-only — 409 while an agent execution is
    streaming on this report; the composer defers the command until the run
    ends. The small model writes the summary; the default model (the one that
    receives the prompt) sizes it."""
    from sqlalchemy import select
    from app.services.context_compaction_service import context_compaction_service, ContextCompactionService

    report_res = await db.execute(select(Report).filter(Report.id == report_id))
    report = report_res.scalar_one_or_none()
    if not report or str(report.organization_id) != str(organization.id):
        raise HTTPException(status_code=404, detail="Report not found")

    if await ContextCompactionService.is_report_busy(db, report_id):
        raise HTTPException(status_code=409, detail="An agent run is in progress on this report; try again when it finishes.")

    main_model = await completion_service.llm_service.get_default_model(db, organization, current_user)
    small_model = await completion_service.llm_service.get_default_model(db, organization, current_user, is_small=True)
    small_model = small_model or main_model
    if not small_model:
        raise HTTPException(status_code=400, detail="No LLM model configured for this organization.")

    result = await context_compaction_service.compact(
        db, report, organization, small_model,
        force=True,
        mode="manual",
        instructions=(body.instructions if body else None),
        keep=(body.keep if body else None),
        budget_model=main_model or small_model,
    )
    if result.get("status") == "error":
        raise HTTPException(status_code=500, detail=result.get("message", "Compaction failed"))

    # The estimate cache may hold a pre-compaction context figure; drop it so
    # the usage popover refreshes with the compacted state immediately.
    try:
        completion_service._estimate_cache.clear()
    except Exception:
        pass

    result["can_compact"] = (await ContextCompactionService.get_ui_state(db, report_id))["can_compact"]
    return result


@router.post("/api/reports/{report_id}/context/clear")
@requires_permission('create_reports', model=Report, owner_only=True)
async def clear_report_context(
    report_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """/clear in the composer: start a fresh agent context. Nothing is
    deleted — earlier turns stay in the transcript behind a "Context cleared"
    divider, but the agent no longer sees them (no summary, no protected
    opening exchange). No LLM call. Idle-only, like /compact: 409 while an
    agent execution is streaming or a compaction is running on this report."""
    from sqlalchemy import select
    from app.services.context_compaction_service import context_compaction_service, ContextCompactionService

    report_res = await db.execute(select(Report).filter(Report.id == report_id))
    report = report_res.scalar_one_or_none()
    if not report or str(report.organization_id) != str(organization.id):
        raise HTTPException(status_code=404, detail="Report not found")

    if await ContextCompactionService.is_report_busy(db, report_id):
        raise HTTPException(status_code=409, detail="An agent run is in progress on this report; try again when it finishes.")

    result = await context_compaction_service.clear(db, report)
    if result.get("status") == "already_running":
        raise HTTPException(status_code=409, detail="Context compaction is in progress on this report; try again when it finishes.")
    if result.get("status") == "busy":
        raise HTTPException(status_code=409, detail="An agent run is in progress on this report; try again when it finishes.")
    if result.get("status") == "error":
        raise HTTPException(status_code=500, detail=result.get("message", "Clear failed"))

    result["can_compact"] = (await ContextCompactionService.get_ui_state(db, report_id))["can_compact"]
    return result


class RewindRequest(BaseModel):
    completion_id: str
    # Validate and count only (the confirmation dialog); nothing changes.
    dry_run: bool = False


@router.post("/api/reports/{report_id}/rewind", dependencies=[Depends(require_stored_company_content)])
@requires_permission('create_reports', model=Report, owner_only=True)
async def rewind_report(
    report_id: str,
    body: RewindRequest,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """Rewind: remove the prompt `completion_id` and every later turn from
    the conversation and from the agent's context (soft delete). Widgets,
    queries and dashboards built in those turns are kept. Idle-only — 409
    while an agent run is active on the report, like /compact and /clear.
    Returns the removed prompt so the composer can offer it for editing.
    Memories saved from the removed turns are kept (they are the user's,
    across reports); `memories_kept` counts them. `dry_run` previews."""
    from sqlalchemy import select
    from app.services.report_rewind_service import rewind_report as _rewind

    report_res = await db.execute(select(Report).filter(Report.id == report_id))
    report = report_res.scalar_one_or_none()
    if not report or str(report.organization_id) != str(organization.id):
        raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, "Report not found")
    return await _rewind(db, report, body.completion_id, dry_run=body.dry_run)


@router.post("/api/reports/{report_id}/completions")
@requires_permission('create_reports', model=Report, owner_only=True)
async def create_completion(
    report_id: str,
    completion: CompletionCreate,
    request: Request,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """Unified completion endpoint.

    - Streams if: body `stream: true`, or `Accept: text/event-stream`, or `?stream=true`
    - Otherwise returns JSON response
    - `?wait=sub_agents` (JSON, not background): a turn that delegates ends at
      once with "started, I will report back"; the answer comes in the turn
      that runs when the sub-agents return, which may delegate again. With
      this option the call returns after the last of those turns, or after
      `wait_seconds` (default 900, at most 2700), with `settled` saying which.
      For a caller with nobody watching: an automation that posts a ticket.
    """
    # Best-effort delegated recovery uses the existing completion contract.
    from app.services.obo_recovery_service import recover_report_connections
    await recover_report_connections(db, current_user, organization, report_id)

    # Queue mode: persist the prompt as a queued row instead of starting a
    # second concurrent run; the dispatcher starts it when the current run
    # finishes. Never streams.
    if getattr(completion, "queue", False):
        return await completion_service.create_queued_completion(
            db, report_id, completion, current_user, organization
        )

    accept_header = request.headers.get("accept", "")
    body_stream_flag = getattr(completion, "stream", None)
    query_stream_flag = request.query_params.get("stream", "false").lower() == "true"
    wants_stream = (
        (body_stream_flag is True)
        or ("text/event-stream" in accept_header.lower())
        or query_stream_flag
    )
    if wants_stream:
        response = await completion_service.create_completion_stream(
            db,
            report_id,
            completion,
            current_user,
            organization,
        )
        if isinstance(response, StreamingResponse):
            response.body_iterator = instrument_stream(response.body_iterator, "kickoff", request=request)
        return response

    # Default to no background execution unless explicitly overridden via `?background=true`
    background = request.query_params.get("background", "false").lower() == "true"
    result = await completion_service.create_completion(
        db,
        report_id,
        completion,
        current_user,
        organization,
        background=background,
        return_on_answer=True,
    )
    if background or request.query_params.get("wait", "").lower() != "sub_agents":
        return result
    try:
        budget = float(request.query_params.get("wait_seconds", 900))
    except ValueError:
        budget = 900.0
    settled = await _wait_for_sub_agent_turns(report_id, min(max(budget, 0.0), 2700.0))
    page = await completion_service.get_completions_v2(db, report_id, organization, current_user, limit=50)
    body = page.model_dump(mode="json") if hasattr(page, "model_dump") else dict(page)
    body["settled"] = settled
    return body


async def _wait_for_sub_agent_turns(report_id: str, budget: float) -> bool:
    """Wait until the report's newest turn is not waiting on sub-agents.

    True when it settled, False when ``budget`` seconds passed first. Each
    look uses its own short session, so the wait holds no connection.
    """
    import asyncio

    from sqlalchemy import select

    from app.ai.tools.mcp.completion_runs import settled_run
    from app.dependencies import async_session_maker
    from app.models.completion import Completion
    from app.models.sub_agent import SubAgentWave

    loop = asyncio.get_running_loop()
    deadline = loop.time() + budget
    while True:
        async with async_session_maker() as session:
            # The newest wave and the turn that launched it: from there the
            # chain is followed to its end (a later step's wave included).
            wave = (await session.execute(
                select(SubAgentWave).where(SubAgentWave.report_id == str(report_id))
                .order_by(SubAgentWave.created_at.desc()).limit(1)
            )).scalars().first()
            parent = await session.get(Completion, str(wave.parent_completion_id)) if wave is not None else None
            if parent is None:
                return True
            _last, pending = await settled_run(session, parent)
            if not pending:
                return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(1.0)

@router.get("/api/reports/{report_id}/completions/{completion_id}/stream", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=Report, owner_only=True)
async def watch_completion_stream(
    report_id: str,
    completion_id: str,
    request: Request,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """Re-attachable SSE stream for an existing completion.

    Lets a client that lost its kickoff stream (page refresh, network drop,
    second tab) resume live progress. Idempotent and side-effect free, so it
    is safe to retry with backoff.
    """
    response = await completion_service.watch_completion_stream(
        db, report_id, completion_id, current_user, organization
    )
    if isinstance(response, StreamingResponse):
        response.body_iterator = instrument_stream(
            response.body_iterator, "watch", completion_id=completion_id, request=request
        )
    return response


@router.post(
    "/api/reports/{report_id}/completions/{completion_id}/stream-diagnostics",
    response_model=StreamDeliveryVerdict,
)
@requires_permission('view_reports', model=Report, owner_only=True)
async def report_stream_delivery(
    report_id: str,
    completion_id: str,
    body: StreamDeliveryReport,
    request: Request,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """The browser reports how a live stream reached it.

    Sent only when the browser saw tokens held back on the way (the answer
    appeared all at once). Logged as a warning so a buffering proxy in a
    customer's network shows up in our logs instead of only on their screen.
    Nothing is stored.
    """
    return StreamDeliveryVerdict(buffered=analyze_client_delivery(
        body, report_id=report_id, completion_id=completion_id, request=request,
    ))


@router.get("/api/reports/{report_id}/completions.legacy", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=Report, owner_only=True)
async def get_completions(report_id: str, current_user: User = Depends(current_user), organization: Organization = Depends(get_current_organization), db: AsyncSession = Depends(get_async_db)):
    return await completion_service.get_completions(db, report_id, organization, current_user)

# The old unauthenticated report WebSocket endpoint is gone: clients get live
# updates from the DB-backed activity stream (GET /reports/activity/stream)
# and the per-completion SSE watch stream, both of which are authenticated
# and correct across uvicorn workers.

@router.get("/api/completions/{completion_id}/plans", dependencies=[Depends(require_stored_company_content)])
@requires_permission('manage_settings')
async def get_completion_plans(completion_id: str, current_user: User = Depends(current_user), organization: Organization = Depends(get_current_organization), db: AsyncSession = Depends(get_async_db)):
    return await completion_service.get_completion_plans(db, current_user, organization, completion_id)


@router.get("/api/reports/{report_id}/completions", dependencies=[Depends(require_stored_company_content)])
@requires_permission('view_reports', model=Report, owner_only=True)
async def get_completions_v2(
    report_id: str,
    limit: int = Query(10, ge=1, le=1000),
    before: str | None = None,
    until: str | None = None,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """New UI-focused completions response with ordered blocks and artifacts.

    - limit: last N completions (user+system), default 10
    - before: ISO datetime cursor to fetch items strictly before it
    - until: a completion id; the page is widened down to and including it
      (jump to an old message in one request). Unknown/hidden ids are ignored.
    """
    return await completion_service.get_completions_v2(db, report_id, organization, current_user, limit=limit, before=before, until=until)


@router.get("/api/reports/{report_id}/completions/search", dependencies=[Depends(require_stored_company_content)], response_model=list[CompletionSearchHit])
@requires_permission('view_reports', model=Report, owner_only=True)
async def search_report_completions(
    report_id: str,
    q: str = "",
    limit: int = Query(20, ge=1, le=50),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """Search this report's messages, including pages the client hasn't loaded.

    Same visibility as the transcript (hidden machine prompts and sub-agent
    children excluded) and the same PII redaction. Newest first. Each hit's
    ``cursor`` is the message's position in the ``next_before`` format; pass
    ``until=<completion_id>`` to GET /completions to load down to it.
    """
    return await completion_service.search_report_completions(db, report_id, organization, q, limit=limit)


@router.get(
    "/api/reports/{report_id}/completions/{completion_id}",
    dependencies=[Depends(require_stored_company_content)],
    response_model=CompletionV2Schema,
)
@requires_permission('view_reports', model=Report, owner_only=True)
async def get_completion_v2(
    report_id: str,
    completion_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    """One completion, in the same shape as an item of GET /completions.

    Poll this after ``POST /completions?background=true`` (use the returned
    system completion's id) until ``status`` is no longer ``in_progress``.
    404 ``completion.not_found`` when the id is not a visible completion of
    this report.
    """
    return await completion_service.get_completion_v2(
        db, report_id, completion_id, organization, current_user
    )


@router.post("/api/reports/{report_id}/completions/stop")
@requires_permission('create_reports', model=Report, owner_only=True, on_deleted_report=True)
async def stop_report_completions(
    report_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Stop the agent run in progress in this report.

    Same effect as `POST /api/completions/{id}/sigkill`, for callers that only
    know the report: a non-streaming `POST .../completions` returns the
    completion id only after the run has ended. Also stops the report's active
    sub-agent waves. Returns `{"stopped": [...], "stopped_waves": [...]}`.
    An empty `stopped` means no turn was running yet or any more: a stop sent
    the instant a run is submitted can precede its row, so retry it then.
    """
    return await completion_service.stop_report_runs(db, report_id, current_user, organization)


@router.post("/api/completions/{completion_id}/sigkill")
@requires_permission('create_reports')
async def update_completion_sigkill(completion_id: str, current_user: User = Depends(current_user), organization: Organization = Depends(get_current_organization), db: AsyncSession = Depends(get_async_db)):
    completion = await completion_service.update_completion_sigkill(db, completion_id, current_user, organization)
    # Not the ORM row: its relationship graph recurses in the JSON encoder.
    return {"id": str(completion.id), "status": completion.status}


@router.delete("/api/completions/{completion_id}/queued")
@requires_permission('create_reports')
async def delete_queued_completion(
    completion_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Remove a prompt from the report's queue (only while still queued)."""
    return await completion_service.delete_queued_completion(db, completion_id, current_user, organization)


@router.post("/api/completions/{completion_id}/steer")
@requires_permission('create_reports')
async def steer_completion(
    completion_id: str,
    body: dict,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Inject a user message into the running completion (``completion_id`` is
    the in-progress system completion). Body: ``{content}`` to steer with new
    text, or ``{queued_completion_id}`` to promote a queued prompt into the
    live run. Falls back to enqueueing when the run already finished."""
    return await completion_service.steer_completion(db, completion_id, body, current_user, organization)


@router.post("/api/completions/{completion_id}/tool-results/{tool_call_id}")
@requires_permission('create_reports')
async def submit_tool_result(
    completion_id: str,
    tool_call_id: str,
    body: dict,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Accept an Office.js execution result from the Excel taskpane and resolve
    the waiting tool future. Used by the write_officejs_code tool."""
    return await completion_service.submit_tool_result(db, completion_id, tool_call_id, body, current_user, organization)


@router.post("/api/completions/{completion_id}/tool_executions/{tool_execution_id}/clarify_response")
@requires_permission('create_reports')
async def submit_clarify_response(
    completion_id: str,
    tool_execution_id: str,
    body: dict,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Persist the user's selections from the clarify tool form so the UI can
    rehydrate them on reload (and across devices)."""
    return await completion_service.submit_clarify_response(
        db, completion_id, tool_execution_id, body, current_user, organization
    )


@router.post("/api/completions/{completion_id}/mcp_tool_confirmations/{confirmation_id}")
@requires_permission('create_reports')
async def respond_to_mcp_tool_confirmation(
    completion_id: str,
    confirmation_id: str,
    body: dict,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Resolve a pending MCP tool approval ('ask' policy) for a running
    completion. Only the user who started the run may respond. With
    ``remember: true`` the decision is persisted as that user's per-tool
    policy preference so future runs skip the prompt.

    The decision is written to the ``tool_confirmations`` row, which the waiting
    run polls. That is what makes this work at all under multiple uvicorn
    workers: this request rarely lands on the worker streaming the completion,
    and that worker's in-memory future is invisible from here."""
    from app.services.tool_confirmation_response import respond

    return await respond(db, completion_id=completion_id, confirmation_id=confirmation_id, body=body,
                         user=current_user, organization=organization)


@router.post("/api/completions/{completion_id}/tool_executions/{tool_execution_id}/cancel_wait")
@requires_permission('create_reports')
async def cancel_wait(
    completion_id: str,
    tool_execution_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Cancel a pending wait: remove its one-shot resume job so the agent never
    wakes, and mark the tool execution cancelled. Idempotent."""
    return await completion_service.cancel_wait(
        db, completion_id, tool_execution_id, current_user, organization
    )