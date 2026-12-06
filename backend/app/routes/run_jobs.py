"""Per-tile chart runs (dashboard_run_jobs) for both dashboard surfaces.

Published dashboard (/d/{ref}) and the conversation's dashboard
(/reports/{id}) share one contract:

- POST   .../runs            queue the reader's charts (open / refresh / run_rest);
                             returns at once with the jobs.
- GET    .../runs            snapshot of the reader's jobs (also keeps the tab's
                             jobs watched: the polling fallback is a heartbeat).
- GET    .../runs/stream     server-sent events: one `job` event per change.
- POST   .../runs/stop       the reader's Stop.
- POST   .../runs/heartbeat  the tab is still open.
- GET    .../runs/history    ended and open jobs with their queries (editors and
                             the owner see everyone's; others their own).

See app/services/dashboard_run_jobs.py for the rules.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.embed_auth import viewer_optional
from app.core.json_response import json_response
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization, release_request_db
from app.errors import AppError, ErrorCode
from app.models.organization import Organization
from app.models.report import Report
from app.routes.company_content import require_stored_company_content
from app.models.user import User

router = APIRouter(tags=["dashboard-runs"])

TRIGGERS = ("open", "refresh", "run_rest")


class RunsRequest(BaseModel):
    tab_id: str | None = Field(default=None, max_length=64)
    trigger: str = "open"
    query_ids: list[str] | None = None
    artifact_id: str | None = None
    params: dict | None = None


class TabRequest(BaseModel):
    tab_id: str | None = Field(default=None, max_length=64)


def _private(data, status_code: int = 200):
    response = json_response(data)
    response.status_code = status_code
    response.headers["Cache-Control"] = "private, no-store"
    return response


# How often the stream sends `:hb`; the page answers each with a heartbeat
# (well inside dashboard_run_jobs.UNWATCHED_GRACE_SECONDS).
HEARTBEAT_SECONDS = 10.0


async def _queue(db, **kwargs):
    from app.services import dashboard_run_jobs

    try:
        out = await dashboard_run_jobs.enqueue(db, **kwargs)
    except dashboard_run_jobs.TooManyOpenJobs as e:
        response = _private({"detail": str(e), "code": "too_many_open_jobs", "retry_after": e.retry_after}, 429)
        response.headers["Retry-After"] = str(e.retry_after)
        return response
    if dashboard_run_jobs.inline_mode():
        await dashboard_run_jobs.runner.drain()
        out["jobs"] = [j for j in await dashboard_run_jobs.snapshot(db, scope_id=kwargs["scope_id"],
                                                                     user_id=kwargs["user_id"])
                       if j["id"] in {x["id"] for x in out["jobs"]}]
    return out


async def _linked(db, run_id: str) -> int:
    """How many jobs the history row `run_id` counts: those queued for it,
    not open ones of an earlier run it joined."""
    from sqlalchemy import func, select

    from app.models.dashboard_run_job import DashboardRunJob

    return int((await db.execute(select(func.count(DashboardRunJob.id)).where(
        DashboardRunJob.prerun_id == run_id))).scalar() or 0)


async def _stream(scope_id: str, user_id: str, tab_id: str | None, db):
    import asyncio

    from fastapi.responses import StreamingResponse

    from app.streaming.delivery import NO_BUFFER_HEADERS
    from app.streaming.run_job_hub import format_event, run_job_hub

    await release_request_db(db)  # never pin a pool slot for the stream's lifetime
    sub = run_job_hub.subscribe(scope_id, user_id, tab_id)

    async def gen():
        # Ends when the hub closes the subscription (its tab stopped sending
        # heartbeats): a closed connection is not reported to this route.
        try:
            yield ":connected\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(sub.queue.get(), timeout=HEARTBEAT_SECONDS)
                except asyncio.TimeoutError:
                    if sub.closed:
                        return
                    yield ":hb\n\n"  # the tab answers with its heartbeat; keeps proxies from reaping it
                    continue
                if ev is None or sub.closed:
                    return
                yield format_event(ev)
        finally:
            run_job_hub.unsubscribe(sub)

    return StreamingResponse(gen(), media_type="text/event-stream", headers=NO_BUFFER_HEADERS)


def _before(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise AppError.bad_request(ErrorCode.VALIDATION, "before must be an ISO timestamp")


def _open_freshness_floor():
    """With "refresh when opened", a reader's own result older than the
    refresh-on-open interval is out of date on their next open."""
    from datetime import datetime, timedelta

    from app.services.report_service import REFRESH_ON_VIEW_MIN_INTERVAL_SECONDS

    return datetime.utcnow() - timedelta(seconds=REFRESH_ON_VIEW_MIN_INTERVAL_SECONDS)


# ── published dashboard: /d/{ref} ────────────────────────────────────────

async def _open_release(db, ref: str, user):
    from app.services import dashboard_access

    if user is None:
        raise AppError.unauthorized()
    artifact, release = await dashboard_access.open_published(db, ref, user, viewer_layout=True)
    if release.viewer_layout:
        raise AppError.bad_request(ErrorCode.VALIDATION, "This dashboard loads its rows on open")
    return artifact, release


@router.post("/d/{ref}/runs")
async def queue_published_runs(ref: str, payload: RunsRequest, db: AsyncSession = Depends(get_async_db),
                               user: User | None = Depends(viewer_optional)):
    """Queue the reader's charts. `open` and `run_rest`: only charts without a
    fresh result of theirs. `refresh`: every chart (cooldown applies)."""
    from app.models.dashboard_run_job import SCOPE_RELEASE
    from app.services import dashboard_runs
    from app.services.dashboard_access import holds_snapshot

    if payload.trigger not in TRIGGERS:
        raise AppError.bad_request(ErrorCode.VALIDATION, "Unknown trigger")
    artifact, release = await _open_release(db, ref, user)
    if await holds_snapshot(db, artifact, release, user):
        raise AppError.bad_request(ErrorCode.VALIDATION, "The owner refreshes the dashboard itself, not as a reader")
    # Who may run, and as whom: refused here, before anything is queued.
    await dashboard_runs.run_identity(db, artifact, release, user, refuse_strangers=True)
    if payload.params:
        await dashboard_runs.require_filter_member(db, artifact, user)
    fresh_after = None
    if payload.trigger == "open" and artifact.refresh_on_view:
        from app.services.dashboard_data import snapshot_shown_to_readers

        if not await snapshot_shown_to_readers(db, artifact, release):
            # "Refresh when opened" on a dashboard every reader runs as
            # themselves: the owner's refresh skips them ("viewer"), so their
            # own open is the refresh -- a result older than the interval
            # counts as out of date, as the owner's last_run_at does.
            fresh_after = _open_freshness_floor()
    targets, unrunnable = await dashboard_runs.reader_job_targets(
        db, release, user, only_stale=payload.trigger != "refresh", query_ids=payload.query_ids,
        params=payload.params, fresh_after=fresh_after)
    out = await _queue(db, organization_id=str(release.organization_id), artifact_id=str(artifact.id),
                       scope=SCOPE_RELEASE, scope_id=str(release.id), user_id=str(user.id), targets=targets,
                       trigger=payload.trigger, tab_id=payload.tab_id)
    if not isinstance(out, dict):
        return out
    out["unrunnable"] = unrunnable
    out["scope_id"] = str(release.id)
    return _private(out)


@router.get("/d/{ref}/runs")
async def published_runs_snapshot(ref: str, tab_id: str | None = Query(default=None, max_length=64),
                                  db: AsyncSession = Depends(get_async_db),
                                  user: User | None = Depends(viewer_optional)):
    from app.services import dashboard_run_jobs

    _, release = await _open_release(db, ref, user)
    await dashboard_run_jobs.heartbeat(db, scope_id=str(release.id), user_id=str(user.id), tab_id=tab_id)
    jobs = await dashboard_run_jobs.snapshot(db, scope_id=str(release.id), user_id=str(user.id))
    return _private({"scope_id": str(release.id), "jobs": jobs})


@router.get("/d/{ref}/runs/stream")
async def published_runs_stream(ref: str, tab_id: str | None = Query(default=None, max_length=64),
                                db: AsyncSession = Depends(get_async_db),
                                user: User | None = Depends(viewer_optional)):
    _, release = await _open_release(db, ref, user)
    return await _stream(str(release.id), str(user.id), tab_id, db)


@router.post("/d/{ref}/runs/heartbeat")
async def published_runs_heartbeat(ref: str, payload: TabRequest, db: AsyncSession = Depends(get_async_db),
                                   user: User | None = Depends(viewer_optional)):
    from app.services import dashboard_run_jobs

    _, release = await _open_release(db, ref, user)
    touched = await dashboard_run_jobs.heartbeat(db, scope_id=str(release.id), user_id=str(user.id),
                                                 tab_id=payload.tab_id)
    return _private({"watched": touched})


@router.post("/d/{ref}/runs/stop")
async def stop_published_runs(ref: str, db: AsyncSession = Depends(get_async_db),
                              user: User | None = Depends(viewer_optional)):
    from app.services import dashboard_run_jobs

    _, release = await _open_release(db, ref, user)
    return _private(await dashboard_run_jobs.stop(db, scope_id=str(release.id), user_id=str(user.id),
                                                  by_user_id=str(user.id)))


@router.get("/d/{ref}/runs/history")
async def published_runs_history(ref: str, limit: int = Query(default=100, ge=1, le=500),
                                 before: str | None = None, db: AsyncSession = Depends(get_async_db),
                                 user: User | None = Depends(viewer_optional)):
    """Run jobs of the dashboard. Its editors (and owner) see everyone's;
    any other reader sees their own."""
    from app.services import dashboard_access, dashboard_run_jobs

    if user is None:
        raise AppError.unauthorized()
    artifact, _ = await dashboard_access.open_published(db, ref, user, viewer_layout=True)
    everyone = await dashboard_access.can_edit(db, artifact, user)
    items = await dashboard_run_jobs.history(db, artifact_id=str(artifact.id),
                                             user_id=None if everyone else str(user.id),
                                             limit=limit, before=_before(before))
    return _private({"items": items, "everyone": everyone})


# ── the conversation's dashboard: /reports/{id} ──────────────────────────

async def _report_for(db, report_id: str, user: User, organization: Organization):
    from app.services.report_service import ReportService

    service = ReportService()
    try:
        report = await service._load_report_for_rerun(db, str(report_id))
    except Exception:
        report = None
    if report is None or str(report.organization_id) != str(organization.id):
        raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND)
    owner = str(report.user_id) == str(user.id)
    if not owner:
        await service._check_visibility(db, report, 'artifact_visibility', user)
    return report, owner


@requires_permission('update_reports', model=Report, owner_only=True)
async def _owner_may_refresh(report_id: str, current_user: User, db: AsyncSession, organization: Organization):
    """The same gate as POST /reports/{id}/rerun, for the owner's jobs."""
    return True


@router.post("/reports/{report_id}/runs", dependencies=[Depends(require_stored_company_content)])
async def queue_report_runs(report_id: str, payload: RunsRequest, db: AsyncSession = Depends(get_async_db),
                            user: User = Depends(current_user),
                            organization: Organization = Depends(get_current_organization)):
    """The owner's refresh (the shared rows, one step per job) or a reader's
    run (their own rows) of the conversation's dashboard."""
    from app.models.dashboard_run_job import SCOPE_REPORT
    from app.services.dashboard_runs import report_fresh_step_ids
    from app.services.report_service import ReportService

    if payload.trigger not in TRIGGERS:
        raise AppError.bad_request(ErrorCode.VALIDATION, "Unknown trigger")
    report, owner = await _report_for(db, report_id, user, organization)
    service = ReportService()
    if owner and payload.trigger == "open":
        return _private({"jobs": [], "skipped": [], "unrunnable": [], "scope_id": str(report.id), "owner": True})
    if owner:
        await _owner_may_refresh(report_id=str(report.id), current_user=user, db=db, organization=organization)
    else:
        # Refused before anything is queued (who may run, as whom). Only the
        # check: each job builds its connection's clients when it runs, so a
        # slow or failing connection shows on its charts, not as a page that
        # waits for every client before anything is queued.
        _, credential_user = await service.viewer_run_identity(db, report, user)
        # The agents it runs on (409 when none is usable): database reads
        # only, like the identity -- no client is built here.
        await service.viewer_run_agents(db, report, credential_user)
    query_ids = payload.query_ids or await service._artifact_query_ids(
        db, str(report.id), payload.artifact_id, with_dependencies=not owner)
    pairs, unrunnable_count = await service._rerun_target_steps(db, query_ids)
    from sqlalchemy import select

    from app.models.step import Step
    step_query = dict((await db.execute(select(Step.id, Step.query_id).where(
        Step.id.in_([sid for sid, _ in pairs])))).all()) if pairs else {}
    step_updated = dict((await db.execute(select(Step.id, Step.updated_at).where(
        Step.id.in_([sid for sid, _ in pairs])))).all()) if pairs else {}
    fresh: set[str] = set()
    if not owner and payload.trigger != "refresh":
        own_rows = []
        if payload.trigger == "open" and pairs:
            from app.services import conversation_dashboard
            from app.services.viewer_data_policy import report_snapshot_withheld

            dashboard = await conversation_dashboard.refresh_on_view_dashboard(db, report, payload.artifact_id, user)
            if dashboard.refresh_on_view if dashboard is not None else report.refresh_on_view:
                # "Refresh when opened" for the charts whose stored rows the
                # reader is not shown (each runs as themselves): the owner's
                # refresh on open does not reach them, so their own open is
                # the refresh (see /d). Charts shown the stored rows are
                # refreshed by the owner's refresh on open: no copy of theirs.
                own_rows = [str(sid) for sid, code in pairs
                            if await report_snapshot_withheld(db, str(report.id), code=code)]
        rest = [str(sid) for sid, _ in pairs if str(sid) not in set(own_rows)]
        fresh = await report_fresh_step_ids(db, rest, str(user.id))
        if own_rows:
            fresh |= await report_fresh_step_ids(db, own_rows, str(user.id), fresh_after=_open_freshness_floor())
    targets, unrunnable = [], []
    for sid, code in pairs:
        if not (code or "").strip():
            unrunnable.append({"step_id": str(sid), "query_id": step_query.get(sid), "reason": "The query has no code"})
            continue
        if str(sid) in fresh:
            continue
        targets.append({"step_id": str(sid), "query_id": str(step_query.get(sid) or "") or None,
                        "floor": step_updated.get(sid)})
    # The owner's Run refreshes the dashboard's own rows: a row of its
    # refresh history, finished when its charts all ended.
    run_id = None
    if owner and payload.trigger == "refresh" and targets:
        from app.services import dashboard_owner_run

        run_id = await dashboard_owner_run.start(db, report, payload.artifact_id, user)
    try:
        out = await _queue(db, organization_id=str(report.organization_id), artifact_id=payload.artifact_id,
                           scope=SCOPE_REPORT, scope_id=str(report.id), user_id=str(user.id), targets=targets,
                           trigger=payload.trigger, tab_id=payload.tab_id, prerun_id=run_id)
    except BaseException:
        if run_id:
            from app.services import dashboard_owner_run

            await dashboard_owner_run.queued(run_id, 0)  # nothing queued: no row
        raise
    if run_id:
        from app.services import dashboard_owner_run

        # Refused (429), or every chart joined a run already open: none of
        # its own, so no row.
        await dashboard_owner_run.queued(run_id, await _linked(db, run_id))
    if not isinstance(out, dict):
        return out
    out["unrunnable"] = unrunnable + ([{"reason": "A query has no version that can run"}] * unrunnable_count)
    out["scope_id"] = str(report.id)
    out["owner"] = owner
    return _private(out)


@router.get("/reports/{report_id}/runs")
async def report_runs_snapshot(report_id: str, tab_id: str | None = Query(default=None, max_length=64),
                               db: AsyncSession = Depends(get_async_db), user: User = Depends(current_user),
                               organization: Organization = Depends(get_current_organization)):
    from app.services import dashboard_run_jobs

    report, _ = await _report_for(db, report_id, user, organization)
    await dashboard_run_jobs.heartbeat(db, scope_id=str(report.id), user_id=str(user.id), tab_id=tab_id)
    jobs = await dashboard_run_jobs.snapshot(db, scope_id=str(report.id), user_id=str(user.id))
    return _private({"scope_id": str(report.id), "jobs": jobs})


@router.get("/reports/{report_id}/runs/stream")
async def report_runs_stream(report_id: str, tab_id: str | None = Query(default=None, max_length=64),
                             db: AsyncSession = Depends(get_async_db), user: User = Depends(current_user),
                             organization: Organization = Depends(get_current_organization)):
    report, _ = await _report_for(db, report_id, user, organization)
    return await _stream(str(report.id), str(user.id), tab_id, db)


@router.post("/reports/{report_id}/runs/heartbeat")
async def report_runs_heartbeat(report_id: str, payload: TabRequest, db: AsyncSession = Depends(get_async_db),
                                user: User = Depends(current_user),
                                organization: Organization = Depends(get_current_organization)):
    from app.services import dashboard_run_jobs

    report, _ = await _report_for(db, report_id, user, organization)
    touched = await dashboard_run_jobs.heartbeat(db, scope_id=str(report.id), user_id=str(user.id),
                                                 tab_id=payload.tab_id)
    return _private({"watched": touched})


@router.post("/reports/{report_id}/runs/stop")
async def stop_report_runs(report_id: str, db: AsyncSession = Depends(get_async_db),
                           user: User = Depends(current_user),
                           organization: Organization = Depends(get_current_organization)):
    from app.services import dashboard_run_jobs

    report, _ = await _report_for(db, report_id, user, organization)
    return _private(await dashboard_run_jobs.stop(db, scope_id=str(report.id), user_id=str(user.id),
                                                  by_user_id=str(user.id)))


@router.get("/reports/{report_id}/runs/history")
async def report_runs_history(report_id: str, limit: int = Query(default=100, ge=1, le=500),
                              before: str | None = None, db: AsyncSession = Depends(get_async_db),
                              user: User = Depends(current_user),
                              organization: Organization = Depends(get_current_organization)):
    """Run jobs of the conversation's dashboard: the owner sees everyone's,
    others their own."""
    from app.services import dashboard_run_jobs

    report, owner = await _report_for(db, report_id, user, organization)
    items = await dashboard_run_jobs.history(db, scope_id=str(report.id),
                                             user_id=None if owner else str(user.id),
                                             limit=limit, before=_before(before))
    return _private({"items": items, "everyone": owner})
