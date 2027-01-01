import logging

logger = logging.getLogger(__name__)
"""WhatsApp Cloud API webhook.

Mirrors slack_webhook.py's style:
- Router is always mounted; effective "enablement" is the existence of an
  ExternalPlatform row of type `whatsapp` whose `platform_config.phone_number_id`
  matches the inbound event's metadata.
- GET handles Meta's verification handshake.
- POST verifies X-Hub-Signature-256 (when an app_secret is configured), dedupes
  by message id, then dispatches to ExternalPlatformManager. Photos first wait
  a few seconds for the ones sent with them (whatsapp_inbound_buffer).
"""

from fastapi import APIRouter, Request, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import json
import hmac
import hashlib

from app.dependencies import get_async_db
from app.services.external_platform_manager import ExternalPlatformManager
from app.services.external_platform_service import ExternalPlatformService
from app.services import whatsapp_inbound_buffer
from app.services.platform_adapters.whatsapp_adapter import IGNORED, IMAGE, TEXT, message_kind
from app.models.external_platform import ExternalPlatform


router = APIRouter(tags=["whatsapp-webhook"])

platform_manager = ExternalPlatformManager()
platform_service = ExternalPlatformService()

# Simple in-memory dedupe (same pattern as Slack webhook)
processed_message_ids: set = set()


async def _list_whatsapp_platforms(db: AsyncSession):
    """List all WhatsApp ExternalPlatform rows (used by verify handshake)."""
    stmt = select(ExternalPlatform).where(ExternalPlatform.platform_type == "whatsapp")
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def _find_platform_by_phone_number_id(
    db: AsyncSession, phone_number_id: str
) -> ExternalPlatform | None:
    """Look up the WhatsApp ExternalPlatform row for a given phone_number_id."""
    if not phone_number_id:
        return None
    matches = [
        platform for platform in await _list_whatsapp_platforms(db)
        if (platform.platform_config or {}).get("phone_number_id") == phone_number_id
    ]
    if not matches:
        return None
    # The number is the routing key, so it should name one platform. If older
    # data has it connected more than once, choose predictably: active first,
    # then the oldest connection.
    matches.sort(key=lambda p: (
        0 if p.is_active else 1,
        p.created_at.isoformat() if getattr(p, "created_at", None) is not None else "",
        str(p.id),
    ))
    if len(matches) > 1:
        logging.getLogger(__name__).warning(
            "WHATSAPP: %d platforms share phone_number_id %s (organizations: %s); using platform %s",
            len(matches), phone_number_id,
            ", ".join(sorted({str(p.organization_id) for p in matches})), matches[0].id,
        )
    return matches[0]


@router.get("/api/settings/integrations/whatsapp/webhook")
async def whatsapp_webhook_verify(
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """Meta verification handshake.

    Meta calls GET with query params:
      hub.mode=subscribe
      hub.verify_token=<what-you-configured>
      hub.challenge=<random>
    We must echo back the challenge if the verify_token matches any configured
    WhatsApp platform's stored verify_token.
    """
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")

    if mode != "subscribe" or not token:
        raise HTTPException(status_code=400, detail="Invalid verification request")

    # Match against any configured WhatsApp platform
    for platform in await _list_whatsapp_platforms(db):
        try:
            creds = platform.decrypt_credentials() or {}
        except Exception:
            continue
        if creds.get("verify_token") == token:
            # Meta expects the bare challenge as plain text
            from fastapi.responses import PlainTextResponse
            return PlainTextResponse(challenge or "")

    raise HTTPException(status_code=403, detail="Verify token mismatch")


def _single_message_event(event_data: dict, message: dict) -> dict:
    """The payload cut down to one of its messages, and that sender's contact."""
    entry = event_data["entry"][0]
    change = entry["changes"][0]
    value = change["value"]
    contacts = value.get("contacts") or []
    own = [c for c in contacts if c.get("wa_id") == message.get("from")]
    value = {**value, "messages": [message], "contacts": own or (contacts if len(contacts) == 1 else [])}
    return {**event_data, "entry": [{**entry, "changes": [{**change, "value": value}]}]}


async def _handle_grouped(db: AsyncSession, organization_id: str, event: dict, platform_id: str):
    return await platform_manager.handle_incoming_message(
        db, "whatsapp", organization_id, event, platform_id=platform_id,
    )


async def _handle_message(db: AsyncSession, platform: ExternalPlatform, event: dict, message: dict):
    """Answer one message, or let it wait for the photos sent with it.
    Returns the manager's result, None when nothing was handled now."""
    # Dedupe by message id
    message_id = message.get("id")
    if message_id and message_id in processed_message_ids:
        logger.info(f"WhatsApp message {message_id} already processed, skipping")
        return None
    if message_id:
        if len(processed_message_ids) >= 1000:
            processed_message_ids.clear()
        processed_message_ids.add(message_id)

    kind = message_kind(message)
    if kind == IGNORED:
        logger.info(f"Ignoring WhatsApp message type: {message.get('type')}")
        return None
    if kind == TEXT and not (message.get("text") or {}).get("body", "").strip():
        return None

    platform_id, wa_id = str(platform.id), message.get("from")
    if message_id and wa_id:
        try:
            # Photos sent together arrive one webhook each: wait for the rest.
            # Text joins photos that are already waiting, else goes right away.
            if kind == IMAGE or (
                kind == TEXT and await whatsapp_inbound_buffer.has_waiting(db, platform_id, wa_id)
            ):
                await whatsapp_inbound_buffer.add(
                    db, organization_id=platform.organization_id, platform_id=platform_id,
                    wa_id=wa_id, message_id=message_id, event=event, handler=_handle_grouped,
                )
                return None
        except Exception:
            # Not stored: let Meta's retry through.
            processed_message_ids.discard(message_id)
            raise

    return await platform_manager.handle_incoming_message(
        db, "whatsapp", platform.organization_id, event, platform_id=platform_id,
    )


@router.post("/api/settings/integrations/whatsapp/webhook")
async def whatsapp_webhook(
    request: Request,
    db: AsyncSession = Depends(get_async_db),
):
    """Handle WhatsApp inbound events."""
    try:
        body = await request.body()
        try:
            event_data = json.loads(body.decode("utf-8"))
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid JSON body")

        if event_data.get("object") != "whatsapp_business_account":
            # Not a WhatsApp payload — acknowledge and ignore
            return {"ok": True}

        # Extract phone_number_id from the payload to find the right platform
        entry = (event_data.get("entry") or [{}])[0]
        change = (entry.get("changes") or [{}])[0]
        value = change.get("value") or {}
        metadata = value.get("metadata") or {}
        phone_number_id = metadata.get("phone_number_id")

        platform = await _find_platform_by_phone_number_id(db, phone_number_id)
        if not platform:
            logger.info(f"No WhatsApp platform found for phone_number_id: {phone_number_id}")
            return {"ok": True}

        # Signature verification
        signature = request.headers.get("x-hub-signature-256", "")
        try:
            creds = platform.decrypt_credentials() or {}
        except Exception:
            creds = {}
        app_secret = creds.get("app_secret")
        if app_secret:
            expected = "sha256=" + hmac.new(
                app_secret.encode("utf-8"), body, hashlib.sha256
            ).hexdigest()
            if not signature or not hmac.compare_digest(expected.encode(), signature.encode("utf-8", "replace")):
                raise HTTPException(status_code=401, detail="Invalid signature")

        # Status-only payloads (delivered/read/sent) have no `messages`
        messages = value.get("messages") or []
        if not messages:
            return {"ok": True}

        # Meta may put several messages in one payload.
        response = {"ok": True}
        for message in messages:
            result = await _handle_message(db, platform, _single_message_event(event_data, message), message)
            if result is not None:
                response["result"] = result
        return response

    except HTTPException:
        raise
    except Exception:
        # Unauthenticated caller: log the detail, return nothing about it.
        logging.getLogger(__name__).exception("Error in WhatsApp webhook")
        raise HTTPException(status_code=500, detail="Webhook processing failed")
