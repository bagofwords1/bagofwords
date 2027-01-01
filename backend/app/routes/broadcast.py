"""/api/broadcasts — define, sample, approve and follow broadcasts, and read
the messages they sent (docs/design/broadcasts-plan.md §10).

Access is decided in BroadcastService (owner / editors / viewers, plus the
create/send/manage_broadcasts permissions); routes only shape the I/O.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.path_safety import UnsafePathError, ensure_within
from app.dependencies import get_async_db, get_current_organization
from app.errors import AppError, ErrorCode
from app.models.broadcast import (
    DELIVERY_DRAFTED, DELIVERY_FAILED, DELIVERY_PENDING, DELIVERY_SENT,
    DELIVERY_HELD, DELIVERY_LEFT_OUT, DELIVERY_SKIPPED, DELIVERY_UNREACHABLE, RUN_OPEN_STATUSES, Broadcast, BroadcastDelivery, BroadcastRun,
)
from app.models.organization import Organization
from app.models.user import User
from app.schemas.query_params import PageOffset
from app.services.broadcast_service import FILES_DIR, STALE_DATA, _cfg, broadcast_service as svc

router = APIRouter(tags=["broadcasts"])


# ── payloads ──────────────────────────────────────────────────────────────

class DetailInput(BaseModel):
    step_id: str
    key_column: str
    mode: str = "file"
    limit: Optional[int] = None
    filename: Optional[str] = None


class MessageInput(BaseModel):
    subject: Optional[str] = ""
    template: Optional[str] = ""
    ai_prompt: Optional[str] = None


class BroadcastCreate(BaseModel):
    report_id: str
    title: str
    recipients_step_id: Optional[str] = None
    key_column: Optional[str] = None
    match_attribute: Optional[str] = None
    run_as_recipient: Optional[bool] = None
    audience_group_ids: Optional[List[str]] = None
    audience_user_ids: Optional[List[str]] = None
    shared_step_ids: Optional[List[str]] = None
    details: Optional[List[DetailInput]] = None
    message: MessageInput
    channels: Optional[List[str]] = None
    llm_model_id: Optional[str] = None
    auto_send: bool = False
    email_approvers: bool = True
    sample: bool = True


class BroadcastUpdate(BaseModel):
    title: Optional[str] = None
    recipients_step_id: Optional[str] = None
    key_column: Optional[str] = None
    match_attribute: Optional[str] = None
    run_as_recipient: Optional[bool] = None
    audience_group_ids: Optional[List[str]] = None
    audience_user_ids: Optional[List[str]] = None
    shared_step_ids: Optional[List[str]] = None
    details: Optional[List[DetailInput]] = None
    message: Optional[MessageInput] = None
    channels: Optional[List[str]] = None
    llm_model_id: Optional[str] = None
    auto_send: Optional[bool] = None
    email_approvers: Optional[bool] = None


class SampleInput(BaseModel):
    ai_prompt: Optional[str] = None
    template: Optional[str] = None
    subject: Optional[str] = None


class ApproveInput(BaseModel):
    send_at: Optional[datetime] = None
    refresh: bool = False


class ScheduleInput(BaseModel):
    cron: Optional[str] = None
    mode: str = "saved"


class ShareInput(BaseModel):
    user_id: Optional[str] = None
    group_id: Optional[str] = None
    role: str = "edit"


class TransferInput(BaseModel):
    user_id: str


class TestInput(BaseModel):
    delivery_id: Optional[str] = None


class DeliveryEdit(BaseModel):
    subject: Optional[str] = None
    body: Optional[str] = None


# ── serializers ───────────────────────────────────────────────────────────

def _iso(v):
    return v.isoformat() if v else None


def run_out(r: Optional[BroadcastRun]) -> Optional[Dict[str, Any]]:
    if r is None:
        return None
    approvals = [a for a in (r.approvals or []) if a.get("user_id")]
    return {
        "id": r.id, "broadcast_id": r.broadcast_id, "version": r.version, "trigger": r.trigger,
        "status": r.status, "total": r.total, "to_send": r.to_send, "written": r.written, "sent": r.sent,
        "failed": r.failed, "skipped": r.skipped, "unreachable": r.unreachable, "queued": r.queued or 0,
        "channel_counts": r.channel_counts or {},
        "warnings": r.warnings or [],
        "approvals": approvals, "approved_by_user_id": r.approved_by_user_id, "approved_at": _iso(r.approved_at),
        "send_at": _iso(r.send_at), "expires_at": _iso(r.expires_at), "data_at": _iso(r.data_at),
        "stale": bool(r.data_at and datetime.utcnow() - r.data_at > STALE_DATA),
        "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at), "created_at": _iso(r.created_at),
        "error": r.error, "is_open": r.status in RUN_OPEN_STATUSES,
    }


def delivery_out(d: BroadcastDelivery, *, full: bool = True) -> Dict[str, Any]:
    out = {
        "id": d.id, "run_id": d.run_id, "position": d.position, "recipient_key": d.recipient_key,
        "user_id": d.user_id, "email": d.email, "display_name": d.display_name, "match_rule": d.match_rule,
        "channel": d.channel, "status": d.status, "skip_reason": d.skip_reason, "is_sample": d.is_sample,
        "subject": d.subject, "short_body": d.short_body, "edited": d.edited, "checks": d.checks or [],
        "attachments": [{"filename": a.get("filename"), "rows": a.get("rows"), "size": a.get("size")}
                        for a in (d.attachments or [])],
        "channel_results": d.channel_results or {}, "sent_at": _iso(d.sent_at), "error": d.error,
        "queued_until": _iso(d.queued_until), "whatsapp_sent_at": _iso(d.whatsapp_sent_at),
    }
    if full:
        out.update({"body": d.body, "facts": d.facts or {}, "detail_rows": d.detail_rows or {}})
    return out


async def _user_brief(db, user_id) -> Optional[Dict[str, Any]]:
    if not user_id:
        return None
    u = await db.get(User, str(user_id))
    return {"id": u.id, "name": u.name, "email": u.email} if u else None


async def broadcast_out(db, b: Broadcast, user, *, detail: bool = False) -> Dict[str, Any]:
    from app.models.group import Group
    role = await svc.role_for(db, b, user)
    run = await svc.latest_run(db, b)
    out = {
        "id": b.id, "title": b.title, "status": b.status, "report_id": b.report_id,
        "owner": await _user_brief(db, b.user_id), "role": role,
        "can_approve": await svc.can_approve(db, b, user),
        "recipients_step_id": b.recipients_step_id, "key_column": b.key_column,
        "match_attribute": b.match_attribute, "run_as_recipient": b.run_as_recipient,
        "audience_group_ids": b.audience_group_ids or [], "audience_user_ids": b.audience_user_ids or [],
        "shared_step_ids": b.shared_step_ids or [], "details": b.details or [], "message": b.message or {},
        "channels": b.channels or [], "llm_model_id": b.llm_model_id, "auto_send": b.auto_send,
        "email_approvers": b.email_approvers is not False,
        "version": b.version, "approved_version": b.approved_version, "consecutive_expired": b.consecutive_expired,
        "schedule": await svc.schedule_of(db, b), "latest_run": run_out(run),
        "created_at": _iso(b.created_at), "updated_at": _iso(b.updated_at),
        "mode": "personal" if b.recipients_step_id else "same",
    }
    if detail:
        shares = []
        for s in b.shares or []:
            if s.deleted_at is not None:
                continue
            item = {"id": s.id, "role": s.role, "user": None, "group": None}
            if s.user_id:
                item["user"] = await _user_brief(db, s.user_id)
            if s.group_id:
                g = await db.get(Group, s.group_id)
                item["group"] = {"id": g.id, "name": g.name} if g else None
            shares.append(item)
        out["shares"] = shares
        out["model"] = await svc._model_label(db, b)
        groups = []
        for gid in b.audience_group_ids or []:
            g = await db.get(Group, gid)
            if g:
                groups.append({"id": g.id, "name": g.name})
        out["audience_groups"] = groups
        out["audience_users"] = [x for x in [await _user_brief(db, u) for u in b.audience_user_ids or []] if x]
        steps = {}
        from app.models.step import Step
        for sid in [b.recipients_step_id, *(b.shared_step_ids or []), *[d["step_id"] for d in b.details or []]]:
            if sid and sid not in steps:
                t = await db.scalar(select(Step.title).where(Step.id == sid))
                steps[sid] = t or "data"
        out["step_titles"] = steps
        rep = await svc.report_brief(db, b, user)
        if rep is not None:
            rep["owner"] = await _user_brief(db, rep.pop("owner_id"))
        out["report"] = rep
    return out


NOT_SENT_PREVIEW = 50


async def _run_payload(db, run: BroadcastRun) -> Dict[str, Any]:
    rows = (await db.execute(select(BroadcastDelivery).where(BroadcastDelivery.run_id == run.id)
                             .order_by(BroadcastDelivery.position))).scalars().all()
    samples = [delivery_out(d) for d in rows if d.is_sample]
    # Only the first few: the full list is paged by GET .../deliveries?filter=not_sent.
    skipped = [d for d in rows if d.status in DELIVERY_HELD]
    not_sent = [delivery_out(d, full=False) for d in skipped[:NOT_SENT_PREVIEW]]
    b = await db.get(Broadcast, run.broadcast_id)
    facts = await svc.review_facts(db, b, run, rows) if b is not None else {}
    return {"run": run_out(run), "samples": samples, "not_sent": not_sent,
            "not_sent_total": len(skipped), "review": facts}


# ── routes ────────────────────────────────────────────────────────────────

@router.get("/broadcasts/permissions")
async def broadcast_permissions(
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    from app.services.organization_settings_service import OrganizationSettingsService
    settings = await OrganizationSettingsService().get_settings(db, organization, current_user)
    perms = await svc._perms(db, current_user, organization.id)
    return {
        "enabled": bool(_cfg(settings, "enable_broadcasts", True)),
        "can_create": perms.has_org_permission("create_broadcasts"),
        "can_send": perms.has_org_permission("send_broadcasts"),
        "can_manage": perms.has_org_permission("manage_broadcasts"),
        "channels": {"email": bool(_cfg(settings, "broadcast_allow_email", True)),
                     "slack": bool(_cfg(settings, "broadcast_allow_slack", True)),
                     "whatsapp": bool(_cfg(settings, "broadcast_allow_whatsapp", True))},
        # Email allowed but nothing to send it with (no SMTP / mailbox): the
        # panel warns instead of letting Email look like it works.
        "email_configured": await svc.email_available(db, organization.id),
        # The panel offers "send without approval" only where the org allows it.
        "auto_send_allowed": bool(_cfg(settings, "broadcast_allow_auto_send", False)),
    }


@router.get("/broadcasts")
async def list_broadcasts(
    report_id: Optional[str] = None,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    items = await svc.list_for_user(db, organization, current_user, report_id=report_id)
    return {"items": [await broadcast_out(db, b, current_user) for b in items]}


@router.post("/broadcasts")
async def create_broadcast(
    body: BroadcastCreate,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    data = body.model_dump(exclude={"sample"})
    data["message"] = body.message.model_dump()
    if body.details is not None:
        data["details"] = [d.model_dump() for d in body.details]
    b = await svc.create(db, organization, current_user, data)
    payload = {"broadcast": await broadcast_out(db, b, current_user, detail=True)}
    if body.sample:
        run = await svc.start_run(db, b, current_user, trigger="manual")
        payload.update(await _run_payload(db, run))
        payload["broadcast"] = await broadcast_out(db, b, current_user, detail=True)
    return payload


@router.get("/broadcasts/runs/{run_id}")
async def get_run(
    run_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    run = await svc.get_run(db, run_id, organization.id)
    b = await svc.get(db, run.broadcast_id, organization.id)
    await svc.require_role(db, b, current_user, "view")
    return await _run_payload(db, run)


_DELIVERY_FILTERS = {
    "all": None, "ready": [DELIVERY_DRAFTED], "failed": [DELIVERY_FAILED],
    "pending": [DELIVERY_PENDING], "sent": [DELIVERY_SENT], "not_sent": list(DELIVERY_HELD), "left_out": [DELIVERY_LEFT_OUT],
}


def delivery_row(d: BroadcastDelivery) -> Dict[str, Any]:
    """One line of the recipient list: who, how it stands, the first line."""
    from app.services.broadcast_engine import preview_line
    out = delivery_out(d, full=False)
    out["preview"] = (d.short_body or preview_line(d.body or "", 140) or "")[:160] if d.status not in (
        DELIVERY_PENDING, DELIVERY_SKIPPED, DELIVERY_UNREACHABLE) else ""
    return out


@router.get("/broadcasts/runs/{run_id}/deliveries")
async def run_deliveries(
    run_id: str, status: Optional[str] = None, filter: Optional[str] = None, q: Optional[str] = None,
    offset: PageOffset = 0, limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The run's recipients a page at a time, for the review list. ``filter``
    is one of all, ready, failed, pending, sent, not_sent, left_out, edited,
    queued (waiting for the person's WhatsApp window);
    ``q`` searches name, email and key."""
    from sqlalchemy import func, or_
    run = await svc.get_run(db, run_id, organization.id)
    b = await svc.get(db, run.broadcast_id, organization.id)
    await svc.require_role(db, b, current_user, "view")
    query = select(BroadcastDelivery).where(BroadcastDelivery.run_id == run.id)
    if status:
        query = query.where(BroadcastDelivery.status.in_(status.split(",")))
    if filter == "edited":
        query = query.where(BroadcastDelivery.edited.is_(True))
    elif filter == "queued":
        query = query.where(BroadcastDelivery.queued_until.isnot(None))
    elif filter == "all":
        query = query.where(BroadcastDelivery.status.notin_(DELIVERY_HELD))
    elif filter in _DELIVERY_FILTERS:
        query = query.where(BroadcastDelivery.status.in_(_DELIVERY_FILTERS[filter]))
    elif filter:
        raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, f"Unknown filter: {filter}")
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        query = query.where(or_(func.lower(BroadcastDelivery.display_name).like(like),
                                func.lower(BroadcastDelivery.email).like(like),
                                func.lower(BroadcastDelivery.recipient_key).like(like)))
    total = await db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = (await db.execute(query.order_by(BroadcastDelivery.position).offset(offset).limit(limit))).scalars().all()
    return {
        "items": [delivery_row(d) for d in rows], "total": int(total), "offset": offset,
        "counts": await svc.delivery_counts(db, run),
        "writing": svc.prewriting(run.id),
        "estimate": await svc.write_estimate(db, b, run),
    }


@router.post("/broadcasts/runs/{run_id}/write_all")
async def write_all_previews(
    run_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    run = await svc.get_run(db, run_id, organization.id)
    started = await svc.start_prewrite(db, run, current_user)
    return {"started": started, "writing": True}


@router.post("/broadcasts/deliveries/{delivery_id}/write")
async def write_delivery_preview(
    delivery_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Write one message for preview if it isn't written yet."""
    d = await svc.get_delivery(db, delivery_id, organization.id)
    d = await svc.write_preview(db, d, current_user)
    return delivery_out(d)


@router.post("/broadcasts/deliveries/{delivery_id}/leave_out")
async def leave_out_delivery(
    delivery_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Take one person out of a run that is waiting for review."""
    d = await svc.get_delivery(db, delivery_id, organization.id)
    return delivery_out(await svc.leave_out(db, d, current_user, out=True))


@router.post("/broadcasts/deliveries/{delivery_id}/put_back")
async def put_back_delivery(
    delivery_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Undo leave_out."""
    d = await svc.get_delivery(db, delivery_id, organization.id)
    return delivery_out(await svc.leave_out(db, d, current_user, out=False))


@router.get("/broadcasts/deliveries/{delivery_id}/preview")
async def get_delivery_preview(
    delivery_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """One recipient's full message, for the reviewer (view access)."""
    d = await svc.get_delivery(db, delivery_id, organization.id)
    b = await svc.get(db, d.broadcast_id, organization.id)
    await svc.require_role(db, b, current_user, "view")
    return delivery_out(d)


@router.post("/broadcasts/runs/{run_id}/approve")
async def approve_run(
    run_id: str, body: ApproveInput,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    run = await svc.get_run(db, run_id, organization.id)
    send_at = body.send_at
    if send_at is not None and send_at.tzinfo is not None:
        send_at = datetime.utcfromtimestamp(send_at.timestamp())
    run = await svc.approve(db, run, current_user, send_at=send_at,
                            refresh=body.refresh)
    return {"run": run_out(run)}


@router.post("/broadcasts/runs/{run_id}/cancel")
async def cancel_run(
    run_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    run = await svc.get_run(db, run_id, organization.id)
    await svc.cancel_run(db, run, current_user)
    return {"run": run_out(run)}


@router.get("/broadcasts/deliveries/{delivery_id}")
async def get_delivery(
    delivery_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The message as its recipient reads it (also opened by editors)."""
    d = await svc.delivery_for_recipient(db, delivery_id, current_user, organization.id)
    b = await db.get(Broadcast, d.broadcast_id)
    out = delivery_out(d)
    out.update({
        "broadcast": {"id": b.id, "title": b.title, "report_id": b.report_id},
        "sender": await _user_brief(db, b.user_id),
        "is_recipient": d.user_id == str(current_user.id),
        "previous_report_ids": await svc.reports_for_delivery(db, d.id, current_user.id),
        "data_source_ids": await _report_ds_ids(db, b.report_id, current_user, organization),
    })
    return out


async def _report_ds_ids(db, report_id, user, organization) -> List[str]:
    """The source report's agents this reader may use, to preselect them."""
    from app.core.permission_resolver import get_accessible_data_source_ids
    from app.models.data_source import DataSource
    from app.models.report_data_source_association import report_data_source_association as rda
    rows = (await db.execute(select(DataSource.id, DataSource.is_public).join(
        rda, rda.c.data_source_id == DataSource.id).where(rda.c.report_id == str(report_id)))).all()
    is_admin, ids = await get_accessible_data_source_ids(db, str(user.id), str(organization.id))
    ids = {str(x) for x in ids}
    return [str(i) for i, pub in rows if is_admin or pub or str(i) in ids]


@router.get("/broadcasts/deliveries/{delivery_id}/attachments/{index}")
async def get_attachment(
    delivery_id: str, index: int,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    d = await svc.delivery_for_recipient(db, delivery_id, current_user, organization.id)
    atts = d.attachments or []
    if index < 0 or index >= len(atts):
        raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Attachment not found.")
    a = atts[index]
    # Defence in depth: the stored path is written under FILES_DIR/<delivery_id>/
    # by _write_xlsx, but this record is semi-trusted (DB-sourced), so confine
    # it to the broadcasts upload root before any filesystem access — a path
    # that escaped the root would otherwise let this route read arbitrary files.
    try:
        safe_path = ensure_within(a.get("path") or "", [FILES_DIR])
    except UnsafePathError:
        raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Attachment not found.")
    if not safe_path.is_file():
        raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Attachment not found.")
    return FileResponse(str(safe_path), filename=a["filename"],
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@router.patch("/broadcasts/deliveries/{delivery_id}")
async def edit_delivery(
    delivery_id: str, body: DeliveryEdit,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    d = await svc.get_delivery(db, delivery_id, organization.id)
    d = await svc.edit_delivery(db, d, current_user, subject=body.subject, body=body.body)
    return delivery_out(d)


@router.post("/broadcasts/deliveries/{delivery_id}/regenerate")
async def regenerate_delivery(
    delivery_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    d = await svc.get_delivery(db, delivery_id, organization.id)
    d = await svc.regenerate_delivery(db, d, current_user)
    return delivery_out(d)


@router.get("/broadcasts/unsubscribe/{delivery_id}", response_class=HTMLResponse)
async def unsubscribe(delivery_id: str, t: str = "", db: AsyncSession = Depends(get_async_db)):
    ok = await svc.unsubscribe(db, delivery_id, t)
    msg = "You will no longer receive this message." if ok else "This unsubscribe link is not valid."
    return HTMLResponse(f"<!doctype html><meta charset=utf-8><title>Unsubscribe</title>"
                        f"<p style='font-family:sans-serif;margin:3em'>{msg}</p>", status_code=200 if ok else 400)


@router.get("/broadcasts/{broadcast_id}")
async def get_broadcast(
    broadcast_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    await svc.require_role(db, b, current_user, "view")
    out = {"broadcast": await broadcast_out(db, b, current_user, detail=True)}
    run = await svc.latest_run(db, b)
    if run is not None:
        out.update(await _run_payload(db, run))
    return out


@router.patch("/broadcasts/{broadcast_id}")
async def update_broadcast(
    broadcast_id: str, body: BroadcastUpdate,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    data = body.model_dump(exclude_unset=True)
    if body.message is not None:
        data["message"] = body.message.model_dump()
    if body.details is not None:
        data["details"] = [d.model_dump() for d in body.details]
    b = await svc.update(db, organization, b, current_user, data)
    return {"broadcast": await broadcast_out(db, b, current_user, detail=True)}


@router.delete("/broadcasts/{broadcast_id}")
async def delete_broadcast(
    broadcast_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    await svc.delete(db, b, current_user)
    return {"ok": True}


@router.post("/broadcasts/{broadcast_id}/sample")
async def sample_broadcast(
    broadcast_id: str, body: SampleInput,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    run = await svc.remake_samples(db, b, current_user, ai_prompt=body.ai_prompt, template=body.template,
                                   subject=body.subject)
    b = await svc.get(db, broadcast_id, organization.id)
    return {"broadcast": await broadcast_out(db, b, current_user, detail=True), **await _run_payload(db, run)}


@router.post("/broadcasts/{broadcast_id}/test")
async def test_broadcast(
    broadcast_id: str, body: TestInput,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    return await svc.send_test(db, b, current_user, delivery_id=body.delivery_id)


@router.post("/broadcasts/{broadcast_id}/pause")
async def pause_broadcast(
    broadcast_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.set_paused(db, await svc.get(db, broadcast_id, organization.id), current_user, True)
    return {"broadcast": await broadcast_out(db, b, current_user)}


@router.post("/broadcasts/{broadcast_id}/resume")
async def resume_broadcast(
    broadcast_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.set_paused(db, await svc.get(db, broadcast_id, organization.id), current_user, False)
    return {"broadcast": await broadcast_out(db, b, current_user)}


@router.put("/broadcasts/{broadcast_id}/schedule")
async def schedule_broadcast(
    broadcast_id: str, body: ScheduleInput,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    b = await svc.set_schedule(db, b, current_user, cron=body.cron, mode=body.mode)
    return {"broadcast": await broadcast_out(db, b, current_user)}


@router.get("/broadcasts/{broadcast_id}/runs")
async def list_runs(
    broadcast_id: str, limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    await svc.require_role(db, b, current_user, "view")
    rows = (await db.execute(select(BroadcastRun).where(BroadcastRun.broadcast_id == b.id)
                             .order_by(BroadcastRun.created_at.desc()).limit(limit))).scalars().all()
    return {"items": [run_out(r) for r in rows]}


@router.post("/broadcasts/{broadcast_id}/shares")
async def share_broadcast(
    broadcast_id: str, body: ShareInput,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    await svc.share(db, b, current_user, user_id=body.user_id, group_id=body.group_id, role=body.role)
    b = await svc.get(db, broadcast_id, organization.id)
    return {"broadcast": await broadcast_out(db, b, current_user, detail=True)}


@router.delete("/broadcasts/{broadcast_id}/shares/{share_id}")
async def unshare_broadcast(
    broadcast_id: str, share_id: str,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    await svc.unshare(db, b, current_user, share_id)
    return {"ok": True}


@router.post("/broadcasts/{broadcast_id}/transfer")
async def transfer_broadcast(
    broadcast_id: str, body: TransferInput,
    current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    b = await svc.get(db, broadcast_id, organization.id)
    b = await svc.transfer(db, b, current_user, body.user_id)
    return {"broadcast": await broadcast_out(db, b, current_user, detail=True)}
