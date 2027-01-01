"""Watches: a query checked on a schedule against a simple rule, as its owner.

This module owns a person's watches: creating them, changing them, and what
they look like to a reader. The checks themselves are in watch_runner.py, the
messages in watch_alerts.py, sharing in shared_watch_service.py.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.organization import Organization
from app.models.organization_settings import OrganizationSettings
from app.models.user import User
from app.models.watch import (
    ACTION_PROMPT, STATUS_WAITING, SharedWatch, Watch, WatchCheck,
)
from app.services import watch_query, watch_rules

logger = logging.getLogger(__name__)

# What a watch checks, when, and what it does: copied between a person's watch
# and the shared definition.
QUERY_FIELDS = ("code", "parameters", "applied_params", "data_source_ids",
                "source_step_id", "source_report_id", "source_entity_id")
RULE_FIELDS = ("rule", "trip_after")
SCHEDULE_FIELDS = ("cron_schedule", "interval_minutes")
ACTION_FIELDS = ("action", "prompt", "agent_ids", "agent_folder_ids", "notify_on_normal", "remind_every_hours")
DEFINITION_FIELDS = ("title",) + QUERY_FIELDS + RULE_FIELDS + SCHEDULE_FIELDS + ACTION_FIELDS

DEFAULTS = {
    "enable_watches": True,
    "watch_min_interval_minutes": 1,
    "watch_shared_min_interval_minutes": 60,
    "watch_max_active_per_user": 20,
    "watch_max_people_per_shared": 50,
    "watch_max_runs_per_day": 10,
    "watch_history_days": 90,
}


# ── organization settings and time ───────────────────────────────────────

async def org_settings(db: AsyncSession, organization_id: str) -> SimpleNamespace:
    """The organization's watch settings and timezone."""
    s = (await db.execute(select(OrganizationSettings).where(
        OrganizationSettings.organization_id == str(organization_id)))).scalar_one_or_none()
    values = {}
    for key, default in DEFAULTS.items():
        v = default
        if s is not None:
            cfg = s.get_config(key)
            v = getattr(cfg, "value", cfg)
        if isinstance(default, bool):
            values[key] = default if v is None else bool(v)
        else:
            try:
                values[key] = max(1, int(v))
            except (TypeError, ValueError):
                values[key] = default
    cfg = (s.config if s is not None and isinstance(s.config, dict) else {}) or {}
    values["timezone"] = cfg.get("timezone") or "UTC"
    return SimpleNamespace(**values)


async def require_enabled(db: AsyncSession, organization: Organization) -> SimpleNamespace:
    s = await org_settings(db, str(organization.id))
    if not s.enable_watches:
        raise AppError.forbidden(ErrorCode.WATCH_DISABLED, "Watches are turned off for this organization")
    return s


def next_check(w: Any, tz: str, now: Optional[datetime] = None) -> datetime:
    """The next check after `now` (naive UTC, like every stored time)."""
    now = now or datetime.utcnow()
    if w.interval_minutes:
        step = timedelta(minutes=int(w.interval_minutes))
        base = getattr(w, "next_check_at", None)
        if base is None or base > now:
            return now + step
        # Keep the rhythm of the schedule and skip what was missed.
        return base + step * (int((now - base) / step) + 1)
    from apscheduler.triggers.cron import CronTrigger

    from app.services.scheduled_prompt_service import _parse_cron_expression
    try:
        zone = ZoneInfo(tz or "UTC")
    except Exception:
        zone = ZoneInfo("UTC")
    trigger = CronTrigger(**_parse_cron_expression(w.cron_schedule), timezone=zone)
    at = trigger.get_next_fire_time(None, now.replace(tzinfo=timezone.utc) + timedelta(seconds=1))
    if at is None:
        raise ValueError(f"'{w.cron_schedule}' never comes")
    return at.astimezone(timezone.utc).replace(tzinfo=None)


def check_schedule(cron: Optional[str], interval: Optional[int], minimum: int) -> tuple:
    """(cron, interval), exactly one set, or a refusal."""
    if bool(cron) == bool(interval):
        raise AppError.bad_request(ErrorCode.WATCH_SCHEDULE_INVALID, "Choose a daily time or an interval")
    if interval:
        if int(interval) < minimum:
            raise AppError.bad_request(ErrorCode.WATCH_INTERVAL_MIN,
                                       f"The shortest interval is {minimum} minutes", minutes=minimum)
        return None, int(interval)
    from app.services.shared_scheduled_task_service import validate_cron
    try:
        cron = validate_cron(cron)
        # Names it does not know, or a day that never comes, fail here.
        next_check(SimpleNamespace(interval_minutes=None, cron_schedule=cron), "UTC")
        return cron, None
    except (HTTPException, ValueError) as e:
        raise AppError.bad_request(ErrorCode.WATCH_SCHEDULE_INVALID, "Choose a daily time or an interval") from e


def start_over(w: Watch) -> None:
    """What it checks changed: forget the state and check afresh."""
    w.status = STATUS_WAITING
    w.match_streak = w.failure_streak = 0
    w.tripped_at = w.last_notified_at = None
    w.error_code = w.error_message = None
    w.pending_event = w.pending_since = None
    w.revision = (w.revision or 0) + 1
    w.claimed_until = None


def plan_first_check(w: Watch, tz: str) -> None:
    """An interval starts right away; a daily watch waits for its time."""
    w.next_check_at = datetime.utcnow() if w.interval_minutes else next_check(w, tz)


# ── reading ──────────────────────────────────────────────────────────────

async def masked(db_value: Any, organization_id: str) -> Any:
    """Values as people may see them: the organization's display redaction."""
    if not db_value:
        return db_value
    from app.ai.llm.pii.display import load_and_redact_grid
    from app.dependencies import async_session_maker
    return await load_and_redact_grid(db_value, str(organization_id), async_session_maker)


async def shared_watch_of(db: AsyncSession, w: Watch) -> Optional[SharedWatch]:
    """The shared watch this is a copy of."""
    if not w.template_id:
        return None
    return (await db.execute(select(SharedWatch).where(
        SharedWatch.id == str(w.template_id), SharedWatch.organization_id == str(w.organization_id),
        SharedWatch.deleted_at.is_(None)))).scalar_one_or_none()


async def conversation_of(db: AsyncSession, report_id: Optional[str], user_id: str, organization_id: str):
    """The person's own live conversation with that id: a prompt may run there."""
    from app.models.report import Report
    if not report_id:
        return None
    return (await db.execute(select(Report).where(
        Report.id == str(report_id), Report.organization_id == str(organization_id), Report.user_id == str(user_id),
        Report.report_type == "regular", Report.status != "archived", Report.deleted_at.is_(None)))).scalar_one_or_none()


def describe_conversation(report) -> Optional[dict]:
    """`shared`: others can open it, so they see what a run there finds."""
    if report is None:
        return None
    return {"id": str(report.id), "title": report.title,
            "shared": bool(report.conversation_visibility != "none" or report.project_id)}


async def _names(db: AsyncSession, ids) -> Dict[str, str]:
    ids = {str(i) for i in ids if i}
    if not ids:
        return {}
    rows = (await db.execute(select(User.id, User.name, User.email).where(User.id.in_(ids)))).all()
    return {str(i): (n or e) for i, n, e in rows}


async def _may_view_code(db, user, organization) -> bool:
    from app.core.code_visibility import can_view_code
    from app.core.permission_resolver import resolve_permissions
    return can_view_code(await resolve_permissions(db, str(user.id), str(organization.id)))


class WatchService:

    async def get(self, db: AsyncSession, watch_id: str, user: User, organization: Organization) -> Watch:
        """The person's own watch, or 404."""
        w = (await db.execute(select(Watch).where(
            Watch.id == str(watch_id), Watch.organization_id == str(organization.id),
            Watch.user_id == str(user.id), Watch.deleted_at.is_(None),
        ))).scalar_one_or_none()
        if w is None:
            raise AppError.not_found(ErrorCode.WATCH_NOT_FOUND, "Watch not found")
        return w

    async def list(self, db: AsyncSession, user: User, organization: Organization, *, everyone: bool = False) -> dict:
        from app.services.shared_scheduled_task_service import is_full_admin
        from app.services.shared_watch_service import shared_watch_service

        settings = await org_settings(db, str(organization.id))
        admin = await is_full_admin(db, user, str(organization.id))
        if everyone and not admin:
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "Only an admin can see everyone's watches")
        q = select(Watch).where(Watch.organization_id == str(organization.id),
                                Watch.deleted_at.is_(None), Watch.is_draft.is_(False))
        q = q.where(Watch.user_id != str(user.id)) if everyone else q.where(Watch.user_id == str(user.id))
        rows = (await db.execute(q.order_by(Watch.created_at.desc()))).scalars().all()
        return {
            "watches": await self.describe_many(db, rows, user, organization),
            "invites": [] if everyone else await shared_watch_service.invites(db, user, organization),
            "settings": {
                "enabled": settings.enable_watches,
                "min_interval_minutes": settings.watch_min_interval_minutes,
                "shared_min_interval_minutes": settings.watch_shared_min_interval_minutes,
                "max_active": settings.watch_max_active_per_user,
                "history_days": settings.watch_history_days,
                "timezone": settings.timezone,
                "can_share": admin,
            },
        }

    async def describe(self, db, w: Watch, user: User, organization: Organization) -> dict:
        return (await self.describe_many(db, [w], user, organization))[0]

    async def describe_many(self, db, rows: List[Watch], user: User, organization: Organization) -> List[dict]:
        """What `user` sees. Someone else's watch (the admin list) comes
        without its values, error text and prompt."""
        templates = {str(t.id): t for t in (await db.execute(select(SharedWatch).where(
            SharedWatch.organization_id == str(organization.id),
            SharedWatch.id.in_({w.template_id for w in rows if w.template_id})))).scalars().all()}
        names = await _names(db, {w.user_id for w in rows} | {t.created_by for t in templates.values()})
        enrolled = dict((await db.execute(
            select(Watch.template_id, func.count()).where(
                Watch.organization_id == str(organization.id),
                Watch.template_id.in_(templates.keys()), Watch.deleted_at.is_(None),
                Watch.is_active.is_(True)).group_by(Watch.template_id))).all()) if templates else {}
        sees_code = await _may_view_code(db, user, organization)
        ds_names = await self._agent_names(db, organization, rows)
        out = []
        own_reports = await self._own_reports(db, user, organization, {w.source_report_id for w in rows if w.source_report_id})
        for w in rows:
            mine = str(w.user_id) == str(user.id)
            t = templates.get(str(w.template_id)) if w.template_id else None
            owns_shared = t is not None and str(t.created_by) == str(w.user_id)
            d = {
                "id": str(w.id), "title": w.title, "rule": w.rule, "trip_after": w.trip_after,
                "cron_schedule": w.cron_schedule, "interval_minutes": w.interval_minutes,
                "personal_time": w.personal_time,
                "action": w.action, "notify_on_normal": bool(w.notify_on_normal),
                "remind_every_hours": w.remind_every_hours, "auto_run": bool(w.auto_run),
                "is_active": bool(w.is_active), "is_draft": bool(w.is_draft),
                "status": "paused" if not w.is_active and not w.is_draft else w.status,
                "tripped_at": w.tripped_at, "last_checked_at": w.last_checked_at,
                "next_check_at": w.next_check_at if w.is_active and not w.is_draft else None,
                "error_code": w.error_code,
                "user_id": str(w.user_id), "user_name": names.get(str(w.user_id)), "mine": mine,
                "data_sources": [{"id": i, "name": ds_names.get(i)} for i in (w.data_source_ids or [])],
                "source": {"step_id": w.source_step_id, "entity_id": w.source_entity_id,
                           # The conversation is its owner's: nobody else can open it.
                           "report_id": w.source_report_id if w.source_report_id in own_reports else None},
                "created_at": w.created_at,
                "shared": None,
            }
            if mine:
                d.update({
                    "last_value": await masked(w.last_value, organization.id),
                    "error_message": w.error_message if sees_code else None,
                    "run_report": describe_conversation(
                        await conversation_of(db, w.run_report_id, user.id, organization.id)),
                    "prompt": w.prompt, "agent_ids": w.agent_ids or [], "agent_folder_ids": w.agent_folder_ids or [],
                    "agents": [{"id": i, "name": ds_names.get(i)} for i in (w.agent_ids or [])],
                    "fixed_dates": watch_rules.fixed_dates(w.code, w.applied_params),
                    # The trip whose prompt may still be started by hand.
                    "can_run_prompt": bool(w.action == ACTION_PROMPT and w.trip_check_id and not w.prompt_started_at),
                    "trip_check_id": w.trip_check_id, "prompt_report_id": w.prompt_report_id,
                    **({"code": w.code} if sees_code else {}),
                })
            if t is not None:
                d["shared"] = {
                    "id": str(t.id), "visibility": t.visibility,
                    "owner_id": str(t.created_by or ""), "owner_name": names.get(str(t.created_by)),
                    "is_owner": owns_shared, "people_count": int(enrolled.get(str(t.id)) or 0),
                    "updated": bool(mine and not owns_shared and t.revised_at
                                    and (w.template_seen_at is None or t.revised_at > w.template_seen_at)),
                    "updated_fields": t.revised_fields or [],
                    "cron_schedule": t.cron_schedule,  # the owner's time, next to a personal one
                }
                if owns_shared and mine:
                    d["shared"]["user_ids"] = [str(s.user_id) for s in t.shares if s.user_id]
                    d["shared"]["group_ids"] = [str(s.group_id) for s in t.shares if s.group_id]
            out.append(d)
        return out

    async def _own_reports(self, db, user, organization, ids) -> set:
        from app.models.report import Report
        if not ids:
            return set()
        return {str(i) for i in (await db.execute(select(Report.id).where(
            Report.id.in_(ids), Report.organization_id == str(organization.id), Report.user_id == str(user.id),
            Report.deleted_at.is_(None)))).scalars()}

    async def _agent_names(self, db, organization, rows) -> Dict[str, str]:
        from app.models.data_source import DataSource
        ids = {str(i) for w in rows for i in (w.data_source_ids or []) + (w.agent_ids or [])}
        if not ids:
            return {}
        return {str(i): n for i, n in (await db.execute(select(DataSource.id, DataSource.name).where(
            DataSource.id.in_(ids), DataSource.organization_id == str(organization.id)))).all()}

    async def checks(self, db, watch_id: str, user: User, organization: Organization, limit: int = 200) -> List[dict]:
        w = await self.get(db, watch_id, user, organization)
        rows = (await db.execute(select(WatchCheck).where(
            WatchCheck.watch_id == str(w.id), WatchCheck.deleted_at.is_(None),
        ).order_by(WatchCheck.checked_at.desc()).limit(limit))).scalars().all()
        values = await masked([c.value for c in rows], organization.id) or []
        return [{"id": str(c.id), "checked_at": c.checked_at, "status": c.status, "value": v,
                 "matched": c.matched, "tripped": bool(c.tripped), "error_code": c.error_code,
                 "report_id": c.report_id} for c, v in zip(rows, values)]

    # ── the form ──

    async def preview(self, db, data, user: User, organization: Organization) -> dict:
        """Run the query once as the person: its columns, some rows, and what
        the rule would say now."""
        await require_enabled(db, organization)
        q = await watch_query.load_source(db, data, user, organization)
        out = {
            "title": q.title, "fixed_dates": watch_rules.fixed_dates(q.code, q.applied_params),
            "source": {"step_id": q.source_step_id, "report_id": q.source_report_id, "entity_id": q.source_entity_id},
            "report": describe_conversation(await conversation_of(db, q.source_report_id, user.id, organization.id)),
            "data_source_ids": q.data_source_ids,
            "columns": [], "default_rows": "any", "rows": [], "total_rows": 0, "result": None, "error": None,
        }
        try:
            df = await watch_query.run_query(db, q, user, organization)
            columns = await asyncio.to_thread(watch_rules.inspect_columns, df)
            out.update({
                "columns": columns, "default_rows": watch_rules.default_rows(columns), "total_rows": int(len(df)),
                "rows": await masked(watch_rules._sample(df, range(min(len(df), 5))), organization.id),
            })
            if data.rule is not None:
                o = await asyncio.to_thread(watch_rules.evaluate, data.rule.model_dump(), df)
                out["result"] = {"matched": o.matched, "value": await masked(o.value, organization.id)}
        except (watch_query.CheckError, watch_rules.RuleError) as e:
            out["error"] = {"code": e.code,
                            "message": str(e) if await _may_view_code(db, user, organization) else None}
        return out

    async def _check_action(self, db, user, organization, action, prompt, agent_ids, folder_ids) -> dict:
        if action != ACTION_PROMPT:
            return {"action": action, "prompt": None, "agent_ids": None, "agent_folder_ids": None}
        if not ((prompt or {}).get("content") or "").strip():
            raise AppError.bad_request(ErrorCode.WATCH_PROMPT_MISSING, "Write the prompt to run")
        from app.ai.tools.implementations.agent_focus_common import accessible_agents
        from app.services.folder_service import validate_scope_folders
        wanted = list(dict.fromkeys(str(i) for i in (agent_ids or []) if i))
        if wanted:
            usable = {str(a.id) for a in await accessible_agents(db, organization, user)}
            if any(i not in usable for i in wanted):
                raise AppError.bad_request(ErrorCode.WATCH_AGENTS_INVALID, "You cannot use one of these agents")
        folders = await validate_scope_folders(db, organization.id, user.id, folder_ids or [])
        return {"action": action, "prompt": prompt, "agent_ids": wanted or None, "agent_folder_ids": folders or None}

    async def _check_report(self, db, report_id, user, organization) -> Optional[str]:
        if report_id and await conversation_of(db, report_id, user.id, organization.id) is None:
            raise AppError.bad_request(ErrorCode.WATCH_REPORT_INVALID, "The prompt can only run in a conversation of yours")
        return str(report_id) if report_id else None

    async def _check_limit(self, db, user, organization, settings, exclude: Optional[str] = None) -> None:
        q = select(func.count()).select_from(Watch).where(
            Watch.organization_id == str(organization.id), Watch.user_id == str(user.id),
            Watch.deleted_at.is_(None), Watch.is_active.is_(True), Watch.is_draft.is_(False))
        if exclude:
            q = q.where(Watch.id != str(exclude))
        if int((await db.execute(q)).scalar() or 0) >= settings.watch_max_active_per_user:
            raise AppError.bad_request(ErrorCode.WATCH_LIMIT,
                                       f"You can have {settings.watch_max_active_per_user} active watches",
                                       count=settings.watch_max_active_per_user)

    # ── changing ──

    async def create(self, db, data, user: User, organization: Organization, *, draft: bool = False) -> Watch:
        settings = await require_enabled(db, organization)
        if not draft:
            await self._check_limit(db, user, organization, settings)
        cron, interval = check_schedule(data.cron_schedule, data.interval_minutes, settings.watch_min_interval_minutes)
        q = await watch_query.load_source(db, data, user, organization)
        action = await self._check_action(db, user, organization, data.action, data.prompt,
                                          data.agent_ids, data.agent_folder_ids)
        w = Watch(
            organization_id=str(organization.id), user_id=str(user.id), title=data.title.strip(),
            rule=data.rule.model_dump(), trip_after=data.trip_after, cron_schedule=cron, interval_minutes=interval,
            notify_on_normal=data.notify_on_normal, remind_every_hours=data.remind_every_hours,
            run_report_id=await self._check_report(db, data.run_report_id, user, organization),
            auto_run=data.auto_run, is_draft=draft, is_active=not draft, revision=0, status=STATUS_WAITING,
            match_streak=0, failure_streak=0, **action, **{f: getattr(q, f) for f in QUERY_FIELDS},
        )
        if not draft:
            plan_first_check(w, settings.timezone)
        db.add(w)
        await db.commit()
        await db.refresh(w)
        return w

    async def start(self, db, watch_id: str, user: User, organization: Organization) -> Watch:
        """"Start watching" on a watch the agent proposed."""
        settings = await require_enabled(db, organization)
        w = await self.get(db, watch_id, user, organization)
        if w.is_draft:
            await self._check_limit(db, user, organization, settings)
            check_schedule(w.cron_schedule, w.interval_minutes, settings.watch_min_interval_minutes)
            await watch_query.usable_sources(db, organization, user, w.data_source_ids)
            w.is_draft, w.is_active = False, True
            start_over(w)
            plan_first_check(w, settings.timezone)
            await db.commit()
            await db.refresh(w)
        return w

    async def update(self, db, watch_id: str, data, user: User, organization: Organization) -> Watch:
        from app.services.shared_watch_service import shared_watch_service

        settings = await org_settings(db, str(organization.id))
        w = await self.get(db, watch_id, user, organization)
        fields = data.model_fields_set
        template = await shared_watch_of(db, w)
        owns = template is None or str(template.created_by) == str(user.id)
        definition = fields & set(DEFINITION_FIELDS)
        if definition and not owns:
            raise AppError.forbidden(ErrorCode.WATCH_SHARED_EDIT, "Only its owner can change a shared watch. Duplicate it to make your own.")
        before = {f: getattr(w, f) for f in DEFINITION_FIELDS}

        if "title" in fields and data.title:
            w.title = data.title.strip()
        if data.rule is not None:
            w.rule = data.rule.model_dump()
        if data.trip_after is not None:
            w.trip_after = data.trip_after
        if fields & {"cron_schedule", "interval_minutes"}:
            minimum = settings.watch_shared_min_interval_minutes if template is not None else settings.watch_min_interval_minutes
            w.cron_schedule, w.interval_minutes = check_schedule(data.cron_schedule, data.interval_minutes, minimum)
        if fields & {"action", "prompt", "agent_ids", "agent_folder_ids"}:
            action = await self._check_action(
                db, user, organization, data.action or w.action,
                data.prompt if "prompt" in fields else w.prompt,
                data.agent_ids if "agent_ids" in fields else w.agent_ids,
                data.agent_folder_ids if "agent_folder_ids" in fields else w.agent_folder_ids)
            for k, v in action.items():
                setattr(w, k, v)
        if data.notify_on_normal is not None:
            w.notify_on_normal = data.notify_on_normal
        if "remind_every_hours" in fields:
            w.remind_every_hours = data.remind_every_hours
        if data.auto_run is not None:
            w.auto_run = data.auto_run
        if "run_report_id" in fields and str(data.run_report_id or "") != str(w.run_report_id or ""):
            if not owns:
                raise AppError.forbidden(ErrorCode.WATCH_SHARED_EDIT, "A shared watch opens a new session each time.")
            w.run_report_id = await self._check_report(db, data.run_report_id, user, organization)
        if "personal_time" in fields and template is not None and not owns:
            shared_watch_service.set_personal_time(w, template, data.personal_time)
        if data.seen:
            w.template_seen_at = datetime.utcnow()

        changed = [f for f in DEFINITION_FIELDS if getattr(w, f) != before[f]]
        resumed = data.is_active is True and not w.is_active and not w.is_draft
        if resumed:
            await require_enabled(db, organization)
            await self._check_limit(db, user, organization, settings, exclude=w.id)
            w.is_active = True
        elif data.is_active is False and w.is_active:
            w.is_active = False
            start_over(w)
        if resumed or set(changed) & set(RULE_FIELDS):
            start_over(w)
        if w.is_active and (resumed or set(changed) & set(RULE_FIELDS)):
            plan_first_check(w, settings.timezone)
        elif w.is_active and (set(changed) & set(SCHEDULE_FIELDS) or "personal_time" in fields):
            w.next_check_at = None
            w.next_check_at = next_check(w, settings.timezone)
        if template is not None and owns and changed:
            await shared_watch_service.publish(db, template, w, changed, settings)
        await db.commit()
        await db.refresh(w)
        return w

    async def delete(self, db, watch_id: str, user: User, organization: Organization) -> Watch:
        """Deleting the owner's watch deletes it for everyone it is shared with."""
        from app.services.shared_watch_service import shared_watch_service

        w = await self.get(db, watch_id, user, organization)
        template = await shared_watch_of(db, w)
        if template is not None and str(template.created_by) == str(user.id):
            await shared_watch_service.end(db, template)
        await self.remove(db, w)
        await db.commit()
        return w

    async def remove(self, db, w: Watch) -> None:
        from app.models.automation_share import AUTOMATION_WATCH
        from app.services.automation_transfer_service import cancel_pending
        w.deleted_at = datetime.utcnow()
        w.is_active = False
        w.revision = (w.revision or 0) + 1
        await cancel_pending(db, AUTOMATION_WATCH, str(w.id), str(w.organization_id))

    async def admin_pause(self, db, watch_id: str, admin: User, organization: Organization) -> Watch:
        """A full admin stops someone else's watch. Its owner may start it again."""
        from app.services.shared_scheduled_task_service import is_full_admin
        if not await is_full_admin(db, admin, str(organization.id)):
            raise AppError.not_found(ErrorCode.WATCH_NOT_FOUND, "Watch not found")
        w = (await db.execute(select(Watch).where(
            Watch.id == str(watch_id), Watch.organization_id == str(organization.id),
            Watch.deleted_at.is_(None), Watch.is_draft.is_(False)))).scalar_one_or_none()
        if w is None:
            raise AppError.not_found(ErrorCode.WATCH_NOT_FOUND, "Watch not found")
        if w.is_active:
            w.is_active = False
            start_over(w)
            await db.commit()
            await db.refresh(w)
        return w


async def pause_for_departed(db: AsyncSession, organization_id: str, user_id: str) -> None:
    """Their watches ran as them, so they stop. Copies other people turned on
    keep running. The caller commits."""
    for w in (await db.execute(select(Watch).where(
        Watch.organization_id == str(organization_id), Watch.user_id == str(user_id),
        Watch.deleted_at.is_(None), Watch.is_active.is_(True)))).scalars().all():
        w.is_active = False
        start_over(w)


watch_service = WatchService()
