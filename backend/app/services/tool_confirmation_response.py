"""Answering a tool's approval request (a ``tool_confirmations`` row).

One implementation for every surface that shows the card: the report page
(routes/completion.py) and an app's own chat (routes/artifact_conversations.py,
which first checks that the request is the viewer's, in their conversation,
and of a kind an app may answer: services/artifact_approvals.py).
"""
from __future__ import annotations

import asyncio

from fastapi import HTTPException

from app.errors import AppError, ErrorCode
from app.models.report import Report


async def respond(db, *, completion_id: str, confirmation_id: str, body: dict, user, organization) -> dict:
    """Record ``user``'s Allow / Deny on a pending confirmation of a run of
    ``organization``. Only the user who started the run may respond. With
    ``remember`` (or ``permission_scope: always``) the decision is kept as
    that user's per-tool preference; ``report`` keeps it for the conversation.

    The decision is written to the row, which the waiting run polls: this
    request rarely lands on the worker streaming the completion, and that
    worker's in-memory future is invisible from here."""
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
            row, completion_id=completion_id, user_id=str(user.id)
        ):
            if row.user_id and str(user.id) != str(row.user_id):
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
        if meta.get("user_id") and str(user.id) != str(meta["user_id"]):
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
        raise AppError.bad_request(ErrorCode.SHELL_CONFIRMATION_REPORT_REQUIRED, "'For this session' needs a session")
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
            user_id=user.id, rule=shell_rule,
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
                    db, str(user.id), str(meta["connection_tool_id"]),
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
            user_id=str(user.id),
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
            "resolved_by_user_id": str(user.id),
            "resolved_by_name": getattr(user, "name", None) or None,
            "response": extra_response,
        },
    )
    if row is None and not resolved_locally:
        raise HTTPException(status_code=404, detail="Confirmation not found or expired")
    return {"status": "ok", "approved": approved, "remembered": remember}
