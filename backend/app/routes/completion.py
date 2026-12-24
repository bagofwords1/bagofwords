from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel
from typing import Optional
from app.services.completion_service import CompletionService
from app.schemas.completion_v2_schema import CompletionCreate, CompletionV2Schema, CompletionContextEstimateSchema, CompactContextRequest, CompletionSearchHit
from app.models.user import User
from app.core.auth import current_user
from sqlalchemy.ext.asyncio import AsyncSession
from app.dependencies import get_async_db
import asyncio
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
    return await completion_service.create_completion(
        db,
        report_id,
        completion,
        current_user,
        organization,
        background=background,
        return_on_answer=True,
    )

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
    limit: int = 10,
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
@requires_permission('create_reports', model=Report, owner_only=True)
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
    from app.ai.tools.confirmation import get_confirmation_meta, resolve_confirmation
    from app.models.tool_confirmation import ToolConfirmation
    from app.services.tool_confirmation_service import (
        KIND_MCP_TOOL_POLICY, ToolConfirmationService,
    )
    from app.services.tool_policy_service import (
        ToolPolicyService, TOOL_POLICY_ALLOW, TOOL_POLICY_DENY,
    )

    approved = bool(body.get("approved"))
    remember = bool(body.get("remember"))
    # Optional structured answer for builtin-tool cards (e.g. which suggested
    # agents stayed ticked). Bounded: it is user input that a tool reads back.
    extra_response = body.get("response")
    if extra_response is not None:
        import json as _json
        if not isinstance(extra_response, dict) or len(_json.dumps(extra_response, default=str)) > 20000:
            raise HTTPException(status_code=400, detail="Invalid confirmation response")

    # Kinds answerable via this endpoint: MCP tool policy asks and builtin-tool
    # confirmations (e.g. set_report_agents expanding a manual agent selection).
    # Everything below the kind check is kind-agnostic; the `remember` branch
    # already no-ops when there is no connection_tool_id.
    from app.ai.tools.confirmation import KIND_BUILTIN_TOOL
    _ANSWERABLE_KINDS = {KIND_MCP_TOOL_POLICY, KIND_BUILTIN_TOOL}

    # The completion in the path must be one of the request's organization
    # (through its report). A principal bound to several organizations answers
    # a run only from the organization that run belongs to; anything else is
    # answered like an unknown confirmation.
    from sqlalchemy import select
    from app.models.completion import Completion as _Completion
    completion_org_id = (await db.execute(
        select(Report.organization_id)
        .join(_Completion, _Completion.report_id == Report.id)
        .where(_Completion.id == str(completion_id))
    )).scalar_one_or_none()
    if completion_org_id is not None and str(completion_org_id) != str(organization.id):
        raise HTTPException(status_code=404, detail="Confirmation not found or expired")

    confirmations = ToolConfirmationService()
    row = await confirmations.get(db, confirmation_id)
    if row is not None:
        if row.organization_id and str(row.organization_id) != str(organization.id):
            raise HTTPException(status_code=404, detail="Confirmation not found or expired")
        if row.kind not in _ANSWERABLE_KINDS:
            raise HTTPException(status_code=404, detail="Confirmation not found or expired")
        if not confirmations.may_respond(
            row, completion_id=completion_id, user_id=str(current_user.id)
        ):
            if row.user_id and str(current_user.id) != str(row.user_id):
                raise HTTPException(
                    status_code=403, detail="Only the user who started this run can respond"
                )
            raise HTTPException(
                status_code=404, detail="Confirmation not found for this completion"
            )
        if row.status == ToolConfirmation.STATUS_EXPIRED:
            raise HTTPException(status_code=410, detail="Confirmation expired")
        meta = {"connection_tool_id": row.connection_tool_id}
        if not row.is_pending:
            # Already answered (double click, or a retry after a dropped
            # response): report the decision on record instead of failing.
            return {
                "status": "ok",
                "approved": row.approved,
                "remembered": bool(row.remember),
                "already_resolved": True,
            }
    else:
        # No row: a confirmation that predates this table (in-flight across a
        # deploy) can still be answered on its own worker.
        meta = get_confirmation_meta(confirmation_id)
        if meta is None or meta.get("kind") not in _ANSWERABLE_KINDS:
            raise HTTPException(status_code=404, detail="Confirmation not found or expired")
        if completion_id not in (meta.get("completion_ids") or []):
            raise HTTPException(status_code=404, detail="Confirmation not found for this completion")
        if meta.get("user_id") and str(current_user.id) != str(meta["user_id"]):
            raise HTTPException(status_code=403, detail="Only the user who started this run can respond")

    # How far the answer reaches: once | report | always. The shell card's
    # older values map on (session = this report, user = always); a client
    # that only sends `remember` means always.
    raw_scope = body.get("permission_scope")
    if raw_scope is not None and not isinstance(raw_scope, str):
        raise AppError.bad_request(ErrorCode.SHELL_CONFIRMATION_INVALID_SCOPE, "Invalid permission scope")
    scope = {"session": "report", "user": "always"}.get(raw_scope, raw_scope) if raw_scope else (
        "always" if remember else "once")
    if scope not in ("once", "report", "always"):
        raise AppError.bad_request(ErrorCode.SHELL_CONFIRMATION_INVALID_SCOPE, "Invalid permission scope")
    if scope == "report" and (row is None or not row.report_id):
        raise AppError.bad_request(ErrorCode.SHELL_CONFIRMATION_REPORT_REQUIRED, "'For this report' needs a report")
    remember = scope == "always"

    shell_target = (row.arguments or {}).get("_execution_target", {}) if row is not None else {}
    shell_scope = {"once": "once", "report": "session", "always": "user"}[scope]
    shell_rule = None
    if shell_target.get("shell_permissions"):
        from app.schemas.data_sources.remote_server import ShellRule
        # The scope and its report were checked above for every row.
        if shell_target.get("mandatory_approval"):
            shell_scope = "once"
        remember = shell_scope != "once"
        if remember:
            try:
                shell_rule = ShellRule.model_validate({
                    "pattern": body.get("command_pattern") or row.arguments.get("command"),
                    "match": body.get("command_match", "exact"),
                    "working_directory": row.arguments.get("working_directory"),
                    "action": "allow" if approved else "deny",
                }).model_dump()
                from app.services.remote_shell_policy import rule_matches
                if not rule_matches(shell_rule, row.arguments.get("command", ""), row.arguments.get("working_directory")):
                    raise ValueError("Rule must match this command")
            except ValueError:
                raise AppError.bad_request(
                    ErrorCode.SHELL_CONFIRMATION_RULE_MISMATCH,
                    "Invalid command rule or pattern does not match this command",
                )

    shell_handled = bool(shell_target.get("shell_permissions"))
    if shell_handled:
        from app.services.remote_shell_policy import resolve_shell_confirmation
        row = await resolve_shell_confirmation(db, row, approved=approved, remember=remember,
            user_id=current_user.id, rule=shell_rule,
            report_id=row.report_id if shell_scope == "session" else None)
        if row.is_pending or row.status == ToolConfirmation.STATUS_EXPIRED:
            raise HTTPException(status_code=410, detail="Confirmation expired")
        approved, remember = row.approved, bool(row.remember)

    if remember and meta.get("connection_tool_id") and not shell_handled:
        # Never store a preference the tool's effect forbids (e.g. "always
        # allow" a destructive action): the decision still applies once.
        from app.models.connection_tool import ConnectionTool as _CT
        from app.services.tool_policy_service import policy_not_allowed_for
        _tool = await db.get(_CT, str(meta["connection_tool_id"]))
        if _tool is not None and policy_not_allowed_for(_tool, TOOL_POLICY_ALLOW if approved else TOOL_POLICY_DENY):
            remember = False
    if remember and meta.get("connection_tool_id") and not shell_handled:
        # Brief retry: on SQLite a concurrent agent write can hold the single
        # writer lock for a moment ("database is locked").
        last_err = None
        for attempt in range(3):
            try:
                await ToolPolicyService().set_user_preference(
                    db, str(current_user.id), str(meta["connection_tool_id"]),
                    TOOL_POLICY_ALLOW if approved else TOOL_POLICY_DENY,
                )
                await db.commit()
                last_err = None
                break
            except Exception as e:
                last_err = e
                await db.rollback()
                await asyncio.sleep(0.4 * (attempt + 1))
        if last_err is not None:
            raise HTTPException(status_code=500, detail="Failed to save preference")

    # Durable decision first — the run polls this row, wherever it is running.
    if row is not None and not shell_handled:
        row = await confirmations.resolve(
            db,
            confirmation_id=confirmation_id,
            approved=approved,
            remember=remember,
            user_id=str(current_user.id),
            response=extra_response,
            # "For this report" is only reused for MCP tool-policy asks (see
            # ToolConfirmationService.report_decision); elsewhere it is once.
            scope=scope if row.kind == KIND_MCP_TOOL_POLICY or scope != "report" else "once",
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Confirmation not found or expired")
        approved, remember = row.approved, bool(row.remember)

    # Same-worker fast path: wakes the run now instead of on its next poll.
    # A False here just means the run is on another worker, which is the norm.
    resolved_locally = resolve_confirmation(
        confirmation_id,
        {
            "approved": approved,
            "remember": remember,
            "scope": (row.scope if row is not None and getattr(row, "scope", None) else scope),
            "resolved_by_user_id": str(current_user.id),
            "resolved_by_name": getattr(current_user, "name", None) or None,
            "response": extra_response,
        },
    )
    if row is None and not resolved_locally:
        raise HTTPException(status_code=404, detail="Confirmation not found or expired")
    return {"status": "ok", "approved": approved, "remembered": remember}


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