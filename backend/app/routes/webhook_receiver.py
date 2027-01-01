import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.dependencies import async_session_maker
from app.models.report import Report
from app.models.webhook import Webhook
from app.services.webhook_service import webhook_service
from app.services.rate_limit_service import RateLimitExceeded, check_webhook_rate_limit
from app.services.webhook_adapters.factory import WebhookAdapterFactory
from app.settings.logging_config import get_logger

router = APIRouter()
logger = get_logger(__name__)


@router.api_route("/webhooks/{token}", methods=["GET", "HEAD"])
async def probe_webhook(token: str):
    """Endpoint-validation probe (Intercom, Zapier and friends HEAD/GET the URL
    before accepting it).

    Always 200 and never touches the database: answering differently for a real
    token than for a bogus one would turn this into an existence oracle for
    unauthenticated callers. Deliveries themselves are POST-only and verified.
    """
    return JSONResponse(status_code=200, content={"status": "ready"})


@router.post("/webhooks/{token}")
async def receive_webhook(token: str, request: Request):
    """Inbound webhook endpoint (no session auth — per-webhook HMAC/token verified).

    Verifies fast and synchronously (so spoofed/duplicate/disabled requests get a
    proper status), then does classification + agent work in the background.
    """
    raw_body = await request.body()
    headers = {k.lower(): v for k, v in request.headers.items()}
    query = dict(request.query_params)

    async with async_session_maker() as db:
        wh = (await db.execute(
            select(Webhook).where(Webhook.token == token, Webhook.deleted_at.is_(None))
        )).scalar_one_or_none()
        if wh is not None and wh.report_id is not None:
            # Its conversation was deleted: it goes with it (conversations
            # deleted before that rule still have theirs).
            live = (await db.execute(select(Report.id).where(
                Report.id == wh.report_id, Report.status != "archived", Report.deleted_at.is_(None)))).first()
            if live is None:
                wh = None
        if not wh:
            return JSONResponse(status_code=404, content={"detail": "Webhook not found"})

        # Org-wide master switch
        if not await webhook_service._flag_enabled(db, str(wh.organization_id)):
            return JSONResponse(status_code=403, content={"detail": "Report webhooks are disabled for this organization"})

        # Verify signature / token (per auth_mode)
        if not webhook_service.verify(wh, raw_body, headers, query):
            logger.warning("Webhook %s: signature/token verification failed", wh.id)
            return JSONResponse(status_code=401, content={"detail": "Invalid signature"})

        # Parse JSON payload (after verification)
        try:
            payload = json.loads(raw_body.decode() or "{}")
        except Exception:
            return JSONResponse(status_code=400, content={"detail": "Invalid JSON body"})

        # Record the delivery on the trigger regardless of what happens next, so
        # the setup UI can show "your event arrived" and offer a real sample
        # payload. Safe: verification has already passed.
        await webhook_service.capture_delivery(db, wh, payload, headers)

        # Paused trigger: accept and record, but don't run. A 200 keeps the
        # provider's endpoint validation green while the trigger is deliberately
        # paused (a 4xx would make senders auto-disable the endpoint).
        if not wh.is_active:
            logger.info("Webhook %s: delivery captured, trigger paused — not running", wh.id)
            return JSONResponse(status_code=200, content={"status": "captured", "detail": "Trigger is not active"})

        # Still being set up: a standalone trigger with neither a task nor a
        # classifier has nothing to instruct the agent with, so record the
        # delivery (that's how the setup UI confirms the URL works) and stop
        # short of spawning an empty run.
        if wh.report_id is None and not (wh.task_template or "").strip() and not wh.classify_enabled:
            logger.info("Webhook %s: delivery captured, trigger has no task yet — not running", wh.id)
            return JSONResponse(status_code=200, content={"status": "captured", "detail": "Trigger has no task yet"})

        # Protocol handshake (e.g. GitHub ping) → 200 no-op
        adapter = WebhookAdapterFactory.create(wh.source)
        if adapter.is_handshake(headers, payload):
            return JSONResponse(status_code=200, content={"status": "pong"})

        # Per-org rate limit (webhook_rate_limit_per_min / _per_hour), shared
        # by every worker and replica.
        wh_id, wh_org_id = str(wh.id), str(wh.organization_id)
        try:
            await check_webhook_rate_limit(db, wh_org_id)
        except RateLimitExceeded as limited:
            await db.rollback()
            logger.warning("Webhook %s: rate limited (org %s, %s per %s)",
                           wh_id, wh_org_id, limited.limit, limited.window)
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded", "window": limited.window,
                         "limit": limited.limit, "retry_after": limited.retry_after},
                headers={"Retry-After": str(limited.retry_after)},
            )

        webhook_id = wh_id

    # Heavy work (event entry, classify, agent) runs in the background.
    asyncio.create_task(webhook_service.process_delivery(webhook_id, payload, headers))
    return JSONResponse(status_code=200, content={"status": "accepted"})
