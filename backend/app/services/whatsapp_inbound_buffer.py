"""Groups WhatsApp photos sent together into one message for the agent.

An album arrives as one webhook per photo, in any order and possibly on
different backend workers. Handled one by one, three photos would start three
runs and get three answers. So a photo waits ``GROUP_SECONDS`` for more, and
each new message from the same chat restarts the wait (up to
``MAX_WAIT_SECONDS`` in total). Text typed while photos are waiting joins them
— "what does this show?" is usually sent right after the picture. Text with no
photo waiting never comes through here and is answered at once.

The rows live in the database because the workers share nothing else. Every
buffered message schedules its own flush; the flush of the newest one takes
the whole group, and the claim is a single UPDATE so a group is taken once.
"""
from __future__ import annotations

import asyncio
import contextvars
import copy
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.fire_and_forget import spawn
from app.models.whatsapp_inbound_message import WhatsAppInboundMessage as Row
from app.settings.database import create_async_session_factory

logger = logging.getLogger(__name__)

# How long to wait for another photo after the last one.
GROUP_SECONDS = 3.0
# A chat that keeps sending is answered at the latest after this long.
MAX_WAIT_SECONDS = 15.0
# A group whose worker died before the flush is picked up by the chat's next
# message, unless it is older than this.
PICKUP_WINDOW = timedelta(hours=1)
# How long handled message ids are remembered, for redeliveries.
KEEP_ROWS = timedelta(days=1)

# (db, organization_id, event, platform_id) -> handles the merged message.
Handler = Callable[[AsyncSession, str, Dict[str, Any], str], Awaitable[Any]]


def _unclaimed(platform_id: str, wa_id: str):
    return (
        Row.platform_id == platform_id,
        Row.wa_id == wa_id,
        Row.batch_id.is_(None),
        Row.created_at >= datetime.utcnow() - PICKUP_WINDOW,
    )


def _message(event: Dict[str, Any]) -> Dict[str, Any]:
    return event["entry"][0]["changes"][0]["value"]["messages"][0]


def _sent_at(event: Dict[str, Any]) -> int:
    try:
        return int(_message(event).get("timestamp") or 0)
    except (TypeError, ValueError):
        return 0


def merge_events(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One webhook payload holding every event's message, oldest first.

    Webhooks can arrive out of order, so WhatsApp's own timestamp decides;
    messages sent in the same second keep their arrival order."""
    ordered = sorted(events, key=_sent_at)
    merged = copy.deepcopy(ordered[0])
    merged["entry"][0]["changes"][0]["value"]["messages"] = [_message(e) for e in ordered]
    return merged


async def has_waiting(db: AsyncSession, platform_id: str, wa_id: str) -> bool:
    """Whether the chat has messages waiting to be grouped."""
    found = await db.execute(select(Row.id).where(*_unclaimed(platform_id, wa_id)).limit(1))
    return found.first() is not None


async def add(
    db: AsyncSession, *, organization_id: str, platform_id: str, wa_id: str,
    message_id: str, event: Dict[str, Any], handler: Handler,
) -> bool:
    """Buffer one message and schedule its flush. False for a redelivery."""
    await db.execute(delete(Row).where(Row.created_at < datetime.utcnow() - KEEP_ROWS))
    row = Row(
        organization_id=organization_id, platform_id=platform_id, wa_id=wa_id,
        message_id=message_id, payload=event,
    )
    row.id = str(uuid.uuid4())
    row_id = row.id
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        return False
    # A context of its own: the work outlives the webhook request.
    spawn(_flush_later(platform_id, wa_id, row_id, handler), context=contextvars.Context())
    return True


async def _flush_later(platform_id: str, wa_id: str, row_id: str, handler: Handler) -> None:
    await asyncio.sleep(GROUP_SECONDS)
    try:
        await flush(platform_id, wa_id, row_id, handler)
    except Exception:
        logger.exception("WhatsApp: handling grouped messages failed")


async def flush(platform_id: str, wa_id: str, row_id: str, handler: Handler) -> bool:
    """Hand the chat's waiting messages over as one, if ``row_id`` is the
    newest of them (or they have waited long enough). Returns whether this
    call took the group."""
    async with create_async_session_factory()() as db:
        waiting = (await db.execute(
            select(Row.id, Row.created_at).where(*_unclaimed(platform_id, wa_id))
            .order_by(Row.created_at, Row.id)
        )).all()
        if not waiting:
            return False
        waited = (datetime.utcnow() - waiting[0].created_at).total_seconds()
        if waiting[-1].id != row_id and waited < MAX_WAIT_SECONDS:
            return False  # a newer message's flush takes them all

        batch_id = str(uuid.uuid4())
        await db.execute(
            update(Row).where(*_unclaimed(platform_id, wa_id)).values(batch_id=batch_id)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        rows = (await db.execute(
            select(Row).where(Row.batch_id == batch_id).order_by(Row.created_at, Row.id)
        )).scalars().all()
        if not rows:
            return False  # another worker took them
        organization_id = rows[0].organization_id
        event = merge_events([r.payload for r in rows])
        # Only the message id is still needed.
        await db.execute(
            update(Row).where(Row.batch_id == batch_id).values(payload=None)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        await handler(db, organization_id, event, platform_id)
        return True
