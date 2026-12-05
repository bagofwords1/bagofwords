"""Shared triggers: the owner keeps the trigger, others turn it on for themselves.

A trigger (a spawn-mode ``webhooks`` row) has one URL, one secret and one
owner. Sharing it changes none of that. The owner (a full admin) opens it to
people or groups (``automation_shares``, type 'trigger') or to the whole
organization (``visibility='internal'``). Each person it reaches may turn it
on for themselves (``trigger_enrollments``). From then on every event the
owner's trigger accepts also starts a run of that person's own, created as
them: their agents (what the trigger uses and they can reach), their folders,
their quota, and their default model.

The people it is shared with never see the URL, the secret or the captured
events: they get a description (``describe``), never a ``WebhookSchema``.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Iterable, List, Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.automation_share import AUTOMATION_TRIGGER as SHARE_TYPE
from app.models.organization import Organization
from app.models.report import Report
from app.models.trigger_enrollment import TriggerEnrollment
from app.models.user import User
from app.models.webhook import Webhook
from app.services import automation_shares as shares

logger = logging.getLogger(__name__)

VISIBILITIES = ("private", "shared", "internal")
# What a person who turned the trigger on actually gets run for them. A change
# to any of these shows them the "Updated" badge.
REVISABLE = ("name", "task_template", "classifier_prompt", "classify_enabled", "agents")
DEFAULT_FANOUT_CAP = 50


def runs_as(wh: Webhook) -> dict:
    return {
        "name": wh.name or "",
        "task_template": (wh.task_template or "").strip(),
        "classifier_prompt": (wh.classifier_prompt or "").strip(),
        "classify_enabled": bool(wh.classify_enabled),
        "agents": (sorted(str(d.id) for d in (wh.data_sources or [])),
                   sorted(str(f) for f in (wh.agent_folder_ids or []))),
    }


def note_revision(wh: Webhook, before: dict) -> None:
    after = runs_as(wh)
    changed = [k for k in REVISABLE if before.get(k) != after.get(k)]
    if changed:
        wh.revised_at = datetime.utcnow()
        wh.revised_fields = changed


async def reached(db: AsyncSession, wh: Webhook) -> set:
    """Live members the trigger is open to, the owner left out."""
    if wh.report_id is not None:
        return set()
    people = await shares.reached_user_ids(db, SHARE_TYPE, str(wh.id), str(wh.organization_id),
                                           wh.visibility or "private")
    people.discard(str(wh.user_id))
    return people


async def can_use(db: AsyncSession, wh: Webhook, user: User) -> bool:
    """May `user` turn this trigger on for themselves: a live member of its
    organization, not its owner, and someone it is shared with (or everyone)."""
    from app.core.permission_resolver import principal_can_act_in_org

    if wh is None or user is None or wh.deleted_at is not None or wh.report_id is not None:
        return False
    if str(wh.user_id) == str(user.id):
        return False
    if (wh.visibility or "private") == "private":
        return False
    if not await principal_can_act_in_org(db, user, str(wh.organization_id)):
        return False
    if wh.visibility == "internal":
        return True
    if wh.visibility != "shared":
        return False
    found = (await db.execute(
        shares.granted_ids(SHARE_TYPE, user.id, str(wh.organization_id))
        .where(shares.AutomationShare.automation_id == str(wh.id)).limit(1)
    )).scalar_one_or_none()
    return found is not None


async def usable_for(db: AsyncSession, wh: Webhook, user: User, organization: Organization):
    """The trigger's agents and folders this person can use, in order."""
    from app.ai.tools.implementations.agent_focus_common import accessible_agents
    from app.core.permission_resolver import resolve_permissions

    usable = {str(a.id) for a in await accessible_agents(db, organization, user)}
    ds_ids = [str(d.id) for d in (wh.data_sources or []) if str(d.id) in usable]
    folders: List[str] = []
    if wh.agent_folder_ids:
        rights = await resolve_permissions(db, str(user.id), str(organization.id))
        folders = [f for f in wh.agent_folder_ids if rights.has_resource_permission("folder", f, "view")]
    return ds_ids, folders


async def fanout_cap(db: AsyncSession, organization_id: str) -> int:
    from app.models.organization_settings import OrganizationSettings
    s = (await db.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == str(organization_id))
    )).scalar_one_or_none()
    if s is None:
        return DEFAULT_FANOUT_CAP
    value = s.get_config("trigger_share_fanout_cap", DEFAULT_FANOUT_CAP)
    value = getattr(value, "value", value)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_FANOUT_CAP


async def fanout_targets(db: AsyncSession, wh: Webhook) -> List[str]:
    """People to run this event for besides the owner, oldest enrollment first:
    turned on, still reached, and able to act in the organization."""
    if (wh.visibility or "private") == "private":
        return []
    open_to = await reached(db, wh)
    if not open_to:
        return []
    rows = (await db.execute(
        select(TriggerEnrollment.user_id).where(
            TriggerEnrollment.webhook_id == str(wh.id),
            TriggerEnrollment.organization_id == str(wh.organization_id),
            TriggerEnrollment.is_active.is_(True),
            TriggerEnrollment.deleted_at.is_(None),
        ).order_by(TriggerEnrollment.created_at.asc())
    )).scalars().all()
    return [str(u) for u in rows if str(u) in open_to]


async def drop_enrollment(db: AsyncSession, wh: Webhook, user_id: str) -> None:
    row = (await db.execute(
        select(TriggerEnrollment).where(
            TriggerEnrollment.webhook_id == str(wh.id),
            TriggerEnrollment.organization_id == str(wh.organization_id),
            TriggerEnrollment.user_id == str(user_id),
        )
    )).scalar_one_or_none()
    if row is not None:
        await db.delete(row)


async def remove_all(db: AsyncSession, wh: Webhook) -> None:
    """The trigger is gone: its shares and enrollments go with it."""
    await shares.replace(db, SHARE_TYPE, str(wh.id), str(wh.organization_id), [], [])
    for row in (await db.execute(
        select(TriggerEnrollment).where(
            TriggerEnrollment.webhook_id == str(wh.id),
            TriggerEnrollment.organization_id == str(wh.organization_id),
        )
    )).scalars().all():
        await db.delete(row)


class TriggerSharingService:

    async def _get(self, db: AsyncSession, trigger_id: str, organization: Organization) -> Webhook:
        wh = (await db.execute(
            select(Webhook).where(
                Webhook.id == str(trigger_id),
                Webhook.organization_id == str(organization.id),
                Webhook.report_id.is_(None),
                Webhook.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if wh is None:
            raise HTTPException(status_code=404, detail="Trigger not found")
        return wh

    async def _get_owned(self, db, trigger_id, user: User, organization: Organization) -> Webhook:
        wh = await self._get(db, trigger_id, organization)
        if str(wh.user_id) != str(user.id):
            raise HTTPException(status_code=404, detail="Trigger not found")
        return wh

    async def _get_usable(self, db, trigger_id, user: User, organization: Organization) -> Webhook:
        wh = await self._get(db, trigger_id, organization)
        if not await can_use(db, wh, user):
            raise HTTPException(status_code=404, detail="Trigger not found")
        return wh

    # ── owner: who it is shared with ──

    async def get_sharing(self, db, trigger_id, user: User, organization: Organization) -> dict:
        wh = await self._get_owned(db, trigger_id, user, organization)
        user_ids, group_ids = await shares.principals(db, SHARE_TYPE, str(wh.id))
        turned_on = (await db.execute(
            select(func.count()).select_from(TriggerEnrollment).where(
                TriggerEnrollment.webhook_id == str(wh.id),
                TriggerEnrollment.organization_id == str(organization.id),
                TriggerEnrollment.is_active.is_(True),
            )
        )).scalar() or 0
        return {"visibility": wh.visibility or "private", "user_ids": sorted(user_ids),
                "group_ids": sorted(group_ids), "turned_on": int(turned_on)}

    async def set_sharing(self, db, trigger_id, data, user: User, organization: Organization) -> dict:
        from app.services.shared_scheduled_task_service import SharedScheduledTaskService, is_full_admin

        wh = await self._get_owned(db, trigger_id, user, organization)
        if data.visibility not in VISIBILITIES:
            raise HTTPException(status_code=400, detail="visibility must be 'private', 'shared' or 'internal'")
        if data.visibility != "private" and not await is_full_admin(db, user, str(organization.id)):
            raise HTTPException(status_code=403, detail="Only an admin can share a trigger")
        user_ids, group_ids = await SharedScheduledTaskService()._validate_principals(
            db, organization, data.user_ids if data.visibility == "shared" else [],
            data.group_ids if data.visibility == "shared" else [])
        before = await reached(db, wh)
        wh.visibility = data.visibility
        await shares.replace(db, SHARE_TYPE, str(wh.id), str(organization.id), user_ids, group_ids)
        after = await reached(db, wh)
        # People it no longer reaches are switched off: if it is shared with
        # them again later, it starts off, like the first time.
        for row in (await db.execute(
            select(TriggerEnrollment).where(
                TriggerEnrollment.webhook_id == str(wh.id),
                TriggerEnrollment.organization_id == str(organization.id),
                TriggerEnrollment.is_active.is_(True),
            )
        )).scalars().all():
            if str(row.user_id) not in after:
                row.is_active = False
        enrolled = {str(u) for u in (await db.execute(
            select(TriggerEnrollment.user_id).where(
                TriggerEnrollment.webhook_id == str(wh.id),
                TriggerEnrollment.organization_id == str(organization.id),
            )
        )).scalars().all()}
        await db.commit()
        await self._notify_shared(db, wh, user, after - before - enrolled)
        return await self.get_sharing(db, trigger_id, user, organization)

    async def _notify_shared(self, db, wh: Webhook, actor: User, user_ids: Iterable[str]) -> None:
        user_ids = [u for u in set(user_ids) if u and u != str(actor.id)]
        if not user_ids:
            return
        try:
            from app.models.notification import SOURCE_SHARE
            from app.services.inbox_service import inbox_service
            actor_name = getattr(actor, "name", None) or actor.email
            await inbox_service.notify_users(
                db, organization_id=str(wh.organization_id), user_ids=user_ids,
                source=SOURCE_SHARE, type="share_trigger",
                title=f"{actor_name} shared a trigger with you",
                body=f"{actor_name} shared the trigger \"{wh.name}\" with you. Turn it on to get a run of your own for each event.",
                link="/automations?tab=triggers&filter=shared",
                subject={"kind": "shared_trigger", "trigger_id": str(wh.id),
                         "i18n": {"actor": actor_name, "trigger": wh.name}},
            )
        except Exception:
            logger.warning("shared trigger: share notification failed", exc_info=True)

    # ── the people it is shared with ──

    async def list_shared_with_me(self, db, user: User, organization: Organization) -> List[dict]:
        from app.core.permission_resolver import principal_can_act_in_org

        if not await principal_can_act_in_org(db, user, str(organization.id)):
            return []
        granted = shares.granted_ids(SHARE_TYPE, user.id, str(organization.id))
        rows = list((await db.execute(
            select(Webhook).where(
                Webhook.organization_id == str(organization.id),
                Webhook.report_id.is_(None),
                Webhook.deleted_at.is_(None),
                Webhook.user_id != str(user.id),
                (Webhook.visibility == "internal")
                | ((Webhook.visibility == "shared") & Webhook.id.in_(granted)),
            ).order_by(Webhook.created_at.asc())
        )).scalars().all())
        if not rows:
            return []
        ids = [str(w.id) for w in rows]
        enrollments = {str(e.webhook_id): e for e in (await db.execute(
            select(TriggerEnrollment).where(
                TriggerEnrollment.organization_id == str(organization.id),
                TriggerEnrollment.user_id == str(user.id),
                TriggerEnrollment.webhook_id.in_(ids),
            )
        )).scalars().all()}
        counts, last = await self._my_run_stats(db, ids, user)
        return [self.describe(w, enrollments.get(str(w.id)), run_count=counts.get(str(w.id), 0),
                              last_run_status=last.get(str(w.id)))
                for w in rows]

    async def _my_run_stats(self, db, trigger_ids: List[str], user: User):
        from app.services.automation_alerts import last_run_statuses

        counts = {str(w): n for w, n in (await db.execute(
            select(Report.webhook_id, func.count()).where(
                Report.webhook_id.in_(trigger_ids), Report.user_id == str(user.id),
                Report.deleted_at.is_(None),
            ).group_by(Report.webhook_id)
        )).all()}
        latest = {str(w): str(r) for w, r in (await db.execute(
            select(Report.webhook_id, Report.id).where(
                Report.webhook_id.in_(trigger_ids), Report.user_id == str(user.id),
                Report.deleted_at.is_(None),
            ).order_by(Report.created_at.asc())
        )).all()}
        statuses = await last_run_statuses(db, list(latest.values())) if latest else {}
        return counts, {w: statuses[r] for w, r in latest.items() if statuses.get(r)}

    @staticmethod
    def describe(wh: Webhook, enrollment: Optional[TriggerEnrollment], *, run_count: int = 0,
                 last_run_status: Optional[str] = None) -> dict:
        """What someone it is shared with sees: what it does, never how it is
        reached (no URL, secret, auth settings or captured events)."""
        owner = getattr(wh, "user", None)
        updated = bool(
            enrollment is not None and wh.revised_at is not None
            and (enrollment.seen_at is None or wh.revised_at > enrollment.seen_at)
        )
        return {
            "id": str(wh.id),
            "name": wh.name,
            "source": wh.source,
            "task_template": wh.task_template,
            "classify_enabled": bool(wh.classify_enabled),
            "classifier_prompt": wh.classifier_prompt,
            "data_sources": [{"id": str(d.id), "name": d.name, "type": getattr(d, "type", None)}
                             for d in (wh.data_sources or [])],
            "visibility": wh.visibility,
            "shared_by": (owner.name or owner.email) if owner is not None else None,
            # The owner's own switch: while it is off, no event runs for anyone.
            "owner_active": bool(wh.is_active),
            "revised_at": wh.revised_at,
            "revised_fields": list(wh.revised_fields or []),
            "run_count": run_count,
            "last_run_status": last_run_status,
            "enrollment": None if enrollment is None else {
                "is_active": bool(enrollment.is_active),
                "updated": updated,
            },
        }

    async def set_enrollment(self, db, trigger_id, data, user: User, organization: Organization) -> dict:
        wh = await self._get_usable(db, trigger_id, user, organization)
        row = (await db.execute(
            select(TriggerEnrollment).where(
                TriggerEnrollment.webhook_id == str(wh.id),
                TriggerEnrollment.organization_id == str(organization.id),
                TriggerEnrollment.user_id == str(user.id),
            )
        )).scalar_one_or_none()
        if row is None:
            # Turning it on is the first look: nothing it shows is news yet.
            row = TriggerEnrollment(organization_id=str(organization.id), webhook_id=str(wh.id),
                                    user_id=str(user.id), is_active=False, seen_at=datetime.utcnow())
            db.add(row)
        if data.is_active is not None:
            if data.is_active and (wh.data_sources or wh.agent_folder_ids):
                ds, folders = await usable_for(db, wh, user, organization)
                if not ds and not folders:
                    raise HTTPException(status_code=403,
                                        detail="You don't have access to the agents this trigger uses")
            row.is_active = bool(data.is_active)
        if data.seen:
            row.seen_at = datetime.utcnow()
        await db.commit()
        await db.refresh(row)
        counts, last = await self._my_run_stats(db, [str(wh.id)], user)
        return self.describe(wh, row, run_count=counts.get(str(wh.id), 0), last_run_status=last.get(str(wh.id)))

    async def my_runs(self, db, trigger_id, user: User, organization: Organization, page: int, limit: int):
        from app.services.webhook_service import webhook_service
        wh = await self._get_usable(db, trigger_id, user, organization)
        return await webhook_service.runs_for(db, wh, str(user.id), page, limit)


trigger_sharing_service = TriggerSharingService()
