"""Broadcasts: one message sent to many people, each with their own data.

The agent does the analysis; a broadcast binds to the final ``create_data``
step (the *recipients table*, one row per person) or to an audience of groups
and users (same message for everyone), and delivers:

    gather inputs → map rows to people → write drafts (one LLM call per row,
    never batched) → code checks → approval → send (in-app / email / Slack)

See docs/design/broadcasts-plan.md. Pure rules (merge fields, checks,
sampling) live in ``broadcast_engine``; this module owns state, access,
runs and delivery.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import hmac
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import func, select, update
from sqlalchemy.orm import lazyload

from app.errors import AppError, ErrorCode
from app.models.broadcast import (
    CHANNEL_EMAIL, CHANNEL_IN_APP, CHANNEL_SLACK, CHANNEL_WHATSAPP, CHANNELS, EXTERNAL_CHANNELS,
    DELIVERY_DRAFTED, DELIVERY_FAILED, DELIVERY_PENDING, DELIVERY_QUEUED, DELIVERY_SENT,
    DELIVERY_HELD, DELIVERY_LEFT_OUT, DELIVERY_SKIPPED, DELIVERY_UNREACHABLE,
    RUN_APPROVED, RUN_CANCELLED, RUN_EXPIRED, RUN_FAILED, RUN_OPEN_STATUSES, RUN_PARTIALLY_SENT,
    RUN_SAMPLED, RUN_SENDING, RUN_SENT, RUN_WAITING_APPROVAL, RUN_WRITING,
    STATUS_ACTIVE, STATUS_DRAFT, STATUS_PAUSED,
    Broadcast, BroadcastDelivery, BroadcastDeliveryReport, BroadcastRun, BroadcastShare,
)
from app.services import broadcast_engine as eng

logger = logging.getLogger(__name__)

OVERDUE_PER_TICK = 500  # WhatsApp copies falling back per minute; the rest next tick
FALLBACK_RETRY = timedelta(minutes=10)  # a fallback that raised is tried again after this

PENDING_TTL = timedelta(hours=48)
STALE_DATA = timedelta(hours=6)
NO_RECIPIENTS = "No one to send to."


def no_recipients_code(b, run) -> Optional[str]:
    if run is None or run.to_send:
        return None
    if not run.total:
        return "no_rows" if b.recipients_step_id else "empty_audience"
    return "unreachable"


def no_recipients_reason(b, run) -> Optional[str]:
    """Why a run can't go out at all, or None. A broadcast without data still
    sends; what blocks is having nobody to send it to."""
    if run is None or run.to_send:
        return None
    if not run.total:
        return ("The data has no rows." if b.recipients_step_id
                else "The audience is empty.")
    return "No one in it can be reached."
MAX_CONSECUTIVE_EXPIRED = 3
FILES_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "uploads", "broadcasts"))

# Fields whose change alters what is sent: they bump the version and clear
# approval (plan §8a). Schedule-only edits do not.
VERSIONED_FIELDS = (
    "title", "recipients_step_id", "key_column", "match_attribute", "run_as_recipient",
    "audience_group_ids", "audience_user_ids", "shared_step_ids", "details", "message",
    "channels", "llm_model_id",
)
SETTING_FIELDS = ("auto_send", "email_approvers")
AUTO_SEND_NEEDS_SEND = "Sending without approval needs the send-broadcasts permission."

# Running tasks by run id, so tests (and shutdown) can await them.
_RUN_TASKS: Dict[str, asyncio.Task] = {}
# organization id -> (email can go out, monotonic time); see email_available.
_EMAIL_AVAILABLE: Dict[str, Tuple[bool, float]] = {}
_EMAIL_AVAILABLE_TTL_S = 30.0
# Background "write every preview" tasks, by run id.
_PREWRITE_TASKS: Dict[str, asyncio.Task] = {}
PREWRITE_CONCURRENCY = 3


def _cfg(settings, key, default=None):
    try:
        f = settings.get_config(key) if settings is not None else None
    except Exception:  # noqa: BLE001
        f = None
    if f is None:
        return default
    return getattr(f, "value", f)



def _next_fire(sp, tz: Optional[str]):
    """When a broadcast's schedule fires next, as the scheduler will fire it.

    The live job is the source of truth: it was registered in the org's
    timezone with standard-cron weekdays. Without one (scheduler not running
    in this process), build the same trigger the scheduler would — not
    CronTrigger.from_crontab, whose weekday numbering starts at Monday.
    """
    from apscheduler.triggers.cron import CronTrigger
    from app.services.scheduled_prompt_service import ScheduledPromptService, _parse_cron_expression
    job_next = ScheduledPromptService().next_run_at(str(sp.id))
    if job_next is not None:
        return job_next
    params = _parse_cron_expression(sp.cron_schedule)
    if not params:
        return None
    if tz:
        params = {**params, "timezone": tz}
    return CronTrigger(**params).get_next_fire_time(None, datetime.now().astimezone())

def _now() -> datetime:
    return datetime.utcnow()


@dataclass
class Person:
    """One recipient after mapping, before a delivery row exists."""
    key: str
    facts: Dict[str, Any]
    user: Any = None
    email: Optional[str] = None
    name: Optional[str] = None
    match_rule: Optional[str] = None
    status: str = DELIVERY_PENDING
    skip_reason: Optional[str] = None
    detail_rows: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)


@dataclass
class Inputs:
    report: Any
    author: Any
    columns: List[str]
    rows: List[Dict[str, Any]]
    key_column: Optional[str]
    shared: Dict[str, List[Dict[str, Any]]]
    details: List[Dict[str, Any]]          # [{step_id, title, key_column, mode, limit, rows}]
    data_at: datetime


class BroadcastService:
    # ── access ────────────────────────────────────────────────────────────

    async def _perms(self, db, user, org_id):
        from app.core.permission_resolver import resolve_permissions
        return await resolve_permissions(db, str(user.id), str(org_id))

    async def has_perm(self, db, user, org_id, perm: str) -> bool:
        return (await self._perms(db, user, org_id)).has_org_permission(perm)

    async def require_enabled(self, db, organization) -> Any:
        from app.services.organization_settings_service import OrganizationSettingsService
        settings = await OrganizationSettingsService().get_settings(db, organization, None)
        if not _cfg(settings, "enable_broadcasts", True):
            raise AppError.forbidden(ErrorCode.BROADCASTS_DISABLED, "Broadcasts are turned off for this organization.")
        return settings

    async def _user_group_ids(self, db, user_id) -> Set[str]:
        from app.models.group_membership import GroupMembership
        rows = await db.execute(select(GroupMembership.group_id).where(
            GroupMembership.user_id == str(user_id), GroupMembership.deleted_at.is_(None)))
        return {str(r[0]) for r in rows.all()}

    async def role_for(self, db, b: Broadcast, user) -> Optional[str]:
        """owner | manage | edit | view | None."""
        if user is None:
            return None
        if str(b.user_id) == str(user.id):
            return "owner"
        if await self.has_perm(db, user, b.organization_id, "manage_broadcasts"):
            return "manage"
        groups = await self._user_group_ids(db, user.id)
        best = None
        for s in b.shares or []:
            if s.deleted_at is not None:
                continue
            if (s.user_id and str(s.user_id) == str(user.id)) or (s.group_id and str(s.group_id) in groups):
                if s.role == "edit":
                    return "edit"
                best = "view"
        return best

    async def require_role(self, db, b, user, need: str) -> str:
        role = await self.role_for(db, b, user)
        order = {"view": 1, "edit": 2, "manage": 3, "owner": 3}
        if role is None or order[role] < order[need]:
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "You don't have access to this broadcast.")
        return role

    async def can_approve(self, db, b, user) -> bool:
        role = await self.role_for(db, b, user)
        if role not in ("owner", "edit", "manage"):
            return False
        return await self.has_perm(db, user, b.organization_id, "send_broadcasts")

    async def get(self, db, broadcast_id, organization_id) -> Broadcast:
        b = (await db.execute(select(Broadcast).where(
            Broadcast.id == str(broadcast_id), Broadcast.organization_id == str(organization_id),
            Broadcast.deleted_at.is_(None)))).scalar_one_or_none()
        if b is None:
            raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Broadcast not found.")
        return b

    async def get_run(self, db, run_id, organization_id) -> BroadcastRun:
        r = (await db.execute(select(BroadcastRun).where(
            BroadcastRun.id == str(run_id), BroadcastRun.organization_id == str(organization_id)))).scalar_one_or_none()
        if r is None:
            raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Broadcast run not found.")
        return r

    async def get_delivery(self, db, delivery_id, organization_id) -> BroadcastDelivery:
        d = (await db.execute(select(BroadcastDelivery).where(
            BroadcastDelivery.id == str(delivery_id),
            BroadcastDelivery.organization_id == str(organization_id)))).scalar_one_or_none()
        if d is None:
            raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Message not found.")
        return d

    async def list_for_user(self, db, organization, user, report_id: Optional[str] = None) -> List[Broadcast]:
        q = select(Broadcast).where(Broadcast.organization_id == str(organization.id), Broadcast.deleted_at.is_(None))
        if report_id:
            q = q.where(Broadcast.report_id == str(report_id))
        rows = (await db.execute(q.order_by(Broadcast.created_at.desc()))).scalars().all()
        if await self.has_perm(db, user, organization.id, "manage_broadcasts"):
            return list(rows)
        out = []
        for b in rows:
            if await self.role_for(db, b, user):
                out.append(b)
        return out

    # ── validation / create / update ─────────────────────────────────────

    async def _report(self, db, report_id, organization_id):
        from app.models.report import Report
        r = (await db.execute(select(Report).where(
            Report.id == str(report_id), Report.organization_id == str(organization_id),
            Report.deleted_at.is_(None)))).scalar_one_or_none()
        if r is None:
            raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, "Report not found.")
        return r

    async def _step(self, db, step_id):
        from app.models.step import Step
        return (await db.execute(select(Step).options(lazyload("*")).where(Step.id == str(step_id)))).scalar_one_or_none()

    async def _check_step_in_org(self, db, step_id, organization_id) -> Any:
        from app.services.row_owner import step_report_id
        from app.models.report import Report
        step = await self._step(db, step_id)
        if step is None:
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, f"Step {step_id} not found.")
        rid = await step_report_id(db, step)
        org = await db.scalar(select(Report.organization_id).where(Report.id == str(rid))) if rid else None
        if str(org) != str(organization_id):
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, f"Step {step_id} not found.")
        return step

    def _clean_channels(self, channels, settings) -> List[str]:
        out = []
        for c in channels or [CHANNEL_IN_APP]:
            c = str(c).strip().lower()
            if c not in CHANNELS or c in out:
                continue
            if c == CHANNEL_EMAIL and not _cfg(settings, "broadcast_allow_email", True):
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Email is not allowed for broadcasts in this organization.")
            if c == CHANNEL_SLACK and not _cfg(settings, "broadcast_allow_slack", True):
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Slack is not allowed for broadcasts in this organization.")
            if c == CHANNEL_WHATSAPP and not _cfg(settings, "broadcast_allow_whatsapp", True):
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "WhatsApp is not allowed for broadcasts in this organization.")
            out.append(c)
        return out or [CHANNEL_IN_APP]

    async def _uses_identity_params(self, db, step_ids: Sequence[str]) -> bool:
        from app.models.query import Query
        from app.schemas.param_schema import parse_param_specs
        for sid in step_ids:
            step = await self._step(db, sid)
            if step is None or not step.query_id:
                continue
            params = await db.scalar(select(Query.parameters).where(Query.id == step.query_id))
            try:
                specs = parse_param_specs(params)
            except Exception:  # noqa: BLE001
                continue
            if any(str(getattr(s, "source", "")).startswith("identity") or getattr(s, "source", "") == "input_identity_default"
                   for s in specs):
                return True
        return False

    async def _validate(self, db, organization, settings, data: Dict[str, Any]) -> Dict[str, Any]:
        """Normalise and validate a create/update payload in place."""
        out = dict(data)
        if out.get("llm_model_id"):
            from app.models.llm_model import LLMModel
            m = (await db.execute(select(LLMModel).where(
                LLMModel.id == str(out["llm_model_id"]), LLMModel.organization_id == str(organization.id),
                LLMModel.is_enabled.is_(True), LLMModel.deleted_at.is_(None)))).scalars().first()
            if m is None:
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "That model is not enabled in this organization.")
        elif "llm_model_id" in out:
            out["llm_model_id"] = None
        if "channels" in out:
            out["channels"] = self._clean_channels(out["channels"], settings)
        if out.get("recipients_step_id"):
            await self._check_step_in_org(db, out["recipients_step_id"], organization.id)
        for sid in out.get("shared_step_ids") or []:
            await self._check_step_in_org(db, sid, organization.id)
        details = []
        for d in out.get("details") or []:
            if not isinstance(d, dict) or not d.get("step_id") or not d.get("key_column"):
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Each details input needs step_id and key_column.")
            await self._check_step_in_org(db, d["step_id"], organization.id)
            mode = d.get("mode") if d.get("mode") in ("file", "inline") else "file"
            cap = eng.MAX_FILE_ROWS if mode == "file" else eng.MAX_INLINE_ROWS
            limit = min(int(d.get("limit") or cap), cap)
            details.append({"step_id": str(d["step_id"]), "key_column": str(d["key_column"]),
                            "mode": mode, "limit": limit, "filename": d.get("filename")})
        if "details" in out:
            out["details"] = details
        if "message" in out:
            m = out.get("message") or {}
            if not isinstance(m, dict):
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "message must be an object.")
            if m.get("ai_prompt") and not _cfg(settings, "broadcast_allow_ai", True):
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "AI-written broadcast messages are turned off; use a template.")
            out["message"] = {"subject": (m.get("subject") or "").strip(),
                              "template": m.get("template") or "",
                              "ai_prompt": (m.get("ai_prompt") or "").strip() or None}
        for k in ("audience_group_ids", "audience_user_ids", "shared_step_ids"):
            if k in out:
                out[k] = [str(x) for x in (out.get(k) or [])]
        return out

    async def create(self, db, organization, user, data: Dict[str, Any]) -> Broadcast:
        settings = await self.require_enabled(db, organization)
        if not await self.has_perm(db, user, organization.id, "create_broadcasts"):
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "You don't have permission to create broadcasts.")
        if data.get("auto_send") and not await self.has_perm(db, user, organization.id, "send_broadcasts"):
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, AUTO_SEND_NEEDS_SEND)
        report = await self._report(db, data.get("report_id"), organization.id)
        from app.services.report_service import ReportService  # noqa: F401 (import side effects)
        if str(report.user_id) != str(user.id) and not await self.has_perm(db, user, organization.id, "manage_broadcasts"):
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "Broadcasts are created from your own conversations.")
        v = await self._validate(db, organization, settings, data)
        if not v.get("recipients_step_id") and not v.get("audience_group_ids") and not v.get("audience_user_ids"):
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Choose who receives it: a recipients table or groups/people.")
        msg = v.get("message") or {}
        if not (msg.get("template") or msg.get("ai_prompt")):
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Give the message a template or instructions for the AI.")
        run_as = v.get("run_as_recipient")
        if run_as is None:
            run_as = await self._uses_identity_params(
                db, [x for x in [v.get("recipients_step_id")] if x] + [d["step_id"] for d in v.get("details") or []])
        b = Broadcast(
            organization_id=str(organization.id), report_id=str(report.id), user_id=str(user.id),
            title=(v.get("title") or "Broadcast").strip()[:200], status=STATUS_DRAFT,
            recipients_step_id=v.get("recipients_step_id"), key_column=v.get("key_column"),
            match_attribute=v.get("match_attribute"), run_as_recipient=bool(run_as),
            audience_group_ids=v.get("audience_group_ids") or None, audience_user_ids=v.get("audience_user_ids") or None,
            shared_step_ids=v.get("shared_step_ids") or None, details=v.get("details") or None,
            message=msg, channels=v.get("channels") or [CHANNEL_IN_APP],
            llm_model_id=v.get("llm_model_id"), auto_send=bool(v.get("auto_send", False)),
            email_approvers=bool(v.get("email_approvers", True)),
            version=1,
        )
        db.add(b)
        await db.commit()
        await db.refresh(b)
        await self._audit(db, b, user, "broadcast.created", {"title": b.title})
        return b

    async def update(self, db, organization, b: Broadcast, user, data: Dict[str, Any]) -> Broadcast:
        settings = await self.require_enabled(db, organization)
        await self.require_role(db, b, user, "edit")
        # Turning it on approves the scheduled runs ahead of time, so it takes
        # the right to approve. Any editor may turn it off.
        if data.get("auto_send") and not b.auto_send and not await self.can_approve(db, b, user):
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, AUTO_SEND_NEEDS_SEND)
        v = await self._validate(db, organization, settings, data)
        changed = False
        for k in VERSIONED_FIELDS:
            if k in v and v[k] != getattr(b, k):
                setattr(b, k, v[k] if v[k] != [] else None)
                changed = True
        for k in SETTING_FIELDS:
            if k in v:
                setattr(b, k, bool(v[k]))
        if changed:
            b.version = (b.version or 1) + 1
            b.approved_version = None
            # Pending approvals were for the old version.
            await db.execute(update(BroadcastRun).where(
                BroadcastRun.broadcast_id == b.id,
                BroadcastRun.status.in_([RUN_WAITING_APPROVAL, RUN_APPROVED]),
            ).values(status=RUN_CANCELLED, error="The broadcast changed; make new samples.", finished_at=_now()))
        await db.commit()
        await db.refresh(b)
        if changed:
            await self._audit(db, b, user, "broadcast.updated", {"version": b.version, "fields": sorted(k for k in v if k in VERSIONED_FIELDS)})
        return b

    async def set_paused(self, db, b, user, paused: bool) -> Broadcast:
        await self.require_role(db, b, user, "edit")
        b.status = STATUS_PAUSED if paused else (STATUS_ACTIVE if b.approved_version else STATUS_DRAFT)
        if not paused:
            b.consecutive_expired = 0
        await db.commit()
        await db.refresh(b)
        await self._audit(db, b, user, "broadcast.paused" if paused else "broadcast.resumed", {})
        return b

    async def delete(self, db, b, user):
        role = await self.require_role(db, b, user, "edit")
        if role == "edit":
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "Only the owner can delete a broadcast.")
        b.deleted_at = _now()
        await self._remove_schedule(db, b)
        await self._audit(db, b, user, "broadcast.deleted", {})

    # ── collaborators / ownership ────────────────────────────────────────

    async def share(self, db, b, user, *, user_id=None, group_id=None, role="edit") -> BroadcastShare:
        await self.require_role(db, b, user, "edit")
        if role not in ("edit", "view") or bool(user_id) == bool(group_id):
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Share with one user or one group, as edit or view.")
        if user_id:
            from app.models.membership import Membership
            ok = await db.scalar(select(Membership.user_id).where(
                Membership.user_id == str(user_id), Membership.organization_id == b.organization_id,
                Membership.deleted_at.is_(None)))
            if not ok:
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "That person is not in this organization.")
        else:
            from app.models.group import Group
            ok = await db.scalar(select(Group.id).where(Group.id == str(group_id), Group.organization_id == b.organization_id))
            if not ok:
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Group not found.")
        for s in b.shares or []:
            if s.deleted_at is None and ((user_id and s.user_id == str(user_id)) or (group_id and s.group_id == str(group_id))):
                s.role = role
                await db.commit()
                return s
        s = BroadcastShare(broadcast_id=b.id, user_id=str(user_id) if user_id else None,
                           group_id=str(group_id) if group_id else None, role=role)
        db.add(s)
        await db.commit()
        await db.refresh(b)
        await self._audit(db, b, user, "broadcast.shared", {"user_id": user_id, "group_id": group_id, "role": role})
        if user_id and str(user_id) != str(user.id):
            await self._notify(db, b.organization_id, [str(user_id)], type="broadcast_shared",
                               title=f"{getattr(user, 'name', None) or 'Someone'} added you to the broadcast “{b.title}”",
                               link=self.panel_link(b), group_key=f"broadcast-share:{b.id}:{user_id}", actor=user)
        return s

    async def unshare(self, db, b, user, share_id):
        await self.require_role(db, b, user, "edit")
        for s in b.shares or []:
            if str(s.id) == str(share_id) and s.deleted_at is None:
                s.deleted_at = _now()
                await db.commit()
                await self._audit(db, b, user, "broadcast.unshared", {"share_id": share_id})
                return
        raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Share not found.")

    async def transfer(self, db, b, user, new_owner_id: str) -> Broadcast:
        """Hand the broadcast to an editor. The previous owner stays an editor;
        approval is cleared (the new owner approves the next send). Mirrors
        dashboard_collab.transfer()."""
        role = await self.require_role(db, b, user, "edit")
        if role == "edit":
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "Only the owner can transfer a broadcast.")
        target = next((s for s in b.shares or [] if s.deleted_at is None and s.user_id == str(new_owner_id) and s.role == "edit"), None)
        if target is None:
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Ownership can only go to someone who can already edit it.")
        old_owner = b.user_id
        target.deleted_at = _now()
        db.add(BroadcastShare(broadcast_id=b.id, user_id=str(old_owner), role="edit"))
        b.user_id = str(new_owner_id)
        b.approved_version = None
        if b.scheduled_prompt_id:
            from app.models.scheduled_prompt import ScheduledPrompt
            sp = await db.get(ScheduledPrompt, b.scheduled_prompt_id)
            if sp is not None:
                sp.user_id = str(new_owner_id)
        await db.commit()
        await db.refresh(b)
        await self._audit(db, b, user, "broadcast.transferred", {"from": old_owner, "to": new_owner_id})
        await self._notify(db, b.organization_id, [str(new_owner_id)], type="broadcast_transferred",
                           title=f"You now own the broadcast “{b.title}”", link=self.panel_link(b),
                           group_key=f"broadcast-owner:{b.id}:{new_owner_id}", actor=user)
        return b

    # ── inputs ────────────────────────────────────────────────────────────

    async def _org_and_settings(self, db, organization_id):
        from app.models.organization import Organization
        from app.services.organization_settings_service import OrganizationSettingsService
        org = await db.get(Organization, str(organization_id))
        settings = await OrganizationSettingsService().get_settings(db, org, None)
        return org, settings

    async def _step_rows_as_author(self, db, step_id, report, author, org, settings, fresh: bool):
        """(title, columns, rows) as the broadcast owner sees them."""
        from app.services.file_replace import reads_replaced_file
        from app.services.step_service import StepService
        from app.services.viewer_data_policy import resolve_step_data
        step = await self._step(db, step_id)
        if step is None:
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, f"Step {step_id} no longer exists.")
        title = step.title or "data"
        # The stored rows would be those of a file replaced since.
        if not fresh and not await reads_replaced_file(db, step, report):
            res = await resolve_step_data(db, step, report, author)
            cols, rows = eng.rows_of(res.data)
            if rows or (res.data and not res.withheld):
                return title, cols, rows
        # Re-run as the owner: their credentials, their identity. Kept off the
        # shared snapshot so a broadcast never changes what the report shows.
        result = await StepService().run_step_to_user_result(
            db, str(step_id), run_user=author, credential_user=author, executed_as="viewer",
            report=report, organization=org, organization_settings=settings)
        if getattr(result, "status", "success") == "error":
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID,
                                       f"“{title}” failed to run: {getattr(result, 'status_reason', '')}")
        cols, rows = eng.rows_of(getattr(result, "data", None))
        return title, cols, rows

    async def _step_rows_as(self, db, step_id, report, author, recipient, org, settings):
        """Rows the step returns when run as ``recipient`` (identity params,
        row-level security) with the owner's credentials. None on error."""
        from app.services.step_service import StepService
        try:
            result = await StepService().run_step_to_user_result(
                db, str(step_id), run_user=recipient, credential_user=author, executed_as="creator",
                report=report, organization=org, organization_settings=settings)
        except Exception as e:  # noqa: BLE001
            logger.info("broadcast: run as recipient failed: %s", e)
            return None
        if getattr(result, "status", "success") == "error":
            return None
        return eng.rows_of(getattr(result, "data", None))

    async def gather(self, db, b: Broadcast, *, fresh: bool = False) -> Inputs:
        from app.models.user import User
        org, settings = await self._org_and_settings(db, b.organization_id)
        report = await self._report(db, b.report_id, b.organization_id)
        author = await db.get(User, b.user_id)
        cols, rows, key_col = [], [], None
        if b.recipients_step_id:
            _t, cols, rows = await self._step_rows_as_author(db, b.recipients_step_id, report, author, org, settings, fresh)
            key_col = eng.find_column(cols, b.key_column) if b.key_column else None
            # An identity-scoped step can return nothing for the author; its
            # columns are checked on each recipient's own run instead.
            if b.key_column and not key_col and (cols or not b.run_as_recipient):
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID,
                                           f"The recipients table has no column “{b.key_column}”. Columns: {', '.join(cols[:20])}")
        shared = {}
        for sid in b.shared_step_ids or []:
            t, _c, r = await self._step_rows_as_author(db, sid, report, author, org, settings, fresh)
            shared[t] = [eng.plain_row(x) for x in r[:200]]
        details = []
        for d in b.details or []:
            t, c, r = await self._step_rows_as_author(db, d["step_id"], report, author, org, settings, fresh)
            kc = eng.find_column(c, d["key_column"])
            if not kc:
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID,
                                           f"“{t}” has no column “{d['key_column']}” to match people on.")
            details.append({**d, "title": t, "key_column": kc, "rows": r})
        return Inputs(report=report, author=author, columns=cols, rows=rows, key_column=key_col,
                      shared=shared, details=details, data_at=_now())

    # ── mapping rows to people ───────────────────────────────────────────

    async def _members(self, db, organization_id):
        from app.models.membership import Membership
        from app.models.user import User
        rows = (await db.execute(
            select(Membership, User).join(User, Membership.user_id == User.id)
            .where(Membership.organization_id == str(organization_id), Membership.deleted_at.is_(None))
        )).all()
        return [(m, u) for m, u in rows if u is not None and getattr(u, "is_active", True) is not False]

    async def _group_user_ids(self, db, organization_id, group_ids) -> List[str]:
        from app.models.group_membership import GroupMembership
        from app.models.group import Group
        if not group_ids:
            return []
        rows = await db.execute(
            select(GroupMembership.user_id).join(Group, Group.id == GroupMembership.group_id)
            .where(GroupMembership.group_id.in_([str(g) for g in group_ids]),
                   Group.organization_id == str(organization_id),
                   GroupMembership.user_id.isnot(None), GroupMembership.deleted_at.is_(None)))
        return [str(r[0]) for r in rows.all()]

    async def _accessible(self, db, user, report) -> bool:
        """Whether ``user`` can query every agent the report's data comes from."""
        from app.core.permission_resolver import get_accessible_data_source_ids
        from app.models.data_source import DataSource
        from app.models.report_data_source_association import report_data_source_association as rda
        ds_rows = (await db.execute(
            select(DataSource.id, DataSource.is_public).join(rda, rda.c.data_source_id == DataSource.id)
            .where(rda.c.report_id == str(report.id)))).all()
        if not ds_rows:
            return True
        is_admin, ids = await get_accessible_data_source_ids(db, str(user.id), str(report.organization_id))
        if is_admin:
            return True
        ids = {str(x) for x in ids}
        return all(pub or str(dsid) in ids for dsid, pub in ds_rows)

    async def map_people(self, db, b: Broadcast, inputs: Inputs, settings) -> List[Person]:
        from app.services.member_attributes import effective_member_attributes
        members = await self._members(db, b.organization_id)
        by_email = {}
        by_attr = {}
        for m, u in members:
            if u.email:
                by_email[u.email.strip().lower()] = u
            if b.match_attribute:
                val = effective_member_attributes(m).get(b.match_attribute)
                if val not in (None, ""):
                    by_attr[eng.key_of(val)] = u
        by_id = {str(u.id): u for _m, u in members}
        allow_external = bool(_cfg(settings, "broadcast_allow_external", False))
        domains = {d.strip().lower().lstrip("@") for d in str(_cfg(settings, "broadcast_external_domains", "") or "").split(",") if d.strip()}
        require_access = bool(_cfg(settings, "broadcast_require_source_access", True))
        unsubscribed = {e.lower() for e in (b.unsubscribed_emails or [])}
        people: List[Person] = []
        seen: Set[str] = set()

        def person_for_user(u, facts, key, rule):
            return Person(key=key, facts=facts, user=u, email=u.email, name=getattr(u, "name", None) or u.email, match_rule=rule)

        # Running as each recipient with an audience: the audience says who
        # gets it (the author's own run of an identity-scoped step only holds
        # the author's rows); each person's rows come from their own run.
        audience_defines = bool(b.run_as_recipient and (b.audience_group_ids or b.audience_user_ids))
        if inputs.rows and not audience_defines:
            email_col = eng.find_column(inputs.columns, "email")
            name_col = eng.name_column(inputs.columns)
            for row in inputs.rows:
                facts = eng.plain_row(row)
                raw_key = row.get(inputs.key_column) if inputs.key_column else (row.get(email_col) if email_col else None)
                key = eng.key_of(raw_key)
                if not key:
                    people.append(Person(key="", facts=facts, status=DELIVERY_UNREACHABLE, skip_reason="Empty key"))
                    continue
                if key in seen:
                    raise AppError.bad_request(ErrorCode.BROADCAST_INVALID,
                                               f"The key column must be unique; “{raw_key}” appears more than once.")
                seen.add(key)
                u, rule = None, None
                if b.match_attribute and key in by_attr:
                    u, rule = by_attr[key], "attribute"
                if u is None and key in by_email:
                    u, rule = by_email[key], "email"
                row_email = eng.key_of(row.get(email_col)) if email_col else None
                if u is None and row_email and row_email in by_email:
                    u, rule = by_email[row_email], "email"
                if u is not None:
                    p = person_for_user(u, facts, str(raw_key), rule)
                    if name_col and row.get(name_col):
                        p.name = str(row.get(name_col))
                else:
                    addr = row_email or (key if "@" in key else None)
                    p = Person(key=str(raw_key), facts=facts, email=addr,
                               name=str(row.get(name_col)) if name_col and row.get(name_col) else addr)
                    if addr and allow_external and addr.split("@")[-1] in domains:
                        p.match_rule = "external"
                    else:
                        p.status = DELIVERY_UNREACHABLE
                        p.skip_reason = ("Not a member, and external recipients are off" if addr
                                         else "No member matches this key")
                if eng.COL_SEND in {c.lower() for c in facts} and p.status == DELIVERY_PENDING:
                    send_col = next(c for c in facts if c.lower() == eng.COL_SEND)
                    if not eng.truthy(facts.get(send_col)):
                        reason_col = next((c for c in facts if c.lower() == eng.COL_REASON), None)
                        p.status = DELIVERY_SKIPPED
                        p.skip_reason = str(facts.get(reason_col) or "send = false") if reason_col else "send = false"
                people.append(p)
        else:
            ids = list(dict.fromkeys((b.audience_user_ids or []) + await self._group_user_ids(db, b.organization_id, b.audience_group_ids)))
            for uid in ids:
                u = by_id.get(str(uid))
                if u is None:
                    continue
                people.append(person_for_user(u, {}, u.email or str(u.id), "group" if uid not in (b.audience_user_ids or []) else "user"))
        # Access, opt-outs and channel reachability.
        for p in people:
            if p.status != DELIVERY_PENDING:
                continue
            if p.email and p.email.lower() in unsubscribed and p.user is None:
                p.status, p.skip_reason = DELIVERY_SKIPPED, "Unsubscribed"
                continue
            if require_access and (inputs.rows or audience_defines):
                if p.user is None:
                    p.status, p.skip_reason = DELIVERY_SKIPPED, "External recipient, and recipients must have access to the data"
                    continue
                if not await self._accessible(db, p.user, inputs.report):
                    p.status, p.skip_reason = DELIVERY_SKIPPED, "Has no access to the agents this data comes from"
                    continue
            if not await self._reachable(db, b, p, settings):
                p.status, p.skip_reason = DELIVERY_UNREACHABLE, "No selected channel reaches this person"
                if CHANNEL_EMAIL in (b.channels or []) and p.email and not await self.email_available(db, b.organization_id):
                    p.skip_reason += " (email is selected, but no SMTP server is configured)"
        # Filter detail rows to each person (filter first, plan §4).
        for d in inputs.details:
            index: Dict[str, List[Dict[str, Any]]] = {}
            for r in d["rows"]:
                index.setdefault(eng.key_of(r.get(d["key_column"])), []).append(eng.plain_row(r))
            for p in people:
                if p.status == DELIVERY_PENDING:
                    p.detail_rows[d["step_id"]] = index.get(eng.key_of(p.key), [])[: d["limit"]]
        return people

    async def _platform_mapping(self, db, organization_id, user_id, platform_type: str):
        """(platform, the person's verified mapping on it); either is None when
        the platform is off or the person never linked their account."""
        from app.services.external_platform_service import ExternalPlatformService
        from app.services.external_user_mapping_service import ExternalUserMappingService
        platform = await ExternalPlatformService().get_platform_by_type(db, str(organization_id), platform_type)
        if not platform or not getattr(platform, "is_active", False):
            return None, None
        mapping = await ExternalUserMappingService().get_mapping_by_app_user(db, str(organization_id), platform_type, str(user_id))
        if not mapping or not mapping.is_verified or not mapping.external_user_id:
            return platform, None
        # An organization may have several numbers/workspaces of one type, and
        # get_platform_by_type returns the oldest. Send from the one the
        # person is linked on (the WhatsApp number they wrote to, whose
        # 24-hour window is open), when it is still active.
        if getattr(mapping, "platform_id", None) and str(mapping.platform_id) != str(platform.id):
            from app.models.external_platform import ExternalPlatform
            own = await db.get(ExternalPlatform, str(mapping.platform_id))
            if own is not None and getattr(own, "is_active", False) \
                    and str(own.organization_id) == str(organization_id):
                platform = own
        return platform, mapping

    async def _slack_mapping(self, db, organization_id, user_id):
        return await self._platform_mapping(db, organization_id, user_id, "slack")

    async def _whatsapp_mapping(self, db, organization_id, user_id):
        return await self._platform_mapping(db, organization_id, user_id, "whatsapp")

    async def _channels_for(self, db, b, p, settings) -> List[str]:
        """The channels this person will get: in-app (members) plus the first
        reachable external channel in the broadcast's order. WhatsApp reaches
        anyone with a verified WhatsApp account: outside their 24-hour window
        the copy waits for them (see deliver)."""
        out = []
        chans = list(b.channels or [CHANNEL_IN_APP])
        if CHANNEL_IN_APP in chans and p.user is not None:
            out.append(CHANNEL_IN_APP)
        for c in chans:
            if c == CHANNEL_SLACK and p.user is not None and _cfg(settings, "broadcast_allow_slack", True):
                _pl, mapping = await self._slack_mapping(db, b.organization_id, p.user.id)
                if mapping is not None:
                    out.append(CHANNEL_SLACK)
                    break
            if c == CHANNEL_WHATSAPP and p.user is not None and _cfg(settings, "broadcast_allow_whatsapp", True):
                _pl, mapping = await self._whatsapp_mapping(db, b.organization_id, p.user.id)
                if mapping is not None:
                    out.append(CHANNEL_WHATSAPP)
                    break
            if (c == CHANNEL_EMAIL and p.email and _cfg(settings, "broadcast_allow_email", True)
                    and await self.email_available(db, b.organization_id)):
                out.append(CHANNEL_EMAIL)
                break
        return out

    async def _reachable(self, db, b, p, settings) -> bool:
        return bool(await self._channels_for(db, b, p, settings))

    # ── models / generation ──────────────────────────────────────────────

    async def _model(self, db, b, organization, settings, author):
        from app.models.llm_model import LLMModel
        from app.models.llm_provider import LLMProvider
        wanted = (str(_cfg(settings, "broadcast_model", "") or "").strip())
        q = select(LLMModel).join(LLMModel.provider).where(
            LLMModel.organization_id == str(organization.id), LLMModel.is_enabled.is_(True),
            LLMModel.deleted_at.is_(None), LLMProvider.deleted_at.is_(None))
        if b.llm_model_id:
            m = (await db.execute(q.where(LLMModel.id == b.llm_model_id))).scalars().first()
            if m:
                return m
        if wanted:
            m = (await db.execute(q.where(LLMModel.model_id == wanted))).scalars().first()
            if m:
                return m
        from app.services.llm_service import LLMService
        return await LLMService().get_default_model(db, organization, author, is_small=True)

    async def _model_label(self, db, b) -> Optional[Dict[str, Any]]:
        """The model that writes this broadcast's messages, for the card and
        panel. None when nothing is written by a model (a plain template)."""
        if not (b.message or {}).get("ai_prompt"):
            return None
        from app.models.user import User
        org, settings = await self._org_and_settings(db, b.organization_id)
        author = await db.get(User, b.user_id)
        try:
            m = await self._model(db, b, org, settings, author)
        except Exception:  # noqa: BLE001
            return None
        if m is None:
            return None
        provider = getattr(m, "provider", None)
        return {"id": m.id, "name": m.name or m.model_id, "model_id": m.model_id,
                "provider_type": getattr(provider, "provider_type", None), "pinned": m.id == b.llm_model_id}

    async def _month_spend(self, db, organization_id) -> float:
        from app.models.llm_usage_record import LLMUsageRecord
        start = _now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        ids = select(Broadcast.id).where(Broadcast.organization_id == str(organization_id))
        total = await db.scalar(select(func.coalesce(func.sum(LLMUsageRecord.total_cost_usd), 0)).where(
            LLMUsageRecord.scope == "broadcast", LLMUsageRecord.scope_ref_id.in_(ids),
            LLMUsageRecord.created_at >= start))
        return float(total or 0)

    async def _llm_write(self, model, prompt: str, broadcast_id: str) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
        """Write one message. Returns (reply, None), or (None, reason) when
        the model failed or replied with no usable message."""
        from app.ai.llm import LLM
        from app.ai.llm.llm import bind_usage_loop
        from app.dependencies import async_session_maker
        bind_usage_loop()
        llm = LLM(model, usage_session_maker=async_session_maker)
        reason = None
        for attempt in range(2):
            try:
                raw = await asyncio.to_thread(functools.partial(
                    llm.inference, prompt, system=eng.SYSTEM_PROMPT,
                    usage_scope="broadcast", usage_scope_ref_id=str(broadcast_id)))
            except Exception as e:  # noqa: BLE001
                logger.warning("broadcast %s: LLM call failed (attempt %d): %s", broadcast_id, attempt + 1, e)
                reason = eng.llm_failure_reason(e)
                continue
            reply = eng.parse_reply(raw)
            if reply:
                return reply, None
            snippet = re.sub(r"\s+", " ", str(raw or ""))[:300]
            logger.warning("broadcast %s: unusable model reply (attempt %d): %r", broadcast_id, attempt + 1, snippet)
            reason = "The model replied without a message" if (raw or "").strip() else "The model returned an empty reply"
        return None, reason or "The model did not return a message"

    async def write_delivery(self, db, b, run, d: BroadcastDelivery, *, model, settings, inputs_shared,
                             locale: Optional[str] = None, author=None, report=None, org=None):
        """Write one draft and run the checks on it. Edited drafts are left as
        they are and only re-checked."""
        msg = b.message or {}
        facts = d.facts or {}
        detail_rows = d.detail_rows or {}
        fields = eng.merge_fields(facts, name=d.display_name, email=d.email)
        files_ok = True

        # Running as the recipient: their own rows replace the owner's view.
        if b.run_as_recipient and d.user_id and author is not None and report is not None:
            from app.models.user import User
            recipient = await db.get(User, d.user_id)
            if b.recipients_step_id:
                got = await self._step_rows_as(db, b.recipients_step_id, report, author, recipient, org, settings)
                if got is None:
                    d.status, d.skip_reason = DELIVERY_SKIPPED, "Their data could not be loaded as them"
                    return
                cols, rows = got
                kc = eng.find_column(cols, b.key_column) if b.key_column else None
                # Only rows keyed to this person. Never fall back to the whole
                # result: a source that does not filter by identity would hand
                # them someone else's row.
                mine = [r for r in rows if eng.key_of(r.get(kc)) == eng.key_of(d.recipient_key)] if kc else rows
                if not mine:
                    d.status, d.skip_reason = DELIVERY_SKIPPED, "No rows for this person"
                    return
                facts = eng.plain_row(mine[0])
                if len(mine) > 1:
                    detail_rows = {**detail_rows, "rows": [eng.plain_row(r) for r in mine[: eng.MAX_INLINE_ROWS]]}
                d.facts = facts
                fields = eng.merge_fields(facts, name=d.display_name, email=d.email)
            for det in b.details or []:
                got = await self._step_rows_as(db, det["step_id"], report, author, recipient, org, settings)
                if got is not None:
                    cols, rows = got
                    kc = eng.find_column(cols, det["key_column"])
                    detail_rows[det["step_id"]] = [eng.plain_row(r) for r in rows
                                                   if not kc or eng.key_of(r.get(kc)) == eng.key_of(d.recipient_key)][: det["limit"]]
            d.detail_rows = detail_rows

        if not d.edited:
            subject_col = next((c for c in facts if c.lower() == eng.COL_SUBJECT), None)
            body_col = next((c for c in facts if c.lower() == eng.COL_BODY), None)
            angle_col = next((c for c in facts if c.lower() == eng.COL_ANGLE), None)
            ai_prompt = msg.get("ai_prompt") if _cfg(settings, "broadcast_allow_ai", True) else None
            subject = eng.render(msg.get("subject"), fields)
            short = ""
            ai_wrote = False
            if body_col and facts.get(body_col):
                body = str(facts.get(body_col))
                subject = str(facts.get(subject_col) or subject)
            elif ai_prompt:
                inline = {}
                file_steps = set()
                for det in b.details or []:
                    rows = detail_rows.get(det["step_id"], [])
                    if det["mode"] == "inline":
                        inline[det.get("title") or det["step_id"]] = rows
                    else:
                        file_steps.add(det["step_id"])
                        inline[(det.get("title") or det["step_id"]) + " (first rows of the attached file)"] = rows[:5]
                if "rows" in detail_rows:
                    inline["your rows"] = detail_rows["rows"]
                prompt = eng.build_prompt(
                    instructions=ai_prompt, template=msg.get("template"), subject_template=msg.get("subject"),
                    person={"name": d.display_name, "first_name": fields.get("first_name"), "email": d.email},
                    facts={k: v for k, v in facts.items() if k.lower() not in eng.CONTROL_COLUMNS},
                    inline_rows=inline, shared=inputs_shared,
                    angle=str(facts.get(angle_col)) if angle_col and facts.get(angle_col) else None, locale=locale)
                reply, why = await self._llm_write(model, prompt, b.id)
                if reply is None:
                    d.status, d.error = DELIVERY_FAILED, why
                    d.checks = [{"name": "written", "ok": False, "detail": why}]
                    return
                body = eng.render(msg.get("template"), fields, reply["body"]) if msg.get("template") else reply["body"]
                subject = subject or reply["subject"] or b.title
                short = reply.get("short_body") or ""
                ai_wrote = eng.uses_ai_text(msg.get("template"))
            else:
                body = eng.render(msg.get("template"), fields)
            # Inline details are appended as a small table, unless the model
            # wrote the message: it was given these rows and has already said
            # what the instructions asked of them.
            for det in b.details or []:
                if not ai_wrote and det["mode"] == "inline" and detail_rows.get(det["step_id"]):
                    table = eng.markdown_table(detail_rows[det["step_id"]], det["limit"])
                    if table and table not in body:
                        body = f"{body}\n\n{table}"
            body = eng.keep_minus_left(body)
            d.subject = eng.keep_minus_left(subject or b.title)[:300]
            d.body = body
            d.short_body = (eng.keep_minus_left(short) or eng.preview_line(body))[:200]
            d.generated_subject, d.generated_body = d.subject, d.body

        # Files: one per details input in file mode, this person's rows only.
        attachments = []
        for det in b.details or []:
            if det["mode"] != "file":
                continue
            rows = detail_rows.get(det["step_id"], [])
            try:
                attachments.append(self._write_xlsx(d, det, rows, settings))
            except Exception as e:  # noqa: BLE001
                logger.warning("broadcast: attachment failed: %s", e)
                files_ok = False
        d.attachments = attachments or None

        self._settle(d, eng.run_checks(subject=d.subject or "", body=d.body or "",
                                       reachable=bool(d.channel), files_ok=files_ok))

    @staticmethod
    def _settle(d: BroadcastDelivery, checks: List[Dict[str, Any]]):
        """Ready to send, or failed with the reason: nothing in between."""
        d.checks = checks
        if eng.checks_ok(checks):
            d.status, d.error = DELIVERY_DRAFTED, None
        else:
            d.status, d.error = DELIVERY_FAILED, eng.first_failure(checks)

    def _write_xlsx(self, d, det, rows, settings) -> Dict[str, Any]:
        from openpyxl import Workbook
        os.makedirs(os.path.join(FILES_DIR, str(d.id)), exist_ok=True)
        raw = re.sub(r"\.(xlsx|xls|csv)$", "", (det.get("filename") or det.get("title") or "details").strip(), flags=re.I)
        base = re.sub(r"[^A-Za-z0-9_\- ]+", "", raw).strip() or "details"
        name = f"{base[:60]}.xlsx"
        path = os.path.join(FILES_DIR, str(d.id), name)
        wb = Workbook()
        ws = wb.active
        ws.title = "data"
        cols = list(rows[0].keys()) if rows else []
        if cols:
            ws.append(cols)
            for r in rows[: eng.MAX_FILE_ROWS]:
                ws.append([r.get(c) for c in cols])
        wb.save(path)
        size = os.path.getsize(path)
        cap = float(_cfg(settings, "broadcast_max_attachment_mb", 10) or 10) * 1024 * 1024
        if size > cap:
            os.remove(path)
            raise ValueError("attachment too large")
        return {"filename": name, "path": path, "rows": min(len(rows), eng.MAX_FILE_ROWS), "size": size}

    # ── runs ──────────────────────────────────────────────────────────────

    async def _expire_open(self, db, b, reason: str):
        """A new run supersedes runs still waiting (plan §8b)."""
        open_runs = (await db.execute(select(BroadcastRun).where(
            BroadcastRun.broadcast_id == b.id,
            BroadcastRun.status.in_([RUN_SAMPLED, RUN_WAITING_APPROVAL, RUN_APPROVED])))).scalars().all()
        for r in open_runs:
            r.status = RUN_EXPIRED if r.status == RUN_WAITING_APPROVAL else RUN_CANCELLED
            r.error = reason
            r.finished_at = _now()
        return open_runs

    async def start_run(self, db, b: Broadcast, user, *, trigger: str = "manual", write_all: bool = False,
                        keep_edits_from: Optional[List[BroadcastRun]] = None, fresh: bool = False) -> BroadcastRun:
        """Gather inputs, map people, create a delivery per person and write the
        samples (or every draft when ``write_all``)."""
        org, settings = await self._org_and_settings(db, b.organization_id)
        if not _cfg(settings, "enable_broadcasts", True):
            raise AppError.forbidden(ErrorCode.BROADCASTS_DISABLED, "Broadcasts are turned off for this organization.")
        inputs = await self.gather(db, b, fresh=fresh)
        people = await self.map_people(db, b, inputs, settings)
        # People a reviewer left out of the run this one replaces stay out.
        carried = list(keep_edits_from or []) + list((await db.execute(select(BroadcastRun).where(
            BroadcastRun.broadcast_id == b.id, BroadcastRun.status.in_(RUN_OPEN_STATUSES)))).scalars().all())
        left_out: Dict[str, Optional[str]] = {}
        for r in carried:
            for d in (await db.execute(select(BroadcastDelivery).where(
                    BroadcastDelivery.run_id == r.id, BroadcastDelivery.status == DELIVERY_LEFT_OUT))).scalars().all():
                left_out.setdefault(d.recipient_key or "", d.skip_reason)
        for p in people:
            if p.status == DELIVERY_PENDING and p.key in left_out:
                p.status, p.skip_reason = DELIVERY_LEFT_OUT, left_out[p.key]
        sendable = [p for p in people if p.status == DELIVERY_PENDING]
        cap = int(_cfg(settings, "broadcast_max_recipients", 200) or 200)
        if len(sendable) > cap:
            raise AppError.bad_request(ErrorCode.BROADCAST_LIMIT,
                                       f"{len(sendable)} recipients is over this organization's limit of {cap} per broadcast.")
        budget = float(_cfg(settings, "broadcast_monthly_budget_usd", 0) or 0)
        if budget > 0 and (b.message or {}).get("ai_prompt") and await self._month_spend(db, b.organization_id) >= budget:
            raise AppError.bad_request(ErrorCode.BROADCAST_LIMIT, "This month's broadcast budget is used up.")

        previous = await self._expire_open(db, b, "Replaced by a newer run")
        edits: Dict[str, BroadcastDelivery] = {}
        for r in (keep_edits_from or []) + list(previous):
            for d in (await db.execute(select(BroadcastDelivery).where(
                    BroadcastDelivery.run_id == r.id, BroadcastDelivery.edited.is_(True)))).scalars().all():
                edits.setdefault(d.recipient_key or "", d)

        run = BroadcastRun(broadcast_id=b.id, organization_id=b.organization_id, version=b.version, trigger=trigger,
                           triggered_by_user_id=str(user.id) if user else None, status=RUN_WRITING,
                           total=len(people), to_send=len(sendable),
                           skipped=sum(1 for p in people if p.status in (DELIVERY_SKIPPED, DELIVERY_LEFT_OUT)),
                           unreachable=sum(1 for p in people if p.status == DELIVERY_UNREACHABLE),
                           data_at=inputs.data_at, started_at=_now())
        run.columns = list(inputs.columns or []) or None
        run.warnings = await self._run_warnings(db, b, run, inputs, people) or None
        db.add(run)
        await db.flush()

        personal = bool(inputs.rows)
        sample_idx = {i for i, _l in eng.pick_samples([p.facts for p in sendable], inputs.key_column)} if personal \
            else set(range(min(eng.SAMPLE_COUNT, len(sendable))))
        deliveries: List[Tuple[BroadcastDelivery, Person]] = []
        pos = 0
        for p in people:
            chans = await self._channels_for(db, b, p, settings) if p.status == DELIVERY_PENDING else []
            d = BroadcastDelivery(
                run_id=run.id, broadcast_id=b.id, organization_id=b.organization_id, position=pos,
                recipient_key=p.key, user_id=str(p.user.id) if p.user is not None else None, email=p.email,
                display_name=p.name, match_rule=p.match_rule, channel="+".join(chans) or None,
                status=p.status, skip_reason=p.skip_reason, facts=p.facts, detail_rows=p.detail_rows or None)
            if p.status == DELIVERY_PENDING:
                d.is_sample = sendable.index(p) in sample_idx
                prior = edits.get(p.key)
                if prior is not None:
                    d.subject, d.body, d.short_body = prior.subject, prior.body, prior.short_body
                    d.edited, d.edited_by_user_id, d.is_sample = True, prior.edited_by_user_id, True
            db.add(d)
            deliveries.append((d, p))
            pos += 1
        await db.commit()

        model = None
        if (b.message or {}).get("ai_prompt"):
            model = await self._model(db, b, org, settings, inputs.author)
            if model is None:
                raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "No model is available to write the messages.")
        locale = self._locale(settings)
        if personal or b.run_as_recipient:
            for d, p in deliveries:
                if d.status != DELIVERY_PENDING or not (write_all or d.is_sample):
                    continue
                await self.write_delivery(db, b, run, d, model=model, settings=settings, inputs_shared=inputs.shared,
                                          locale=locale,
                                          author=inputs.author, report=inputs.report, org=org)
                run.written += 1
                await db.commit()
        else:
            await self._write_same_message(db, b, run, [d for d, _p in deliveries], model=model, settings=settings,
                                           shared=inputs.shared, locale=locale, write_all=write_all)
        await self._recount(db, run)
        run.status = RUN_SAMPLED
        await db.commit()
        await db.refresh(run)
        return run

    async def _write_same_message(self, db, b, run, deliveries, *, model, settings, shared, locale, write_all):
        """Same message for everyone: one call, then merge fields per person."""
        msg = b.message or {}
        ai_text, ai_subject, short = None, None, ""
        if msg.get("ai_prompt") and _cfg(settings, "broadcast_allow_ai", True):
            prompt = eng.build_prompt(instructions=msg["ai_prompt"], template=msg.get("template"),
                                      subject_template=msg.get("subject"), person={"name": "{{first_name}}"},
                                      facts={}, inline_rows={}, shared=shared, locale=locale)
            reply, why = await self._llm_write(model, prompt, b.id)
            if reply is None:
                for d in deliveries:
                    if d.status == DELIVERY_PENDING:
                        d.status, d.error = DELIVERY_FAILED, why
                        d.checks = [{"name": "written", "ok": False, "detail": why}]
                await db.commit()
                return
            ai_text, ai_subject, short = reply["body"], reply["subject"], reply.get("short_body") or ""
        for d in deliveries:
            if d.status != DELIVERY_PENDING or not (write_all or d.is_sample):
                continue
            fields = eng.merge_fields({}, name=d.display_name, email=d.email)
            if not d.edited:
                body = eng.render(msg.get("template"), fields, ai_text) if msg.get("template") else (ai_text or "")
                body = eng.render(body, fields)
                body = eng.keep_minus_left(body)
                d.subject = eng.keep_minus_left(eng.render(msg.get("subject"), fields) or ai_subject or b.title)[:300]
                d.body = body
                d.short_body = (eng.keep_minus_left(eng.render(short, fields)) or eng.preview_line(body))[:200]
                d.generated_subject, d.generated_body = d.subject, d.body
            self._settle(d, eng.run_checks(subject=d.subject or "", body=d.body or "", reachable=bool(d.channel)))
            run.written += 1
        await db.commit()

    def _locale(self, settings) -> Optional[str]:
        try:
            return (settings.config or {}).get("locale")
        except Exception:  # noqa: BLE001
            return None

    async def _recount(self, db, run, channels: bool = False):
        """Run totals from its deliveries. ``channels`` also refreshes the
        per-channel counts, which read every delivery's results: callers ask
        for it once per batch, not per delivery."""
        rows = (await db.execute(select(BroadcastDelivery.status, func.count()).where(
            BroadcastDelivery.run_id == run.id).group_by(BroadcastDelivery.status))).all()
        c = {s: n for s, n in rows}
        run.sent = c.get(DELIVERY_SENT, 0)
        run.failed = c.get(DELIVERY_FAILED, 0)
        run.skipped = c.get(DELIVERY_SKIPPED, 0) + c.get(DELIVERY_LEFT_OUT, 0)
        run.unreachable = c.get(DELIVERY_UNREACHABLE, 0)
        run.written = (c.get(DELIVERY_DRAFTED, 0) + c.get(DELIVERY_SENT, 0) + c.get(DELIVERY_FAILED, 0)
                       + c.get(DELIVERY_QUEUED, 0))
        run.to_send = run.total - run.skipped - run.unreachable
        run.queued = int(await db.scalar(select(func.count()).select_from(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run.id, BroadcastDelivery.queued_until.isnot(None))) or 0)
        if channels:
            tried = (await db.execute(select(BroadcastDelivery.channel_results, BroadcastDelivery.queued_until).where(
                BroadcastDelivery.run_id == run.id,
                BroadcastDelivery.status.in_([DELIVERY_SENT, DELIVERY_FAILED, DELIVERY_QUEUED])))).all()
            run.channel_counts = eng.channel_counts(tried)

    @staticmethod
    def _settle_run(run):
        """A finished run's status after copies waiting for WhatsApp went out
        or fell back."""
        if run.error:
            return  # it stopped partway; its status says so
        if run.status in (RUN_SENT, RUN_PARTIALLY_SENT, RUN_FAILED):
            run.status = RUN_SENT if not run.failed else (
                RUN_FAILED if run.sent == 0 and not run.queued and run.to_send else RUN_PARTIALLY_SENT)

    async def _claim(self, db, d: BroadcastDelivery) -> bool:
        """Take a waiting WhatsApp copy so only one sender handles it (two
        inbound messages at once, or a message racing the fallback). Commits
        the claim; the caller puts the deadline back if sending fails."""
        res = await db.execute(update(BroadcastDelivery).where(
            BroadcastDelivery.id == d.id, BroadcastDelivery.queued_until.isnot(None))
            .values(queued_until=None).execution_options(synchronize_session=False))
        await db.commit()
        if (res.rowcount or 0) != 1:
            return False
        # The session keeps loaded state across commits: record what the row
        # now holds, so putting the deadline back is written.
        from sqlalchemy.orm.attributes import set_committed_value
        set_committed_value(d, "queued_until", None)
        return True

    async def _run_warnings(self, db, b, run, inputs, people) -> List[Dict[str, str]]:
        sendable = [p for p in people if p.status == DELIVERY_PENDING]
        unmatched = []
        if sendable and not b.run_as_recipient:
            for det in inputs.details or []:
                if not any(p.detail_rows.get(det["step_id"]) for p in sendable):
                    unmatched.append(det.get("title") or "details")
        prev = (await db.execute(select(BroadcastRun).where(
            BroadcastRun.broadcast_id == b.id, BroadcastRun.status.in_([RUN_SENT, RUN_PARTIALLY_SENT]))
            .order_by(BroadcastRun.created_at.desc()).limit(1))).scalars().first()
        current = {"to_send": run.to_send, "total": run.total, "not_sent": run.skipped + run.unreachable,
                   "columns": run.columns or [], "unmatched_details": unmatched,
                   "empty_shared": [t for t, rows in (inputs.shared or {}).items() if not rows]}
        previous = None if prev is None else {"to_send": prev.to_send, "total": prev.total,
                                              "not_sent": prev.skipped + prev.unreachable, "columns": prev.columns or []}
        return eng.run_warnings(current, previous)

    async def remake_samples(self, db, b, user, *, ai_prompt: Optional[str] = None, template: Optional[str] = None,
                             subject: Optional[str] = None) -> BroadcastRun:
        await self.require_role(db, b, user, "edit")
        if ai_prompt is not None or template is not None or subject is not None:
            msg = dict(b.message or {})
            if ai_prompt is not None:
                msg["ai_prompt"] = ai_prompt
            if template is not None:
                msg["template"] = template
            if subject is not None:
                msg["subject"] = subject
            org, _s = await self._org_and_settings(db, b.organization_id)
            b = await self.update(db, org, b, user, {"message": msg})
        return await self.start_run(db, b, user, trigger="manual")

    async def edit_delivery(self, db, d: BroadcastDelivery, user, *, subject: Optional[str], body: Optional[str]):
        b = await self.get(db, d.broadcast_id, d.organization_id)
        await self.require_role(db, b, user, "edit")
        run = await db.get(BroadcastRun, d.run_id)
        if run.status not in (RUN_SAMPLED, RUN_WAITING_APPROVAL, RUN_APPROVED):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "This run can no longer be edited.")
        if d.status not in (DELIVERY_DRAFTED, DELIVERY_PENDING, DELIVERY_FAILED):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "This message can't be edited.")
        if subject is not None:
            d.subject = eng.keep_minus_left(subject)[:300]
        if body is not None:
            body = eng.keep_minus_left(body)
            d.body = body
            d.short_body = eng.preview_line(body)
        d.edited, d.edited_by_user_id = True, str(user.id)
        # A hand edit is checked like a written message: empty means failed.
        self._settle(d, eng.run_checks(subject=d.subject or "", body=d.body or "", reachable=bool(d.channel)))
        await self._recount(db, run)
        await db.commit()
        await db.refresh(d)
        return d

    async def _is_personal(self, b) -> bool:
        return bool(b.recipients_step_id)

    async def _write_context(self, db, b) -> Dict[str, Any]:
        """What writing one delivery needs, loaded once per session."""
        org, settings = await self._org_and_settings(db, b.organization_id)
        from app.models.user import User
        author = await db.get(User, b.user_id)
        report = await self._report(db, b.report_id, b.organization_id)
        model = await self._model(db, b, org, settings, author) if (b.message or {}).get("ai_prompt") else None
        shared = {}
        for sid in b.shared_step_ids or []:
            t, _c, r = await self._step_rows_as_author(db, sid, report, author, org, settings, False)
            shared[t] = [eng.plain_row(x) for x in r[:200]]
        return {"org": org, "settings": settings, "author": author, "report": report, "model": model,
                "shared": shared, "locale": self._locale(settings)}

    async def _write_one(self, db, b, run, d: BroadcastDelivery, ctx: Dict[str, Any]):
        if b.recipients_step_id or b.run_as_recipient:
            await self.write_delivery(db, b, run, d, model=ctx["model"], settings=ctx["settings"],
                                      inputs_shared=ctx["shared"], locale=ctx["locale"],
                                      author=ctx["author"], report=ctx["report"], org=ctx["org"])
        else:
            d.status = DELIVERY_PENDING
            await self._write_same_message(db, b, run, [d], model=ctx["model"], settings=ctx["settings"],
                                           shared=ctx["shared"], locale=ctx["locale"], write_all=True)

    async def regenerate_delivery(self, db, d: BroadcastDelivery, user):
        b = await self.get(db, d.broadcast_id, d.organization_id)
        await self.require_role(db, b, user, "edit")
        run = await db.get(BroadcastRun, d.run_id)
        if run.status not in (RUN_SAMPLED, RUN_WAITING_APPROVAL, RUN_APPROVED):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "This run can no longer be edited.")
        d.edited = False
        await self._write_one(db, b, run, d, await self._write_context(db, b))
        await self._recount(db, run)
        await db.commit()
        await db.refresh(d)
        return d

    async def write_preview(self, db, d: BroadcastDelivery, user) -> BroadcastDelivery:
        """Write one not-yet-written message so it can be previewed; a message
        already written (or edited) is returned as it is."""
        b = await self.get(db, d.broadcast_id, d.organization_id)
        await self.require_role(db, b, user, "edit")
        if d.status != DELIVERY_PENDING:
            return d
        return await self.regenerate_delivery(db, d, user)

    async def leave_out(self, db, d: BroadcastDelivery, user, *, out: bool = True) -> BroadcastDelivery:
        """Take one person out of this run before it is approved, or put them
        back. Kept when the run is replaced by a newer one (new samples, fresh
        data); a later scheduled run includes them again."""
        b = await self.get(db, d.broadcast_id, d.organization_id)
        await self.require_role(db, b, user, "edit")
        run = await db.get(BroadcastRun, d.run_id)
        if run is None or run.status not in (RUN_SAMPLED, RUN_WAITING_APPROVAL):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "Only a run waiting for review can change who it goes to.")
        if out:
            if d.status in (DELIVERY_SKIPPED, DELIVERY_UNREACHABLE, DELIVERY_SENT):
                raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "This person is not in the send.")
            if d.status != DELIVERY_LEFT_OUT:
                d.status = DELIVERY_LEFT_OUT
                d.skip_reason = f"Left out by {getattr(user, 'name', None) or getattr(user, 'email', None) or 'a reviewer'}"
        else:
            if d.status != DELIVERY_LEFT_OUT:
                return d
            d.skip_reason = None
            if d.body:
                self._settle(d, d.checks or eng.run_checks(subject=d.subject or "", body=d.body, reachable=bool(d.channel)))
            else:
                d.status = DELIVERY_PENDING
        await self._recount(db, run)
        await db.commit()
        await db.refresh(d)
        return d

    # ── previews for the whole run ───────────────────────────────────────

    async def delivery_counts(self, db, run) -> Dict[str, int]:
        rows = (await db.execute(select(BroadcastDelivery.status, func.count()).where(
            BroadcastDelivery.run_id == run.id).group_by(BroadcastDelivery.status))).all()
        c = {st: n for st, n in rows}
        edited = await db.scalar(select(func.count()).select_from(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run.id, BroadcastDelivery.edited.is_(True))) or 0
        not_sent = sum(c.get(st, 0) for st in DELIVERY_HELD)
        queued = await db.scalar(select(func.count()).select_from(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run.id, BroadcastDelivery.queued_until.isnot(None))) or 0
        return {
            "queued": int(queued),
            "all": sum(c.values()) - not_sent, "ready": c.get(DELIVERY_DRAFTED, 0),
            "failed": c.get(DELIVERY_FAILED, 0),
            "pending": c.get(DELIVERY_PENDING, 0), "sent": c.get(DELIVERY_SENT, 0),
            "edited": int(edited), "not_sent": not_sent, "left_out": c.get(DELIVERY_LEFT_OUT, 0),
        }

    async def write_estimate(self, db, b, run) -> Optional[Dict[str, Any]]:
        """Rough cost of writing the rest, from what this run's messages cost
        so far. None when no model writes the messages."""
        if not (b.message or {}).get("ai_prompt"):
            return None
        from app.models.llm_usage_record import LLMUsageRecord
        remaining = int(await db.scalar(select(func.count()).select_from(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run.id, BroadcastDelivery.status == DELIVERY_PENDING)) or 0)
        written = int(await db.scalar(select(func.count()).select_from(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run.id, BroadcastDelivery.edited.is_(False),
            BroadcastDelivery.status.in_([DELIVERY_DRAFTED, DELIVERY_FAILED]))) or 0)
        spent = float(await db.scalar(select(func.coalesce(func.sum(LLMUsageRecord.total_cost_usd), 0)).where(
            LLMUsageRecord.scope == "broadcast", LLMUsageRecord.scope_ref_id == str(b.id),
            LLMUsageRecord.created_at >= run.created_at)) or 0)
        per = spent / written if written and spent else None
        personal = bool(b.recipients_step_id or b.run_as_recipient)
        return {"remaining": remaining, "per_message_usd": per,
                "total_usd": (per * remaining if personal else per) if per is not None else None,
                "calls": remaining if personal else min(1, remaining)}

    def prewriting(self, run_id: str) -> bool:
        t = _PREWRITE_TASKS.get(str(run_id))
        return bool(t is not None and not t.done())

    async def start_prewrite(self, db, run, user) -> bool:
        """Write every not-yet-written message in the background, for review.
        Nothing is sent; approving stops it and sends as usual."""
        b = await self.get(db, run.broadcast_id, run.organization_id)
        await self.require_role(db, b, user, "edit")
        if run.status not in (RUN_SAMPLED, RUN_WAITING_APPROVAL):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "Only a run waiting for review can write previews.")
        rid = str(run.id)
        if self.prewriting(rid):
            return False
        self.launch_prewrite(rid)
        return True

    def launch_prewrite(self, rid: str):
        from app.core.fire_and_forget import spawn
        import contextvars
        task = spawn(self._prewrite(rid), context=contextvars.Context())
        _PREWRITE_TASKS[rid] = task
        task.add_done_callback(lambda _t: _PREWRITE_TASKS.pop(rid, None) if _PREWRITE_TASKS.get(rid) is _t else None)
        return task

    async def stop_prewrite(self, run_id: str):
        t = _PREWRITE_TASKS.pop(str(run_id), None)
        if t is not None and not t.done():
            t.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(t), 5)
            except BaseException:  # noqa: BLE001  (cancelled or timed out)
                pass

    async def _prewrite(self, run_id: str):
        from app.dependencies import async_session_maker
        async with async_session_maker() as db:
            run = await db.get(BroadcastRun, str(run_id))
            if run is None:
                return
            b = await db.get(Broadcast, run.broadcast_id)
            bid = str(b.id)
            ids = [i for (i,) in (await db.execute(select(BroadcastDelivery.id).where(
                BroadcastDelivery.run_id == run.id, BroadcastDelivery.status == DELIVERY_PENDING)
                .order_by(BroadcastDelivery.position))).all()]
            if not ids:
                return
            if not (b.recipients_step_id or b.run_as_recipient):
                # Same message for everyone: one call writes them all.
                ctx = await self._write_context(db, b)
                rows = (await db.execute(select(BroadcastDelivery).where(BroadcastDelivery.id.in_(ids)))).scalars().all()
                await self._write_same_message(db, b, run, rows, model=ctx["model"], settings=ctx["settings"],
                                               shared=ctx["shared"], locale=ctx["locale"], write_all=True)
                await self._recount(db, run)
                await db.commit()
                return
        queue: asyncio.Queue = asyncio.Queue()
        for i in ids:
            queue.put_nowait(i)

        async def worker():
            async with async_session_maker() as wdb:
                wb = await wdb.get(Broadcast, bid)
                ctx = await self._write_context(wdb, wb)
                while True:
                    try:
                        did = queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
                    status = await wdb.scalar(select(BroadcastRun.status).where(BroadcastRun.id == str(run_id)))
                    if status not in (RUN_SAMPLED, RUN_WAITING_APPROVAL):
                        return  # approved, cancelled or replaced: stop
                    d = await wdb.get(BroadcastDelivery, did)
                    await wdb.refresh(d)
                    if d.status != DELIVERY_PENDING:
                        continue
                    wrun = await wdb.get(BroadcastRun, str(run_id))
                    try:
                        await self._write_one(wdb, wb, wrun, d, ctx)
                        await self._recount(wdb, wrun)
                        await wdb.commit()
                    except Exception:  # noqa: BLE001
                        logger.exception("broadcast %s: preview write failed for %s", bid, did)
                        await wdb.rollback()

        try:
            await asyncio.gather(*(worker() for _ in range(PREWRITE_CONCURRENCY)))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("broadcast run %s: writing previews failed", run_id)

    async def send_test(self, db, b, user, delivery_id: Optional[str] = None) -> Dict[str, Any]:
        """Send one sample's text to the person asking, on the broadcast's channels."""
        await self.require_role(db, b, user, "edit")
        run = await self.latest_run(db, b)
        if run is None:
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "Make samples first.")
        q = select(BroadcastDelivery).where(BroadcastDelivery.run_id == run.id,
                                            BroadcastDelivery.status == DELIVERY_DRAFTED)
        if delivery_id:
            q = q.where(BroadcastDelivery.id == str(delivery_id))
        d = (await db.execute(q.order_by(BroadcastDelivery.position))).scalars().first()
        if d is None:
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "No written sample to send.")
        org, settings = await self._org_and_settings(db, b.organization_id)
        results: Dict[str, str] = {}
        errors: Dict[str, str] = {}
        subject = f"[Test] {d.subject}"
        body = f"{d.body}\n\n— Test of “{b.title}” as {d.display_name or d.recipient_key}"
        chans = b.channels or []

        # Each channel on its own: a provider error on one (SMTP, the
        # WhatsApp API) used to fail the whole request as a bare 500, so the
        # panel said "Something went wrong" without saying which channel.
        async def attempt(channel: str, send) -> None:
            try:
                status, error = await send()
            except Exception as e:  # noqa: BLE001
                logger.exception("broadcast test: %s failed for broadcast %s", channel, b.id)
                status, error = "failed", (str(e) or e.__class__.__name__)[:300]
            results[channel] = status or "failed"
            if error:
                errors[channel] = str(error)[:300]

        async def in_app():
            await self._notify(db, b.organization_id, [str(user.id)], type="broadcast_test", title=subject,
                               body=(d.short_body or "")[:300], link=f"/broadcasts/deliveries/{d.id}/open?test=1",
                               group_key=f"broadcast-test:{d.id}:{_now().timestamp()}", actor=None)
            return "sent", None

        async def email():
            if not user.email:
                return "no_address", None
            if not await self.email_available(db, b.organization_id):
                return "no_smtp", None
            r = await self._send_email(db, b, org, d, to=user.email, subject=subject, body=body, test=True)
            return r.get("status"), r.get("error")

        async def slack():
            _pl, mapping = await self._slack_mapping(db, b.organization_id, user.id)
            if mapping is None:
                return "not_linked", None
            ts = await self._send_slack(db, b, d, mapping, f"*{subject}*\n{body}")
            return ("sent" if ts else "failed"), None

        async def whatsapp():
            platform, mapping = await self._whatsapp_mapping(db, b.organization_id, user.id)
            if mapping is None:
                return "not_linked", None
            if not eng.in_whatsapp_window(mapping.last_inbound_at, _now()):
                # A test is not queued: write to the bot, then test again.
                return "outside_window", None
            ok = await self._send_whatsapp(platform, mapping, d, subject=subject, body=body)
            return ("sent" if ok else "failed"), None

        for channel, send in ((CHANNEL_IN_APP, in_app), (CHANNEL_EMAIL, email),
                              (CHANNEL_SLACK, slack), (CHANNEL_WHATSAPP, whatsapp)):
            if channel in chans:
                await attempt(channel, send)
        return {"delivery_id": d.id, "results": results, "errors": errors}

    async def latest_run(self, db, b) -> Optional[BroadcastRun]:
        return (await db.execute(select(BroadcastRun).where(BroadcastRun.broadcast_id == b.id)
                                 .order_by(BroadcastRun.created_at.desc()).limit(1))).scalars().first()

    async def review_facts(self, db, b, run, rows: Sequence[BroadcastDelivery]) -> Dict[str, Any]:
        """What an approver needs on the card without opening the panel: who
        gets it, whether the samples passed their checks, how many approvals
        the send takes, and how old the data is."""
        _, settings = await self._org_and_settings(db, b.organization_id)
        second = int(_cfg(settings, "broadcast_second_approver_above", 100) or 0)
        held = DELIVERY_HELD
        going = [d for d in rows if d.status not in held]
        samples = [d for d in rows if d.is_sample and d.status not in held]
        failed = [d for d in samples if not eng.sample_usable(d.status, d.subject, d.body, d.checks)]
        return {
            "recipients_preview": [{"name": d.display_name or d.recipient_key, "email": d.email, "channel": d.channel}
                                   for d in going[:8]],
            "approvals_required": 2 if second and run.to_send > second else 1,
            "approvals": len([a for a in (run.approvals or []) if a.get("user_id")]),
            "samples_passed": sum(1 for d in samples if eng.sample_usable(d.status, d.subject, d.body, d.checks)
                                  and eng.checks_ok(d.checks)),
            "samples_total": len(samples),
            "samples_failed": len(failed),
            "failure": (failed[0].error or ("Not written yet" if failed[0].status == DELIVERY_PENDING
                                            else "The message is empty")) if failed else None,
            "model": await self._model_label(db, b),
            "data_at": run.data_at.isoformat() if run.data_at else None,
            "run_as_recipient": bool(b.run_as_recipient),
            "blocked": no_recipients_reason(b, run),
            "blocked_code": no_recipients_code(b, run),
            "warnings": list(run.warnings or []),
        }

    async def _sent_last_day(self, db, organization_id) -> int:
        return int(await db.scalar(select(func.count()).select_from(BroadcastDelivery).where(
            BroadcastDelivery.organization_id == str(organization_id), BroadcastDelivery.status == DELIVERY_SENT,
            BroadcastDelivery.sent_at >= _now() - timedelta(days=1))) or 0)

    async def approve(self, db, run: BroadcastRun, user, *, send_at: Optional[datetime] = None,
                      refresh: bool = False) -> BroadcastRun:
        b = await self.get(db, run.broadcast_id, run.organization_id)
        # A long-lived session (the agent's, while its card waits for review)
        # may hold copies from before the panel remade samples.
        await db.refresh(b)
        await db.refresh(run)
        org, settings = await self._org_and_settings(db, b.organization_id)
        if not _cfg(settings, "enable_broadcasts", True):
            raise AppError.forbidden(ErrorCode.BROADCASTS_DISABLED, "Broadcasts are turned off for this organization.")
        if not await self.can_approve(db, b, user):
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "Approving a send needs the send-broadcasts permission and edit access.")
        if run.status not in (RUN_SAMPLED, RUN_WAITING_APPROVAL, RUN_APPROVED):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, f"This run is {run.status}; it can't be approved.")
        if run.version != b.version:
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "The broadcast changed after these samples; make new samples.")
        if b.status == STATUS_PAUSED and run.trigger == "scheduled":
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "The broadcast is paused.")
        if refresh or (run.data_at and _now() - run.data_at > STALE_DATA and run.status == RUN_WAITING_APPROVAL):
            if not refresh:
                raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "The data is more than 6 hours old: refresh and send.")
            new = await self.start_run(db, b, user, trigger="refresh", keep_edits_from=[run], fresh=True)
            return await self.approve(db, new, user, send_at=send_at)
        if not run.to_send:
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, f"{NO_RECIPIENTS} {no_recipients_reason(b, run)}")
        samples = (await db.execute(select(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run.id, BroadcastDelivery.is_sample.is_(True),
            BroadcastDelivery.status.notin_(DELIVERY_HELD)))).scalars().all()
        failed_previews = await db.scalar(select(func.count()).select_from(BroadcastDelivery).where(
            BroadcastDelivery.run_id == run.id, BroadcastDelivery.status == DELIVERY_FAILED)) or 0
        if failed_previews or any(not eng.sample_usable(d.status, d.subject, d.body, d.checks) for d in samples):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE,
                                       "Some messages could not be written. Try them again before approving.")
        cap = int(_cfg(settings, "broadcast_max_per_day", 2000) or 2000)
        if await self._sent_last_day(db, b.organization_id) + run.to_send > cap:
            raise AppError.bad_request(ErrorCode.BROADCAST_LIMIT, f"This send would pass the organization's limit of {cap} broadcast messages per day.")
        approvals = list(run.approvals or [])
        if not any(a.get("user_id") == str(user.id) for a in approvals):
            approvals.append({"user_id": str(user.id), "at": _now().isoformat()})
        run.approvals = approvals
        second = int(_cfg(settings, "broadcast_second_approver_above", 100) or 0)
        if second and run.to_send > second and len(approvals) < 2:
            run.status = RUN_WAITING_APPROVAL
            run.expires_at = run.expires_at or _now() + PENDING_TTL
            await db.commit()
            await self._notify_approvers(db, b, run, exclude=[str(user.id)],
                                         title=f"“{b.title}” to {run.to_send} people needs a second approver")
            await db.refresh(run)
            return run
        # Sending writes whatever is left; the preview writer must not race it.
        await self.stop_prewrite(run.id)
        run.approved_by_user_id = str(user.id)
        run.approved_at = _now()
        run.error = None
        b.approved_version = b.version
        if b.status != STATUS_PAUSED:
            b.status = STATUS_ACTIVE
        b.consecutive_expired = 0
        window_ok = eng.in_send_window(_cfg(settings, "broadcast_send_window", ""), _now())
        if (send_at and send_at > _now()) or not window_ok:
            run.status = RUN_APPROVED
            run.send_at = send_at if send_at and send_at > _now() else None
            await db.commit()
        else:
            run.status = RUN_WRITING
            await db.commit()
            self.launch(run.id)
        await self._audit(db, b, user, "broadcast.approved", {"run_id": run.id, "to_send": run.to_send,
                                                               "send_at": send_at.isoformat() if send_at else None})
        await db.refresh(run)
        return run

    async def cancel_run(self, db, run, user):
        b = await self.get(db, run.broadcast_id, run.organization_id)
        await self.require_role(db, b, user, "edit")
        if run.status not in (RUN_SAMPLED, RUN_WAITING_APPROVAL, RUN_APPROVED):
            raise AppError.bad_request(ErrorCode.BROADCAST_RUN_STATE, "Only a run that has not started sending can be cancelled.")
        run.status, run.finished_at = RUN_CANCELLED, _now()
        await db.commit()

    def launch(self, run_id: str):
        from app.core.fire_and_forget import spawn
        import contextvars
        task = spawn(self.execute(run_id), context=contextvars.Context())
        _RUN_TASKS[str(run_id)] = task
        task.add_done_callback(lambda _t: _RUN_TASKS.pop(str(run_id), None))
        return task

    async def wait(self, run_id: str, timeout: float = 120):
        t = _RUN_TASKS.get(str(run_id))
        if t is not None:
            await asyncio.wait_for(asyncio.shield(t), timeout)

    async def execute(self, run_id: str):
        """Background: write the remaining drafts, then send. Commits per
        delivery so progress is visible while it runs."""
        from app.dependencies import async_session_maker
        from app.models.user import User
        async with async_session_maker() as db:
            run = await db.get(BroadcastRun, str(run_id))
            if run is None:
                return
            try:
                b = await db.get(Broadcast, run.broadcast_id)
                org, settings = await self._org_and_settings(db, b.organization_id)
                author = await db.get(User, b.user_id)
                report = await self._report(db, b.report_id, b.organization_id)
                run.status = RUN_WRITING
                await db.commit()
                deliveries = (await db.execute(select(BroadcastDelivery).where(BroadcastDelivery.run_id == run.id)
                                               .order_by(BroadcastDelivery.position))).scalars().all()
                pending = [d for d in deliveries if d.status == DELIVERY_PENDING]
                if pending:
                    shared = {}
                    for sid in b.shared_step_ids or []:
                        t, _c, r = await self._step_rows_as_author(db, sid, report, author, org, settings, False)
                        shared[t] = [eng.plain_row(x) for x in r[:200]]
                    model = await self._model(db, b, org, settings, author) if (b.message or {}).get("ai_prompt") else None
                    if b.recipients_step_id or b.run_as_recipient:
                        for d in pending:
                            await self.write_delivery(db, b, run, d, model=model, settings=settings, inputs_shared=shared,
                                                      locale=self._locale(settings),
                                                      author=author, report=report, org=org)
                            await self._recount(db, run)
                            await db.commit()
                    else:
                        await self._write_same_message(db, b, run, pending, model=model, settings=settings,
                                                       shared=shared, locale=self._locale(settings), write_all=True)
                        await self._recount(db, run)
                        await db.commit()
                run.status = RUN_SENDING
                await db.commit()
                for i, d in enumerate(deliveries):
                    if d.status == DELIVERY_DRAFTED:
                        await self.deliver(db, b, org, settings, report, d)
                        await self._recount(db, run, channels=i % 25 == 0)
                        await db.commit()
                await self._recount(db, run, channels=True)
                run.status = RUN_SENT if not run.failed else (
                    RUN_FAILED if run.sent == 0 and not run.queued and run.to_send else RUN_PARTIALLY_SENT)
                run.finished_at = _now()
                b.consecutive_expired = 0
                await db.commit()
                await self._audit(db, b, None, "broadcast.sent", {"run_id": run.id, "sent": run.sent, "failed": run.failed})
            except Exception as e:  # noqa: BLE001
                logger.exception("broadcast run %s failed", run_id)
                await db.rollback()
                run = await db.get(BroadcastRun, str(run_id))
                run.status, run.error, run.finished_at = RUN_FAILED, str(e)[:1000], _now()
                await db.commit()

    # ── delivery ──────────────────────────────────────────────────────────

    def _base_url(self) -> str:
        try:
            from app.settings.config import settings
            return (settings.bow_config.base_url or "").rstrip("/")
        except Exception:  # noqa: BLE001
            return ""

    def open_link(self, d) -> str:
        return f"/broadcasts/deliveries/{d.id}/open"

    def panel_link(self, b) -> str:
        return f"/reports/{b.report_id}?broadcast={b.id}"

    def unsubscribe_token(self, delivery_id: str) -> str:
        from app.settings.config import settings
        key = (getattr(settings.bow_config, "encryption_key", None) or "bow").encode()
        return hmac.new(key, f"bcast-unsub:{delivery_id}".encode(), hashlib.sha256).hexdigest()[:32]

    async def deliver(self, db, b, org, settings, report, d: BroadcastDelivery):
        chans = (d.channel or "").split("+") if d.channel else []
        if d.user_id:
            await self._replace_waiting(db, d)
        results = dict(d.channel_results or {})
        ok_any = False
        wait_for_whatsapp = False
        for c in chans:
            try:
                if c == CHANNEL_IN_APP and d.user_id:
                    n = await self._notify(db, b.organization_id, [d.user_id], type="broadcast_message",
                                           title=d.subject or b.title, body=(d.short_body or d.body or "")[:400],
                                           link=self.open_link(d), group_key=f"broadcast:{d.id}", actor=None,
                                           source_id=d.id)
                    d.notification_id = n
                    results[c] = {"status": "sent"}
                    ok_any = True
                elif c == CHANNEL_EMAIL and d.email:
                    r = await self._send_email(db, b, org, d, to=d.email, subject=d.subject or b.title, body=d.body or "")
                    results[c] = r
                    ok_any = ok_any or r.get("status") == "sent"
                elif c == CHANNEL_SLACK and d.user_id:
                    _pl, mapping = await self._slack_mapping(db, b.organization_id, d.user_id)
                    if mapping is None:
                        results[c] = {"status": "failed", "error": "Slack account not linked"}
                        continue
                    link = f"{self._base_url()}{self.open_link(d)}"
                    ts = await self._send_slack(db, b, d, mapping, f"*{d.subject}*\n{d.body}\n\n<{link}|Ask a follow-up question>")
                    results[c] = {"status": "sent" if ts else "failed"}
                    if ts:
                        d.slack_ts = ts
                        ok_any = True
                elif c == CHANNEL_WHATSAPP and d.user_id:
                    platform, mapping = await self._whatsapp_mapping(db, b.organization_id, d.user_id)
                    if mapping is None:
                        results[c] = {"status": "failed", "error": "WhatsApp account not linked"}
                        continue
                    if not eng.in_whatsapp_window(mapping.last_inbound_at, _now()):
                        # WhatsApp refuses free text outside the window: wait
                        # for the person to write (flush_whatsapp) or fall back.
                        results[c] = {"status": "queued"}
                        wait_for_whatsapp = True
                        continue
                    if await self._send_whatsapp(platform, mapping, d):
                        results[c] = {"status": "sent"}
                        d.whatsapp_sent_at = _now()
                        ok_any = True
                    else:
                        results[c] = {"status": "failed", "error": "WhatsApp did not accept the message"}
            except Exception as e:  # noqa: BLE001
                logger.warning("broadcast: %s delivery failed: %s", c, e)
                results[c] = {"status": "failed", "error": str(e)[:300]}
        d.channel_results = results
        if wait_for_whatsapp:
            d.queued_until = _now() + eng.whatsapp_wait(_cfg(settings, "broadcast_whatsapp_wait_days", eng.WHATSAPP_WAIT_DAYS))
            if ok_any:
                d.status, d.sent_at, d.error = DELIVERY_SENT, _now(), None
            else:
                d.status, d.error = DELIVERY_QUEUED, None
            return
        if ok_any:
            d.status, d.sent_at, d.error = DELIVERY_SENT, _now(), None
        else:
            d.status = DELIVERY_FAILED
            d.error = "; ".join(f"{k}: {v.get('error') or v.get('status')}" for k, v in results.items()) or "No channel"

    async def _send_whatsapp(self, platform, mapping, d: BroadcastDelivery, *, subject: Optional[str] = None,
                             body: Optional[str] = None) -> bool:
        """The message as WhatsApp text, then each file as a document."""
        from app.services.platform_adapters.adapter_factory import PlatformAdapterFactory
        adapter = PlatformAdapterFactory.create_adapter(platform)
        text = eng.whatsapp_text(subject if subject is not None else d.subject,
                                 body if body is not None else d.body)
        if not await adapter.send_dm(mapping.external_user_id, text):
            return False
        for a in d.attachments or []:
            if not (a.get("path") and os.path.exists(a["path"])):
                continue
            try:
                await adapter.send_file_in_dm(mapping.external_user_id, a["path"], a["filename"])
            except Exception:  # noqa: BLE001
                logger.warning("broadcast: whatsapp attachment failed")
        return True

    async def _replace_waiting(self, db, d: BroadcastDelivery):
        """A newer run of the same broadcast replaces this person's copy still
        waiting for WhatsApp: they get the latest message, not a backlog."""
        older = (await db.execute(select(BroadcastDelivery).where(
            BroadcastDelivery.broadcast_id == d.broadcast_id, BroadcastDelivery.user_id == d.user_id,
            BroadcastDelivery.queued_until.isnot(None), BroadcastDelivery.run_id != d.run_id))).scalars().all()
        runs = set()
        for o in older:
            if not await self._claim(db, o):
                continue  # they wrote just now and it went out
            o.queued_until = None
            o.channel_results = {**(o.channel_results or {}), CHANNEL_WHATSAPP: {"status": "replaced"}}
            if o.status == DELIVERY_QUEUED:
                o.status, o.skip_reason = DELIVERY_SKIPPED, "Replaced by a newer run before they wrote on WhatsApp"
            runs.add(o.run_id)
        for rid in runs:
            r = await db.get(BroadcastRun, rid)
            if r is not None:
                await self._recount(db, r, channels=True)

    async def flush_whatsapp(self, organization_id, user_id) -> int:
        """The person just wrote to the bot on WhatsApp, which opens the
        window: send every broadcast message waiting for it. Runs in its own
        session so nothing here can disturb the handling of their message.
        Returns how many went out."""
        from app.dependencies import async_session_maker
        async with async_session_maker() as db:
            waiting = (await db.execute(select(BroadcastDelivery).where(
                BroadcastDelivery.organization_id == str(organization_id), BroadcastDelivery.user_id == str(user_id),
                BroadcastDelivery.queued_until.isnot(None)).order_by(BroadcastDelivery.created_at))).scalars().all()
            if not waiting:
                return 0
            _org, settings = await self._org_and_settings(db, organization_id)
            if not _cfg(settings, "broadcast_allow_whatsapp", True):
                return 0  # turned off: they wait for the fallback
            platform, mapping = await self._whatsapp_mapping(db, organization_id, user_id)
            if mapping is None:
                return 0
            sent, runs = 0, set()
            for d in waiting:
                deadline = d.queued_until
                if not await self._claim(db, d):
                    continue  # another message or the fallback took it
                runs.add(d.run_id)
                try:
                    b = await db.get(Broadcast, d.broadcast_id)
                    if b is None or b.deleted_at is not None:
                        self._drop_waiting(d, "The broadcast was deleted")
                    elif await self._send_whatsapp(platform, mapping, d):
                        d.channel_results = {**(d.channel_results or {}), CHANNEL_WHATSAPP: {"status": "sent"}}
                        d.queued_until, d.whatsapp_sent_at = None, _now()
                        if d.status == DELIVERY_QUEUED:
                            d.status, d.sent_at, d.error = DELIVERY_SENT, _now(), None
                        sent += 1
                    else:
                        d.queued_until = deadline  # try again next time, or fall back
                except Exception as e:  # noqa: BLE001
                    logger.warning("broadcast: whatsapp flush of %s failed: %s", d.id, e)
                    d.queued_until = deadline  # never leave a claimed copy unowned
                await db.commit()
            for rid in runs:
                run = await db.get(BroadcastRun, rid)
                if run is not None:
                    await self._recount(db, run, channels=True)
                    self._settle_run(run)
            await db.commit()
            return sent

    @staticmethod
    def _drop_waiting(d: BroadcastDelivery, why: str):
        d.queued_until = None
        d.channel_results = {**(d.channel_results or {}), CHANNEL_WHATSAPP: {"status": "skipped", "error": why}}
        if d.status == DELIVERY_QUEUED:
            d.status, d.skip_reason = DELIVERY_SKIPPED, why

    async def fall_back(self, db, b, org, settings, d: BroadcastDelivery):
        """The WhatsApp copy waited its full time: send it by the broadcast's
        other external channel (email, Slack), or mark it not sent."""
        if b is None or b.deleted_at is not None:
            self._drop_waiting(d, "The broadcast was deleted")
            return
        why = "Did not write on WhatsApp within the wait"
        results = {**(d.channel_results or {}), CHANNEL_WHATSAPP: {"status": "expired", "error": why}}
        reached = False
        for c in b.channels or []:
            if c not in EXTERNAL_CHANNELS or c == CHANNEL_WHATSAPP or reached:
                continue
            try:
                if c == CHANNEL_EMAIL and d.email and _cfg(settings, "broadcast_allow_email", True):
                    r = await self._send_email(db, b, org, d, to=d.email, subject=d.subject or b.title, body=d.body or "")
                    results[c] = r
                    reached = r.get("status") == "sent"
                elif c == CHANNEL_SLACK and d.user_id and _cfg(settings, "broadcast_allow_slack", True):
                    _pl, mapping = await self._slack_mapping(db, b.organization_id, d.user_id)
                    if mapping is None:
                        continue
                    link = f"{self._base_url()}{self.open_link(d)}"
                    ts = await self._send_slack(db, b, d, mapping, f"*{d.subject}*\n{d.body}\n\n<{link}|Ask a follow-up question>")
                    results[c] = {"status": "sent" if ts else "failed"}
                    if ts:
                        d.slack_ts, reached = ts, True
            except Exception as e:  # noqa: BLE001
                logger.warning("broadcast: fallback %s failed: %s", c, e)
                results[c] = {"status": "failed", "error": str(e)[:300]}
        d.channel_results = results
        d.queued_until = None
        if reached and d.status == DELIVERY_QUEUED:
            d.status, d.sent_at, d.error = DELIVERY_SENT, _now(), None
        elif not reached and d.status == DELIVERY_QUEUED:
            d.status, d.error = DELIVERY_FAILED, f"{why}, and no other channel reached them"

    async def _email_platform(self, db, organization_id):
        from app.services.external_platform_service import ExternalPlatformService
        try:
            p = await ExternalPlatformService().get_platform_by_type(db, str(organization_id), "email")
            return p if p is not None and getattr(p, "is_active", False) else None
        except Exception:  # noqa: BLE001
            return None

    async def email_available(self, db, organization_id) -> bool:
        """Whether an email would actually go out for this organization: the
        same resolution _send_email uses (the org's AI mailbox, its own SMTP,
        then the instance's). With none, Email on a broadcast reached nobody
        while the card and the test said it was sent. Cached briefly: it is
        asked once per recipient."""
        import time
        from app.services.email_client_resolver import is_outbound_available
        key = str(organization_id)
        hit = _EMAIL_AVAILABLE.get(key)
        if hit and time.monotonic() - hit[1] < _EMAIL_AVAILABLE_TTL_S:
            return hit[0]
        platform = await self._email_platform(db, organization_id)
        ok = await is_outbound_available(db, key, "analyst" if platform is not None else "system")
        _EMAIL_AVAILABLE[key] = (ok, time.monotonic())
        return ok

    async def _send_email(self, db, b, org, d, *, to: str, subject: str, body: str, test: bool = False) -> Dict[str, Any]:
        from app.services.notification_service import NotificationService
        link = f"{self._base_url()}{self.open_link(d)}"
        platform = await self._email_platform(db, b.organization_id)
        footer = []
        if d.user_id:
            footer.append(f"Ask a follow-up question: {link}")
        if platform is not None:
            footer.append("Or reply to this email.")
        if d.user_id is None:
            unsub = f"{self._base_url()}/api/broadcasts/unsubscribe/{d.id}?t={self.unsubscribe_token(d.id)}"
            footer.append(f"Unsubscribe: {unsub}")
        text = body + ("\n\n—\n" + "\n".join(footer) if footer else "")
        domain = "bagofwords.local"
        if platform is not None:
            addr = ((getattr(platform, "config", None) or {}).get("from_address") or "")
            domain = addr.split("@")[-1] or domain
        message_id = f"<bcast-{d.id}{'-test' if test else ''}@{domain}>"
        attachments = [{"file": a["path"], "filename": a["filename"], "type": "application",
                        "subtype": "vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
                       for a in (d.attachments or []) if a.get("path") and os.path.exists(a["path"])]
        r = await NotificationService().send_custom_email(
            recipients=[to], subject=subject, body=text, attachments=attachments or None, retries=1,
            timeout=30, db=db, organization_id=str(b.organization_id),
            purpose="analyst" if platform is not None else "system", message_id=message_id)
        if r.status == "sent" and not test:
            d.external_message_id = message_id
        return {"status": r.status, "error": getattr(r, "error", None)}

    async def _send_slack(self, db, b, d, mapping, text: str) -> Optional[str]:
        from app.services.platform_adapters.adapter_factory import PlatformAdapterFactory
        platform, _m = await self._slack_mapping(db, b.organization_id, mapping.app_user_id if hasattr(mapping, "app_user_id") else d.user_id)
        if platform is None:
            from app.services.external_platform_service import ExternalPlatformService
            platform = await ExternalPlatformService().get_platform_by_type(db, str(b.organization_id), "slack")
        adapter = PlatformAdapterFactory.create_adapter(platform)
        if hasattr(adapter, "send_dm_with_ts"):
            ts = await adapter.send_dm_with_ts(mapping.external_user_id, text)
        else:
            ts = "sent" if await adapter.send_dm(mapping.external_user_id, text) else None
        if ts:
            for a in d.attachments or []:
                try:
                    await adapter.send_file_in_dm(mapping.external_user_id, a["path"], a["filename"])
                except Exception:  # noqa: BLE001
                    logger.warning("broadcast: slack attachment failed")
        return ts

    async def _notify(self, db, organization_id, user_ids, *, type, title, body=None, link=None,
                      group_key=None, actor=None, source_id=None) -> Optional[str]:
        from app.models.notification import SOURCE_BROADCAST
        from app.services.inbox_service import inbox_service
        try:
            rows = await inbox_service.notify_users(
                db, organization_id=str(organization_id), user_ids=[str(u) for u in user_ids],
                source=SOURCE_BROADCAST, type=type, title=title[:300], body=body, link=link,
                actor_user_id=str(actor.id) if actor is not None else None, source_id=source_id,
                group_key=group_key, dedup=True)
        except Exception:  # noqa: BLE001
            logger.exception("broadcast: notify failed")
            return None
        try:
            first = (rows or [None])[0]
            return str(first.id) if first is not None and getattr(first, "id", None) else None
        except Exception:  # noqa: BLE001
            return None

    async def approvers(self, db, b) -> List[str]:
        ids = [str(b.user_id)]
        groups_users = []
        for s in b.shares or []:
            if s.deleted_at is None and s.role == "edit":
                if s.user_id:
                    ids.append(str(s.user_id))
                elif s.group_id:
                    groups_users += await self._group_user_ids(db, b.organization_id, [s.group_id])
        out = []
        from app.models.user import User
        for uid in dict.fromkeys(ids + groups_users):
            u = await db.get(User, uid)
            if u is not None and await self.has_perm(db, u, b.organization_id, "send_broadcasts"):
                out.append(uid)
        return out

    async def _notify_approvers(self, db, b, run, *, title: str, exclude: Sequence[str] = ()):
        ids = [u for u in await self.approvers(db, b) if u not in exclude]
        if ids:
            body = f"{run.to_send} messages are written and waiting for review."
            await self._notify(db, b.organization_id, ids, type="broadcast_approval", title=title,
                               body=body, link=self.panel_link(b), group_key=f"broadcast-approval:{run.id}",
                               source_id=run.id)
            exp = run.expires_at.replace(tzinfo=None) if run.expires_at else None
            left = (exp - _now()) if exp else PENDING_TTL
            hours = max(1, round(left.total_seconds() / 3600))
            await self._email_users(db, b, ids, subject=title, lines=[
                body, "", f"Review and approve: {self._base_url()}{self.panel_link(b)}", "",
                f"Nothing is sent until it is approved. If nobody approves it within about {hours} hours, "
                "this run is not sent."])

    async def _email_users(self, db, b, user_ids: Sequence[str], *, subject: str, lines: Sequence[str]):
        """The same notice by email, for people who are not in the app when
        a run waits on them (the bell alone let runs expire unseen). Best
        effort: skipped when the organization has no outgoing email, sent in
        the background so an approval click does not wait on SMTP."""
        try:
            if getattr(b, "email_approvers", True) is False:
                return
            if not await self.email_available(db, b.organization_id):
                return
            from app.models.user import User
            to = []
            for uid in dict.fromkeys(str(u) for u in user_ids):
                u = await db.get(User, uid)
                if u is not None and getattr(u, "email", None):
                    to.append(u.email)
            if to:
                self._queue_notice_email(str(b.organization_id), to, subject, "\n".join(lines))
        except Exception:  # noqa: BLE001
            logger.exception("broadcast: approver email failed")

    def _queue_notice_email(self, organization_id: str, to: List[str], subject: str, text: str):
        from app.core.fire_and_forget import spawn
        import contextvars
        return spawn(self._send_notice_email(organization_id, to, subject, text), context=contextvars.Context())

    async def _send_notice_email(self, organization_id: str, to: List[str], subject: str, text: str):
        from app.dependencies import async_session_maker
        from app.services.notification_service import NotificationService
        async with async_session_maker() as db:
            for addr in to:  # one each: approvers don't see each other's address
                try:
                    r = await NotificationService().send_custom_email(
                        recipients=[addr], subject=subject[:300], body=text, retries=1, timeout=30,
                        db=db, organization_id=organization_id, purpose="system")
                    if r.status != "sent":
                        logger.warning("broadcast: approver email not sent: %s", getattr(r, "error", None))
                except Exception:  # noqa: BLE001
                    logger.exception("broadcast: approver email failed")

    # ── scheduling ────────────────────────────────────────────────────────

    async def fire_scheduled(self, broadcast_id: str):
        """A scheduled task fired (rerun-saved-code mode): rerun the steps,
        write every draft, then send (auto-send) or wait for approval."""
        from app.dependencies import async_session_maker
        from app.models.user import User
        async with async_session_maker() as db:
            b = await db.get(Broadcast, str(broadcast_id))
            if b is None or b.deleted_at is not None or b.status == STATUS_PAUSED:
                return None
            org, settings = await self._org_and_settings(db, b.organization_id)
            if not _cfg(settings, "enable_broadcasts", True):
                return None
            owner = await db.get(User, b.user_id)
            try:
                run = await self.start_run(db, b, owner, trigger="scheduled", write_all=True, fresh=True)
            except Exception as e:  # noqa: BLE001
                logger.warning("broadcast %s scheduled run failed: %s", broadcast_id, e)
                run = BroadcastRun(broadcast_id=b.id, organization_id=b.organization_id, version=b.version,
                                   trigger="scheduled", status=RUN_FAILED, error=str(e)[:1000], finished_at=_now())
                db.add(run)
                await db.commit()
                await self._notify(db, b.organization_id, [b.user_id], type="broadcast_failed",
                                   title=f"The scheduled run of “{b.title}” failed", body=str(e)[:300],
                                   link=self.panel_link(b), group_key=f"broadcast-failed:{run.id}")
                return run.id
            blocked = no_recipients_reason(b, run)
            if blocked:
                # Nothing to approve: say so instead of waiting for a review.
                run.status, run.error, run.finished_at = RUN_FAILED, f"{NO_RECIPIENTS} {blocked}", _now()
                await db.commit()
                await self._notify(db, b.organization_id, [b.user_id], type="broadcast_failed",
                                   title=f"“{b.title}” was not sent: no one to send to", body=blocked,
                                   link=self.panel_link(b), group_key=f"broadcast-failed:{run.id}")
                return run.id
            # Auto-send only when this run looks like the last one sent: any
            # warning, or any message that could not be written, waits for a person.
            second = int(_cfg(settings, "broadcast_second_approver_above", 100) or 0)
            looks_same = not run.warnings and not run.failed
            auto = (bool(_cfg(settings, "broadcast_allow_auto_send", False)) and b.auto_send
                    and b.approved_version == b.version and looks_same
                    and eng.in_send_window(_cfg(settings, "broadcast_send_window", ""), _now())
                    and not (second and run.to_send > second))
            if auto:
                run.status = RUN_WRITING
                run.approved_at = _now()
                run.approvals = [{"auto": True, "at": _now().isoformat()}]
                await db.commit()
                self.launch(run.id)
            else:
                run.status = RUN_WAITING_APPROVAL
                run.expires_at = _now() + PENDING_TTL
                await db.commit()
                why = (run.warnings or [{}])[0].get("text") if run.warnings else (
                    f"{run.failed} messages could not be written" if run.failed else None)
                title = (f"“{b.title}” needs a look before it sends: {why}" if why and b.auto_send
                         else f"“{b.title}” is ready to send to {run.to_send:,} people")
                await self._notify_approvers(db, b, run, title=title)
            return run.id

    async def tick(self):
        """Every minute: expire runs waiting too long (3 in a row pause the
        broadcast) and start approved runs whose time has come."""
        from app.dependencies import async_session_maker
        async with async_session_maker() as db:
            now = _now()
            expired = (await db.execute(select(BroadcastRun).where(
                BroadcastRun.status == RUN_WAITING_APPROVAL, BroadcastRun.expires_at.isnot(None),
                BroadcastRun.expires_at < now))).scalars().all()
            for r in expired:
                r.status, r.finished_at, r.error = RUN_EXPIRED, now, "Not approved in time"
                b = await db.get(Broadcast, r.broadcast_id)
                if b is not None:
                    b.consecutive_expired = (b.consecutive_expired or 0) + 1
                    if b.consecutive_expired >= MAX_CONSECUTIVE_EXPIRED and b.status != STATUS_PAUSED:
                        b.status = STATUS_PAUSED
                        paused = f"“{b.title}” was paused after {MAX_CONSECUTIVE_EXPIRED} runs nobody approved"
                        await self._notify(db, b.organization_id, [b.user_id], type="broadcast_paused",
                                           title=paused,
                                           link=self.panel_link(b), group_key=f"broadcast-paused:{b.id}:{r.id}")
                        await self._email_users(db, b, [b.user_id], subject=paused, lines=[
                            paused + ". Scheduled runs stop until it is resumed.", "",
                            f"Open it: {self._base_url()}{self.panel_link(b)}"])
            await db.commit()
            # WhatsApp copies that waited their full time go by the next channel.
            overdue = (await db.execute(select(BroadcastDelivery).where(
                BroadcastDelivery.queued_until.isnot(None), BroadcastDelivery.queued_until < now)
                .order_by(BroadcastDelivery.queued_until).limit(OVERDUE_PER_TICK))).scalars().all()
            orgs, runs = {}, set()
            for d in overdue:
                if not await self._claim(db, d):
                    continue  # they wrote just now and it went out on WhatsApp
                runs.add(d.run_id)
                try:
                    if d.organization_id not in orgs:
                        orgs[d.organization_id] = await self._org_and_settings(db, d.organization_id)
                    org, settings = orgs[d.organization_id]
                    await self.fall_back(db, await db.get(Broadcast, d.broadcast_id), org, settings, d)
                except Exception as e:  # noqa: BLE001
                    logger.warning("broadcast: whatsapp fallback of %s failed: %s", d.id, e)
                    d.queued_until = now + FALLBACK_RETRY  # try again shortly
                await db.commit()
            for rid in runs:
                run = await db.get(BroadcastRun, rid)
                if run is not None:
                    await self._recount(db, run, channels=True)
                    self._settle_run(run)
            await db.commit()
            due = (await db.execute(select(BroadcastRun).where(BroadcastRun.status == RUN_APPROVED))).scalars().all()
            for r in due:
                if r.send_at and r.send_at > now:
                    continue
                org, settings = await self._org_and_settings(db, r.organization_id)
                if not eng.in_send_window(_cfg(settings, "broadcast_send_window", ""), now):
                    continue
                r.status = RUN_WRITING
                await db.commit()
                self.launch(r.id)

    async def set_schedule(self, db, b, user, *, cron: Optional[str], mode: str = "saved") -> Broadcast:
        """Create, change or remove the scheduled task that fires this broadcast.
        mode 'saved' reruns saved code; 'agent' reruns the agent, which calls
        run_broadcast (always needs approval). Schedule edits don't bump the version."""
        await self.require_role(db, b, user, "edit")
        from app.models.scheduled_prompt import ScheduledPrompt
        from app.services.scheduled_prompt_service import ScheduledPromptService
        svc = ScheduledPromptService()
        if not cron:
            await self._remove_schedule(db, b)
            await db.refresh(b)
            return b
        from app.core.scheduler import validate_cron
        try:
            valid = validate_cron(cron) is not None
        except ValueError:
            valid = False
        if not valid:
            raise AppError.bad_request(ErrorCode.BROADCAST_INVALID, "Invalid schedule.")
        if mode == "agent":
            # It would redo the analysis in the conversation it was made in.
            from app.services.report_lifecycle import assert_live
            assert_live(await self._report(db, b.report_id, b.organization_id))
        sp = await db.get(ScheduledPrompt, b.scheduled_prompt_id) if b.scheduled_prompt_id else None
        content = (f"Redo the analysis for the broadcast “{b.title}” and call run_broadcast with broadcast_id "
                   f"{b.id} and the new recipients step." if mode == "agent" else f"Broadcast: {b.title}")
        if sp is None or sp.deleted_at is not None:
            sp = ScheduledPrompt(report_id=b.report_id, user_id=b.user_id, title=b.title,
                                 prompt={"content": content}, cron_schedule=cron, is_active=True)
            db.add(sp)
        sp.cron_schedule = cron
        sp.prompt = {"content": content}
        sp.title = b.title
        sp.is_active = True
        sp.target_type = "prompt" if mode == "agent" else "broadcast"
        sp.broadcast_id = b.id
        await db.flush()
        b.scheduled_prompt_id = sp.id
        await db.commit()
        await db.refresh(sp)
        await svc.sync_jobs([sp])
        await db.refresh(b)
        return b

    async def _remove_schedule(self, db, b):
        """Remove the broadcast's scheduled task, if any. Commits (the job goes
        after the row)."""
        from app.models.scheduled_prompt import ScheduledPrompt
        from app.services.scheduled_prompt_service import ScheduledPromptService
        sp = await db.get(ScheduledPrompt, b.scheduled_prompt_id) if b.scheduled_prompt_id else None
        if sp is not None:
            sp.is_active = False
            sp.deleted_at = _now()
        b.scheduled_prompt_id = None
        await db.commit()
        if sp is not None:
            await ScheduledPromptService().sync_jobs([sp])

    async def report_brief(self, db, b, user) -> Optional[Dict[str, Any]]:
        """The conversation the broadcast lives in, and whether this person can
        open it. A collaborator on the broadcast is not thereby a reader of its
        conversation: the report page is owner-only. The rules mirror what
        GET /reports/{id} lets through (permissions_decorator, owner_only +
        allow_public): the owner, a full admin, a collaborator on its project,
        or a report shared as public / internal / with this person."""
        from app.models.report import Report
        r = (await db.execute(select(Report).options(lazyload("*")).where(
            Report.id == str(b.report_id), Report.organization_id == str(b.organization_id),
            Report.deleted_at.is_(None)))).scalar_one_or_none()
        if r is None:
            return None
        return {"id": r.id, "title": r.title, "owner_id": r.user_id,
                "can_open": await self._can_open_report(db, r, user, b.organization_id)}

    async def _can_open_report(self, db, r, user, organization_id) -> bool:
        if str(r.user_id) == str(user.id):
            return True
        from app.core.permission_resolver import FULL_ADMIN, resolve_permissions
        resolved = await resolve_permissions(db, str(user.id), str(organization_id))
        if FULL_ADMIN in resolved.org_permissions:
            return True
        if not resolved.has_org_permission("view_reports"):
            return False
        if getattr(r, "project_id", None):
            from app.models.project import Project
            from app.services.project_service import project_service
            proj = (await db.execute(select(Project).options(lazyload("*")).where(
                Project.id == r.project_id, Project.organization_id == str(organization_id)))).scalar_one_or_none()
            if proj is not None and await project_service.user_can_view_project(db, user, proj):
                return True
        vis = getattr(r, "artifact_visibility", "none") or "none"
        if vis != "none":
            from app.services.dashboard_legacy import is_link_taken_over
            if await is_link_taken_over(db, r.id):
                vis = "none"
        if vis in ("public", "internal"):
            return True
        if vis == "shared":
            from app.models.report_share import ReportShare
            return bool(await db.scalar(select(ReportShare.id).where(
                ReportShare.report_id == r.id, ReportShare.user_id == str(user.id),
                ReportShare.share_type == "artifact", ReportShare.deleted_at.is_(None))))
        return False

    async def auto_send_on(self, db, b) -> bool:
        """The broadcast is set to send without approval and the org allows it.
        Whether one run does is decided in ``fire_scheduled``."""
        _, settings = await self._org_and_settings(db, b.organization_id)
        return bool(b.auto_send) and bool(_cfg(settings, "broadcast_allow_auto_send", False))

    async def schedule_of(self, db, b) -> Optional[Dict[str, Any]]:
        if not b.scheduled_prompt_id:
            return None
        from app.models.scheduled_prompt import ScheduledPrompt
        sp = await db.get(ScheduledPrompt, b.scheduled_prompt_id)
        if sp is None or sp.deleted_at is not None:
            return None
        tz = await self._org_timezone(db, b.organization_id)
        next_run = None
        try:
            nxt = _next_fire(sp, tz) if sp.is_active else None
            next_run = nxt.isoformat() if nxt else None
            if nxt is not None and not tz:
                tz = getattr(nxt.tzinfo, "key", None) or getattr(nxt.tzinfo, "zone", None) or nxt.tzname()
        except Exception:  # noqa: BLE001
            logger.debug("broadcast: next fire time unavailable", exc_info=True)
        return {"id": sp.id, "cron": sp.cron_schedule, "mode": "agent" if sp.target_type == "prompt" else "saved",
                "is_active": sp.is_active, "last_run_at": sp.last_run_at.isoformat() if sp.last_run_at else None,
                "next_run_at": next_run, "timezone": tz or "UTC"}

    async def _org_timezone(self, db, organization_id) -> Optional[str]:
        """The IANA timezone the schedule fires in (Settings → General), or None."""
        from app.models.organization_settings import OrganizationSettings
        cfg = (await db.execute(select(OrganizationSettings.config)
                                .where(OrganizationSettings.organization_id == organization_id))).scalar_one_or_none()
        tz = (cfg or {}).get("timezone") if isinstance(cfg, dict) else None
        return tz or None

    # ── replies ───────────────────────────────────────────────────────────

    async def delivery_for_recipient(self, db, delivery_id, user, organization_id) -> BroadcastDelivery:
        d = await self.get_delivery(db, delivery_id, organization_id)
        if d.user_id != str(user.id) or d.status != DELIVERY_SENT:
            # Editors may open any delivery from the panel.
            b = await self.get(db, d.broadcast_id, organization_id)
            if await self.role_for(db, b, user) is None:
                raise AppError.not_found(ErrorCode.BROADCAST_NOT_FOUND, "Message not found.")
        return d

    async def attach_to_report(self, db, d: BroadcastDelivery, report_id: str, user_id: Optional[str], channel: str):
        exists = await db.scalar(select(BroadcastDeliveryReport.id).where(
            BroadcastDeliveryReport.delivery_id == d.id, BroadcastDeliveryReport.report_id == str(report_id)))
        if exists:
            return
        db.add(BroadcastDeliveryReport(delivery_id=d.id, report_id=str(report_id), user_id=user_id, channel=channel))
        await db.commit()

    async def attach_recent_whatsapp(self, organization_id, user_id: str, report_id: str) -> Optional[str]:
        """The person's latest broadcast message sent to them on WhatsApp in
        the last 24 hours, attached to the WhatsApp conversation their reply
        lands in (WhatsApp has no threads to match a reply on). Its own
        session, so a failure can't spoil the caller's."""
        from app.dependencies import async_session_maker
        since = _now() - eng.WHATSAPP_WINDOW
        async with async_session_maker() as db:
            d = (await db.execute(select(BroadcastDelivery).where(
                BroadcastDelivery.organization_id == str(organization_id), BroadcastDelivery.user_id == str(user_id),
                BroadcastDelivery.whatsapp_sent_at.isnot(None), BroadcastDelivery.whatsapp_sent_at >= since)
                .order_by(BroadcastDelivery.whatsapp_sent_at.desc()).limit(1))).scalars().first()
            if d is None:
                return None
            await self.attach_to_report(db, d, report_id, user_id, CHANNEL_WHATSAPP)
            await db.commit()
            return d.id

    async def reports_for_delivery(self, db, delivery_id, user_id) -> List[str]:
        rows = await db.execute(select(BroadcastDeliveryReport.report_id).where(
            BroadcastDeliveryReport.delivery_id == str(delivery_id), BroadcastDeliveryReport.user_id == str(user_id),
            BroadcastDeliveryReport.deleted_at.is_(None)).order_by(BroadcastDeliveryReport.created_at.desc()))
        return [str(r[0]) for r in rows.all()]

    async def delivery_for_report(self, db, report_id) -> Optional[BroadcastDelivery]:
        did = await db.scalar(select(BroadcastDeliveryReport.delivery_id).where(
            BroadcastDeliveryReport.report_id == str(report_id), BroadcastDeliveryReport.deleted_at.is_(None)).limit(1))
        return await db.get(BroadcastDelivery, did) if did else None

    async def message_for_report(self, db, report_id, user) -> Optional[Dict[str, Any]]:
        """What the recipient's follow-up conversation shows of the message it
        started from. Nobody but the recipient sees it, even on a shared report."""
        from app.models.user import User
        d = await self.delivery_for_report(db, report_id)
        if d is None or d.deleted_at is not None or d.user_id != str(user.id):
            return None
        b = await db.get(Broadcast, d.broadcast_id)
        sender = await db.get(User, b.user_id) if b and b.user_id else None
        return {
            "id": d.id, "subject": d.subject, "short_body": d.short_body, "body": d.body,
            "sent_at": d.sent_at.isoformat() if d.sent_at else None,
            "attachments": [{"filename": a.get("filename"), "rows": a.get("rows")} for a in (d.attachments or [])],
            "broadcast": {"id": b.id, "title": b.title} if b else None,
            "sender": {"name": sender.name, "email": sender.email} if sender else None,
        }

    async def match_reply(self, db, organization_id, platform_type: str, thread_ts: Optional[str]) -> Optional[BroadcastDelivery]:
        if not thread_ts:
            return None
        col = BroadcastDelivery.slack_ts if platform_type == "slack" else BroadcastDelivery.external_message_id
        ts = thread_ts.strip()
        cands = [ts] if platform_type == "slack" else list({ts, ts.strip("<>"), f"<{ts.strip('<>')}>"})
        return (await db.execute(select(BroadcastDelivery).where(
            BroadcastDelivery.organization_id == str(organization_id), col.in_(cands),
            BroadcastDelivery.status == DELIVERY_SENT))).scalars().first()

    async def unsubscribe(self, db, delivery_id: str, token: str) -> bool:
        # As bytes: compare_digest refuses a str with non-ASCII characters,
        # which a mail client that re-encodes links can produce.
        if not hmac.compare_digest(self.unsubscribe_token(delivery_id).encode(), (token or "").encode("utf-8", "replace")):
            return False
        d = await db.get(BroadcastDelivery, str(delivery_id))
        if d is None or not d.email:
            return False
        b = await db.get(Broadcast, d.broadcast_id)
        emails = set(b.unsubscribed_emails or [])
        emails.add(d.email.lower())
        b.unsubscribed_emails = sorted(emails)
        await db.commit()
        return True

    # ── audit ────────────────────────────────────────────────────────────

    async def _audit(self, db, b, user, action, details):
        try:
            from app.ee.audit.service import audit_service
            await audit_service.log(db=db, organization_id=str(b.organization_id), action=action,
                                    user_id=str(user.id) if user is not None else None,
                                    resource_type="broadcast", resource_id=str(b.id), details=details)
        except Exception:  # noqa: BLE001
            logger.debug("broadcast audit failed", exc_info=True)


broadcast_service = BroadcastService()
