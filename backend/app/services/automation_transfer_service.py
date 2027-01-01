"""Handing an automation to a new owner: a trigger, a watch, or a shared scheduled task.

An automation runs as its owner, on their access and quota, so a transfer
changes nothing until the new owner accepts it. Asking is open to the owner
and to any full admin (so a trigger whose owner left can be recovered).

On accept, a trigger is re-checked against the new owner: agents, folders,
project and model they cannot use are dropped (and listed on the transfer),
the URL and secret stay the same unless the request asked for a new secret,
and earlier runs stay with whoever they ran as.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.automation_share import AUTOMATION_SCHEDULED_TASK, AUTOMATION_TRIGGER, AUTOMATION_WATCH
from app.models.automation_transfer import (
    TRANSFER_ACCEPTED, TRANSFER_CANCELLED, TRANSFER_DECLINED, TRANSFER_PENDING, AutomationTransfer,
)
from app.models.organization import Organization
from app.models.user import User

logger = logging.getLogger(__name__)

TYPES = (AUTOMATION_TRIGGER, AUTOMATION_SCHEDULED_TASK, AUTOMATION_WATCH)


async def cancel_pending(db: AsyncSession, automation_type: str, automation_id: str, organization_id: str) -> None:
    """The automation is gone or changed hands another way: open requests lapse."""
    for t in (await db.execute(
        select(AutomationTransfer).where(
            AutomationTransfer.organization_id == str(organization_id),
            AutomationTransfer.automation_type == automation_type,
            AutomationTransfer.automation_id == str(automation_id),
            AutomationTransfer.status == TRANSFER_PENDING,
        )
    )).scalars().all():
        t.status = TRANSFER_CANCELLED
        t.decided_at = datetime.utcnow()


def _name(user: Optional[User]) -> Optional[str]:
    return (user.name or user.email) if user is not None else None


class AutomationTransferService:

    # ── the automation ──

    async def _load(self, db, automation_type: str, automation_id: str, organization: Organization):
        """(row, current owner id, display name), or 404."""
        if automation_type == AUTOMATION_TRIGGER:
            from app.models.webhook import Webhook
            wh = (await db.execute(select(Webhook).where(
                Webhook.id == str(automation_id), Webhook.organization_id == str(organization.id),
                Webhook.report_id.is_(None), Webhook.deleted_at.is_(None),
            ))).scalar_one_or_none()
            if wh is None:
                raise HTTPException(status_code=404, detail="Trigger not found")
            return wh, str(wh.user_id), wh.name
        if automation_type == AUTOMATION_SCHEDULED_TASK:
            from app.models.shared_scheduled_task import SharedScheduledTask
            task = (await db.execute(select(SharedScheduledTask).where(
                SharedScheduledTask.id == str(automation_id),
                SharedScheduledTask.organization_id == str(organization.id),
                SharedScheduledTask.deleted_at.is_(None),
            ))).scalar_one_or_none()
            if task is None:
                raise HTTPException(status_code=404, detail="Shared scheduled task not found")
            return task, (str(task.created_by) if task.created_by else None), task.title
        if automation_type == AUTOMATION_WATCH:
            from app.models.watch import Watch
            from app.services.watch_service import shared_watch_of
            w = (await db.execute(select(Watch).where(
                Watch.id == str(automation_id), Watch.organization_id == str(organization.id),
                Watch.deleted_at.is_(None), Watch.is_draft.is_(False),
            ))).scalar_one_or_none()
            shared = await shared_watch_of(db, w) if w is not None else None
            # A copy of a shared watch is not its person's to hand over.
            if w is None or (shared is not None and str(shared.created_by) != str(w.user_id)):
                raise HTTPException(status_code=404, detail="Watch not found")
            return w, str(w.user_id), w.title
        raise HTTPException(status_code=400, detail="automation_type must be 'trigger', 'scheduled_task' or 'watch'")

    async def _may_hand_over(self, db, automation_type, row, owner_id, user: User, organization) -> bool:
        from app.services.shared_scheduled_task_service import is_full_admin, is_owner
        if await is_full_admin(db, user, str(organization.id)):
            return True
        if automation_type in (AUTOMATION_TRIGGER, AUTOMATION_WATCH):
            return owner_id == str(user.id)
        return await is_owner(db, row, user)

    async def _check_target(self, db, automation_type, row, target: Optional[User], organization) -> None:
        from app.core.permission_resolver import principal_can_act_in_org
        from app.services.shared_scheduled_task_service import is_full_admin

        if target is None or not await principal_can_act_in_org(db, target, str(organization.id)):
            raise HTTPException(status_code=400, detail="The new owner must be an active member of this organization")
        # Sharing is an admin's act: whatever is shared needs an admin owner.
        shared = (automation_type == AUTOMATION_SCHEDULED_TASK
                  or (automation_type == AUTOMATION_WATCH and row.template_id is not None)
                  or (getattr(row, "visibility", "private") or "private") != "private")
        if shared and not await is_full_admin(db, target, str(organization.id)):
            raise HTTPException(status_code=400, detail="Only an admin can own something that is shared. Stop sharing it first, or pick an admin.")

    # ── requests ──

    async def request(self, db, data, user: User, organization: Organization) -> dict:
        row, owner_id, _ = await self._load(db, data.automation_type, data.automation_id, organization)
        if not await self._may_hand_over(db, data.automation_type, row, owner_id, user, organization):
            # The same answer as a missing one: no existence leak.
            raise HTTPException(status_code=404, detail="Not found")
        if str(data.to_user_id) == owner_id:
            raise HTTPException(status_code=400, detail="They already own it")
        target = await db.get(User, str(data.to_user_id))
        await self._check_target(db, data.automation_type, row, target, organization)
        await cancel_pending(db, data.automation_type, str(row.id), str(organization.id))
        t = AutomationTransfer(
            organization_id=str(organization.id), automation_type=data.automation_type,
            automation_id=str(row.id), from_user_id=owner_id, to_user_id=str(target.id),
            requested_by=str(user.id), status=TRANSFER_PENDING,
            rotate_secret=bool(data.rotate_secret) and data.automation_type == AUTOMATION_TRIGGER,
        )
        db.add(t)
        await db.commit()
        await db.refresh(t)
        ntype = "automation_transfer"
        await self._notify(db, t, [str(target.id)], ntype,
                           f"{_name(user)} wants to hand you an automation",
                           f"{_name(user)} asked you to take over \"{self._label(row, data.automation_type)}\". "
                           "It will run as you, with your access, once you accept.",
                           actor=user, row=row)
        return await self.describe(db, t)

    async def list_for(self, db, user: User, organization: Organization, direction: str) -> List[dict]:
        q = select(AutomationTransfer).where(
            AutomationTransfer.organization_id == str(organization.id),
            AutomationTransfer.status == TRANSFER_PENDING,
        )
        if direction == "incoming":
            q = q.where(AutomationTransfer.to_user_id == str(user.id))
        else:
            q = q.where((AutomationTransfer.requested_by == str(user.id))
                        | (AutomationTransfer.from_user_id == str(user.id)))
        rows = (await db.execute(q.order_by(AutomationTransfer.created_at.desc()))).scalars().all()
        out = []
        for t in rows:
            try:
                out.append(await self.describe(db, t))
            except HTTPException:
                continue  # the automation is gone
        return out

    async def pending_for(self, db, automation_type: str, automation_id: str, organization_id: str):
        return (await db.execute(select(AutomationTransfer).where(
            AutomationTransfer.organization_id == str(organization_id),
            AutomationTransfer.automation_type == automation_type,
            AutomationTransfer.automation_id == str(automation_id),
            AutomationTransfer.status == TRANSFER_PENDING,
        ))).scalar_one_or_none()

    async def _get(self, db, transfer_id: str, organization: Organization) -> AutomationTransfer:
        t = (await db.execute(select(AutomationTransfer).where(
            AutomationTransfer.id == str(transfer_id),
            AutomationTransfer.organization_id == str(organization.id),
        ))).scalar_one_or_none()
        if t is None:
            raise HTTPException(status_code=404, detail="Transfer not found")
        return t

    async def decline(self, db, transfer_id, user: User, organization: Organization) -> dict:
        t = await self._get(db, transfer_id, organization)
        if str(t.to_user_id) != str(user.id):
            raise HTTPException(status_code=404, detail="Transfer not found")
        self._require_pending(t)
        t.status, t.decided_at = TRANSFER_DECLINED, datetime.utcnow()
        await db.commit()
        row, _, _ = await self._load(db, t.automation_type, t.automation_id, organization)
        ntype = "automation_transfer_declined"
        await self._notify(db, t, self._askers(t, user), ntype,
                           f"{_name(user)} declined an automation",
                           f"{_name(user)} declined to take over \"{self._label(row, t.automation_type)}\". Nothing changed.",
                           actor=user, row=row)
        return await self.describe(db, t)

    async def cancel(self, db, transfer_id, user: User, organization: Organization) -> dict:
        from app.services.shared_scheduled_task_service import is_full_admin
        t = await self._get(db, transfer_id, organization)
        mine = str(user.id) in {str(t.requested_by), str(t.from_user_id)}
        if not mine and not await is_full_admin(db, user, str(organization.id)):
            raise HTTPException(status_code=404, detail="Transfer not found")
        self._require_pending(t)
        t.status, t.decided_at = TRANSFER_CANCELLED, datetime.utcnow()
        await db.commit()
        return await self.describe(db, t)

    async def accept(self, db, transfer_id, user: User, organization: Organization) -> dict:
        t = await self._get(db, transfer_id, organization)
        if str(t.to_user_id) != str(user.id):
            raise HTTPException(status_code=404, detail="Transfer not found")
        self._require_pending(t)
        row, owner_id, _ = await self._load(db, t.automation_type, t.automation_id, organization)
        if owner_id != (str(t.from_user_id) if t.from_user_id else None):
            # It changed hands since the request: what was agreed no longer holds.
            t.status, t.decided_at = TRANSFER_CANCELLED, datetime.utcnow()
            await db.commit()
            raise HTTPException(status_code=409, detail="This automation changed hands since the request")
        await self._check_target(db, t.automation_type, row, user, organization)

        secret = None
        if t.automation_type == AUTOMATION_TRIGGER:
            t.dropped, secret = await self._take_trigger(db, row, t, user, organization)
        elif t.automation_type == AUTOMATION_WATCH:
            from app.services.shared_watch_service import shared_watch_service
            t.dropped = await shared_watch_service.hand_over(db, row, user, organization)
        else:
            row.created_by = str(user.id)
            t.dropped = {}
        t.status, t.decided_at = TRANSFER_ACCEPTED, datetime.utcnow()
        await db.commit()
        if t.automation_type == AUTOMATION_SCHEDULED_TASK:
            from app.services.shared_scheduled_task_service import SharedScheduledTaskService
            await SharedScheduledTaskService().sync_enrollments(db, row)
            await db.commit()
        ntype = "automation_transfer_accepted"
        await self._notify(db, t, self._askers(t, user), ntype,
                           f"{_name(user)} took over an automation",
                           f"{_name(user)} accepted \"{self._label(row, t.automation_type)}\". It now runs as them. "
                           "Earlier runs stay with whoever they ran as.",
                           actor=user, row=row)
        out = await self.describe(db, t)
        out["secret"] = secret  # shown once, to the new owner
        return out

    async def _take_trigger(self, db, wh, t: AutomationTransfer, new_owner: User, organization):
        """Make `new_owner` the trigger's owner; drop what they cannot use."""
        from app.core.permission_resolver import resolve_permissions
        from app.models.webhook import Webhook
        from app.services import trigger_sharing_service as sharing
        from app.services.data_source_service import DataSourceService

        dropped: dict = {}
        usable = {str(d.id) for d in await DataSourceService().get_active_data_sources(db, organization, new_owner)}
        keep = [d for d in (wh.data_sources or []) if str(d.id) in usable]
        lost = [d.name for d in (wh.data_sources or []) if str(d.id) not in usable]
        if lost:
            dropped["agents"] = lost
            wh.data_sources = keep
        if wh.agent_folder_ids:
            rights = await resolve_permissions(db, str(new_owner.id), str(organization.id))
            folders = [f for f in wh.agent_folder_ids if rights.has_resource_permission("folder", f, "view")]
            if len(folders) != len(wh.agent_folder_ids):
                dropped["folders"] = len(wh.agent_folder_ids) - len(folders)
                wh.agent_folder_ids = folders
        if wh.project_id:
            from app.services.project_service import project_service
            try:
                await project_service.get_project_for_view(db, str(wh.project_id), new_owner, organization)
            except HTTPException:
                dropped["project"] = wh.project.name if wh.project is not None else True
                wh.project_id = None
        if wh.model_id:
            from app.services.llm_service import LLMService
            try:
                ok = await LLMService().get_model_by_id(db, organization, new_owner, wh.model_id)
            except HTTPException:
                ok = None
            if not ok:
                dropped["model"] = True
                wh.model_id = None
                wh.reasoning_effort = None
        # They own it now; their own enrollment in it would run them twice.
        await sharing.drop_enrollment(db, wh, str(new_owner.id))
        wh.user_id = str(new_owner.id)
        secret = None
        if t.rotate_secret:
            from app.services.webhook_service import webhook_service
            if webhook_service.uses_provider_key(wh.source, wh.auth_mode):
                # Only the sending service can issue the next key, so it waits
                # paused until the new owner pastes one.
                wh.clear_secret()
                wh.is_active = False
                dropped["signing_key"] = True
            else:
                secret = Webhook.generate_secret()
                wh.set_secret(secret)
                if wh.auth_mode == "url_token":
                    wh.token = Webhook.generate_token()
        return dropped, secret

    # ── helpers ──

    @staticmethod
    def _require_pending(t: AutomationTransfer) -> None:
        if t.status != TRANSFER_PENDING:
            raise HTTPException(status_code=409, detail=f"This request was already {t.status}")

    @staticmethod
    def _askers(t: AutomationTransfer, actor: User) -> List[str]:
        return [u for u in {str(t.requested_by or ""), str(t.from_user_id or "")} if u and u != str(actor.id)]

    @staticmethod
    def _label(row, automation_type: str) -> str:
        return (row.name if automation_type == AUTOMATION_TRIGGER else row.title) or ""

    async def _notify(self, db, t: AutomationTransfer, user_ids: List[str], ntype: str, title: str,
                      body: str, *, actor: User, row) -> None:
        if not user_ids:
            return
        try:
            from app.services.inbox_service import inbox_service
            tab = {AUTOMATION_TRIGGER: "triggers", AUTOMATION_WATCH: "watches"}.get(t.automation_type, "scheduled")
            await inbox_service.notify_users(
                db, organization_id=str(t.organization_id), user_ids=user_ids,
                source="share", type=ntype, title=title, body=body,
                link=f"/automations?tab={tab}",
                subject={"kind": "automation_transfer", "transfer_id": str(t.id),
                         "automation_type": t.automation_type, "automation_id": str(t.automation_id),
                         "i18n": {"actor": _name(actor) or "", "name": self._label(row, t.automation_type)}},
            )
        except Exception:
            logger.warning("automation transfer: notification failed", exc_info=True)

    async def describe(self, db, t: AutomationTransfer) -> dict:
        org = await db.get(Organization, str(t.organization_id))
        row, _, name = await self._load(db, t.automation_type, t.automation_id, org)
        users = {}
        for uid in {t.from_user_id, t.to_user_id, t.requested_by}:
            if uid:
                users[str(uid)] = _name(await db.get(User, str(uid)))
        return {
            "id": str(t.id),
            "automation_type": t.automation_type,
            "automation_id": str(t.automation_id),
            "automation_name": name,
            "from_user_id": t.from_user_id, "from_user_name": users.get(str(t.from_user_id)),
            "to_user_id": t.to_user_id, "to_user_name": users.get(str(t.to_user_id)),
            "requested_by": t.requested_by, "requested_by_name": users.get(str(t.requested_by)),
            "status": t.status,
            "rotate_secret": bool(t.rotate_secret),
            "dropped": t.dropped or {},
            "created_at": t.created_at,
            "decided_at": t.decided_at,
        }


automation_transfer_service = AutomationTransferService()
