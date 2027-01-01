"""Machine-initiated turns — the webhook three-completion idiom, generalized.

A machine wake (eval run finished, wait elapsed, ...) should not impersonate
the user. This helper reproduces the pattern ``WebhookService`` established:

1. a **visible event entry** — ``role='external'``, rendered by the UI as a
   compact event strip (👀 while the follow-up runs, ✅/❌ when it ends);
2. a **hidden trigger** — the ``role='user'`` prompt the agent actually
   answers, stamped with ``trigger_source`` so ``get_completions_v2``
   filters it from the timeline;
3. the agent's normal ``role='system'`` reply.

Callers run in background tasks / scheduler jobs and pass their own session.
"""
from __future__ import annotations

import logging
from typing import Optional

from sqlalchemy import select

from app.models.completion import Completion

logger = logging.getLogger(__name__)


async def unattended_origin(session, completion_id: Optional[str]) -> Optional[str]:
    """The ``started_via`` mark for a turn started from ``completion_id``
    (the system or head row of the turn that waited, planned the check-in or
    delegated), or None when a person watched that turn.

    The origin's own mark carries over (``'api_key'`` stays), so a chain of
    machine turns inherits it; a scheduled, webhook or eval origin, or one
    with a trigger the permission rules do not count as watched, gives
    ``'unattended'``; a turn a person sent from another channel (Slack,
    Teams, email, an app surface) gives ``'channel'``, the same kind of run
    as that turn. An origin that is named but whose row is gone gives
    ``'unattended'`` (fail closed), and so does a system row whose head row
    is gone: only the head says how the turn was started. A turn with no
    origin at all (a dream check-in) gives None."""
    from app.core.request_origin import CHANNEL_STARTED, UNATTENDED_STARTED
    from app.services.tool_policy_service import ToolPolicyService

    if not completion_id:
        return None
    row = await session.get(Completion, str(completion_id))
    if row is None:
        logger.warning("machine turn: origin completion %s is gone; the turn runs unattended", completion_id)
        return UNATTENDED_STARTED
    head = row
    if row.role != "user" and row.parent_id:
        head = await session.get(Completion, str(row.parent_id))
        if head is None:
            logger.warning("machine turn: the head %s of origin completion %s is gone; the turn runs unattended",
                           row.parent_id, completion_id)
            return UNATTENDED_STARTED
    if head.started_via:
        return head.started_via
    if any(getattr(c, "scheduled_prompt_id", None) or getattr(c, "webhook_id", None) for c in (head, row)):
        return UNATTENDED_STARTED
    # The platform of a run, as the agent reads it: the head's column, else
    # the prompt's own (an app surface).
    prompt = head.prompt if isinstance(head.prompt, dict) else {}
    if head.external_platform or prompt.get("platform"):
        return CHANNEL_STARTED
    trigger = head.trigger_source
    if trigger and trigger not in ToolPolicyService.WATCHED_TRIGGERS | ToolPolicyService.GRANTED_TRIGGERS:
        return UNATTENDED_STARTED
    return None


async def run_machine_turn(
    session,
    *,
    report,
    user,
    organization,
    summary: str,
    trigger_source: str,
    message_type: str,
    instruction: str,
    details: Optional[str] = None,
    meta: Optional[dict] = None,
    mode: Optional[str] = None,
    on_event=None,
    parent_completion_id: Optional[str] = None,
    original_request: Optional[str] = None,
    platform=None,
    platform_context=None,
    model_id: Optional[str] = None,
    reasoning_effort: Optional[str] = None,
    mentions: Optional[list] = None,
    run_data_source_ids: Optional[list] = None,
    run_folder_ids: Optional[list] = None,
):
    """Post a visible machine event on ``report`` and run the agent on
    ``instruction`` as a hidden trigger. Blocks until the agent turn ends;
    the event entry's status mirrors the outcome. Returns the event entry.

    ``on_event(event)`` (optional) is called with the event entry as soon as
    it is committed — before the agent runs — so a caller can link to it even
    if the run raises."""
    from app.schemas.completion_v2_schema import CompletionCreate, PromptSchema
    from app.services.completion_service import CompletionService
    from app.services.report_lifecycle import assert_live
    assert_live(report)  # before the visible event is written

    from app.services.response_language_context import machine_response_context
    language_context = await machine_response_context(
        session, str(report.id), parent_completion_id=parent_completion_id,
        original_request=original_request,
    )

    # Resolve legacy origins before creating the visible reply so its first
    # persisted/broadcast state already has the right direction.
    service = CompletionService()
    from app.ai.response_language import resolve_response_locale, SUPPORTED_LOCALES
    if language_context.get("response_locale") not in SUPPORTED_LOCALES:
        from app.dependencies import _locale_from_org
        await session.refresh(organization, ["settings"])
        fallback = _locale_from_org(organization) or "en"
        async def infer(prompt):
            from app.ai.agents.reporter.reporter import Reporter
            model = await service.llm_service.get_default_model(session, organization, user, is_small=True)
            if model is None:
                return ""
            return await Reporter(model).infer_response_language(prompt)
        language_context["response_locale"] = await resolve_response_locale(
            infer, "", fallback=fallback, trigger_source=trigger_source,
            original_request=language_context.get("response_original_request"),
        )

    last = (
        await session.execute(
            select(Completion)
            .where(Completion.report_id == str(report.id))
            .order_by(Completion.turn_index.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    turn = (last.turn_index + 1) if last else 0

    event = Completion(
        # ``summary`` is the fallback text; ``meta`` carries structured fields
        # so the frontend can render a locale-aware label instead.
        prompt={
            "content": summary,
            "response_locale": language_context["response_locale"],
            "summary": summary,
            **({"details": details} if details else {}),
            **({"meta": meta} if meta else {}),
        },
        completion={"content": ""},
        model=trigger_source,
        report_id=str(report.id),
        turn_index=turn,
        message_type=message_type,
        role="external",
        status="in_progress",
        user_id=str(user.id),
        # Drives the event-strip icon in the UI (same field webhooks use for
        # their source icon); no external system is actually involved.
        external_platform=trigger_source,
        trigger_source=trigger_source,
    )
    session.add(event)
    await session.commit()
    await session.refresh(event)
    if on_event is not None:
        try:
            on_event(event)
        except Exception:
            pass

    try:
        # The turn this one continues (parent_completion_id) decides whether a
        # person is in the loop: a wake of a scheduled, webhook or API-key run
        # stays unattended. Read inside the try: if it fails, the event above
        # ends as an error instead of staying "in progress".
        started_via = await unattended_origin(session, parent_completion_id)
        await service.create_completion(
            db=session,
            report_id=str(report.id),
            completion_data=CompletionCreate(
                prompt=PromptSchema(content=instruction, mode=mode, platform=platform, platform_context=platform_context,
                                    model_id=model_id, reasoning_effort=reasoning_effort, mentions=mentions, **language_context)
            ),
            current_user=user,
            organization=organization,
            background=False,
            trigger_source=trigger_source,
            started_via=started_via,
            # Named only when given: this turn uses them instead of the report's.
            **({"run_data_source_ids": run_data_source_ids} if run_data_source_ids else {}),
            **({"run_folder_ids": run_folder_ids} if run_folder_ids else {}),
        )
        event.status = "success"
        await session.commit()
        return event
    except Exception as e:
        logger.error(f"machine turn ({trigger_source}) on report {report.id} failed: {e}")
        try:
            event.status = "error"
            event.completion = {"content": f"Follow-up failed: {e}"}
            await session.commit()
        except Exception:
            pass
        raise
