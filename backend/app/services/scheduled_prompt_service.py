import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import List, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException

from app.models.report import report_folder_ids
from app.models.scheduled_prompt import ScheduledPrompt
from app.models.report import Report
from app.models.user import User
from app.models.organization import Organization
from app.schemas.scheduled_prompt_schema import ScheduledPromptCreate, ScheduledPromptUpdate
from app.core.scheduler import (
    claim_scheduled_run, cron_fields, drop_job, drop_job_async, put_job, scheduler, validate_cron, write_jobs_async,
)
from app.services.notification_service import notification_service
from app.services.scheduled_task_naming import synced_report_title, task_display_name
from app.settings.config import settings
from app.core.telemetry import telemetry

logger = logging.getLogger(__name__)

# cron_schedule of a one-time task (the column is NOT NULL). Not a valid cron,
# so nothing can register it as a recurring job by mistake.
ONE_TIME_CRON = "@once"
# A one-time run missed while the server was down still runs when it comes
# back within this window; past it the task is deactivated without running.
ONE_TIME_MISFIRE_GRACE = timedelta(hours=24)
# Clock skew tolerated between the browser that picked the time and the server.
_ONE_TIME_PAST_TOLERANCE = timedelta(minutes=1)


def _apply_schedule(sp: ScheduledPrompt, cron_schedule: Optional[str], run_once_at: Optional[datetime]) -> None:
    """Set the task's schedule from exactly one of a cron or a one-time instant."""
    if cron_schedule is not None and run_once_at is not None:
        raise HTTPException(status_code=400, detail="Provide either cron_schedule or run_once_at, not both")
    if run_once_at is not None:
        sp.run_once_at = run_once_at
        sp.cron_schedule = ONE_TIME_CRON
    elif cron_schedule is not None:
        try:
            valid = validate_cron(cron_schedule) is not None
        except ValueError:
            valid = False
        if not valid:
            raise HTTPException(status_code=400, detail="Invalid cron schedule")
        sp.cron_schedule = cron_schedule
        sp.run_once_at = None


def _ensure_one_time_not_past(sp: ScheduledPrompt, tolerance: timedelta = _ONE_TIME_PAST_TOLERANCE) -> None:
    """An active one-time task must still be ahead of us, or it would never fire."""
    if sp.is_active and sp.run_once_at is not None \
            and sp.run_once_at < datetime.utcnow() - tolerance:
        raise HTTPException(status_code=400, detail="run_once_at is in the past")


def _org_timezone_for_report(report_id) -> Optional[str]:
    """Resolve the org timezone (IANA string) for a report, synchronously.

    Used at cron-registration time so a scheduled prompt fires at the configured
    wall-clock time *in the organization's timezone* rather than the server's.
    Returns None on any miss/error → APScheduler falls back to its default tz
    (the prior behaviour). Storage stays UTC; only the fire schedule is shifted.
    """
    import json as _json
    try:
        from app.core.scheduler import _engine
        from sqlalchemy import text
        with _engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT os.config FROM organization_settings os "
                    "JOIN reports r ON r.organization_id = os.organization_id "
                    "WHERE r.id = :rid"
                ),
                {"rid": str(report_id)},
            ).fetchone()
        if row and row[0]:
            cfg = row[0] if isinstance(row[0], dict) else _json.loads(row[0])
            tz = cfg.get("timezone")
            return tz or None
    except Exception:
        return None
    return None


def _parse_cron_expression(cron_expression: str) -> Optional[dict]:
    """A stored cron as APScheduler kwargs; None for no schedule or a malformed one."""
    try:
        return cron_fields(cron_expression)
    except ValueError:
        return None


class ScheduledPromptService:

    def _job_id(self, sp_id: str) -> str:
        return f"scheduled_prompt_{sp_id}"

    async def ensure_can_manage(
        self,
        db: AsyncSession,
        report: Report,
        current_user: User,
        organization: Organization,
    ) -> None:
        """Authorize creating/editing a scheduled task on ``report``.

        Mirrors the REST routes' ``@requires_permission('update_reports',
        model=Report, owner_only=True)`` so every caller of the service —
        HTTP routes AND the agent tools (create/edit_scheduled_task) — goes
        through one control: the report must belong to the org, the caller
        must own it, and must hold ``update_reports``. Raises 403/404.
        """
        from app.core.permission_resolver import resolve_permissions

        if report is None or str(report.organization_id) != str(organization.id):
            raise HTTPException(status_code=404, detail="Report not found")
        if str(report.user_id) != str(current_user.id):
            raise HTTPException(status_code=403, detail="Only the report owner can manage its scheduled tasks")
        resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
        if not resolved.has_org_permission("update_reports"):
            raise HTTPException(
                status_code=403,
                detail="You need the update_reports permission to manage scheduled tasks",
            )
        from app.services.report_lifecycle import assert_live
        assert_live(report)

    async def _ensure_can_manage_prompt(
        self, db: AsyncSession, sp: ScheduledPrompt, current_user: User, organization: Organization,
    ) -> None:
        """ensure_can_manage against the schedule's HOST report (sp.report_id),
        wherever the caller is acting from (host report or a spawned run report)."""
        report = (await db.execute(select(Report).filter(Report.id == sp.report_id))).scalar_one_or_none()
        await self.ensure_can_manage(db, report, current_user, organization)

    async def _resolve_task_agents(self, db: AsyncSession, ids, user: User, organization: Organization):
        """Validate a task's agent selection and return what to store.

        Empty or None means "the host report's agents" and is stored as None.
        Every id must be a live agent the task's owner can use; anything else
        is a 400, so a task never saves a selection its runs would drop.
        """
        wanted = list(dict.fromkeys(str(i) for i in (ids or []) if i))
        if not wanted:
            return None
        from app.ai.tools.implementations.agent_focus_common import accessible_agents
        usable = {str(a.id) for a in await accessible_agents(db, organization, user)}
        unknown = [i for i in wanted if i not in usable]
        if unknown:
            raise HTTPException(status_code=400, detail="Unknown or inaccessible agents: " + ", ".join(unknown))
        return wanted

    async def create_scheduled_prompt(
        self,
        db: AsyncSession,
        report_id: str,
        data: ScheduledPromptCreate,
        current_user: User,
        organization: Organization,
    ) -> ScheduledPrompt:
        # Verify report exists and belongs to user
        result = await db.execute(select(Report).filter(Report.id == report_id))
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")
        await self.ensure_can_manage(db, report, current_user, organization)

        subscribers = [s.model_dump() for s in data.notification_subscribers] if data.notification_subscribers else None
        from app.services.folder_service import validate_scope_folders
        task_folders = await validate_scope_folders(db, organization.id, current_user.id, data.agent_folder_ids)
        task_agents = await self._resolve_task_agents(db, data.data_source_ids, current_user, organization)

        sp = ScheduledPrompt(
            report_id=report_id,
            user_id=current_user.id,
            title=(data.title or "").strip() or None,
            prompt=data.prompt,
            # Honor the requested state: the schema has always advertised
            # is_active on create, but it was pinned to True here.
            is_active=True if data.is_active is None else bool(data.is_active),
            spawn_new_report=bool(data.spawn_new_report),
            notification_subscribers=subscribers,
            data_source_ids=task_agents, agent_folder_ids=task_folders,
        )
        if data.cron_schedule is None and data.run_once_at is None:
            raise HTTPException(status_code=400, detail="Provide cron_schedule or run_once_at")
        _apply_schedule(sp, data.cron_schedule, data.run_once_at)
        _ensure_one_time_not_past(sp)
        # Name the host report after the task (the "New task" flow creates it
        # with a generic placeholder), unless someone already named it.
        report_title = synced_report_title(
            report.title, None, task_display_name(sp.title, sp.prompt, report.title))
        if report_title:
            report.title = report_title
        db.add(sp)
        await db.commit()
        await db.refresh(sp)

        # Register the cron job only when the schedule is live — a task created
        # paused must not fire (update_scheduled_prompt registers it on resume).
        if sp.is_active:
            await self.sync_jobs([sp])

        logger.info(f"Created scheduled prompt {sp.id} for report {report_id}")
        try:
            await telemetry.capture(
                "scheduled_prompt_created",
                {
                    "scheduled_prompt_id": str(sp.id),
                    "report_id": str(report_id),
                    "is_active": bool(sp.is_active),
                    "spawn_new_report": bool(sp.spawn_new_report),
                    "subscriber_count": len(subscribers) if subscribers else 0,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass
        return sp

    async def update_scheduled_prompt(
        self,
        db: AsyncSession,
        scheduled_prompt_id: str,
        data: ScheduledPromptUpdate,
        current_user: User,
        organization: Organization,
    ) -> ScheduledPrompt:
        sp = await self._get_or_404(db, scheduled_prompt_id)
        await self._ensure_can_manage_prompt(db, sp, current_user, organization)
        if sp.template_id is not None:
            # Someone's own copy of a shared task: the definition owns the
            # prompt, agents and schedule; its person may only pause/resume it,
            # and resuming needs the task to still be shared with them.
            if set(data.model_fields_set) - {"is_active"}:
                raise HTTPException(
                    status_code=400,
                    detail="This task is shared by an admin. You can turn it on or off here, or set your own time under Automations → Scheduled → Shared with me.",
                )
            if data.is_active:
                from app.models.shared_scheduled_task import SharedScheduledTask
                from app.services.shared_scheduled_task_service import can_use
                # The copy runs as its own person, so it is their access that counts.
                if not await can_use(db, await db.get(SharedScheduledTask, sp.template_id),
                                     await db.get(User, sp.user_id)):
                    raise HTTPException(status_code=403, detail="This shared task is no longer shared with you")

        host_report = await db.get(Report, sp.report_id)
        previous_name = task_display_name(sp.title, sp.prompt, host_report.title if host_report else None)
        if data.prompt is not None:
            sp.prompt = data.prompt
        if data.title is not None:
            # An explicit empty string clears the title (falls back to report title).
            sp.title = data.title.strip() or None
        if host_report is not None:
            # Renaming the task renames its report, unless the user renamed the
            # report to something of their own.
            report_title = synced_report_title(
                host_report.title, previous_name,
                task_display_name(sp.title, sp.prompt, host_report.title))
            if report_title:
                host_report.title = report_title
        _apply_schedule(sp, data.cron_schedule, data.run_once_at)
        reactivated = data.is_active is True and not sp.is_active
        if data.is_active is not None:
            sp.is_active = data.is_active
        # Only when this update moves the run time or resumes the task: editing
        # the title of a task whose run is in flight must not fail. Resuming
        # gets no clock-skew tolerance — a task whose instant has passed has
        # already run (or been dropped), and re-arming it would run it again.
        if data.run_once_at is not None:
            _ensure_one_time_not_past(sp)
        elif reactivated:
            _ensure_one_time_not_past(sp, tolerance=timedelta(0))
        if data.spawn_new_report is not None:
            sp.spawn_new_report = data.spawn_new_report
        if data.notification_subscribers is not None:
            sp.notification_subscribers = [s.model_dump() for s in data.notification_subscribers]
        if data.agent_folder_ids is not None:
            from app.services.folder_service import validate_scope_folders
            sp.agent_folder_ids = await validate_scope_folders(db, organization.id, sp.user_id, data.agent_folder_ids)
        if data.data_source_ids is not None:
            # Checked against the task's owner: their access is what the runs use.
            owner = await db.get(User, sp.user_id) or current_user
            sp.data_source_ids = await self._resolve_task_agents(db, data.data_source_ids, owner, organization)

        await db.commit()
        await db.refresh(sp)

        await self.sync_jobs([sp])

        logger.info(f"Updated scheduled prompt {sp.id}")
        return sp

    async def delete_scheduled_prompt(
        self,
        db: AsyncSession,
        scheduled_prompt_id: str,
        current_user: User,
        organization: Organization,
    ) -> None:
        sp = await self._get_or_404(db, scheduled_prompt_id)
        await self._ensure_can_manage_prompt(db, sp, current_user, organization)
        sp.deleted_at = datetime.utcnow()
        await db.commit()
        await self.sync_jobs([sp])
        logger.info(f"Deleted scheduled prompt {sp.id}")

    async def list_scheduled_prompts(
        self,
        db: AsyncSession,
        report_id: str,
    ) -> List[ScheduledPrompt]:
        result = await db.execute(
            select(ScheduledPrompt)
            .filter(ScheduledPrompt.report_id == report_id)
            .filter(ScheduledPrompt.deleted_at == None)
            .filter(ScheduledPrompt.target_type != "broadcast")  # broadcasts list their own schedule
            .order_by(ScheduledPrompt.created_at.asc())
        )
        return list(result.scalars().all())

    async def list_all_scheduled_prompts(
        self,
        db: AsyncSession,
        organization_id: str,
        page: int = 1,
        limit: int = 20,
        search: str = None,
        filter: str = 'my',
        current_user_id: str = None,
        status: str = 'all',
        include_shared_copies: bool = True,
    ) -> dict:
        """List all scheduled prompts across all reports for an organization.

        ``status`` narrows by run state: 'active' / 'paused' / 'all' (default).
        """
        from sqlalchemy import func, or_
        from sqlalchemy.orm import joinedload

        query = (
            select(ScheduledPrompt)
            .join(Report, ScheduledPrompt.report_id == Report.id)
            .filter(Report.organization_id == organization_id)
            .filter(ScheduledPrompt.deleted_at == None)
            .filter(ScheduledPrompt.target_type != "broadcast")  # broadcasts list their own schedule
            .filter(Report.deleted_at == None)
            .options(joinedload(ScheduledPrompt.report), joinedload(ScheduledPrompt.user))
        )

        if filter == 'my' and current_user_id:
            query = query.filter(ScheduledPrompt.user_id == current_user_id)
        elif filter == 'shared' and current_user_id:
            query = query.filter(ScheduledPrompt.user_id != current_user_id)

        if not include_shared_copies:
            query = query.filter(ScheduledPrompt.template_id.is_(None))

        if status == 'active':
            query = query.filter(ScheduledPrompt.is_active == True)  # noqa: E712
        elif status == 'paused':
            query = query.filter(ScheduledPrompt.is_active == False)  # noqa: E712

        if search:
            search_term = f"%{search}%"
            query = query.filter(
                or_(
                    ScheduledPrompt.title.ilike(search_term),
                    Report.title.ilike(search_term),
                )
            )

        # Count total
        count_query = select(func.count()).select_from(query.subquery())
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0

        total_pages = max(1, (total + limit - 1) // limit)

        # Fetch page
        query = query.order_by(ScheduledPrompt.created_at.desc())
        query = query.offset((page - 1) * limit).limit(limit)
        result = await db.execute(query)
        prompts = list(result.unique().scalars().all())

        return {
            "prompts": prompts,
            "meta": {
                "total": total,
                "page": page,
                "limit": limit,
                "total_pages": total_pages,
                "has_next": page < total_pages,
                "has_prev": page > 1,
            }
        }

    async def get_scheduled_prompt(
        self,
        db: AsyncSession,
        scheduled_prompt_id: str,
    ) -> ScheduledPrompt:
        return await self._get_or_404(db, scheduled_prompt_id)

    def next_run_at(self, sp_id: str):
        """Next fire time from the live APScheduler job (None when paused).

        Read rather than stored: the job is the source of truth, and it already
        accounts for the org timezone the cron was registered with.
        """
        try:
            job = scheduler.get_job(job_id=self._job_id(str(sp_id)))
            return getattr(job, "next_run_time", None) if job else None
        except Exception:
            return None

    def _next_run_label(self, sp_id: str) -> str | None:
        """When the schedule fires next, for a failure alert.

        A cron failure is not the end of the schedule — saying when it will try
        again is the difference between "something broke" and "something broke,
        here's your window to fix it".

        The job is registered in the org's timezone, so `next_run_time` is
        already tz-aware there; `%Z` keeps the zone visible rather than leaving
        the reader to guess. Deliberately a bare timestamp and not a sentence:
        the sentence around it is localized by the caller, and this ISO-ish
        shape reads the same in every language a `%b`-style one would not.
        """
        nxt = self.next_run_at(sp_id)
        if not nxt:
            return None
        try:
            return nxt.strftime("%Y-%m-%d %H:%M %Z").strip()
        except Exception:
            return None

    async def last_run_status_map(self, db: AsyncSession, sps: list) -> dict:
        """Verdict of each schedule's most recent run, keyed by schedule id.

        Two queries for the whole page, not two per row: the list is the first
        place a broken schedule should be visible, but it is also the hottest
        automations request there is.

        In report-per-run mode the latest run is the newest stamped report; in
        host-report mode every run appends to the host, so the host's last
        system turn IS the last run.
        """
        from app.services.automation_alerts import last_run_statuses

        if not sps:
            return {}
        spawn_ids = [str(sp.id) for sp in sps if sp.spawn_new_report]
        latest_report: dict[str, str] = {}
        if spawn_ids:
            try:
                rows = (await db.execute(
                    select(Report.scheduled_prompt_id, Report.id)
                    .filter(Report.scheduled_prompt_id.in_(spawn_ids))
                    .filter(Report.deleted_at == None)  # noqa: E711
                    .order_by(Report.created_at.asc())
                )).all()
                # Ascending, so the last row per schedule is its newest run.
                latest_report = {str(sp_id): str(rid) for sp_id, rid in rows}
            except Exception:
                logger.warning("scheduled prompts: latest-run lookup failed", exc_info=True)
        for sp in sps:
            if not sp.spawn_new_report and sp.report_id:
                latest_report[str(sp.id)] = str(sp.report_id)
        # A schedule that has never run has no report to ask about.
        latest_report = {k: v for k, v in latest_report.items()
                         if any(str(sp.id) == k and sp.last_run_at for sp in sps)}
        statuses = await last_run_statuses(db, list(latest_report.values()))
        return {sp_id: statuses.get(rid) for sp_id, rid in latest_report.items() if statuses.get(rid)}

    async def list_runs(
        self,
        db: AsyncSession,
        scheduled_prompt_id: str,
        limit: int = 20,
    ) -> dict:
        """Past runs of a schedule: the reports it produced, newest first.

        In report-per-run mode that is one row per fire (reports carry a
        `scheduled_prompt_id` stamp). In host-report mode every run appends to
        the same report, so the caller gets that single report back with
        `spawns_reports=False` to render it differently.
        """
        from sqlalchemy import func

        from app.services.automation_alerts import last_run_statuses

        sp = await self._get_or_404(db, scheduled_prompt_id)

        if not sp.spawn_new_report:
            report = await db.get(Report, sp.report_id)
            runs = []
            if report is not None and report.deleted_at is None:
                statuses = await last_run_statuses(db, [str(report.id)])
                runs.append({"report_id": str(report.id), "title": report.title,
                             "created_at": report.created_at,
                             "status": statuses.get(str(report.id))})
            return {"runs": runs, "total": len(runs), "spawns_reports": False}

        base = (
            select(Report)
            .filter(Report.scheduled_prompt_id == str(sp.id))
            .filter(Report.deleted_at == None)  # noqa: E711
        )
        total = (await db.execute(
            select(func.count()).select_from(base.subquery())
        )).scalar() or 0
        rows = (await db.execute(
            base.order_by(Report.created_at.desc()).limit(limit)
        )).scalars().all()
        statuses = await last_run_statuses(db, [str(r.id) for r in rows])
        return {
            "runs": [{"report_id": str(r.id), "title": r.title, "created_at": r.created_at,
                      "status": statuses.get(str(r.id))}
                     for r in rows],
            "total": total,
            "spawns_reports": True,
        }

    # ---- Execution (called by APScheduler, no HTTP context) ----

    async def scheduled_run_prompt(self, scheduled_prompt_id: str, force: bool = False):
        """Execute a scheduled prompt. Called by APScheduler cron trigger.

        ``force=True`` bypasses the cross-worker claim and is used for manual
        "Run now" triggers: a single request initiated by one user should always
        run, even if a cron fire for the same job landed in the current claim
        window.
        """
        # Every uvicorn worker/replica runs its own scheduler against the shared
        # job store, so this fires once per worker. Claim the run so exactly one
        # worker proceeds — otherwise subscribers get one email per worker.
        if not force and not await asyncio.to_thread(claim_scheduled_run, self._job_id(scheduled_prompt_id)):
            return
        from app.dependencies import async_session_maker
        from app.services.completion_service import CompletionService
        completion_service = CompletionService()
        from app.schemas.completion_v2_schema import CompletionCreate
        from app.schemas.completion_schema import PromptSchema

        async with async_session_maker() as db:
            sp = await db.get(ScheduledPrompt, scheduled_prompt_id)
            # A manual "Run now" (force) runs even while the schedule is paused;
            # an automated cron fire respects the is_active flag.
            if not sp or sp.deleted_at or (not sp.is_active and not force):
                # The row is what counts: a job left behind stops here.
                await drop_job_async(self._job_id(scheduled_prompt_id))
                return

            # A one-time task is consumed by its first run, scheduled or "Run
            # now": deactivate it before running so it never fires again. The
            # conditional UPDATE lets exactly one fire win when several workers
            # (or a fire and a manual run) race for it.
            if sp.run_once_at is not None:
                consumed = await db.execute(
                    update(ScheduledPrompt)
                    .where(ScheduledPrompt.id == sp.id, ScheduledPrompt.is_active == True)  # noqa: E712
                    .values(is_active=False)
                )
                await db.commit()
                await drop_job_async(self._job_id(sp.id))
                if consumed.rowcount == 0 and not force:
                    return
                sp.is_active = False

            # A broadcast target fires the broadcast directly (rerun saved
            # code → drafts → send or wait for approval); no agent run.
            if getattr(sp, "target_type", "prompt") == "broadcast" and sp.broadcast_id:
                sp.last_run_at = datetime.utcnow()
                await db.commit()
                from app.services.broadcast_service import broadcast_service
                await broadcast_service.fire_scheduled(sp.broadcast_id)
                return

            user = await db.get(User, sp.user_id)
            if not user:
                logger.error(f"Scheduled prompt {sp.id}: user {sp.user_id} not found")
                return

            report = await db.get(Report, sp.report_id)
            if not report:
                logger.error(f"Scheduled prompt {sp.id}: report {sp.report_id} not found")
                return
            from app.services.report_lifecycle import is_deleted
            if is_deleted(report):
                # Its report was deleted: the task went with it.
                logger.warning(f"Scheduled prompt {sp.id}: report {sp.report_id} is deleted; removing the task.")
                sp.deleted_at = datetime.utcnow()
                await db.commit()
                await drop_job_async(self._job_id(sp.id))
                return

            organization = await db.get(Organization, report.organization_id)
            if not organization:
                logger.error(f"Scheduled prompt {sp.id}: organization not found")
                return

            # Membership invariant: don't keep running a departed member's
            # schedule as them. If the owner is no longer bound to the org
            # (removed directly or via LDAP/OIDC/SCIM sync), deactivate the
            # schedule and drop its cron job instead of firing it.
            from app.core.permission_resolver import principal_can_act_in_org
            if not await principal_can_act_in_org(db, user, str(organization.id)):
                logger.warning(
                    f"Scheduled prompt {sp.id}: owner {sp.user_id} is deactivated or no "
                    f"longer a member of org {organization.id}; deactivating schedule."
                )
                sp.is_active = False
                await db.commit()
                await drop_job_async(self._job_id(sp.id))
                return

            # Someone's own copy of a shared task runs only while the task
            # still exists and is still shared with them.
            run_folders = run_agents = None
            if sp.template_id is not None:
                may_run, run_folders, run_agents = await self._shared_copy_may_run(db, sp, user, organization)
                if not may_run:
                    return
                if (sp.agent_folder_ids or sp.data_source_ids) and not run_folders and not run_agents:
                    # The task's agents and folders are all out of this
                    # person's reach right now. Running anyway would mean
                    # either no agents at all or "every agent I can reach" —
                    # neither is what was shared — so skip and say so.
                    from app.services.automation_alerts import RunOutcome, notify_owner_of_failure
                    await notify_owner_of_failure(
                        db, kind="task", automation_id=str(sp.id),
                        automation_name=task_display_name(sp.title, sp.prompt, report.title) or "Scheduled task",
                        owner=user, organization=organization,
                        outcome=RunOutcome(ok=False, error_code="no_agent_access",
                                           error_message="You don't have access to the agents this shared task uses."),
                        report_id=str(report.id), next_run_at=self._next_run_label(sp.id),
                    )
                    return

            # The run executes as this member in this organization.
            from app.core.request_org import set_request_organization_id
            set_request_organization_id(str(organization.id))

            # Routing: spawn_new_report = fresh dated report per run (clean
            # snapshot, no context growth), else run in the host report
            # (default — keeps cross-run memory for trend commentary).
            target_report = report
            if sp.spawn_new_report:
                try:
                    target_report = await self._spawn_run_report(db, sp, report, user, organization,
                                                                 folders_override=run_folders,
                                                                 agents_override=run_agents)
                except Exception as e:
                    logger.error(f"Scheduled prompt {sp.id}: spawning run report failed: {e}")
                    return

            response = None
            raised = None
            try:
                prompt_data = PromptSchema(**sp.prompt)
                response = await completion_service.create_completion(
                    db=db,
                    report_id=target_report.id,
                    completion_data=CompletionCreate(prompt=prompt_data),
                    current_user=user,
                    organization=organization,
                    background=False,
                    scheduled_prompt_id=sp.id,
                    # The task's own agents. A spawned run report is created
                    # with them attached, so it needs no override.
                    run_folder_ids=sp.agent_folder_ids if target_report is report else None,
                    run_data_source_ids=(
                        list(sp.data_source_ids)
                        if sp.data_source_ids and target_report is report else None
                    ),
                )
            except Exception as e:
                raised = e
                logger.error(f"Scheduled prompt {sp.id} execution failed: {e}")

            # Update last_run_at
            sp.last_run_at = datetime.utcnow()
            await db.commit()

            # Did it actually work? The agent's usual failure mode is to return
            # normally with an errored system completion, so "no exception" is
            # not success — ask the run itself.
            from app.services.automation_alerts import RunOutcome, notify_owner_of_failure, run_outcome
            if raised is not None:
                outcome = RunOutcome(ok=False, error_code="unknown", error_message=str(raised)[:1000])
            else:
                outcome = await run_outcome(db, target_report.id)

            if not outcome.ok:
                # Tell the owner, and tell nobody else: the subscriber list means
                # "send me the results", and a failed run has none. Emailing it
                # anyway is how a dead schedule used to look healthy for weeks.
                await notify_owner_of_failure(
                    db,
                    kind="task",
                    automation_id=str(sp.id),
                    automation_name=task_display_name(sp.title, sp.prompt, report.title) or "Scheduled task",
                    owner=user,
                    organization=organization,
                    outcome=outcome,
                    report_id=str(target_report.id),
                    next_run_at=self._next_run_label(sp.id),
                )
                return

            # Build execution summary from response
            exec_summary = self._build_execution_summary(response)

            # Send notification
            if sp.notification_subscribers:
                from app.dependencies import _locale_from_org
                base_url = getattr(settings.bow_config, 'base_url', 'http://localhost:3000') if settings.bow_config else 'http://localhost:3000'
                # Link to where the run actually landed (the spawned report in
                # report-per-run mode); grouping stays keyed on the schedule's
                # host report so repeated runs still collapse to one inbox row.
                report_url = f"{base_url}/reports/{target_report.id}"
                try:
                    from app.services.inbox_service import inbox_service
                    user_ids = [str(s.get("id")) for s in sp.notification_subscribers
                                if s.get("type") == "user" and s.get("id")]
                    if user_ids:
                        es = exec_summary or {}
                        await inbox_service.notify_users(
                            db, organization_id=str(report.organization_id), user_ids=user_ids,
                            source="schedule", type="scheduled_run",
                            title=f'"{sp.title or target_report.title or "Untitled"}" ran',
                            body=(f"Your scheduled report ran — {es.get('iterations', 0)} steps, "
                                  f"{es.get('queries', 0)} queries, {es.get('artifacts', 0)} artifacts."),
                            link=f"/reports/{target_report.id}",
                            subject={"kind": "report", "report_id": str(target_report.id),
                                     "i18n": {"report": sp.title or target_report.title or "Untitled",
                                              "iterations": es.get('iterations', 0),
                                              "queries": es.get('queries', 0),
                                              "artifacts": es.get('artifacts', 0)}},
                            group_key=f"schedule:{report.id}",
                        )
                except Exception:
                    logger.warning("scheduled-run in-app notification failed", exc_info=True)
                asyncio.create_task(
                    notification_service.send_scheduled_prompt_results(
                        report_id=target_report.id,
                        report_title=target_report.title or "Untitled Report",
                        subscribers=sp.notification_subscribers,
                        report_url=report_url,
                        exec_summary=exec_summary,
                        locale=_locale_from_org(organization),
                    )
                )

    async def _shared_copy_may_run(self, db: AsyncSession, sp: ScheduledPrompt, user: User,
                                   organization: Organization):
        """For a personal copy of a shared task: remove it (and say no) when
        the task was deleted or is no longer shared with its person.

        Returns (may_run, folders, agents): the copy's folders and agents this
        person can use right now, for this run only, or (True, None, None)
        when the task names neither. The copy itself keeps the full lists, so
        an agent or folder out of reach for a moment comes back on the next run."""
        from app.models.shared_scheduled_task import SharedScheduledTask
        from app.services.shared_scheduled_task_service import can_use

        task = await db.get(SharedScheduledTask, sp.template_id)
        if task is None or not await can_use(db, task, user):
            logger.warning(
                f"Scheduled prompt {sp.id}: shared task {sp.template_id} is gone or no longer "
                f"shared with {sp.user_id}; deactivating."
            )
            sp.is_active = False
            sp.deleted_at = datetime.utcnow()
            await db.commit()
            await drop_job_async(self._job_id(sp.id))
            return False, None, None
        if not sp.agent_folder_ids and not sp.data_source_ids:
            return True, None, None
        folders = []
        if sp.agent_folder_ids:
            from app.services.folder_service import visible_branch
            for fid in sp.agent_folder_ids:
                try:
                    await visible_branch(db, organization.id, user.id, fid)
                    folders.append(fid)
                except HTTPException:
                    continue
        agents = []
        if sp.data_source_ids:
            from app.ai.tools.implementations.agent_focus_common import accessible_agents
            usable = {str(a.id) for a in await accessible_agents(db, organization, user)}
            agents = [str(i) for i in sp.data_source_ids if str(i) in usable]
        return True, folders, agents

    async def _spawn_run_report(self, db: AsyncSession, sp: ScheduledPrompt, host_report: Report, user: User,
                                organization: Organization, folders_override: Optional[list] = None,
                                agents_override: Optional[list] = None) -> Report:
        """Report-per-run routing: create a fresh, dated report for this run.

        Copies the host report's data source attachments (create_report
        re-validates the creator's access, so drifted access is dropped) and
        stamps scheduled_prompt_id provenance for the 🕐 origin indicator.
        """
        from app.services.report_service import ReportService
        from app.schemas.report_schema import ReportCreate

        if folders_override is not None or agents_override is not None:
            # A shared task's copy: the folders and agents its person can use
            # for this run, as they are (never the host report's, which may
            # hold the ones now out of reach). The run is skipped before this
            # when the task would be left with nothing.
            folders = list(folders_override or [])
            ds_ids = [str(i) for i in (agents_override or [])]
        else:
            ds_ids = (
                [str(i) for i in (sp.data_source_ids or [])] if sp.data_source_ids or sp.agent_folder_ids
                else [str(ds.id) for ds in (host_report.data_sources or [])]
            )
            folders = sp.agent_folder_ids or ([] if sp.data_source_ids else report_folder_ids(host_report))
        run_date = datetime.utcnow().strftime("%b %d, %Y")
        name = task_display_name(sp.title, sp.prompt, host_report.title) or "Scheduled run"
        title = f"{name} — {run_date}"

        # Stay in the host report's project so a schedule that lives in a
        # project keeps its dated runs there instead of scattering them to the
        # root. If access to the project has since gone, fall back to the root
        # rather than losing the run.
        report_schema = None
        if getattr(host_report, "project_id", None):
            try:
                report_schema = await ReportService().create_report(
                    db=db,
                    report_data=ReportCreate(title=title, files=[], agent_folder_ids=folders, data_sources=ds_ids,
                                             project_id=str(host_report.project_id)),
                    current_user=user,
                    organization=organization,
                )
            except HTTPException as e:
                logger.warning(
                    "Scheduled prompt %s: cannot spawn into project %s (%s) — spawning at the root",
                    sp.id, host_report.project_id, getattr(e, "detail", e),
                )
        if report_schema is None:
            report_schema = await ReportService().create_report(
                db=db,
                report_data=ReportCreate(title=title, files=[], agent_folder_ids=folders, data_sources=ds_ids),
                current_user=user,
                organization=organization,
            )
        spawned = await db.get(Report, report_schema.id)
        spawned.scheduled_prompt_id = str(sp.id)
        spawned.mode = getattr(host_report, "mode", "chat") or "chat"
        await db.commit()
        logger.info(f"Scheduled prompt {sp.id}: spawned run report {spawned.id} ({title})")
        return spawned

    def _build_execution_summary(self, response) -> dict:
        """Extract execution stats from CompletionsV2Response."""
        summary = {
            "iterations": 0,
            "queries": 0,
            "artifacts": 0,
            "last_content": None,
        }
        if not response:
            return summary

        for c in (response.completions or []):
            if c.role != 'system':
                continue
            blocks = c.completion_blocks or []
            summary["iterations"] = len(blocks)
            for b in blocks:
                te = getattr(b, 'tool_execution', None)
                if not te:
                    continue
                tool_name = getattr(te, 'tool_name', '')
                status = getattr(te, 'status', '')
                if tool_name == 'create_data' and status == 'success' and getattr(te, 'created_step_id', None):
                    summary["queries"] += 1
                if tool_name in ('create_artifact', 'edit_artifact') and status == 'success':
                    summary["artifacts"] += 1
            # Get the last block's content as summary text
            for b in reversed(blocks):
                content = getattr(b, 'content', None)
                if content:
                    # The email/notification renders plain text: drop
                    # `{{cite:…}}` markers (they're chips only on the web).
                    from app.ai.citations import strip_citations
                    summary["last_content"] = strip_citations(content)
                    break

        return summary

    # ---- Startup re-registration ----

    async def register_all_jobs(self):
        """Re-register APScheduler jobs for all active scheduled prompts. Call on app startup."""
        prompts = await self._scheduled_rows()
        for sp in prompts:
            await write_jobs_async(self._write_job, self._job_id(sp.id), sp)
        try:
            await self._drop_orphan_jobs({self._job_id(sp.id) for sp in prompts})
        except Exception:
            # Never keeps the server from starting: an orphan stops at its next fire.
            logger.exception("Could not check for scheduled prompt jobs without a task")
        logger.info(f"Registered {len(prompts)} scheduled prompt jobs on startup")

    async def reconcile_jobs(self) -> None:
        """On the leader, every few minutes: jobs without an active task go
        (one kept firing when its removal failed), tasks without a job get it
        back. A job that is there is left as it is, so a due fire is not moved."""
        present = await asyncio.to_thread(self._present_job_ids)
        prompts = await self._scheduled_rows()
        for sp in prompts:
            if self._job_id(sp.id) not in present and await write_jobs_async(
                    self._write_job, self._job_id(sp.id), sp):
                logger.info(f"Scheduled prompt {sp.id}: missing job restored")
        await self._drop_orphan_jobs({self._job_id(sp.id) for sp in prompts}, present)

    # ---- Internal helpers ----

    async def _scheduled_rows(self) -> list:
        """The tasks that should have a job. A one-time run missed for longer
        than the grace window is dropped, not run late: it is deactivated here
        so it stops being registered."""
        from app.dependencies import async_session_maker

        async with async_session_maker() as db:
            prompts = (await db.execute(
                select(ScheduledPrompt)
                .filter(ScheduledPrompt.is_active == True)  # noqa: E712
                .filter(ScheduledPrompt.deleted_at == None)  # noqa: E711
            )).scalars().all()
            cutoff = datetime.utcnow() - ONE_TIME_MISFIRE_GRACE
            expired = {sp.id for sp in prompts if sp.run_once_at is not None and sp.run_once_at < cutoff}
            for sp in prompts:
                if sp.id in expired:
                    sp.is_active = False
                    logger.warning(f"Scheduled prompt {sp.id}: one-time run at {sp.run_once_at} was missed; deactivating")
            if expired:
                await db.commit()
            return [self._job_view(sp) for sp in prompts if sp.id not in expired]

    async def _drop_orphan_jobs(self, wanted: set, present: Optional[set] = None) -> None:
        if present is None:
            present = await asyncio.to_thread(self._present_job_ids)
        orphans = present - wanted
        if not orphans:
            return
        # A task saved since `wanted` was read is not an orphan.
        from app.dependencies import async_session_maker
        ids = [job_id[len(self._job_id("")):] for job_id in orphans]
        async with async_session_maker() as db:
            live = set((await db.execute(
                select(ScheduledPrompt.id).where(
                    ScheduledPrompt.id.in_(ids), ScheduledPrompt.is_active == True,  # noqa: E712
                    ScheduledPrompt.deleted_at.is_(None)))).scalars().all())
        orphans = [self._job_id(i) for i in ids if i not in live]
        if orphans and await drop_job_async(*orphans):
            logger.info(f"Removed {len(orphans)} scheduled prompt jobs without an active task")

    def _present_job_ids(self) -> set:
        return {job.id for job in scheduler.get_jobs() if job.id.startswith(self._job_id(""))}

    @staticmethod
    def _job_view(sp: ScheduledPrompt) -> SimpleNamespace:
        """What a job is made of, readable from another thread (the row's
        session is not)."""
        return SimpleNamespace(id=str(sp.id), report_id=sp.report_id, run_once_at=sp.run_once_at,
                               cron_schedule=sp.cron_schedule)

    async def sync_jobs(self, sps: list) -> None:
        """Make each task's job match its row. Call after the commit."""
        views = [(self._job_view(sp), bool(sp.is_active) and sp.deleted_at is None) for sp in sps]
        for view, live in views:
            await write_jobs_async(self._write_job if live else self._drop_view, self._job_id(view.id), view)

    def _write_job(self, _job_id: str, view) -> None:
        self._register_job(view)

    def _drop_view(self, job_id: str, _view) -> None:
        drop_job(job_id)

    def _register_job(self, sp):
        """The task's job, added or replaced (none for a cron that is not one)."""
        if sp.run_once_at is not None:
            # An absolute instant, so no org timezone is involved.
            put_job(
                self._job_id(sp.id), self.scheduled_run_prompt, 'date',
                run_date=sp.run_once_at.replace(tzinfo=timezone.utc),
                args=[sp.id],
                misfire_grace_time=int(ONE_TIME_MISFIRE_GRACE.total_seconds()),
            )
            return
        cron_params = _parse_cron_expression(sp.cron_schedule)
        if cron_params is None:
            drop_job(self._job_id(sp.id))
            return
        # Fire the cron in the org's timezone when configured (UTC/server-local
        # fallback otherwise). The job re-registers on update/restart, so a later
        # timezone change is picked up then.
        tz = _org_timezone_for_report(sp.report_id)
        if tz:
            cron_params = {**cron_params, 'timezone': tz}
        put_job(self._job_id(sp.id), self.scheduled_run_prompt, 'cron', args=[sp.id], **cron_params)

    async def _get_or_404(self, db: AsyncSession, sp_id: str) -> ScheduledPrompt:
        result = await db.execute(
            select(ScheduledPrompt)
            .filter(ScheduledPrompt.id == sp_id)
            .filter(ScheduledPrompt.deleted_at == None)
        )
        sp = result.scalar_one_or_none()
        if not sp:
            raise HTTPException(status_code=404, detail="Scheduled prompt not found")
        return sp


scheduled_prompt_service = ScheduledPromptService()
