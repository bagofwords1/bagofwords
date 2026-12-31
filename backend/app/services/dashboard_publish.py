"""Publish a dashboard (phase 5, part B).

The owner publishes a version of the draft: the version open in the editor,
by default the newest that completed. The request checks what it can check
at once and returns; the run happens in the background:

1. `start_publish` (the request): the version completed; no other publish of
   this dashboard is running (dashfc04 holds at most one release in
   'publishing'; one that stopped beating is failed first); a public
   dashboard may not take on monitoring data; the publisher's connections to
   the conversation's sources open (no query runs). Then a release in
   'publishing' gets a copy of the version (dashboard_copy) and the request
   commits.
2. `run_publish` (background): every copied step runs again with the
   publisher's credentials, what a step loads first, beating the release's
   updated_at as it goes. A slide deck is frozen: nothing runs. A step whose
   query needs a required input nobody gave is not run: its copy holds no
   rows and waits for the viewer's value (`info.needs_input`).
3. All or nothing. Every step succeeded: the release goes live in one switch
   (artifacts.published_release_id, with last_run_at) and the dashboard's
   other releases -- the previous live one, failed attempts -- are deleted
   with their copies, readers' results and files; its thumbnail is drawn
   again from it in the background (part C). One step failed: the release is 'failed' with
   the reason, its copies and files are deleted, and readers keep the live
   release as if nothing happened.

Readers' own results on the previous release go with it: they run again on
first open.
"""
import contextlib
import logging
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import lazyload, selectinload

from app.errors import AppError, ErrorCode
from app.models.artifact import Artifact, ArtifactVersion
from app.models.artifact_release import (
    ArtifactRelease,
    artifact_release_data_source_association,
    artifact_release_file_association,
)
from app.models.query import Query
from app.models.report import Report
from app.models.step import Step
from app.models.user import User
from app.models.visualization import Visualization

logger = logging.getLogger(__name__)

# A publish that has not beaten for this long stopped (its server died);
# the next publish or status read fails it. It beats every
# PUBLISH_HEARTBEAT_SECONDS, also while one step runs: a step may run longer
# than the window (several slow warehouse queries).
PUBLISH_STALE_SECONDS = 300
PUBLISH_HEARTBEAT_SECONDS = 60

_ERROR_LIMIT = 2000


# ── what the owner sees ──────────────────────────────────────────────────

def _release_view(release: ArtifactRelease | None, version: ArtifactVersion | None = None,
                  waiting: list[str] | None = None) -> dict | None:
    if release is None:
        return None
    waiting = waiting or []
    return {
        # Steps left unrun, waiting for a viewer's input (a context app): the owner is told which.
        "steps_needing_input": len(waiting), "steps_needing_input_labels": list(waiting),
        "id": str(release.id), "status": release.status, "error": release.error,
        "source_version_id": str(release.source_version_id) if release.source_version_id else None,
        "source_version_number": version.version if version is not None else None,
        "source_version_name": version.name if version is not None else None,
        "published_by": str(release.published_by) if release.published_by else None,
        "started_at": release.created_at, "published_at": release.published_at,
        "step_failures": list(release.step_failures or []),
    }


async def _newest_completed_version(db, artifact: Artifact) -> ArtifactVersion | None:
    from app.services.dashboard_data import draft_version

    return await draft_version(db, artifact, light=True)


async def publish_status(db, artifact: Artifact) -> dict:
    """The live release, the latest attempt (which may be it), and whether
    the draft's newest completed version is not the live one's."""
    await reap_stale(db, artifact)
    live = None
    if artifact.published_release_id:
        live = await db.get(ArtifactRelease, str(artifact.published_release_id))
    latest = (await db.execute(
        select(ArtifactRelease).options(lazyload("*")).where(
            ArtifactRelease.artifact_id == str(artifact.id), ArtifactRelease.deleted_at.is_(None),
        ).order_by(ArtifactRelease.created_at.desc()).limit(1)
    )).scalars().first()
    newest = await _newest_completed_version(db, artifact)
    published_version = str(live.source_version_id) if live is not None and live.source_version_id else None

    async def source(release):
        if release is None or not release.source_version_id:
            return None
        return (await db.execute(select(ArtifactVersion).options(lazyload("*")).where(
            ArtifactVersion.id == str(release.source_version_id)))).scalars().first()

    shown = live if live is not None and live.status == "ready" else None
    waiting = await waiting_step_labels(db, str(shown.id)) if shown is not None else []
    same = shown is not None and latest is not None and str(latest.id) == str(shown.id)
    return {
        "published": _release_view(shown, await source(shown), waiting),
        "latest": _release_view(latest, await source(latest), waiting if same else None),
        "has_unpublished_changes": newest is not None and str(newest.id) != published_version,
        "newest_version_id": str(newest.id) if newest is not None else None,
        "newest_version_number": newest.version if newest is not None else None,
        "last_run": await last_run_view(db, artifact),
    }


async def last_run_view(db, artifact: Artifact) -> dict:
    """How the published release's refreshes stand: the last success, the
    last attempt's outcome, whether one runs now, and a retry that waits
    (dashboard_refresh_retry)."""
    from app.services.dashboard_refresh_history import published_refresh_running
    from app.services.dashboard_refresh_retry import clamp_retries

    waiting = artifact.refresh_retry_at is not None and bool(artifact.refresh_retry_attempt)
    return {"at": artifact.last_run_at, "status": artifact.last_run_status, "error": artifact.last_run_error,
            "refreshing": await published_refresh_running(db, str(artifact.id)),
            "retry_attempt": artifact.refresh_retry_attempt if waiting else None,
            "retry_max": clamp_retries(artifact.refresh_retries) if waiting else None,
            "retry_at": artifact.refresh_retry_at if waiting else None}


async def waiting_step_labels(db, release_id: str) -> list[str]:
    """The labels of the release's copies that wait for a viewer's input
    (their data is a waiting frame), in the run's order."""
    from app.services.dashboard_runs import needs_input_names

    rows = (await db.execute(
        select(Step.id, Step.title, Step.context_summary_json).join(Query, Query.default_step_id == Step.id)
        .where(Query.artifact_release_id == release_id).order_by(Query.created_at, Query.id)
    )).all()
    waiting = []
    for sid, title, summary in rows:
        # Step writes preserve info.needs_input in the bounded summary. Only
        # legacy rows without a summary need their full encrypted grid read.
        if summary is None:
            summary = (await db.execute(select(Step.data).where(Step.id == sid))).scalar()
        if needs_input_names(summary):
            waiting.append(title or str(sid))
    return waiting


# ── starting ─────────────────────────────────────────────────────────────

async def _version_to_publish(db, artifact: Artifact, version_id: str | None) -> ArtifactVersion:
    if version_id is None:
        version = await _newest_completed_version(db, artifact)
    else:
        version = (await db.execute(
            select(ArtifactVersion).options(lazyload("*")).where(
                ArtifactVersion.id == str(version_id),
                ArtifactVersion.artifact_id == str(artifact.id),
                ArtifactVersion.deleted_at.is_(None),
            )
        )).scalars().first()
        if version is None:
            raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND)
    if version is None or version.status != "completed":
        raise AppError.conflict(ErrorCode.DASHBOARD_VERSION_NOT_PUBLISHABLE,
                                "Only a version that finished successfully can be published")
    return version


def needed_sources(sources: list, codes: list) -> list:
    """The sources the dashboard's code uses: generated code addresses clients
    by "<data source name>:<connection>" keys, so those whose name it
    contains. Code that names none of them may use any: then all of them
    (as viewer_data_policy._org_fallback_ds_ids counts them)."""
    text = "\n".join(c for c in codes if c)
    named = [ds for ds in sources if ds.name and str(ds.name) in text]
    return named or list(sources)


def _probed_down(ds) -> bool:
    """A source the connection sweep took down: every connection is shared
    (system_only) and one failed its probes in a row (`is_active` on an
    agent and a connection is reachability, not a setting -- the lifecycle
    is `publish_status`). construct_clients builds no client for such a
    connection, and gives no error either."""
    from app.services.connection_tool_gateway import TOOL_CONNECTION_TYPES

    conns = list(ds.connections or [])
    if not conns or (getattr(ds, "publish_status", None) or "published") == "disabled":
        return False
    if any((getattr(c, "auth_policy", None) or "system_only") != "system_only" for c in conns):
        return False
    return not ds.is_active or any(not c.is_active and c.type not in TOOL_CONNECTION_TYPES for c in conns)


async def _still_down(db, sources: list, organization, run_user) -> "RunFailure | None":
    """The run's sources the sweep took down (`_probed_down`) are probed now,
    as the sweep would probe them: one that answers is active again at once
    (a refresh after the source came back does not wait for the next sweep,
    up to minutes); one that does not fails the run as a connection failure
    -- with the probe's reason, so a scheduled refresh retries it
    (refretry01) -- instead of running its code with no client."""
    from app.dependencies import async_session_maker
    from app.services.data_source_service import DataSourceService

    for ds in sources:
        if not _probed_down(ds):
            continue
        try:
            async with async_session_maker() as probe_db:  # the probe commits
                status = await DataSourceService().test_data_source_connection(
                    probe_db, str(ds.id), organization, run_user, persist=True)
        except Exception as e:  # noqa: BLE001 -- reported as the run's failure
            status = {"success": False, "message": _reason(e)}
        await db.refresh(ds, attribute_names=["is_active"])
        for conn in ds.connections or []:
            await db.refresh(conn, attribute_names=["is_active"])
        if not (isinstance(status, dict) and status.get("success")) or _probed_down(ds):
            message = (status.get("message") if isinstance(status, dict) else None) or "could not be reached"
            return RunFailure(ds.name, str(message), stage="connect")
    return None


async def _version_codes(db, version: ArtifactVersion) -> list:
    """The code of every step the version needs (what a copy would run)."""
    from app.services.dashboard_copy import collect_dashboard_deps

    deps = await collect_dashboard_deps(db, version)
    if not deps.all_query_ids:
        return []
    return [c for (c,) in (await db.execute(
        select(Step.code).join(Query, Query.default_step_id == Step.id).where(Query.id.in_(deps.all_query_ids))
    )).all()]


async def _check_connections(db, report: Report, version: ArtifactVersion, publisher: User) -> None:
    """The publisher's clients for the conversation's sources the dashboard
    uses build (credentials resolve, tokens refresh); no query runs. A
    broken connection the dashboard does not use does not block it. An
    "Auto" conversation has none of its own: its run reports what it cannot
    reach."""
    from app.models.data_source import DataSource
    from app.models.report_data_source_association import report_data_source_association as assoc
    from app.services.data_source_service import DataSourceService

    ids = select(assoc.c.data_source_id).where(assoc.c.report_id == str(report.id))
    # Model-default loaders: construct_clients reads connections eagerly.
    sources = (await db.execute(
        select(DataSource).where(DataSource.id.in_(ids), DataSource.deleted_at.is_(None))
    )).scalars().unique().all()
    sources = needed_sources(list(sources), await _version_codes(db, version)) if sources else []
    service = DataSourceService()
    broken: list[str] = []
    for ds in sources:
        if not DataSourceService.is_execution_live(ds):
            continue
        errors: list = []
        try:
            await service.construct_clients(db, ds, current_user=publisher, connection_errors=errors)
        except Exception as e:
            logger.info("Publish: no client for %s as %s: %s", ds.id, publisher.id, e)
            broken.append(ds.name)
            continue
        broken.extend(e.get("connection_name") or e.get("data_source_name") or ds.name for e in errors)
    if broken:
        names = ", ".join(dict.fromkeys(broken))
        raise AppError.bad_request(ErrorCode.DASHBOARD_PUBLISH_CONNECTION,
                                   "Connections that need attention: " + names, names=names)


async def start_publish(db, artifact: Artifact, publisher: User, organization, *,
                        version_id: str | None = None, force: bool = False) -> ArtifactRelease:
    """Checks, a release in 'publishing' with the version copied into it,
    committed. The caller spawns run_publish(release.id) after this returns.

    Collaboration (collab01): a version is publishable from any live
    conversation editing the dashboard; and unless `force`, a version that
    does not build on the live release (someone published since it started)
    is refused with who and when, so nobody overwrites another's work
    unknowingly.

    A refusal is an AppError as before. Anything unexpected is rolled back
    and raised as dashboard.publish_failed naming the step it stopped at and
    the kind of error (`publish_failed`): an admin of a self-hosted install
    often cannot read the server log, and "Internal server error" told them
    nothing."""
    from fastapi import HTTPException

    stage = ["prepare"]
    artifact_id, publisher_id = str(artifact.id), str(publisher.id)  # read before a rollback expires them
    try:
        return await _start_publish(db, artifact, publisher, organization,
                                    version_id=version_id, force=force, stage=stage)
    except (AppError, HTTPException):
        raise
    except Exception as e:
        raise await publish_failed(db, e, getattr(e, "publish_stage", None) or stage[0],
                                   artifact_id, publisher_id) from e


def _failure_reason(exc: BaseException) -> str:
    """The kind of error, safe to show: the exception class, an OS error's
    errno name (ENOSPC, EACCES, EROFS...) and a database error's SQLSTATE,
    constraint and table. Never the message, which can hold paths, hosts or
    row values."""
    import errno as errno_codes

    from app.services.data_source_service import _db_error_facts

    origin = getattr(exc, "orig", None)
    parts = [type(getattr(origin, "__cause__", None) or origin or exc).__name__]
    if isinstance(exc, OSError) and exc.errno in errno_codes.errorcode:
        parts.append(errno_codes.errorcode[exc.errno])
    facts = _db_error_facts(exc)
    for key, label in (("sqlstate", "SQLSTATE"), ("constraint", "constraint"), ("table", "table")):
        if facts.get(key):
            parts.append(f"{label} {facts[key]}")
    return ", ".join(parts)


async def publish_failed(db, exc: BaseException, stage: str, artifact_id: str, publisher_id: str) -> AppError:
    """Log the whole error, roll back what this publish began, and return the
    typed error the publisher sees."""
    reason = _failure_reason(exc)
    logger.error("Publishing dashboard %s as %s failed at %s (%s)", artifact_id, publisher_id, stage, reason,
                 exc_info=(type(exc), exc, exc.__traceback__))
    with contextlib.suppress(Exception):
        await db.rollback()
    return AppError(
        ErrorCode.DASHBOARD_PUBLISH_FAILED,
        f"Publishing stopped at step {stage}: {reason}. Nothing was published.",
        status_code=500,
        params={"stage": stage, "reason": reason},
    )


async def _start_publish(db, artifact: Artifact, publisher: User, organization, *,
                         version_id: str | None, force: bool, stage: list) -> ArtifactRelease:
    """start_publish's steps; `stage[0]` names the one running."""
    from app.ee.audit.service import audit_service
    from app.services.bow_source_access import assert_read
    from app.services.dashboard_copy import copy_dashboard

    # The connections first, unlocked: building the clients may wait on a
    # warehouse's handshake or an OAuth refresh, which must not hold a
    # conversation delete or another Publish on the dashboard's row.
    stage[0] = "find_draft"
    report, version = await _publish_target(db, artifact, version_id)
    if not force:
        await _refuse_if_published_since(db, artifact, version)
    stage[0] = "check_connections"
    if artifact.mode != "slides":
        await _check_connections(db, report, version, publisher)
    # Then locked, so a conversation delete (dashboard_lifecycle.settle_
    # dashboards locks it too) cannot settle the dashboard while this starts;
    # what was checked is read again under the lock.
    stage[0] = "lock_dashboard"
    artifact = (await db.execute(
        select(Artifact).where(Artifact.id == str(artifact.id)).with_for_update()
        .execution_options(populate_existing=True))).scalar_one()
    checked = str(version.id)
    report, version = await _publish_target(db, artifact, version_id)
    if artifact.mode != "slides" and str(version.id) != checked:
        stage[0] = "check_connections"
        await _check_connections(db, report, version, publisher)  # the draft moved meanwhile
    stage[0] = "check_charts"
    if artifact.mode != "slides":
        await _refuse_failed_charts(db, version)
    if not force:
        # Again under the lock: someone may have published while the
        # connections above were being checked (a handshake can take long).
        await _refuse_if_published_since(db, artifact, version)
    # What is published is the conversation's: the publisher must still read
    # its monitoring data, and a public dashboard may not show it.
    stage[0] = "check_access"
    await assert_read(db, report.bow_source_access, publisher, owner_id=report.user_id)
    if report.bow_source_access and artifact.visibility == "public":
        raise AppError.conflict(ErrorCode.DASHBOARD_PUBLISH_PUBLIC_MONITORING,
                                "A public dashboard cannot show monitoring data; change its sharing first")
    stage[0] = "create_release"
    await reap_stale(db, artifact, commit=False)  # with the rest of this start, or not at all
    if await _publishing(db, artifact) is not None:
        raise AppError.conflict(ErrorCode.DASHBOARD_PUBLISH_IN_PROGRESS, "This dashboard is already being published")

    release = ArtifactRelease(artifact_id=str(artifact.id), organization_id=str(artifact.organization_id),
                              status="publishing", published_by=str(publisher.id))
    db.add(release)
    try:
        await db.flush()
    except IntegrityError:
        # Another server started one between the check and this insert.
        await db.rollback()
        raise AppError.conflict(ErrorCode.DASHBOARD_PUBLISH_IN_PROGRESS, "This dashboard is already being published")
    try:
        stage[0] = "copy"  # copy_dashboard tags its own step (copy_stage)
        await copy_dashboard(db, version, release)
        stage[0] = "save"
        await db.commit()
    except Exception:
        pptx = release.pptx_path  # a new object keeps its values through the rollback
        await db.rollback()
        _remove_files(str(release.id), pptx)
        raise
    with contextlib.suppress(Exception):  # the audit trail never fails the publish
        await audit_service.log(db=db, organization_id=str(organization.id), action="dashboard.publish_started",
                                user_id=str(publisher.id), resource_type="artifact", resource_id=str(artifact.id),
                                details={"release_id": str(release.id), "version_id": str(version.id)})
    return release


async def _refuse_failed_charts(db, version: ArtifactVersion) -> None:
    """409 naming the charts `version` shows whose step failed -- or has not
    finished yet (a joiner's copy still running again, a step the agent is
    still building) -- in its conversation: the copy takes successful steps
    only, so the release would go out without them, unseen. Failed ones are
    named first: those need fixing, the others only waiting. Deleted ones
    were removed on purpose; a version that lists no charts shows whatever
    succeeded, as before."""
    from app.models.query import Query
    from app.models.step import Step
    from app.models.visualization import Visualization

    listed = [str(v) for v in ((version.content or {}).get("visualization_ids") or [])]
    if not listed:
        return
    rows = (await db.execute(
        select(Visualization.id, Visualization.title, Query.title, Step.status)
        .join(Query, Query.id == Visualization.query_id).join(Step, Step.id == Query.default_step_id)
        .where(Visualization.id.in_(listed), Visualization.deleted_at.is_(None),
               Query.report_id == str(version.report_id), Query.deleted_at.is_(None),
               Step.status.in_(("error", "pending", "draft")))
    )).all()
    for statuses, code, message in (
        (("error",), ErrorCode.DASHBOARD_PUBLISH_CHARTS_FAILED, "Charts that failed in this conversation: "),
        (("pending", "draft"), ErrorCode.DASHBOARD_PUBLISH_CHARTS_RUNNING, "Charts still running: "),
    ):
        title = {str(viz_id): viz_title or query_title or ""
                 for viz_id, viz_title, query_title, status in rows if status in statuses}
        if title:
            names = ", ".join(dict.fromkeys(title[v] for v in listed if v in title))
            raise AppError.conflict(code, message + names, names=names)


async def _refuse_if_published_since(db, artifact: Artifact, version) -> None:
    """409 when someone published since `version`'s draft started (collab01),
    or when it would bring back a release a Restore rolled back."""
    from app.services.dashboard_collab import published_since

    since = await published_since(db, artifact, version)
    if since is not None:
        raise AppError.conflict(
            ErrorCode.DASHBOARD_PUBLISHED_SINCE, "A version this one does not include is live",
            by=(since["by"] or {}).get("name"), by_id=(since["by"] or {}).get("id"),
            at=since["at"].isoformat() if since["at"] else None,
            live_version_id=since["live_version_id"], live_version=since["live_version"],
            version=getattr(version, "version", None),
            restored=bool(since.get("restored")), rolled_back_version=since.get("rolled_back_version"))


async def _publish_target(db, artifact: Artifact, version_id: str | None):
    """The conversation and the version a Publish would copy -- refused when
    there is no draft to publish."""
    # A dashboard whose conversations were all deleted has no draft:
    # publishing an old version from one would roll the dashboard back. Edit
    # it first. Several conversations may edit it (collab01).
    from app.services.dashboard_collab import editing_report_ids

    editing = await editing_report_ids(db, artifact)
    if not editing:
        raise AppError.conflict(ErrorCode.DASHBOARD_EDIT_FIRST, "This dashboard has no draft to publish; edit it first")
    version = await _version_to_publish(db, artifact, version_id)
    if str(version.report_id) not in editing:
        # A version from a conversation the dashboard has left (Edit moved it).
        raise AppError.conflict(ErrorCode.DASHBOARD_VERSION_NOT_PUBLISHABLE,
                                "This version belongs to a deleted conversation")
    report = (await db.execute(
        select(Report).options(lazyload("*")).where(Report.id == str(version.report_id))
    )).scalar_one()
    return report, version


async def _publishing(db, artifact: Artifact) -> ArtifactRelease | None:
    return (await db.execute(
        select(ArtifactRelease).options(lazyload("*")).where(
            ArtifactRelease.artifact_id == str(artifact.id), ArtifactRelease.status == "publishing",
        )
    )).scalars().first()


async def reap_stale(db, artifact: Artifact, *, commit: bool = True) -> None:
    """A publish that stopped beating fails, and its copies go. `commit`
    False: part of the caller's transaction (starting a publish, deleting a
    conversation) -- flushed only, so a refusal later rolls it back and the
    caller's row locks hold; its files go once the caller commits."""
    cutoff = datetime.utcnow() - timedelta(seconds=PUBLISH_STALE_SECONDS)
    stale = (await db.execute(
        select(ArtifactRelease.id, ArtifactRelease.pptx_path).where(
            ArtifactRelease.artifact_id == str(artifact.id), ArtifactRelease.status == "publishing",
            ArtifactRelease.updated_at < cutoff,
        )
    )).all()
    for rid, pptx in stale:
        failed = await db.execute(
            update(ArtifactRelease).where(ArtifactRelease.id == rid, ArtifactRelease.status == "publishing",
                                          ArtifactRelease.updated_at < cutoff)
            .values(status="failed", error="Publishing stopped before it finished. Publish again.")
        )
        if failed.rowcount == 1:
            await delete_release_rows(db, str(rid), keep_release=True)
            if commit:
                await db.commit()
                _remove_files(str(rid), pptx)
            else:
                await db.flush()
                _after_commit(db, lambda rid=str(rid), pptx=pptx: _remove_files(rid, pptx))


def _after_commit(db, action) -> None:
    """Run `action` once the session's transaction commits -- never when it
    rolls back first (the files of rows that were not deleted stay)."""
    from sqlalchemy import event

    session = db.sync_session
    state = {"settled": False}

    def committed(_session):
        if not state["settled"]:
            state["settled"] = True
            action()

    def rolled_back(_session, _previous=None):
        state["settled"] = True

    event.listen(session, "after_commit", committed, once=True)
    event.listen(session, "after_soft_rollback", rolled_back, once=True)


# ── running ──────────────────────────────────────────────────────────────

_ABANDONED = object()
_NEXT_SESSION = object()  # a step failed: the run goes on in a fresh session (run_publish)


class RunFailure(str):
    """Why a run of the copies stopped: "<step or connection>: <reason>", as
    Publish and the dashboard have always shown it, with the two parts kept
    for the refresh history (refhist01).

    `stage`: where it stopped -- "connect" (a source could not be reached)
    or "query" (a step's code failed); a refresh's retry reads it
    (dashboard_refresh_retry.retryable)."""

    def __new__(cls, source: str, reason: str, stage: str = "query"):
        failure = super().__new__(cls, f"{source}: {reason}"[:_ERROR_LIMIT])
        failure.source, failure.reason, failure.stage = source, reason, stage
        return failure

    def __reduce__(self):
        # copy / pickle rebuild it from its parts, not from the joined text.
        return (RunFailure, (self.source, self.reason, self.stage))


class StepFailure:
    """A copy that could not run at Publish. `keepable`: it may go live with
    the rows it was copied with (the conversation's last run) -- not when
    its parameters or identity binding are what failed, nor when it has no
    rows to keep. `kept`: it did."""

    def __init__(self, step: str, reason: str, *, keepable: bool, kept: bool):
        self.step, self.reason, self.keepable, self.kept = step, reason, keepable, kept

    def as_dict(self) -> dict:
        return {"step": self.step, "reason": self.reason[:_ERROR_LIMIT],
                "keepable": self.keepable, "kept": self.kept}


async def _keepable(db, step_id: str, error: Exception) -> bool:
    from app.ai.code_execution.query_params import ParamError

    if isinstance(error, ParamError):
        return False  # a parameter or the reader's identity: old rows could be the wrong scope
    data = (await db.execute(select(Step.data).where(Step.id == step_id))).scalar()
    return isinstance(data, dict) and bool(data.get("rows"))


def _reason(e: Exception) -> str:
    return str(getattr(e, "detail", None) or e)[:_ERROR_LIMIT] or e.__class__.__name__


async def run_publish(release_id: str, *, keep_failed: bool = False) -> None:
    """The background half: run the copies, then go live or fail.

    Every copy runs, also after one failed, so the owner learns all that
    failed at once (`step_failures`). A failed step rolls its session back,
    which expires everything loaded in it: the rest run in a fresh session,
    past the steps already done. `keep_failed` -- the owner's answer to such
    a list -- lets a copy that fails keep the rows it was published with,
    when it may (StepFailure.keepable); the release records which."""
    import asyncio

    from app.dependencies import async_session_maker

    failures: list[StepFailure] = []
    done: set[str] = set()
    history: dict[str, str] = {}  # what each copy read of the run history (usage_sharing)
    beating = asyncio.create_task(_keep_beating(str(release_id)))
    try:
        while True:
            async with async_session_maker() as db:
                outcome = await _run_copies(db, str(release_id), failures=failures, done=done,
                                            keep_failed=keep_failed, history=history)
            if outcome is not _NEXT_SESSION:
                break
        if outcome is None:
            failed = next((f for f in failures if not f.kept), None)
            outcome = RunFailure(failed.step, failed.reason) if failed is not None else None
    except Exception as e:
        logger.warning("Publish %s failed while running", release_id, exc_info=True)
        outcome = f"Publishing failed: {_reason(e)}"
    finally:
        beating.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await beating
    recorded = [f.as_dict() for f in failures] or None
    async with async_session_maker() as db:
        if outcome is None:
            if await _go_live(db, str(release_id), step_failures=recorded, history=history):
                return
            outcome = _ABANDONED
        await _fail(db, str(release_id), None if outcome is _ABANDONED else outcome, step_failures=recorded)


async def _keep_beating(release_id: str) -> None:
    """Beat on a session of its own every PUBLISH_HEARTBEAT_SECONDS until
    cancelled: the run's own session is busy inside a step."""
    import asyncio

    from app.dependencies import async_session_maker

    while True:
        await asyncio.sleep(PUBLISH_HEARTBEAT_SECONDS)
        try:
            async with async_session_maker() as db:
                if not await _beat(db, release_id):
                    return
        except Exception:
            logger.debug("Publish %s: heartbeat failed", release_id, exc_info=True)


async def _beat(db, release_id: str) -> bool:
    """Still publishing (and now marked alive)? False once it was failed."""
    alive = await db.execute(
        update(ArtifactRelease).where(ArtifactRelease.id == release_id, ArtifactRelease.status == "publishing")
        .values(updated_at=datetime.utcnow())
    )
    await db.commit()
    return alive.rowcount == 1


async def _run_copies(db, release_id: str, *, failures: list | None = None, done: set | None = None,
                      keep_failed: bool = False, history: dict | None = None):
    """None when every copy ran, else the reason (or _ABANDONED, or
    _NEXT_SESSION: see run_release_copies). Each step commits as it goes:
    nothing reads a release before it goes live, and a failure deletes every
    copy anyway."""
    from app.models.organization import Organization

    release = await db.get(ArtifactRelease, release_id)
    if release is None or release.status != "publishing":
        return _ABANDONED
    artifact = await db.get(Artifact, str(release.artifact_id))
    if artifact is None:
        return _ABANDONED
    from app.services.viewer_data_policy import org_has_company_policy
    if await org_has_company_policy(db, artifact.organization_id):
        from app.services import protected_dashboard
        release.viewer_layout = await protected_dashboard.prepare(db, artifact, release)
        await db.commit()
        return None  # Reader executions never materialize publisher rows.
    if artifact.mode == "slides":
        return None  # a published deck is frozen
    publisher = await db.get(User, str(release.published_by)) if release.published_by else None
    organization = await db.get(Organization, str(release.organization_id))
    if publisher is None or organization is None:
        return "The publisher is no longer available"

    async def beat() -> bool:
        return await _beat(db, release_id)

    async def write(step, data, params) -> None:
        step.data = data
        step.applied_params = dict(params) if params else None
        step.status = "success"
        await db.commit()

    org_id, publisher_id = str(organization.id), str(publisher.id)

    async def record(step, queries, data_source_ids) -> None:
        from app.services.dashboard_usage import record_release_usage
        await record_release_usage(db, step, queries, data_source_ids, organization_id=org_id,
                                   user_id=publisher_id)

    return await run_release_copies(db, release, publisher, organization, before_step=beat, after_step=write,
                                    failures=failures, done=done, keep_failed=keep_failed, record_usage=record,
                                    history=history)


async def run_release_copies(db, release: ArtifactRelease, run_user: User, organization, *,
                             after_step, before_step=None, failures: list | None = None,
                             done: set | None = None, keep_failed: bool = False, record_usage=None,
                             only_steps: set | None = None, history: dict | None = None):
    """Run every copied default step of `release` with `run_user`'s
    credentials, what a step loads first: Publish's run, and a refresh's
    (phase 6). `after_step(step, data, params)` is handed each result --
    Publish writes it at once, a refresh keeps it until every step ran.
    `before_step()` returning False stops the run (_ABANDONED). None when
    every step ran, else the reason; a step that fails rolls the session
    back.

    Without `failures` the run stops at the first step that fails (a
    refresh). With it (Publish) a failure is appended (a StepFailure; kept
    when `keep_failed` and it may keep its copied rows) and the run returns
    _NEXT_SESSION: the rollback expired what this session loaded, so the
    caller goes on in a fresh one. `done` holds the steps finished (run or
    failed) so far, skipped there.

    `record_usage(step, queries, data_source_ids)`, when given (Publish),
    is handed the statements each executed step ran (maybe none), before `after_step`
    writes it, so the tables it read are recorded in the same commit.

    `only_steps`, when given, runs just those steps (still in dependency
    order); a step they load that is not among them is read as stored.

    `history`, when given, is filled with what each executed step read of the
    run history: {step id: kind} (usage_sharing.classify_step)."""
    from app.ai.code_execution.query_params import missing_required_inputs
    from app.ai.tools.implementations.agent_focus_common import accessible_agents
    from app.services.dashboard_runs import (in_dependency_order, loaded_input_wait, needs_input_frame,
                                             release_data_sources, release_files)
    from app.services.identity_taint import release_step_lookup
    from app.services.data_source_service import DataSourceService
    from app.services.exec_context import ExecContext
    from app.services.step_service import StepService
    from app.services.usage_sharing import classify_step, start_step

    release_id = str(release.id)
    org_settings = await organization.get_settings(db)

    steps = {str(s.id): s for s in (await db.execute(
        select(Step).options(lazyload("*"), selectinload(Step.query).options(lazyload("*")))
        .join(Query, Query.default_step_id == Step.id)
        .where(Query.artifact_release_id == release_id)
        .order_by(Query.created_at, Query.id)
    )).scalars().all()}
    sources = await release_data_sources(db, release)
    own_sources = bool(sources)
    if not own_sources:
        sources = await accessible_agents(db, organization, run_user)
    else:
        # A source the code uses that the sweep took down: probed now (back:
        # it runs; still down: the run fails as a connection failure).
        down = await _still_down(db, needed_sources(sources, [s.code for s in steps.values()]),
                                 organization, run_user)
        if down is not None:
            return down
    sources = [ds for ds in sources if DataSourceService.is_execution_live(ds)]
    # A broken source the code does not use fails nothing (as the check
    # before the copy); it gets no client either.
    needed = {str(ds.id) for ds in needed_sources(sources, [s.code for s in steps.values()])}
    ds_service = DataSourceService()
    clients: dict = {}
    for ds in sources:
        errors: list = []
        try:
            clients.update(await ds_service.construct_clients(db, ds, current_user=run_user,
                                                              connection_errors=errors))
        except Exception as e:
            if own_sources and str(ds.id) in needed:
                return RunFailure(ds.name, _reason(e), stage="connect")
            continue
        if errors and own_sources and str(ds.id) in needed:
            first = errors[0]
            return RunFailure(first.get('connection_name') or ds.name, str(first.get('error')), stage="connect")

    ctx = ExecContext.from_release(release, data_sources=sources, files=await release_files(db, release),
                                   credential_user=run_user, reader=run_user, organization=organization,
                                   organization_settings=org_settings)
    ctx.fresh_rows = {}  # the new rows of each step another one loads
    loaded = await _loaded_step_ids(db, release, [s.code for s in steps.values()])
    order = await in_dependency_order(db, release, [(sid, s.code) for sid, s in steps.items()])
    lookup = await release_step_lookup(db, release_id)
    service = StepService()
    for step_id, code in order:
        if done is not None and step_id in done:
            continue
        if only_steps is not None and step_id not in only_steps:
            continue
        if before_step is not None and not await before_step():
            return _ABANDONED
        if not (code or "").strip():
            continue  # nothing to run: the copied rows stay
        step = steps[step_id]
        label = step.title or step_id  # read before a rollback expires it
        try:
            specs = service._step_param_specs(step)
            missing = missing_required_inputs(specs, step.applied_params)
            if missing:
                _refuse_stale_values(step.applied_params, specs, missing)
            # Only its viewer can give the value (a context app): never run
            # without it -- nor a step that loads one waiting (it would read
            # an empty frame as the loaded step's rows). No rows until a
            # viewer's own run.
            # With `only_steps`, a loaded step that is not re-run is read as
            # stored: a waiting one keeps its loader waiting too.
            waiting = missing or loaded_input_wait(
                step.code, lookup,
                lambda dep: ctx.fresh_rows[str(dep.id)] if str(dep.id) in ctx.fresh_rows
                else (getattr(steps.get(str(dep.id)), "data", None) if only_steps is not None else None))
            if waiting:
                # Missing host inputs defer execution, not validation of the
                # other parameters (including the publisher's identity).
                await service._resolve_step_params(
                    db, step, stored=step.applied_params, run_user=run_user,
                    organization_id=str(release.organization_id),
                    specs=[s for s in specs if s.name not in missing])
                # The stored values stay (a missing one is still None, so
                # still missing): the author's other values -- and a
                # loader's own -- are what the viewer's run resolves with.
                data, params = needs_input_frame(step.data, waiting), dict(step.applied_params or {})
            else:
                params = await service._resolve_step_params(
                    db, step, stored=step.applied_params, run_user=run_user,
                    organization_id=str(release.organization_id), specs=specs)
                queries: list | None = [] if record_usage is not None else None
                if history is not None:
                    start_step(release)
                data = await service._execute_step_code(db, step, ctx, db_clients=clients, params=params,
                                                        param_specs=specs, captured_queries=queries)
                if history is not None:
                    classify_step(release, step, history, lookup)
                if record_usage is not None:
                    await record_usage(step, queries, [str(ds.id) for ds in sources])
        except Exception as e:
            await db.rollback()
            if failures is None:
                return RunFailure(label, _reason(e))
            # The copy keeps its rows as copied: what loads it reads those.
            keepable = await _keepable(db, step_id, e)
            failures.append(StepFailure(label, _reason(e), keepable=keepable, kept=keep_failed and keepable))
            if done is not None:
                done.add(step_id)
            return _NEXT_SESSION
        if step_id in loaded:
            ctx.fresh_rows[step_id] = data
        await after_step(step, data, params)
        if done is not None:
            done.add(step_id)
    return None


def _refuse_stale_values(stored: dict | None, specs: list, missing: list[str]) -> None:
    """A required input has no value while the step holds a value under a
    name no parameter declares (one renamed since it ran): a broken query,
    not a wait for the viewer. Fails the run, naming the stale key."""
    from app.ai.code_execution.query_params import ParamError

    declared = {s.name for s in specs}
    stale = sorted(k for k in (stored or {}) if k not in declared)
    if stale:
        raise ParamError(
            f"stored value(s) for {', '.join(repr(k) for k in stale)}, which no parameter declares, while "
            f"required input(s) {', '.join(repr(k) for k in missing)} have none. Run the query again in its "
            f"conversation, then publish.")


async def _loaded_step_ids(db, release: ArtifactRelease, codes: list) -> set:
    """The release's steps some copy loads (load_step, resolved as the
    release resolves it)."""
    from app.ai.code_execution.loadables import extract_loadable_refs
    from app.services.identity_taint import release_step_lookup

    lookup = await release_step_lookup(db, str(release.id))
    loaded = set()
    for code in codes:
        for ref in extract_loadable_refs(code or "")[0]:
            step = lookup(ref)
            if step is not None:
                loaded.add(str(step.id))
    return loaded


async def _frozen_rows_producer(db, release: ArtifactRelease) -> str | None:
    """Whose run a frozen copy's rows are: the owner of the conversation its
    source version lives in, whose steps produced them -- not whoever
    published it."""
    from app.models.report import Report

    if not release.source_version_id:
        return None
    version = await db.get(ArtifactVersion, str(release.source_version_id))
    if version is None or not version.report_id:
        return None
    report = await db.get(Report, str(version.report_id))
    return str(report.user_id) if report is not None and report.user_id else None


async def _go_live(db, release_id: str, *, step_failures: list | None = None,
                   history: dict | None = None) -> bool:
    """The switch: this release live, every other one of the dashboard gone,
    in one transaction under the dashboard's row lock -- so a publish that
    goes live right after never deletes this one, nor this one it. False
    when it is no longer publishing (it was failed meanwhile) or may not go
    live (failed here)."""
    from app.ee.audit.service import audit_service

    release = await db.get(ArtifactRelease, release_id)
    if release is None:
        return False
    artifact_id, organization_id = str(release.artifact_id), str(release.organization_id)
    published_by = str(release.published_by) if release.published_by else None
    version_id = str(release.source_version_id or "")
    artifact = (await db.execute(
        select(Artifact).options(lazyload("*")).where(Artifact.id == artifact_id).with_for_update()
    )).scalar_one_or_none()
    if artifact is None or artifact.deleted_at is not None:
        await db.rollback()
        await _fail(db, release_id, "The dashboard was deleted while it was being published.")
        return True
    if release.bow_source_access and artifact.visibility == "public":
        # Made public while this publish ran: monitoring data may not go live there.
        await db.rollback()
        await _fail(db, release_id, "A public dashboard cannot show monitoring data; change its sharing and "
                                    "publish again.")
        return True

    from app.services.usage_sharing import with_kinds
    release.bow_source_access = with_kinds(release.bow_source_access, history)

    # Whose run the stored rows are (collab01): a page reran every copy as
    # the publisher; a deck is frozen -- nothing ran, its rows stay the run
    # of the conversation they were copied from (#1455 review).
    run_by = ArtifactRelease.published_by
    if artifact.mode == "slides":
        run_by = await _frozen_rows_producer(db, release) or published_by

    async def switch() -> bool:
        switched = await db.execute(
            update(ArtifactRelease).where(ArtifactRelease.id == release_id, ArtifactRelease.status == "publishing")
            .values(status="ready", error=None, published_at=datetime.utcnow(), run_by=run_by,
                    step_failures=step_failures)
        )
        if switched.rowcount != 1:
            return False
        await db.execute(update(Artifact).where(Artifact.id == artifact_id)
                         .values(published_release_id=release_id, last_run_at=datetime.utcnow(),
                                 last_run_status="success", last_run_error=None,
                                 content_updated_at=datetime.utcnow()))
        return True

    if not await switch():
        await db.rollback()
        return False
    # The last KEEP_RELEASES ready releases stay, for Roll back (collab01);
    # older ones and failed attempts go.
    from app.services.dashboard_collab import KEEP_RELEASES

    kept = [rid for (rid,) in (await db.execute(
        select(ArtifactRelease.id).where(
            ArtifactRelease.artifact_id == artifact_id, ArtifactRelease.id != release_id,
            ArtifactRelease.status == "ready", ArtifactRelease.deleted_at.is_(None),
        ).order_by(ArtifactRelease.published_at.desc(), ArtifactRelease.created_at.desc())
        .limit(KEEP_RELEASES - 1)
    )).all()]
    others = (await db.execute(
        select(ArtifactRelease.id, ArtifactRelease.pptx_path).where(
            ArtifactRelease.artifact_id == artifact_id, ArtifactRelease.id != release_id,
            ArtifactRelease.status != "publishing", ArtifactRelease.id.notin_(kept or [""]),
        )
    )).all()
    try:
        for rid, _ in others:
            await delete_release_rows(db, str(rid))
        await db.commit()
    except Exception:
        # The release still goes live; the old ones wait for the next publish.
        logger.exception("Publish %s: the dashboard's other releases were not deleted", release_id)
        await db.rollback()
        others = []
        artifact = (await db.execute(
            select(Artifact).options(lazyload("*")).where(Artifact.id == artifact_id).with_for_update()
        )).scalar_one_or_none()
        if artifact is None or not await switch():
            await db.rollback()
            return False
        await db.commit()
    for rid, pptx in others:
        _remove_files(str(rid), pptx)
    # A named draft that went live is promoted (collab01); the implicit
    # draft simply goes on.
    with contextlib.suppress(Exception):
        await _mark_promoted(db, release_id, version_id)

    from app.core import fire_and_forget
    from app.services.thumbnail_service import ThumbnailService
    fire_and_forget.spawn(ThumbnailService().regenerate_for_release(release_id))
    with contextlib.suppress(Exception):
        waiting = await waiting_step_labels(db, release_id)
        await audit_service.log(db=db, organization_id=organization_id, action="dashboard.published",
                                user_id=published_by, resource_type="artifact", resource_id=artifact_id,
                                details={"release_id": release_id, "version_id": version_id,
                                         "steps_needing_input": len(waiting),
                                         "steps_needing_input_labels": waiting})
    return True


async def _mark_promoted(db, release_id: str, version_id: str) -> None:
    from app.models.artifact_release import ArtifactDraft

    if not version_id:
        return
    draft_id = (await db.execute(
        select(ArtifactVersion.draft_id).where(ArtifactVersion.id == version_id))).scalar()
    if draft_id:
        await db.execute(update(ArtifactDraft).where(ArtifactDraft.id == str(draft_id))
                         .values(status="promoted", promoted_release_id=release_id))
        await db.commit()


async def _fail(db, release_id: str, error: str | None, *, step_failures: list | None = None) -> None:
    """Failed with its reason (unless already failed); its copies and files go."""
    from app.ee.audit.service import audit_service

    release = await db.get(ArtifactRelease, release_id)
    if release is None:
        return
    pptx = release.pptx_path
    if error is not None:
        await db.execute(
            update(ArtifactRelease).where(ArtifactRelease.id == release_id, ArtifactRelease.status == "publishing")
            .values(status="failed", error=error[:_ERROR_LIMIT], step_failures=step_failures)
        )
    await db.refresh(release)
    if release.status == "ready":
        return  # live after all (a second run of it): never delete a live release
    await delete_release_rows(db, release_id, keep_release=True)
    await db.commit()
    _remove_files(release_id, pptx)
    if error is not None:
        with contextlib.suppress(Exception):
            await audit_service.log(db=db, organization_id=str(release.organization_id),
                                    action="dashboard.publish_failed",
                                    user_id=str(release.published_by) if release.published_by else None,
                                    resource_type="artifact", resource_id=str(release.artifact_id),
                                    details={"release_id": release_id, "error": error[:500]})


# ── deleting a release ───────────────────────────────────────────────────

async def delete_release_rows(db, release_id: str, *, keep_release: bool = False) -> None:
    """A release's copies, readers' results on them and links, deleted in
    the order the foreign keys need (no ON DELETE on the copies' columns;
    SQLite does not enforce them, Postgres does). `keep_release` keeps the
    release row itself -- a failed attempt's record. Not committed; files
    are the caller's (after the commit)."""
    from app.models.completion import Completion
    from app.models.entity import Entity
    from app.models.step_user_result import StepUserResult
    from app.models.table_feedback_event import TableFeedbackEvent
    from app.models.table_usage_event import TableUsageEvent
    from app.models.tool_execution import ToolExecution

    query_ids = select(Query.id).where(Query.artifact_release_id == release_id).scalar_subquery()
    step_ids = [str(s) for (s,) in (await db.execute(
        select(Step.id).where(Step.query_id.in_(query_ids))
    )).all()]
    await db.execute(update(Query).where(Query.artifact_release_id == release_id).values(default_step_id=None))
    if step_ids:
        # Nothing should point at a copy; if something does, it lets go.
        await db.execute(update(Entity).where(Entity.source_step_id.in_(step_ids)).values(source_step_id=None))
        await db.execute(update(Completion).where(Completion.step_id.in_(step_ids)).values(step_id=None))
        await db.execute(update(ToolExecution).where(ToolExecution.created_step_id.in_(step_ids))
                         .values(created_step_id=None))
        await db.execute(delete(TableUsageEvent).where(TableUsageEvent.step_id.in_(step_ids)))
        await db.execute(delete(TableFeedbackEvent).where(TableFeedbackEvent.step_id.in_(step_ids)))
        await db.execute(delete(StepUserResult).where(StepUserResult.step_id.in_(step_ids)))
        await db.execute(delete(Step).where(Step.id.in_(step_ids)))
    await db.execute(delete(Visualization).where(
        (Visualization.artifact_release_id == release_id) | Visualization.query_id.in_(query_ids)))
    await db.execute(delete(Query).where(Query.artifact_release_id == release_id))
    await db.execute(delete(artifact_release_data_source_association).where(
        artifact_release_data_source_association.c.artifact_release_id == release_id))
    await db.execute(delete(artifact_release_file_association).where(
        artifact_release_file_association.c.artifact_release_id == release_id))
    if not keep_release:
        await db.execute(update(Artifact).where(Artifact.published_release_id == release_id)
                         .values(published_release_id=None))
        await db.execute(delete(ArtifactRelease).where(ArtifactRelease.id == release_id))


def _remove_files(release_id: str, pptx_path: str | None) -> None:
    from app.services.dashboard_copy import remove_release_files
    try:
        remove_release_files(release_id, pptx_path)
    except Exception:
        logger.warning("Publish: files of release %s not removed", release_id, exc_info=True)
