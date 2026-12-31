"""Shared watches: an admin shares one of their own, each person turns it on.

The shared definition (SharedWatch) never runs. A person it is shared with
turns it on and gets a watch of their own (template_id = the definition),
which checks as them: their credentials, their rows, their inbox. The
owner's own watch is a copy like any other, and the one they edit; saving it
updates the definition and every other copy.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import List, Optional

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.automation_share import AUTOMATION_WATCH as SHARE_TYPE
from app.models.organization import Organization
from app.models.user import User
from app.models.watch import STATUS_WAITING, SharedWatch, Watch
from app.services import automation_shares as shares
from app.services import watch_query
from app.services.shared_scheduled_task_service import (
    cron_at_time, is_full_admin, normalize_time, shared_scheduled_task_service,
)
from app.services.watch_service import (
    DEFINITION_FIELDS, QUERY_FIELDS, RULE_FIELDS, SCHEDULE_FIELDS, check_schedule, next_check,
    org_settings, plan_first_check, require_enabled, shared_watch_of, start_over, watch_service,
)

logger = logging.getLogger(__name__)


async def can_use(db: AsyncSession, t: Optional[SharedWatch], user: Optional[User]) -> bool:
    """May `user` run this shared watch as themselves right now."""
    from app.core.permission_resolver import principal_can_act_in_org

    if t is None or t.deleted_at is not None or user is None:
        return False
    if not await principal_can_act_in_org(db, user, str(t.organization_id)):
        return False
    if t.visibility == "internal" or str(t.created_by or "") == str(user.id):
        return True
    if t.visibility != "shared":
        return False
    return (await db.execute(
        shares.granted_ids(SHARE_TYPE, user.id, str(t.organization_id))
        .where(shares.AutomationShare.automation_id == str(t.id)).limit(1)
    )).scalar_one_or_none() is not None


def _copy(t: SharedWatch, w: Watch, *, owner: bool) -> None:
    """The definition as this person's watch runs it."""
    for f in DEFINITION_FIELDS:
        setattr(w, f, getattr(t, f))
    if not owner and t.prompt:
        # The owner's model pick may be one this person cannot use.
        w.prompt = {k: v for k, v in t.prompt.items() if k not in ("model_id", "reasoning_effort")}
    if w.personal_time:
        if t.cron_schedule:
            w.cron_schedule = cron_at_time(t.cron_schedule, w.personal_time)
        else:
            w.personal_time = None


class SharedWatchService:

    async def _get(self, db, shared_id: str, organization: Organization) -> SharedWatch:
        t = (await db.execute(select(SharedWatch).where(
            SharedWatch.id == str(shared_id), SharedWatch.organization_id == str(organization.id),
            SharedWatch.deleted_at.is_(None)))).scalar_one_or_none()
        if t is None:
            raise AppError.not_found(ErrorCode.WATCH_NOT_FOUND, "Watch not found")
        return t

    async def _copies(self, db, t: SharedWatch) -> List[Watch]:
        return list((await db.execute(select(Watch).where(
            Watch.template_id == str(t.id), Watch.organization_id == str(t.organization_id),
            Watch.deleted_at.is_(None)))).scalars().all())

    # ── the owner ──

    async def set_sharing(self, db, watch_id: str, data, user: User, organization: Organization) -> Watch:
        """Open the watch to people or groups, everyone, or only its owner."""
        if not await is_full_admin(db, user, str(organization.id)):
            raise AppError.forbidden(ErrorCode.WATCH_ADMIN_SHARES, "Only an admin can share a watch")
        w = await watch_service.get(db, watch_id, user, organization)
        t = await shared_watch_of(db, w)
        if t is not None and str(t.created_by) != str(user.id):
            raise AppError.forbidden(ErrorCode.WATCH_SHARED_EDIT, "Only its owner can change a shared watch")
        if data.visibility == "private":
            if t is not None:
                w.template_id = None
                w.template_seen_at = None
                await self.end(db, t, keep=str(w.id))
                await db.commit()
                await db.refresh(w)
            return w

        settings = await require_enabled(db, organization)
        check_schedule(w.cron_schedule, w.interval_minutes, settings.watch_shared_min_interval_minutes)
        user_ids, group_ids = await shared_scheduled_task_service._validate_principals(
            db, organization, data.user_ids, data.group_ids)
        already = await self._reached(db, t) if t is not None else set()
        if t is None:
            t = SharedWatch(organization_id=str(organization.id), created_by=str(user.id),
                            **{f: getattr(w, f) for f in DEFINITION_FIELDS})
            db.add(t)
            await db.flush()
            w.template_id = str(t.id)
        t.visibility = data.visibility
        await shares.replace(db, SHARE_TYPE, str(t.id), str(organization.id),
                             user_ids if data.visibility == "shared" else [],
                             group_ids if data.visibility == "shared" else [])
        reached = await self._reached(db, t)
        for c in await self._copies(db, t):
            if str(c.user_id) != str(user.id) and str(c.user_id) not in reached:
                await watch_service.remove(db, c)
        await db.commit()
        await db.refresh(w)
        from app.services.watch_alerts import notify_shared
        # Someone who cannot open its data cannot turn it on: they are not told
        # to. The Watches tab lists it for them, with the reason.
        new = reached - already - {str(user.id)}
        people = (await db.execute(select(User).where(User.id.in_(new)))).scalars().all() if new else []
        await notify_shared(db, t, user, [
            str(p.id) for p in people if await self._has_data(db, t, p, organization)])
        return w

    async def _has_data(self, db, t: SharedWatch, user: User, organization: Organization) -> bool:
        try:
            await watch_query.usable_sources(db, organization, user, t.data_source_ids)
            return True
        except AppError:
            return False

    async def _reached(self, db, t: SharedWatch) -> set:
        return await shares.reached_user_ids(db, SHARE_TYPE, str(t.id), str(t.organization_id), t.visibility)

    async def end(self, db, t: SharedWatch, keep: Optional[str] = None) -> None:
        """It is no longer shared: everyone's copy goes, but not `keep`. The caller commits."""
        for c in await self._copies(db, t):
            if str(c.id) != str(keep or ""):
                await watch_service.remove(db, c)
        await shares.replace(db, SHARE_TYPE, str(t.id), str(t.organization_id), [], [])
        t.deleted_at = datetime.utcnow()

    async def publish(self, db, t: SharedWatch, w: Watch, changed: List[str], settings) -> None:
        """The owner changed their watch: update the definition and every copy.
        A copy starts over only when what it checks changed. The caller commits."""
        for f in changed:
            setattr(t, f, getattr(w, f))
        t.revised_at = datetime.utcnow()
        t.revised_fields = changed
        for c in await self._copies(db, t):
            if str(c.id) != str(w.id):
                self.refresh_copy(t, c, changed, settings)

    def refresh_copy(self, t: SharedWatch, c: Watch, changed: List[str], settings) -> None:
        _copy(t, c, owner=False)
        if set(changed) & set(RULE_FIELDS + QUERY_FIELDS):
            start_over(c)
            if c.is_active:
                plan_first_check(c, settings.timezone)
        elif c.is_active and set(changed) & set(SCHEDULE_FIELDS):
            c.next_check_at = None
            c.next_check_at = next_check(c, settings.timezone)

    # ── everyone it is shared with ──

    async def invites(self, db, user: User, organization: Organization) -> List[dict]:
        """Shared watches this person has not turned on."""
        from app.services.watch_service import _names

        mine = select(Watch.template_id).where(
            Watch.user_id == str(user.id), Watch.deleted_at.is_(None), Watch.template_id.is_not(None))
        rows = (await db.execute(select(SharedWatch).where(
            SharedWatch.organization_id == str(organization.id), SharedWatch.deleted_at.is_(None),
            SharedWatch.created_by != str(user.id), SharedWatch.id.not_in(mine),
            (SharedWatch.visibility == "internal")
            | SharedWatch.id.in_(shares.granted_ids(SHARE_TYPE, user.id, str(organization.id))),
        ).order_by(SharedWatch.created_at.desc()))).scalars().all()
        names = await _names(db, {t.created_by for t in rows})
        out = []
        for t in rows:
            out.append({
                "id": str(t.id), "title": t.title, "rule": t.rule, "trip_after": t.trip_after,
                "cron_schedule": t.cron_schedule, "interval_minutes": t.interval_minutes,
                "action": t.action, "prompt": {"content": (t.prompt or {}).get("content")} if t.prompt else None,
                "owner_name": names.get(str(t.created_by)), "has_access": await self._has_data(db, t, user, organization), "created_at": t.created_at,
            })
        return out

    async def turn_on(self, db, shared_id: str, data, user: User, organization: Organization) -> Watch:
        """Their own copy, checking as them. Nothing runs a prompt by itself
        for them unless they asked for it."""
        settings = await require_enabled(db, organization)
        t = await self._get(db, shared_id, organization)
        if not await can_use(db, t, user):
            raise AppError.not_found(ErrorCode.WATCH_NOT_FOUND, "Watch not found")
        await watch_query.usable_sources(db, organization, user, t.data_source_ids)
        tid, uid = str(t.id), str(user.id)
        existing = select(Watch).where(Watch.template_id == tid, Watch.user_id == uid, Watch.deleted_at.is_(None),
                                       Watch.organization_id == str(organization.id))
        w = (await db.execute(existing)).scalar_one_or_none()
        if w is not None:
            return w
        await watch_service._check_limit(db, user, organization, settings)
        people = (await db.execute(select(func.count()).select_from(Watch).where(
            Watch.template_id == tid, Watch.organization_id == str(organization.id),
            Watch.deleted_at.is_(None)))).scalar() or 0
        if people >= settings.watch_max_people_per_shared:
            raise AppError.bad_request(ErrorCode.WATCH_SHARED_FULL,
                                       f"{settings.watch_max_people_per_shared} people already use this watch",
                                       count=settings.watch_max_people_per_shared)
        w = Watch(organization_id=str(organization.id), user_id=uid, template_id=tid, is_draft=False, is_active=True,
                  auto_run=bool(data.auto_run), personal_time=normalize_time(data.personal_time),
                  template_seen_at=datetime.utcnow(), revision=0, status=STATUS_WAITING,
                  match_streak=0, failure_streak=0)
        _copy(t, w, owner=False)
        plan_first_check(w, settings.timezone)
        db.add(w)
        try:
            await db.commit()
        except IntegrityError:
            # A second click got there first.
            await db.rollback()
            return (await db.execute(existing)).scalar_one()
        await db.refresh(w)
        return w

    def set_personal_time(self, w: Watch, t: SharedWatch, value: Optional[str]) -> None:
        value = normalize_time(value)
        if value and not t.cron_schedule:
            raise AppError.bad_request(ErrorCode.WATCH_SCHEDULE_INVALID, "Only a daily watch has a time")
        w.personal_time = value
        w.cron_schedule = cron_at_time(t.cron_schedule, value) if t.cron_schedule else None

    async def duplicate(self, db, watch_id: str, data, user: User, organization: Organization) -> Watch:
        """An ordinary watch of their own, paused, no longer tied to the shared one."""
        src = await watch_service.get(db, watch_id, user, organization)
        w = Watch(organization_id=str(organization.id), user_id=str(user.id),
                  **{f: getattr(src, f) for f in DEFINITION_FIELDS},
                  is_draft=False, is_active=False, auto_run=src.auto_run, revision=0, status=STATUS_WAITING,
                  match_streak=0, failure_streak=0)
        if (data.title or "").strip():
            w.title = data.title.strip()
        db.add(w)
        if data.turn_off_copy and src.template_id and src.is_active:
            t = await shared_watch_of(db, src)
            if t is not None and str(t.created_by) != str(user.id):
                src.is_active = False
                start_over(src)
        await db.commit()
        await db.refresh(w)
        return w

    # ── a new owner ──

    async def hand_over(self, db, w: Watch, new_owner: User, organization: Organization) -> dict:
        """`new_owner` accepted this watch. It checks as them from now on, so
        what the previous owner's access returned goes. The caller commits."""
        from sqlalchemy import delete as sql_delete

        from app.ai.tools.implementations.agent_focus_common import accessible_agents
        from app.models.data_source import DataSource
        from app.models.watch import WatchCheck

        dropped: dict = {}
        settings = await org_settings(db, str(organization.id))
        t = await shared_watch_of(db, w)
        if t is not None:
            for c in await self._copies(db, t):
                if str(c.user_id) == str(new_owner.id) and str(c.id) != str(w.id):
                    await watch_service.remove(db, c)
            await db.flush()  # one live copy per person: free theirs before the owner's moves to them
            t.created_by = str(new_owner.id)
        w.user_id = str(new_owner.id)
        await db.execute(sql_delete(WatchCheck).where(WatchCheck.watch_id == str(w.id)))
        w.last_value = w.last_checked_at = w.trip_check_id = w.prompt_started_at = w.prompt_report_id = None
        w.run_report_id = None  # the previous owner's conversation
        start_over(w)
        usable = {str(a.id) for a in await accessible_agents(db, organization, new_owner)}

        async def names(ids):
            return [n for (n,) in (await db.execute(select(DataSource.name).where(DataSource.id.in_(ids)))).all()]

        lost = [i for i in (w.agent_ids or []) if i not in usable]
        if lost:
            dropped["agents"] = await names(lost)
            w.agent_ids = [i for i in w.agent_ids if i in usable] or None
        if any(i not in usable for i in (w.data_source_ids or [])):
            dropped["data"] = await names([i for i in w.data_source_ids if i not in usable])
            w.is_active = False
        if w.is_active:
            plan_first_check(w, settings.timezone)
        return dropped


shared_watch_service = SharedWatchService()
