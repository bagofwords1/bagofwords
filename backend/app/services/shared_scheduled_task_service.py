"""Shared scheduled tasks: an admin publishes, each person turns it on as themselves.

The definition (SharedScheduledTask) never runs. A person it is shared with
turns it on, which gives them their own ScheduledPrompt row (template_id = the
definition) on a report they own, with every run spawning a fresh report.
From there the ordinary scheduled-prompt path runs it AS that person — their
agents, rows, quota, model and failure alerts — so nothing about running is
new here. This module only keeps those personal rows in step with their
definition and decides who may see and turn on what.

Off by default: publishing or sharing creates no runs; a person opts in.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Iterable, List, Optional

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.group import Group
from app.models.organization import Organization
from app.models.scheduled_prompt import ScheduledPrompt
from app.models.automation_share import AUTOMATION_SCHEDULED_TASK as SHARE_TYPE
from app.models.shared_scheduled_task import SharedScheduledTask
from app.models.user import User
from app.services import automation_shares as shares

logger = logging.getLogger(__name__)

VISIBILITIES = ("shared", "internal")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_INT_RE = re.compile(r"^\d{1,2}$")


# ── schedule helpers ─────────────────────────────────────────────────────

def validate_cron(cron: str) -> str:
    """A shared task is recurring with a fixed minute and hour, since that is
    what a person's own time of day replaces ("30 8 * * 1-5")."""
    from app.services.scheduled_prompt_service import _parse_cron_expression

    cron = (cron or "").strip()
    parts = cron.split()
    if len(parts) != 5 or _parse_cron_expression(cron) is None:
        raise HTTPException(status_code=400, detail="Invalid cron schedule")
    minute, hour = parts[0], parts[1]
    if not (_INT_RE.match(minute) and _INT_RE.match(hour) and int(minute) < 60 and int(hour) < 24):
        raise HTTPException(
            status_code=400,
            detail="A shared task needs a fixed time of day (one minute and one hour)",
        )
    return cron


def normalize_time(value: Optional[str]) -> Optional[str]:
    """'HH:MM' (24h) or None. Anything else is a 400."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if not _TIME_RE.match(value):
        raise HTTPException(status_code=400, detail="personal_time must be HH:MM (24-hour)")
    return value


def cron_at_time(cron: str, personal_time: Optional[str]) -> str:
    """The definition's cron, at the person's own time of day when they set one."""
    if not personal_time:
        return cron
    hour, minute = personal_time.split(":")
    parts = cron.split()
    parts[0], parts[1] = str(int(minute)), str(int(hour))
    return " ".join(parts)


def default_time(cron: str) -> str:
    parts = cron.split()
    return f"{int(parts[1]):02d}:{int(parts[0]):02d}"


def _runs_as(task: SharedScheduledTask) -> dict:
    """What a person's copy runs, field by field, for the "Updated" badge. The
    publisher's model pick is left out: it is never copied to anyone else."""
    prompt = dict(task.prompt or {})
    prompt.pop("model_id", None)
    prompt.pop("reasoning_effort", None)
    return {
        "title": task.title,
        "prompt": prompt,
        "schedule": task.cron_schedule,
        "agents": (sorted(task.data_source_ids or []), sorted(task.agent_folder_ids or [])),
    }


# ── access ───────────────────────────────────────────────────────────────

async def is_full_admin(db: AsyncSession, user: User, organization_id: str) -> bool:
    from app.core.permission_resolver import FULL_ADMIN, principal_belongs_to_org, resolve_permissions

    if user is None or not await principal_belongs_to_org(db, user, str(organization_id)):
        return False
    resolved = await resolve_permissions(db, str(user.id), str(organization_id))
    return FULL_ADMIN in resolved.org_permissions


async def _require_owner(db: AsyncSession, task: SharedScheduledTask, user: User) -> None:
    """Edit, stop sharing, delete: the task's owner only (see is_owner).
    Another admin turning it on must not be able to take it away from a
    publisher who still manages it."""
    if not await is_owner(db, task, user):
        raise HTTPException(status_code=403, detail="Only the person who shared this task can change it")


async def _require_admin(db: AsyncSession, user: User, organization: Organization) -> None:
    if not await is_full_admin(db, user, str(organization.id)):
        raise HTTPException(status_code=403, detail="Only an admin can manage shared scheduled tasks")


async def _publisher_manages(db: AsyncSession, task: SharedScheduledTask) -> bool:
    """Does the task's publisher still manage it: a live member of its
    organization with full admin there. Sharing is an admin's act, so a
    publisher who left or lost that role hands the task to the admins."""
    if not task.created_by:
        return False
    publisher = await db.get(User, str(task.created_by))
    return publisher is not None and await is_full_admin(db, publisher, str(task.organization_id))


def _is_publisher(task: SharedScheduledTask, user: User) -> bool:
    return bool(task.created_by) and str(task.created_by) == str(user.id)


async def is_owner(db: AsyncSession, task: SharedScheduledTask, user: User) -> bool:
    """Who manages the task (edit, stop sharing, delete), the way a dashboard
    is its owner's: its publisher while they are a full admin; once they are
    not (they left, or were moved to another role), every full admin, so the
    task never ends up managed by nobody."""
    if task is None or user is None:
        return False
    if not await is_full_admin(db, user, str(task.organization_id)):
        return False
    if _is_publisher(task, user):
        return True
    return not await _publisher_manages(db, task)


async def can_use(db: AsyncSession, task: SharedScheduledTask, user: User) -> bool:
    """May `user` run this task as themselves right now: a live member of its
    organization, and its publisher, its owner, or someone it is shared with
    (or everyone). A publisher who is no longer an admin keeps running their
    own task; they just no longer manage it."""
    from app.core.permission_resolver import principal_can_act_in_org

    if task is None or task.deleted_at is not None or user is None:
        return False
    if not await principal_can_act_in_org(db, user, str(task.organization_id)):
        return False
    if _is_publisher(task, user) or await is_owner(db, task, user):
        return True
    if task.visibility == "internal":
        return True
    if task.visibility != "shared":
        return False  # a value this code does not know opens to no one
    found = (await db.execute(
        select(SharedScheduledTask.id).where(
            SharedScheduledTask.id == task.id,
            SharedScheduledTask.id.in_(shares.granted_ids(SHARE_TYPE, user.id, str(task.organization_id))),
        ).limit(1)
    )).scalar_one_or_none()
    return found is not None


# ── service ──────────────────────────────────────────────────────────────

class SharedScheduledTaskService:

    async def _get(self, db: AsyncSession, task_id: str, organization: Organization) -> SharedScheduledTask:
        task = (await db.execute(
            select(SharedScheduledTask).where(
                SharedScheduledTask.id == str(task_id),
                SharedScheduledTask.organization_id == str(organization.id),
                SharedScheduledTask.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if task is None:
            raise HTTPException(status_code=404, detail="Shared scheduled task not found")
        return task

    async def _validate_agents(self, db, organization, admin: User, ids) -> Optional[List[str]]:
        wanted = list(dict.fromkeys(str(i) for i in (ids or []) if i))
        if not wanted:
            return None
        from app.ai.tools.implementations.agent_focus_common import accessible_agents
        usable = {str(a.id) for a in await accessible_agents(db, organization, admin)}
        unknown = [i for i in wanted if i not in usable]
        if unknown:
            raise HTTPException(status_code=400, detail="Unknown agents: " + ", ".join(unknown))
        return wanted

    async def _validate_principals(self, db, organization, user_ids, group_ids):
        from app.models.membership import Membership

        user_ids = list(dict.fromkeys(str(u) for u in (user_ids or []) if u))
        group_ids = list(dict.fromkeys(str(g) for g in (group_ids or []) if g))
        if user_ids:
            members = set((await db.execute(
                select(Membership.user_id).where(
                    Membership.organization_id == str(organization.id),
                    Membership.user_id.in_(user_ids), Membership.deleted_at.is_(None),
                )
            )).scalars().all())
            if set(user_ids) - {str(m) for m in members}:
                raise HTTPException(status_code=400, detail="Unknown members")
        if group_ids:
            groups = set((await db.execute(
                select(Group.id).where(
                    Group.organization_id == str(organization.id),
                    Group.id.in_(group_ids), Group.deleted_at.is_(None),
                )
            )).scalars().all())
            if set(group_ids) - {str(g) for g in groups}:
                raise HTTPException(status_code=400, detail="Unknown groups")
        return user_ids, group_ids

    async def _set_shares(self, db, task: SharedScheduledTask, user_ids, group_ids) -> None:
        await shares.replace(db, SHARE_TYPE, str(task.id), str(task.organization_id), user_ids, group_ids)

    async def _reached(self, db, task: SharedScheduledTask) -> set:
        """Live members the task is open to as it stands (visibility and shares)."""
        return await shares.reached_user_ids(db, SHARE_TYPE, str(task.id), str(task.organization_id),
                                             task.visibility)

    async def _enrolled_user_ids(self, db, task: SharedScheduledTask) -> set:
        return {str(u) for u in (await db.execute(
            select(ScheduledPrompt.user_id).where(
                ScheduledPrompt.template_id == str(task.id), ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalars().all()}

    async def _notify_shared(self, db, task: SharedScheduledTask, actor: User, user_ids: Iterable[str]) -> None:
        user_ids = [u for u in set(user_ids) if u and u != str(actor.id)]
        if not user_ids:
            return
        try:
            from app.models.notification import SOURCE_SHARE
            from app.services.inbox_service import inbox_service
            actor_name = getattr(actor, "name", None) or actor.email
            await inbox_service.notify_users(
                db, organization_id=str(task.organization_id), user_ids=user_ids,
                source=SOURCE_SHARE, type="share_scheduled_task",
                title=f"{actor_name} shared a scheduled task with you",
                body=f"{actor_name} shared the scheduled task \"{task.title}\" with you. Turn it on to have it run for you.",
                link="/automations?tab=scheduled&filter=shared",
                subject={"kind": "shared_scheduled_task", "task_id": str(task.id),
                         "i18n": {"actor": actor_name, "task": task.title}},
            )
        except Exception:
            logger.warning("shared scheduled task: share notification failed", exc_info=True)

    # ── admin: publish / edit / delete ──

    async def create(self, db: AsyncSession, data, user: User, organization: Organization) -> SharedScheduledTask:
        await _require_admin(db, user, organization)
        title = (data.title or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="A shared task needs a title")
        if data.visibility not in VISIBILITIES:
            raise HTTPException(status_code=400, detail="visibility must be 'shared' or 'internal'")
        from app.services.folder_service import validate_scope_folders
        task = SharedScheduledTask(
            organization_id=str(organization.id),
            created_by=str(user.id),
            title=title,
            prompt=data.prompt,
            cron_schedule=validate_cron(data.cron_schedule),
            data_source_ids=await self._validate_agents(db, organization, user, data.data_source_ids),
            agent_folder_ids=await validate_scope_folders(db, organization.id, user.id, data.agent_folder_ids) or None,
            visibility=data.visibility,
        )
        db.add(task)
        await db.flush()
        user_ids, group_ids = await self._validate_principals(db, organization, data.user_ids, data.group_ids)
        await self._set_shares(db, task, user_ids, group_ids)
        notify = await self._reached(db, task)
        await db.commit()
        await db.refresh(task)
        await self._notify_shared(db, task, user, notify)
        logger.info("Published shared scheduled task %s", task.id)
        return task

    async def share_existing(self, db: AsyncSession, scheduled_prompt_id: str, data, user: User,
                             organization: Organization) -> SharedScheduledTask:
        """Share one of the admin's own scheduled tasks, the way a dashboard is
        created first and shared after.

        The task becomes a shared definition, and the task itself becomes the
        admin's own copy of it: it keeps running for them as before (same host
        report, same on/off state), now one dated report per run like every copy.

        The body is the task as the admin left it in the edit window (title,
        prompt, schedule, agents), so sharing and saving those edits happen in
        one step. Its schedule must be a fixed time of day (validate_cron);
        email recipients other than the admin are dropped, since a shared task
        sends each person only their own results.
        """
        from app.models.report import Report

        await _require_admin(db, user, organization)
        sp = (await db.execute(
            select(ScheduledPrompt).join(Report, Report.id == ScheduledPrompt.report_id).where(
                ScheduledPrompt.id == str(scheduled_prompt_id),
                ScheduledPrompt.deleted_at.is_(None),
                Report.organization_id == str(organization.id),
            )
        )).scalar_one_or_none()
        if sp is None or str(sp.user_id) != str(user.id):
            raise HTTPException(status_code=404, detail="Scheduled task not found")
        if sp.template_id is not None:
            raise HTTPException(status_code=400, detail="This task is already shared")
        # Agents and folders: the body's, else the task's own, else (a task
        # that followed its report) the report's agents.
        if not data.data_source_ids and data.agent_folder_ids is None:
            if sp.data_source_ids or sp.agent_folder_ids:
                data.data_source_ids = list(sp.data_source_ids or [])
                data.agent_folder_ids = list(sp.agent_folder_ids or [])
            else:
                host = await db.get(Report, sp.report_id)
                data.data_source_ids = [str(ds.id) for ds in (getattr(host, "data_sources", None) or [])]

        task = await self.create(db, data, user, organization)
        sp.template_id = str(task.id)
        sp.personal_time = None
        self._copy_definition(task, sp)
        await db.commit()
        await db.refresh(sp)
        from app.services.scheduled_prompt_service import scheduled_prompt_service as sps
        sps._remove_job(sp.id)
        if sp.is_active:
            sps._register_job(sp)
        return task

    async def update(self, db: AsyncSession, task_id: str, data, user: User, organization: Organization) -> SharedScheduledTask:
        await _require_admin(db, user, organization)
        task = await self._get(db, task_id, organization)
        await _require_owner(db, task, user)
        # Who it reached before this edit (and who already has a copy): only
        # the people it newly reaches are told, so widening it to the whole
        # organization or adding a group never re-notifies anyone.
        reached_before = await self._reached(db, task)
        enrolled = await self._enrolled_user_ids(db, task)
        before = _runs_as(task)
        if data.title is not None:
            title = data.title.strip()
            if not title:
                raise HTTPException(status_code=400, detail="A shared task needs a title")
            task.title = title
        if data.prompt is not None:
            task.prompt = data.prompt
        if data.cron_schedule is not None:
            task.cron_schedule = validate_cron(data.cron_schedule)
        if data.data_source_ids is not None:
            task.data_source_ids = await self._validate_agents(db, organization, user, data.data_source_ids)
        if data.agent_folder_ids is not None:
            from app.services.folder_service import validate_scope_folders
            task.agent_folder_ids = await validate_scope_folders(
                db, organization.id, user.id, data.agent_folder_ids) or None
        if data.visibility is not None:
            if data.visibility not in VISIBILITIES:
                raise HTTPException(status_code=400, detail="visibility must be 'shared' or 'internal'")
            task.visibility = data.visibility
        if data.user_ids is not None or data.group_ids is not None:
            current_users = [str(s.user_id) for s in task.shares if s.user_id]
            current_groups = [str(s.group_id) for s in task.shares if s.group_id]
            user_ids, group_ids = await self._validate_principals(
                db, organization,
                data.user_ids if data.user_ids is not None else current_users,
                data.group_ids if data.group_ids is not None else current_groups,
            )
            await self._set_shares(db, task, user_ids, group_ids)
        notify = await self._reached(db, task) - reached_before - enrolled
        changed = [f for f, v in _runs_as(task).items() if before[f] != v]
        if changed:
            task.revised_at = datetime.utcnow()
            task.revised_fields = changed
        await db.commit()
        await db.refresh(task)
        await self.sync_enrollments(db, task)
        await self._notify_shared(db, task, user, notify)
        return task

    async def delete(self, db: AsyncSession, task_id: str, user: User, organization: Organization,
                     owner_copy: str = "delete") -> None:
        """Remove a shared task: every copy stops running.

        ``owner_copy`` decides what happens to the caller's own copy:
        ``delete`` (the task is gone, for them too) or ``keep`` (stop sharing:
        it goes back to being their ordinary task and keeps its on/off state).
        """
        if owner_copy not in ("delete", "keep"):
            raise HTTPException(status_code=400, detail="owner_copy must be 'delete' or 'keep'")
        await _require_admin(db, user, organization)
        task = await self._get(db, task_id, organization)
        await _require_owner(db, task, user)
        mine = (await db.execute(
            select(ScheduledPrompt).where(
                ScheduledPrompt.template_id == str(task.id),
                ScheduledPrompt.user_id == str(user.id),
                ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        from app.services.scheduled_prompt_service import scheduled_prompt_service as sps
        if mine is not None:
            if owner_copy == "keep":
                mine.template_id = None
                mine.personal_time = None
            else:
                mine.deleted_at = datetime.utcnow()
                sps._remove_job(mine.id)
        task.deleted_at = datetime.utcnow()
        await db.commit()
        await self.sync_enrollments(db, task)

    async def stop_sharing(self, db: AsyncSession, task_id: str, edits, user: User,
                           organization: Organization) -> ScheduledPrompt:
        """Back to "only me", in one step: the caller's copy becomes their
        ordinary task again with the edits from the edit window applied, and
        the shared task stops for everyone else. If the edits are refused,
        nothing changes (sharing included)."""
        from app.services.scheduled_prompt_service import scheduled_prompt_service as sps

        await _require_admin(db, user, organization)
        task = await self._get(db, task_id, organization)
        await _require_owner(db, task, user)
        mine = (await db.execute(
            select(ScheduledPrompt).where(
                ScheduledPrompt.template_id == str(task.id),
                ScheduledPrompt.user_id == str(user.id),
                ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if mine is None:
            raise HTTPException(status_code=404, detail="You have no copy of this shared task")
        mine.template_id = None
        mine.personal_time = None
        task.deleted_at = datetime.utcnow()
        try:
            # Commits the detach, the task's removal and the edits together.
            mine = await sps.update_scheduled_prompt(db, str(mine.id), edits, user, organization)
        except Exception:
            await db.rollback()
            raise
        await self.sync_enrollments(db, task)
        return mine

    async def sync_enrollments(self, db: AsyncSession, task: SharedScheduledTask) -> None:
        """Copy the definition onto every personal row and re-register their
        jobs; remove the rows of people who can no longer use it (the task was
        deleted, unshared from them, or they left)."""
        from app.services.scheduled_prompt_service import scheduled_prompt_service as sps

        rows = list((await db.execute(
            select(ScheduledPrompt).where(
                ScheduledPrompt.template_id == str(task.id), ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalars().all())
        # Who may keep a copy, in one query (members it is shared with, or
        # everyone for 'internal'). Anyone outside it gets the full check,
        # which also covers the task's owner and admins of an orphaned task.
        allowed = await self._reached(db, task) if task.deleted_at is None and rows else set()

        async def may_keep(sp) -> bool:
            if task.deleted_at is not None:
                return False
            if str(sp.user_id) in allowed:
                return True
            return await can_use(db, task, await db.get(User, sp.user_id))

        for sp in rows:
            if not await may_keep(sp):
                # Gone for them: the copy leaves their list (its run reports
                # stay). Shared with them again later, they get a fresh copy.
                sp.is_active = False
                sp.deleted_at = datetime.utcnow()
            else:
                self._copy_definition(task, sp)
        await db.commit()
        for sp in rows:
            sps._remove_job(sp.id)
            if sp.is_active:
                sps._register_job(sp)

    @staticmethod
    def _copy_definition(task: SharedScheduledTask, sp: ScheduledPrompt) -> None:
        sp.title = task.title
        prompt = dict(task.prompt or {})
        if str(sp.user_id) != str(task.created_by):
            # The publisher's model pick is theirs: someone else runs with
            # their own default model (they may have no grant for this one).
            prompt.pop("model_id", None)
            prompt.pop("reasoning_effort", None)
        sp.prompt = prompt
        sp.cron_schedule = cron_at_time(task.cron_schedule, sp.personal_time)
        sp.run_once_at = None
        sp.spawn_new_report = True
        sp.data_source_ids = list(task.data_source_ids) if task.data_source_ids else None
        sp.agent_folder_ids = list(task.agent_folder_ids) if task.agent_folder_ids else None
        # The results go to the person who turned it on, and nobody else.
        sp.notification_subscribers = [{"type": "user", "id": str(sp.user_id)}]

    # ── everyone: list / turn on / off / own time ──

    async def list_for_user(self, db: AsyncSession, user: User, organization: Organization,
                            view: str = "shared_with_me") -> List[dict]:
        """Shared tasks split the way dashboards are.

        ``mine``: the tasks this person manages (is_owner): the ones they
        published, and for an admin also those whose publisher left or is no
        longer an admin. Listed with their own scheduled tasks. ``shared_with_me``:
        tasks shared with them that they do not manage, to turn on for
        themselves (a publisher who lost the admin role finds their own task
        here). Each comes with the caller's own on/off state and time.
        """
        from app.core.permission_resolver import principal_can_act_in_org

        if not await principal_can_act_in_org(db, user, str(organization.id)):
            return []
        uid = str(user.id)
        all_tasks = list((await db.execute(
            select(SharedScheduledTask).where(
                SharedScheduledTask.organization_id == str(organization.id),
                SharedScheduledTask.deleted_at.is_(None),
            ).order_by(SharedScheduledTask.created_at.desc())
        )).scalars().all())
        if not all_tasks:
            return []
        admin = await is_full_admin(db, user, str(organization.id))
        # Whether each publisher still manages their tasks, once per publisher.
        manages: dict = {}
        owned = set()
        if admin:
            for t in all_tasks:
                if t.created_by and str(t.created_by) == uid:
                    owned.add(t.id)
                    continue
                key = str(t.created_by or "")
                if key not in manages:
                    manages[key] = await _publisher_manages(db, t)
                if not manages[key]:
                    owned.add(t.id)
        if view == "mine":
            tasks = [t for t in all_tasks if t.id in owned]
        else:
            granted = set((await db.execute(
                shares.granted_ids(SHARE_TYPE, uid, str(organization.id)))).scalars().all())
            tasks = [t for t in all_tasks if t.id not in owned and (
                t.visibility == "internal"
                or (t.visibility == "shared" and str(t.id) in {str(g) for g in granted})
                or (t.created_by and str(t.created_by) == uid))]
        if not tasks:
            return []
        ids = [t.id for t in tasks]
        mine = {
            str(sp.template_id): sp for sp in (await db.execute(
                select(ScheduledPrompt).where(
                    ScheduledPrompt.template_id.in_(ids),
                    ScheduledPrompt.user_id == str(user.id),
                    ScheduledPrompt.deleted_at.is_(None),
                )
            )).scalars().all()
        }
        enrolled_counts: dict = {}
        if admin:
            from sqlalchemy import func
            enrolled_counts = {str(tid): n for tid, n in (await db.execute(
                select(ScheduledPrompt.template_id, func.count(ScheduledPrompt.id)).where(
                    ScheduledPrompt.template_id.in_(ids),
                    ScheduledPrompt.is_active == True,  # noqa: E712
                    ScheduledPrompt.deleted_at.is_(None),
                ).group_by(ScheduledPrompt.template_id)
            )).all()}
        authors = {str(u.id): (u.name or u.email) for u in (await db.execute(
            select(User).where(User.id.in_([t.created_by for t in tasks if t.created_by]))
        )).scalars().all()}
        manage = view == "mine"  # only the owner manages a shared task
        return [self.describe(t, mine.get(str(t.id)), manage=manage,
                              enrolled_count=enrolled_counts.get(str(t.id), 0) if manage else None,
                              shared_by=authors.get(str(t.created_by)))
                for t in tasks]

    async def describe_for(self, db: AsyncSession, task: SharedScheduledTask, user: User) -> dict:
        """The task as its owner sees it right after a change: their own copy
        and how many people have it on."""
        from sqlalchemy import func

        mine = (await db.execute(
            select(ScheduledPrompt).where(
                ScheduledPrompt.template_id == str(task.id),
                ScheduledPrompt.user_id == str(user.id),
                ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        enrolled = (await db.execute(
            select(func.count(ScheduledPrompt.id)).where(
                ScheduledPrompt.template_id == str(task.id),
                ScheduledPrompt.is_active == True,  # noqa: E712
                ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalar() or 0
        author = await db.get(User, task.created_by) if task.created_by else None
        return self.describe(task, mine, manage=True, enrolled_count=enrolled,
                             shared_by=(author.name or author.email) if author else None)

    def describe(self, task: SharedScheduledTask, sp: Optional[ScheduledPrompt], *, manage: bool,
                 enrolled_count: Optional[int] = None, shared_by: Optional[str] = None) -> dict:
        from app.services.scheduled_prompt_service import scheduled_prompt_service as sps

        out = {
            "id": str(task.id),
            "title": task.title,
            "prompt": task.prompt,
            "cron_schedule": task.cron_schedule,
            "default_time": default_time(task.cron_schedule),
            "data_source_ids": task.data_source_ids,
            "agent_folder_ids": task.agent_folder_ids,
            "visibility": task.visibility,
            "revised_at": task.revised_at,
            "revised_fields": task.revised_fields or [],
            "created_at": task.created_at,
            "updated_at": task.updated_at,
            "can_manage": manage,
            # Who published it; None once they have no account here.
            "shared_by": shared_by,
            "enrollment": None,
        }
        if manage:
            out["user_ids"] = [str(s.user_id) for s in task.shares if s.user_id]
            out["group_ids"] = [str(s.group_id) for s in task.shares if s.group_id]
            out["enrolled_count"] = enrolled_count or 0
        if sp is not None:
            out["enrollment"] = {
                "scheduled_prompt_id": str(sp.id),
                "report_id": str(sp.report_id),
                "is_active": bool(sp.is_active),
                "personal_time": sp.personal_time,
                "last_run_at": sp.last_run_at,
                "next_run_at": sps.next_run_at(str(sp.id)) if sp.is_active else None,
                # Changed since this person last looked. Never for whoever
                # manages it or published it: they made the change.
                "updated": bool(
                    not manage and str(sp.user_id) != str(task.created_by or "")
                    and task.revised_at is not None
                    and (sp.template_seen_at is None or task.revised_at > sp.template_seen_at)
                ),
            }
        return out

    async def set_enrollment(self, db: AsyncSession, task_id: str, data, user: User,
                             organization: Organization) -> dict:
        """Turn the task on or off for the caller and/or set their own time.

        Turning it on the first time gives them a host report of their own and
        a personal ScheduledPrompt row; later toggles reuse that row."""
        from app.services.scheduled_prompt_service import scheduled_prompt_service as sps

        task = await self._get(db, task_id, organization)
        # Plain ids: a lost creation race rolls the session back, and every
        # ORM object in it (task, user, organization) is expired after that.
        tid, uid, oid = str(task.id), str(user.id), str(organization.id)
        sp = (await db.execute(
            select(ScheduledPrompt).where(
                ScheduledPrompt.template_id == tid,
                ScheduledPrompt.user_id == uid,
                ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalar_one_or_none()

        fields = data.model_fields_set
        wants_on = data.is_active is True
        if (wants_on or sp is None) and not await can_use(db, task, user):
            # Not shared with them: as good as not there.
            raise HTTPException(status_code=404, detail="Shared scheduled task not found")
        # The task's owner always gets a copy, even switched off: it is the
        # task they open and edit from their own list.
        if sp is None and not wants_on and not await is_owner(db, task, user):
            if "personal_time" in fields:
                raise HTTPException(status_code=400, detail="Turn the task on to set your own time")
            return self.describe(task, None, manage=False)

        if sp is None:
            from sqlalchemy.exc import IntegrityError
            try:
                sp = await self._create_enrollment(db, task, user, organization)
            except IntegrityError:
                # Another request (the bar, the bell, the list) created it
                # first; _create_enrollment removed its own host report.
                task = await db.get(SharedScheduledTask, tid, populate_existing=True)
                sp = (await db.execute(
                    select(ScheduledPrompt).where(
                        ScheduledPrompt.template_id == tid,
                        ScheduledPrompt.user_id == uid,
                        ScheduledPrompt.deleted_at.is_(None),
                    )
                )).scalar_one()

        if "personal_time" in fields:
            sp.personal_time = normalize_time(data.personal_time)
        if data.is_active is not None:
            sp.is_active = bool(data.is_active)
        if data.seen:
            sp.template_seen_at = datetime.utcnow()
        self._copy_definition(task, sp)
        await db.commit()
        await db.refresh(sp)
        sps._remove_job(sp.id)
        if sp.is_active:
            sps._register_job(sp)
        try:
            from app.ee.audit.service import audit_service
            await audit_service.log(
                db=db, organization_id=oid,
                action="scheduled_prompt.enrolled" if sp.is_active else "scheduled_prompt.unenrolled",
                user_id=uid, resource_type="shared_scheduled_task", resource_id=tid,
                details={"scheduled_prompt_id": str(sp.id), "personal_time": sp.personal_time},
            )
        except Exception:
            pass
        return self.describe(task, sp, manage=False)

    async def _create_enrollment(self, db, task: SharedScheduledTask, user: User,
                                 organization: Organization) -> ScheduledPrompt:
        """The person's own host report and schedule row. Agents and folders
        they cannot use are left out rather than failing: every run spawns a
        report that re-checks their access anyway."""
        from app.schemas.report_schema import ReportCreate
        from app.services.report_service import ReportService

        ds_ids, folders = await self._usable_for(db, task, user, organization)
        report = await ReportService().create_report(
            db=db,
            report_data=ReportCreate(title=task.title, files=[], data_sources=ds_ids, agent_folder_ids=folders),
            current_user=user,
            organization=organization,
        )
        report_id = str(report.id)
        sp = ScheduledPrompt(
            report_id=report_id,
            user_id=str(user.id),
            template_id=str(task.id),
            prompt=task.prompt,
            cron_schedule=task.cron_schedule,
            is_active=False,
            spawn_new_report=True,
            # Just turned on: they see the task as it is now.
            template_seen_at=datetime.utcnow(),
        )
        db.add(sp)
        from sqlalchemy.exc import IntegrityError
        try:
            await db.flush()
        except IntegrityError:
            # Lost the race for this person's one live copy: take back the
            # host report we just made, then let the caller reuse the winner.
            await db.rollback()
            from app.models.report import Report
            orphan = await db.get(Report, report_id)
            if orphan is not None:
                orphan.deleted_at = datetime.utcnow()
                await db.commit()
            raise
        return sp


    async def _usable_for(self, db, task: SharedScheduledTask, user: User, organization: Organization):
        """The task's agents and folders this person can use, in order."""
        from app.ai.tools.implementations.agent_focus_common import accessible_agents
        from app.services.folder_service import visible_branch

        usable = {str(a.id) for a in await accessible_agents(db, organization, user)}
        ds_ids = [str(i) for i in (task.data_source_ids or []) if str(i) in usable]
        folders = []
        for fid in task.agent_folder_ids or []:
            try:
                await visible_branch(db, organization.id, user.id, fid)
                folders.append(fid)
            except HTTPException:
                continue
        return ds_ids, folders

    async def duplicate(self, db: AsyncSession, task_id: str, data, user: User,
                        organization: Organization) -> ScheduledPrompt:
        """An ordinary scheduled task of the caller's own, made from a shared
        task they can use: theirs to edit, and no longer tied to the shared
        task (its later edits, unsharing or deletion leave it alone).

        It starts switched off (nobody runs anything they did not turn on),
        at the caller's own time of day if they set one, with only the agents
        and folders they can use, and its results go to them alone.
        ``stop_shared`` also turns their copy of the shared task off, so the
        two do not both run."""
        from app.schemas.report_schema import ReportCreate
        from app.schemas.scheduled_prompt_schema import ScheduledPromptCreate
        from app.services.report_service import ReportService
        from app.services.scheduled_prompt_service import scheduled_prompt_service as sps

        task = await self._get(db, task_id, organization)
        if not await can_use(db, task, user):
            raise HTTPException(status_code=404, detail="Shared scheduled task not found")
        copy = (await db.execute(
            select(ScheduledPrompt).where(
                ScheduledPrompt.template_id == str(task.id),
                ScheduledPrompt.user_id == str(user.id),
                ScheduledPrompt.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        title = ((data.title or "").strip() or task.title)[:255]
        prompt = dict(task.prompt or {})
        if not _is_publisher(task, user):
            prompt.pop("model_id", None)
            prompt.pop("reasoning_effort", None)
        ds_ids, folders = await self._usable_for(db, task, user, organization)
        report = await ReportService().create_report(
            db=db,
            report_data=ReportCreate(title=title, files=[], data_sources=ds_ids, agent_folder_ids=folders),
            current_user=user,
            organization=organization,
        )
        sp = await sps.create_scheduled_prompt(
            db, str(report.id),
            ScheduledPromptCreate(
                title=title, prompt=prompt,
                cron_schedule=cron_at_time(task.cron_schedule, copy.personal_time if copy else None),
                is_active=False, spawn_new_report=True,
                notification_subscribers=[{"type": "user", "id": str(user.id)}],
                data_source_ids=ds_ids or None, agent_folder_ids=folders or None,
            ),
            user, organization,
        )
        if data.stop_shared and copy is not None and copy.is_active:
            copy.is_active = False
            await db.commit()
            sps._remove_job(copy.id)
        logger.info("Duplicated shared scheduled task %s as %s", task.id, sp.id)
        return sp


shared_scheduled_task_service = SharedScheduledTaskService()
