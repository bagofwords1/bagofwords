
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload, lazyload, noload
from app.models.report import report_folder_ids
from app.models.report import Report
from app.schemas.report_schema import ReportCreate, ReportSchema, ReportUpdate
from app.schemas.project_schema import ProjectMiniSchema
from app.schemas.data_source_schema import DataSourceReportSchema
from app.services.widget_service import WidgetService
from app.core.telemetry import telemetry
from app.schemas.step_schema import StepSchema
from app.schemas.user_schema import UserSchema
from app.models.file import File
from app.models.user import User
from app.models.organization import Organization
from app.models.data_source import DataSource
from app.models.report_data_source_association import report_data_source_association
from app.models.report_file_association import report_file_association
from fastapi import HTTPException

import json
import uuid
from sqlalchemy import select, and_, or_, func, cast, delete, case, String as SAString
from sqlalchemy.exc import IntegrityError, OperationalError
from apscheduler.jobstores.base import JobLookupError
from logging import getLogger
import asyncio

from app.core.scheduler import scheduler, cron_dow_to_apscheduler, claim_scheduled_run
from app.models.organization_settings import OrganizationSettings
from app.models.dashboard_layout_version import DashboardLayoutVersion
from app.ee.audit.service import audit_service
from app.models.visualization import Visualization
from app.models.query import Query
from app.models.step import Step
from app.models.scheduled_prompt import ScheduledPrompt
from app.core.otel import get_tracer

logger = getLogger(__name__)
tracer = get_tracer(__name__)

# Minimum gap between two refresh-on-view reruns of the same report.
#
# Deliberately a constant and not a per-report column: because owners cannot
# turn it down, this single number is both the staleness threshold AND the rate
# limit for the whole feature. A report can cost at most one query rerun per
# interval — 12/hour at 5 minutes — however much traffic its shared page gets.
# Making it configurable would reintroduce the need for a separate per-report
# ceiling, since an owner could otherwise set it to a few seconds.
REFRESH_ON_VIEW_MIN_INTERVAL_SECONDS = 300


def _org_timezone_from_config(config) -> str | None:
    """The org's IANA timezone from its settings config; None when unset or not a valid zone."""
    import json
    from zoneinfo import ZoneInfo

    if isinstance(config, str):  # some drivers hand JSON columns back as text
        config = json.loads(config or "{}")
    tz = (config or {}).get("timezone") or None
    if tz is None:
        return None
    try:
        ZoneInfo(tz)
    except Exception:
        logger.warning(f"Ignoring invalid org timezone {tz!r}; refresh uses the server clock")
        return None
    return tz


def _tz_key(tz) -> str:
    """Comparable name of a tzinfo (IANA key when it has one)."""
    return getattr(tz, "key", None) or str(tz)



# A conversation over a connection with live access rules holds answers and rows
# computed for its author; another person could see rows the rules hide from them.
ACCESS_RULES_SHARE_DETAIL = (
    "This conversation uses data protected by access rules. Its answers were computed for its author, "
    "so it can't be shared or opened by others. Ask the same question yourself to get your own answer."
)

class ReportService:

    def __init__(self):
        self.widget_service = WidgetService()
    
    async def _check_visibility(
        self,
        db: AsyncSession,
        report: Report,
        visibility_field: str,
        user=None,
    ) -> None:
        """Check if a user can access a report based on its visibility setting.

        visibility_field: 'artifact_visibility' or 'conversation_visibility'
        Raises 401 if login needed, 403 if denied, or passes silently if allowed.
        """
        # A report is the workspace. Someone who is only an app user in the
        # report's organization is, for it, a signed-out visitor: they get
        # what the public gets, whatever they hold in another organization
        # (these routes carry no organization of their own, so the request's
        # gate cannot know which one the report belongs to).
        if user is not None:
            from app.core.workspace_access import has_workspace_access
            if not await has_workspace_access(db, user, str(report.organization_id)):
                user = None
        from app.services.bow_source_access import assert_read
        await assert_read(db, getattr(report, "bow_source_access", None), user, owner_id=report.user_id)
        from app.models.membership import Membership
        from app.models.report_share import ReportShare

        # Org admins (full_admin_access) may view any report artifact in their
        # own org, matching the in-app GET /reports/{id} admin view bypass.
        # Artifact surface only — a private conversation stays owner/share-gated.
        if (
            user is not None
            and visibility_field == 'artifact_visibility'
            and await self._is_report_org_admin(db, user, report)
        ):
            # Except a report that used someone else's private connection
            # (app/services/private_content.py): its dashboard is built from
            # what that run read.
            from app.services import private_content
            if not await private_content.admin_read_blocked(db, report.id, user):
                return

        # Project membership grants read access to both surfaces (a project is
        # a sharing boundary): anyone who can view the containing project can
        # view its reports, regardless of per-report visibility settings.
        if user is not None and getattr(report, 'project_id', None):
            from app.services.project_service import project_service
            from app.models.project import Project
            proj = (await db.execute(
                select(Project).where(
                    Project.id == report.project_id,
                    Project.deleted_at.is_(None),
                )
            )).scalar_one_or_none()
            if proj is not None and await project_service.user_can_view_project(db, user, proj):
                return

        visibility = getattr(report, visibility_field, 'none') or 'none'
        if visibility_field == 'artifact_visibility' and visibility != 'none':
            # Phase 9: a dashboard took over this conversation's link; its own
            # sharing decides, on /d. The old setting admits no one here.
            from app.services.dashboard_legacy import is_link_taken_over
            if await is_link_taken_over(db, report.id):
                visibility = 'none'

        # Org turned public links off: a report still stored as 'public' only
        # opens for members of its own org (the stored value is kept so the
        # links come back if the setting is turned on again).
        if visibility == 'public':
            from app.services.public_sharing_policy import public_sharing_allowed
            if not await public_sharing_allowed(db, report.organization_id):
                visibility = 'internal'

        if visibility == 'none':
            # Only owner can access
            if user is None or str(user.id) != str(report.user_id):
                raise HTTPException(status_code=404, detail="Not found")
            return

        if visibility == 'public':
            return  # Anyone can view

        if visibility == 'internal':
            if user is None:
                raise HTTPException(status_code=401, detail="Authentication required")
            stmt = select(Membership.id).where(
                Membership.user_id == user.id,
                Membership.organization_id == report.organization_id,
                Membership.deleted_at.is_(None),
            ).limit(1)
            result = await db.execute(stmt)
            if result.first() is None:
                raise HTTPException(status_code=403, detail="Access denied")
            return

        if visibility == 'shared':
            if user is None:
                raise HTTPException(status_code=401, detail="Authentication required")
            # Owner always has access
            if str(user.id) == str(report.user_id):
                return
            # A share only counts for someone who still belongs to the
            # report's organization.
            from app.core.permission_resolver import principal_belongs_to_org
            if not await principal_belongs_to_org(db, user, str(report.organization_id)):
                raise HTTPException(status_code=403, detail="Access denied")
            share_type = 'artifact' if visibility_field == 'artifact_visibility' else 'conversation'
            # Granted directly, or through membership of a shared group.
            user_group_ids = self._user_group_ids_subquery(user.id, report.organization_id)
            stmt = select(ReportShare.id).where(
                ReportShare.report_id == report.id,
                ReportShare.share_type == share_type,
                ReportShare.deleted_at.is_(None),
                or_(
                    ReportShare.user_id == user.id,
                    ReportShare.group_id.in_(user_group_ids),
                ),
            ).limit(1)
            result = await db.execute(stmt)
            if not result.scalar_one_or_none():
                raise HTTPException(status_code=403, detail="Access denied")
            return

    @staticmethod
    async def _live_member_ids(db: AsyncSession, organization_id, user_ids) -> set[str]:
        """The subset of ``user_ids`` holding a live membership in the organization."""
        from app.models.membership import Membership
        ids = [str(u) for u in (user_ids or []) if u]
        if not ids:
            return set()
        rows = (await db.execute(
            select(Membership.user_id).where(
                Membership.user_id.in_(ids),
                Membership.organization_id == str(organization_id),
                Membership.deleted_at.is_(None),
            )
        )).all()
        return {str(r[0]) for r in rows}

    @staticmethod
    async def _is_report_org_admin(db: AsyncSession, user, report: Report) -> bool:
        """True if the user holds full_admin_access in the report's own org."""
        from app.core.permission_resolver import (
            resolve_permissions,
            principal_belongs_to_org,
            FULL_ADMIN,
        )
        org_id = str(report.organization_id)
        if not await principal_belongs_to_org(db, user, org_id):
            return False
        resolved = await resolve_permissions(db, str(user.id), org_id)
        return FULL_ADMIN in resolved.org_permissions

    @staticmethod
    def _user_group_ids_subquery(user_id, organization_id):
        """Selectable of group ids the user belongs to within an org."""
        from app.models.group import Group
        from app.models.group_membership import GroupMembership
        return (
            select(GroupMembership.group_id)
            .join(Group, Group.id == GroupMembership.group_id)
            .where(
                GroupMembership.user_id == str(user_id),
                GroupMembership.deleted_at.is_(None),
                Group.organization_id == str(organization_id),
                Group.deleted_at.is_(None),
            )
        )

    async def _emit_share_event(
        self, db, *, report, share_type, visibility, shared_user_ids, current_user,
        shared_group_ids=None,
    ) -> None:
        """Emit a silent report_shared / artifact_shared (or the unshared/off
        counterpart) event when sharing changes. share_type ∈ {conversation,
        artifact}; visibility ∈ {none, shared, internal, public}."""
        from app.services.session_event_service import SessionEventService
        from app.ai.context.session_events import (
            REPORT_SHARED, REPORT_UNPUBLISHED, ARTIFACT_SHARED, ARTIFACT_UNSHARED,
        )
        is_conv = (share_type == 'conversation')
        if visibility and visibility != 'none':
            # Friendly "shared with" label.
            if visibility == 'shared':
                names = []
                if shared_user_ids:
                    from app.models.user import User as _User
                    rows = (await db.execute(
                        select(_User.name, _User.email).where(_User.id.in_([str(u) for u in shared_user_ids]))
                    )).all()
                    names = [(n or e) for (n, e) in rows]
                if shared_group_ids:
                    from app.models.group import Group as _Group
                    group_rows = (await db.execute(
                        select(_Group.name).where(_Group.id.in_([str(g) for g in shared_group_ids]))
                    )).all()
                    names.extend([f"the {n} group" for (n,) in group_rows])
                shared_with = names or ['specific people']
            elif visibility == 'public':
                shared_with = ['anyone with the link']
            elif visibility == 'internal':
                shared_with = ['the workspace']
            else:
                shared_with = []
            kind = REPORT_SHARED if is_conv else ARTIFACT_SHARED
            meta = {"visibility": visibility, "shared_with": shared_with, "share_type": share_type}
            if not is_conv:
                meta["title"] = report.title or "Artifact"
            await SessionEventService.emit_safe(
                db, report=report, kind=kind, user=current_user, commit=False, meta=meta,
            )
            await self._capture_share_telemetry(
                report=report, share_type=share_type, visibility=visibility,
                shared_user_ids=shared_user_ids, shared_group_ids=shared_group_ids,
                current_user=current_user, shared=True,
            )
        else:
            kind = REPORT_UNPUBLISHED if is_conv else ARTIFACT_UNSHARED
            content = ("Conversation sharing was turned off" if is_conv
                       else f'"{report.title or "Artifact"}" was made private')
            await SessionEventService.emit_safe(
                db, report=report, kind=kind, user=current_user, commit=False,
                content=content, meta={"visibility": "none", "share_type": share_type},
            )
            await self._capture_share_telemetry(
                report=report, share_type=share_type, visibility="none",
                shared_user_ids=None, shared_group_ids=None,
                current_user=current_user, shared=False,
            )

    async def _capture_share_telemetry(
        self, *, report, share_type, visibility, shared_user_ids, shared_group_ids,
        current_user, shared: bool,
    ) -> None:
        """Telemetry for conversation/artifact share toggles. Counts only —
        never the resolved names built in _emit_share_event's shared_with."""
        try:
            event = f"{share_type}_{'shared' if shared else 'unshared'}"
            await telemetry.capture(
                event,
                {
                    "visibility": visibility,
                    "shared_user_count": len(shared_user_ids) if shared_user_ids else 0,
                    "shared_group_count": len(shared_group_ids) if shared_group_ids else 0,
                },
                user_id=current_user.id if current_user else None,
                org_id=str(report.organization_id) if getattr(report, "organization_id", None) else None,
            )
        except Exception:
            pass

    async def set_visibility(
        self,
        db: AsyncSession,
        report_id: str,
        share_type: str,
        visibility: str,
        shared_user_ids: list[str] | None,
        current_user: User,
        organization: Organization,
        run_identity: str | None = None,
        shared_group_ids: list[str] | None = None,
        include_data_tab: bool | None = None,
        artifact_chat_enabled: bool | None = None,
        artifact_chat_data_source_ids: list[str] | None = None,
        artifact_chat_model_id: str | None = None,
        include_code_data: bool | None = None,
    ) -> dict:
        """Set visibility for artifact or conversation sharing.

        share_type: 'artifact' or 'conversation'
        visibility: 'none', 'shared', 'internal', 'public'
        shared_user_ids: list of user IDs (required when visibility == 'shared')
        shared_group_ids: list of group IDs whose members can view; like
        shared_user_ids, None leaves the existing group grants unchanged
        run_identity: artifact only — whose credentials viewer-triggered runs
        use ('viewer' | 'creator'); None leaves the current setting unchanged
        include_data_tab: artifact only — show viewers the Data tab on
        /r/{id}; None leaves the current setting unchanged
        include_code_data: conversation only — serve the steps' code and rows
        on /c/{token}; None keeps the setting, except on a change of audience
        """
        from app.models.report_share import ReportShare
        from app.models.group import Group

        result = await db.execute(select(Report).filter(Report.id == report_id))
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        if share_type == 'artifact':
            # Phase 9: a conversation with a dashboard shares the dashboard.
            from app.services import conversation_dashboard
            dashboard = await conversation_dashboard.require(db, report)
            if dashboard is not None:
                from app.services import dashboard_settings_service
                from app.services.dashboard_access import CAP_SETTINGS

                needs = conversation_dashboard.share_needs(dashboard, visibility)
                changes = {k: v for k, v in {
                    "shared_run_identity": run_identity, "include_data_tab": include_data_tab,
                    "chat_enabled": artifact_chat_enabled, "chat_data_source_ids": artifact_chat_data_source_ids,
                    "chat_model_id": artifact_chat_model_id}.items() if v is not None}
                await conversation_dashboard.assert_may(db, dashboard, current_user,
                                                        *needs, *((CAP_SETTINGS,) if changes else ()))
                # Everything is checked before anything is saved: a refused
                # share leaves the settings sent with it (an identity switch
                # drops readers' results) as they were.
                if changes:
                    await dashboard_settings_service.check_settings(db, dashboard, changes,
                                                                    current_user=current_user, organization=organization)
                await conversation_dashboard.share(
                    db, dashboard, visibility=visibility,
                    user_ids=shared_user_ids if visibility == 'shared' else None,
                    group_ids=shared_group_ids if visibility == 'shared' else None,
                    current_user=current_user, organization=organization)
                if changes:
                    await dashboard_settings_service.set_settings(db, dashboard, changes,
                                                                  current_user=current_user, organization=organization)
                await db.refresh(dashboard)
                return await conversation_dashboard.visibility_answer(db, dashboard, share_type)

        # Group grants must reference groups of the report's own organization.
        if shared_group_ids:
            shared_group_ids = [str(g) for g in shared_group_ids]
            valid_rows = (await db.execute(
                select(Group.id).where(
                    Group.id.in_(shared_group_ids),
                    Group.organization_id == str(organization.id),
                    Group.deleted_at.is_(None),
                )
            )).all()
            valid_ids = {str(r[0]) for r in valid_rows}
            unknown = [g for g in shared_group_ids if g not in valid_ids]
            if unknown:
                raise HTTPException(status_code=400, detail="Unknown group in shared_group_ids")

        # User grants must reference live members of the report's own
        # organization. An id that already holds a share here but is no longer
        # a member (the dialog re-sends the whole list) is dropped, not refused.
        if shared_user_ids:
            shared_user_ids = [str(u) for u in shared_user_ids]
            member_ids = await self._live_member_ids(db, report.organization_id, shared_user_ids)
            not_members = [u for u in shared_user_ids if u not in member_ids]
            if not_members:
                already_shared = {str(r[0]) for r in (await db.execute(
                    select(ReportShare.user_id).where(
                        ReportShare.report_id == report_id,
                        ReportShare.share_type == share_type,
                        ReportShare.user_id.in_(not_members),
                    )
                )).all()}
                if any(u not in already_shared for u in not_members):
                    raise HTTPException(status_code=400, detail="Unknown user in shared_user_ids")
                shared_user_ids = [u for u in shared_user_ids if u in member_ids]

        from app.services.bow_source_access import assert_shareable
        await assert_shareable(db, report.id, visibility == 'public')
        field = 'artifact_visibility' if share_type == 'artifact' else 'conversation_visibility'
        previous_visibility = getattr(report, field, None)
        # No new public shares while the org has them off. Re-sending an
        # unchanged 'public' stays allowed: the share dialog does that when
        # it saves display settings, and it opens nothing new.
        if visibility == 'public' and previous_visibility != 'public':
            from app.services.public_sharing_policy import assert_public_sharing_allowed
            await assert_public_sharing_allowed(db, report.organization_id)
        if share_type == 'artifact':
            # Organization-wide or public sharing of the report's artifact
            # needs `share_to_organization` (org_sharing_policy).
            from app.services.org_sharing_policy import assert_may_widen
            await assert_may_widen(db, current_user, report.organization_id,
                                   previous=previous_visibility, visibility=visibility)
        setattr(report, field, visibility)

        if share_type == 'artifact' and run_identity in ('viewer', 'creator'):
            # Creator mode ("run on behalf of the owner") is refused on reports
            # that read an RLS relation: it would resolve the owner's identity
            # in the fast client and hand the owner's row slice to every viewer,
            # silently bypassing the row-level policy. Force such reports to
            # viewer identity.
            if run_identity == 'creator':
                from app.services.viewer_data_policy import has_rls_relations
                if await has_rls_relations(db, str(report.id)):
                    raise HTTPException(
                        status_code=400,
                        detail="This dashboard uses row-level security — viewers must run under their own identity, so 'run on my behalf' is not available.",
                    )
            if report.shared_run_identity != run_identity:
                # Cached per-viewer results were executed under the previous
                # identity's credentials, and a success row outranks the shared
                # snapshot on read — so switching must drop them both ways:
                # into creator mode a viewer stays pinned to their own slice;
                # out of it they keep the owner's rows after the revoke.
                from app.models.step_user_result import StepUserResult
                await db.execute(
                    delete(StepUserResult).where(StepUserResult.report_id == str(report.id))
                )
            report.shared_run_identity = run_identity

        # Artifact-only, same as run_identity: the conversation share has no
        # Data tab, so a conversation request carrying the field is ignored
        # rather than writing a setting that means nothing there.
        if share_type == 'artifact' and include_data_tab is not None:
            report.include_data_tab = bool(include_data_tab)

        if share_type == 'conversation':
            if include_code_data is not None:
                report.conversation_include_data = bool(include_code_data)
            elif visibility == 'public' and previous_visibility != 'public':
                # A choice made for colleagues is not one for anyone with the link.
                report.conversation_include_data = False
            elif visibility != 'none' and (previous_visibility or 'none') == 'none':
                report.conversation_include_data = True

        # Artifact-only chat settings, same omit-means-unchanged semantics.
        if share_type == 'artifact' and artifact_chat_enabled is not None:
            report.artifact_chat_enabled = bool(artifact_chat_enabled)
        if share_type == 'artifact' and artifact_chat_data_source_ids is not None:
            if artifact_chat_data_source_ids == ["*"]:
                # Sentinel: reset to "inherit the report's attached roster".
                report.artifact_chat_data_source_ids = None
            else:
                # Validate every id is a data source of this org; anything else
                # (typo, foreign org) must not end up in the allowlist.
                from app.models.data_source import DataSource
                ids = [str(x) for x in artifact_chat_data_source_ids]
                if ids:
                    valid_rows = (await db.execute(
                        select(DataSource.id).where(
                            DataSource.id.in_(ids),
                            DataSource.organization_id == str(organization.id),
                            DataSource.deleted_at.is_(None),
                        )
                    )).all()
                    valid_ids = {str(r[0]) for r in valid_rows}
                    unknown = [i for i in ids if i not in valid_ids]
                    if unknown:
                        raise HTTPException(status_code=400, detail="Unknown data source in artifact_chat_data_source_ids")
                report.artifact_chat_data_source_ids = ids

        if share_type == 'artifact' and artifact_chat_model_id is not None:
            from app.services.artifact_chat_service import ORG_DEFAULT_CHAT_MODEL
            if artifact_chat_model_id == "":
                report.artifact_chat_model_id = None
            elif artifact_chat_model_id == ORG_DEFAULT_CHAT_MODEL:
                report.artifact_chat_model_id = ORG_DEFAULT_CHAT_MODEL
            else:
                # Same gate as ReportUpdate.model_id: the owner must be able to
                # use the model they hand to viewers (exists, enabled, granted).
                from app.services.llm_service import LLMService
                await LLMService().validate_model_for_user(
                    db, organization, current_user, artifact_chat_model_id
                )
                report.artifact_chat_model_id = artifact_chat_model_id

        # Sync legacy fields for backward compatibility
        if share_type == 'artifact':
            report.status = 'published' if visibility != 'none' else 'draft'
        elif share_type == 'conversation':
            if visibility != 'none':
                report.conversation_share_enabled = True
                if not report.conversation_share_token:
                    report.conversation_share_token = uuid.uuid4().hex
            else:
                report.conversation_share_enabled = False

        # Update shares list. User and group grants are replaced independently:
        # a None list leaves that principal kind untouched (so e.g. the
        # run-identity-only PUT, which sends neither list, changes nothing).
        newly_added_user_ids: list[str] = []
        newly_added_group_ids: list[str] = []
        if visibility == 'shared':
            if shared_user_ids is not None:
                # Snapshot who already had this share so we only notify *new* recipients.
                existing_rows = (await db.execute(
                    select(ReportShare.user_id).where(
                        ReportShare.report_id == report_id,
                        ReportShare.share_type == share_type,
                        ReportShare.user_id.isnot(None),
                        ReportShare.deleted_at.is_(None),
                    )
                )).all()
                existing_uids = {str(r[0]) for r in existing_rows}
                # Remove existing user shares for this type
                await db.execute(
                    delete(ReportShare).where(
                        ReportShare.report_id == report_id,
                        ReportShare.share_type == share_type,
                        ReportShare.user_id.isnot(None),
                    )
                )
                # Add new shares
                for uid in shared_user_ids:
                    share = ReportShare(
                        report_id=report_id,
                        user_id=uid,
                        share_type=share_type,
                    )
                    db.add(share)
                newly_added_user_ids = [str(u) for u in shared_user_ids if str(u) not in existing_uids]
            if shared_group_ids is not None:
                existing_group_rows = (await db.execute(
                    select(ReportShare.group_id).where(
                        ReportShare.report_id == report_id,
                        ReportShare.share_type == share_type,
                        ReportShare.group_id.isnot(None),
                        ReportShare.deleted_at.is_(None),
                    )
                )).all()
                existing_gids = {str(r[0]) for r in existing_group_rows}
                await db.execute(
                    delete(ReportShare).where(
                        ReportShare.report_id == report_id,
                        ReportShare.share_type == share_type,
                        ReportShare.group_id.isnot(None),
                    )
                )
                for gid in shared_group_ids:
                    db.add(ReportShare(
                        report_id=report_id,
                        group_id=gid,
                        share_type=share_type,
                    ))
                newly_added_group_ids = [g for g in shared_group_ids if g not in existing_gids]
        else:
            # Clear shares if moving away from shared mode
            await db.execute(
                delete(ReportShare).where(
                    ReportShare.report_id == report_id,
                    ReportShare.share_type == share_type,
                )
            )

        await db.commit()
        await db.refresh(report)

        # Strict-mode shared dashboards get no thumbnail: it renders the creator
        # snapshot and the /thumbnails route is unauthenticated. Drop any existing
        # one now that sharing is (re)configured; regeneration stays skipped.
        if share_type == 'artifact':
            try:
                from app.services.viewer_data_policy import report_snapshot_withheld
                if await report_snapshot_withheld(db, str(report.id)):
                    from app.services.thumbnail_service import ThumbnailService
                    await ThumbnailService().clear_for_report(str(report.id))
            except Exception:
                logger.warning("Failed to clear thumbnails for strict report %s", report.id, exc_info=True)

        # Silent session event: conversation/artifact sharing changed. Covers
        # both share_types via the same set_visibility path.
        #
        # Only when sharing ACTUALLY changed. This endpoint doubles as the write
        # path for the display-only toggles (include_data_tab, run_identity),
        # which re-send the current visibility and omit both principal lists to
        # leave grants untouched. Emitting unconditionally posted a
        # "shared with ..." event into the report's conversation on every such
        # click. A None list means "leave unchanged", so its presence — not its
        # contents — is what marks a real grant edit.
        sharing_changed = (
            previous_visibility != visibility
            or shared_user_ids is not None
            or shared_group_ids is not None
        )
        if sharing_changed:
            try:
                await self._emit_share_event(
                    db, report=report, share_type=share_type, visibility=visibility,
                    shared_user_ids=shared_user_ids, current_user=current_user,
                    shared_group_ids=shared_group_ids,
                )
            except Exception:
                pass

        # Notify-first: the durable in-app notification is the canonical record of
        # "shared with you" — created here on the share grant itself (email stays
        # the explicit opt-in action). Non-fatal: sharing must not depend on it.
        notify_user_ids = list(newly_added_user_ids)
        if newly_added_group_ids:
            # A newly shared group notifies its registered members too.
            try:
                from app.models.group_membership import GroupMembership
                member_rows = (await db.execute(
                    select(GroupMembership.user_id).where(
                        GroupMembership.group_id.in_(newly_added_group_ids),
                        GroupMembership.user_id.isnot(None),
                        GroupMembership.deleted_at.is_(None),
                    )
                )).all()
                seen = set(notify_user_ids)
                seen.add(str(report.user_id))
                seen.add(str(current_user.id))
                for (uid,) in member_rows:
                    if str(uid) not in seen:
                        notify_user_ids.append(str(uid))
                        seen.add(str(uid))
            except Exception:
                logger.warning("failed to expand group members for share notification", exc_info=True)
        if notify_user_ids:
            try:
                from app.services.inbox_service import inbox_service
                await inbox_service.notify_share(
                    db, report=report, share_type=share_type,
                    user_ids=notify_user_ids, actor_user=current_user,
                )
            except Exception:
                logger.warning("share in-app notification failed", exc_info=True)

        # Telemetry
        try:
            await telemetry.capture(
                "report_visibility_changed",
                {
                    "report_id": str(report.id),
                    "share_type": share_type,
                    "visibility": visibility,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="report.visibility_changed",
                user_id=str(current_user.id),
                resource_type="report",
                resource_id=str(report.id),
                details={
                    "title": report.title,
                    "share_type": share_type,
                    "visibility": visibility,
                },
            )
        except Exception:
            pass

        return {
            "share_type": share_type,
            "visibility": visibility,
            "shared_user_ids": shared_user_ids or [],
            "shared_group_ids": shared_group_ids or [],
            "shared_run_identity": report.shared_run_identity,
            "include_data_tab": report.include_data_tab,
            "conversation_include_data": bool(report.conversation_include_data),
            "artifact_chat_enabled": bool(report.artifact_chat_enabled),
            "artifact_chat_data_source_ids": report.artifact_chat_data_source_ids,
            "artifact_chat_model_id": report.artifact_chat_model_id,
            "conversation_share_token": report.conversation_share_token if share_type == 'conversation' and visibility != 'none' else None,
        }

    async def get_shares(
        self,
        db: AsyncSession,
        report_id: str,
        share_type: str,
        current_user=None,
    ) -> list[dict]:
        """Get the users and groups a report is shared with for a share_type."""
        from app.models.report_share import ReportShare
        from app.models.group_membership import GroupMembership

        if share_type == 'artifact':
            from app.services import conversation_dashboard
            report = await db.get(Report, str(report_id))
            dashboard = await conversation_dashboard.dashboard_of(db, report) if report is not None else None
            if dashboard is not None:  # phase 9: the dashboard's grants
                if current_user is not None:  # who has access: the dashboard's sharing is theirs to read
                    from app.services.dashboard_access import CAP_SHARE
                    await conversation_dashboard.assert_may(db, dashboard, current_user, CAP_SHARE)
                return await conversation_dashboard.shares_answer(db, dashboard)

        stmt = (
            select(ReportShare)
            .options(selectinload(ReportShare.user), selectinload(ReportShare.group))
            .where(
                ReportShare.report_id == report_id,
                ReportShare.share_type == share_type,
                ReportShare.deleted_at.is_(None),
            )
        )
        result = await db.execute(stmt)
        shares = result.scalars().all()

        # Member counts for group entries, one grouped query.
        group_ids = [str(s.group_id) for s in shares if s.group_id]
        member_counts: dict[str, int] = {}
        if group_ids:
            count_rows = (await db.execute(
                select(GroupMembership.group_id, func.count(GroupMembership.id))
                .where(
                    GroupMembership.group_id.in_(group_ids),
                    GroupMembership.deleted_at.is_(None),
                )
                .group_by(GroupMembership.group_id)
            )).all()
            member_counts = {str(gid): cnt for gid, cnt in count_rows}

        report_org_id = (await db.execute(
            select(Report.organization_id).where(Report.id == str(report_id))
        )).scalar_one_or_none()
        member_ids = await self._live_member_ids(
            db, report_org_id, [s.user_id for s in shares if s.user_id]
        )

        out = []
        for s in shares:
            # A share held by someone outside the organization grants nothing
            # and is not listed (nor is their name or email).
            if s.user_id and str(s.user_id) not in member_ids:
                continue
            entry = {
                "id": str(s.id),
                "principal_type": "group" if s.group_id else "user",
                "user_id": str(s.user_id) if s.user_id else None,
                "user_name": s.user.name if s.user else None,
                "user_email": s.user.email if s.user else None,
                "group_id": str(s.group_id) if s.group_id else None,
                "group_name": s.group.name if s.group else None,
                "member_count": member_counts.get(str(s.group_id), 0) if s.group_id else None,
                "share_type": s.share_type,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            out.append(entry)
        return out

    async def _detect_app_version(self, db: AsyncSession, report_id: str) -> str:
        """Detect app version for routing decisions based on agent execution data."""
        from app.models.agent_execution import AgentExecution
        from app.models.completion import Completion
        
        # Check if there are any agent executions for this report
        ae_query = select(AgentExecution).join(
            Completion, AgentExecution.completion_id == Completion.id
        ).where(
            Completion.report_id == report_id,
            Completion.role == 'system'
        ).order_by(AgentExecution.created_at.desc()).limit(1)
        
        result = await db.execute(ae_query)
        latest_execution = result.scalar_one_or_none()
        
        if latest_execution and latest_execution.bow_version:
            return latest_execution.bow_version
        
        # Fallback: check if any system completions exist (indicating it has AI interactions)
        completion_query = select(Completion).where(
            Completion.report_id == report_id,
            Completion.role == 'system'
        ).limit(1)
        
        completion_result = await db.execute(completion_query)
        has_system_completions = completion_result.scalar_one_or_none() is not None
        
        # If it has system completions but no agent executions, it's legacy
        if has_system_completions:
            return "0.0.189"  # Legacy version
        
        # New reports default to current version
        from app.settings.config import settings
        return settings.version
        

    async def get_report(self, db: AsyncSession, report_id: str, current_user: User, organization: Organization) -> ReportSchema:
        # Load only the relationships this method serializes (user,
        # external_platform, data_sources+connections, shares). Report's
        # mapper-level lazy="selectin" would otherwise hydrate the entire
        # graph — every step version's data JSON, every artifact version,
        # the chat history — on every report open. The summary counts below
        # are computed with COUNT queries instead of loading the rows.
        result = await db.execute(
            select(Report)
            .options(
                lazyload("*"),
                selectinload(Report.additional_folders),
                # UserSchema serializes external_user_mappings — load it, the
                # top-level wildcard turned User's own eager defaults off too.
                selectinload(Report.user).selectinload(User.external_user_mappings),
                selectinload(Report.external_platform),
                selectinload(Report.shares).options(lazyload("*")),
                selectinload(Report.data_sources).options(
                    lazyload("*"),
                    selectinload(DataSource.connections).options(lazyload("*")),
                ),
                selectinload(Report.project).options(lazyload("*")),
            )
            .filter(Report.id == report_id)
        )
        report = result.unique().scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        from app.services.bow_source_access import assert_read
        await assert_read(db, report.bow_source_access, current_user, owner_id=report.user_id)

        # Per-user starred state (same source of truth as the list view)
        from app.models.report_star import ReportStar
        star_result = await db.execute(
            select(ReportStar.id).where(
                ReportStar.report_id == report.id,
                ReportStar.user_id == current_user.id,
                ReportStar.deleted_at.is_(None),
            )
        )
        is_starred = star_result.scalar_one_or_none() is not None

        user_schema = UserSchema.from_orm(report.user)

        # Lifecycle-filter the attached data sources before serializing. The
        # association is a creation-time snapshot, so agents disabled (or moved
        # back to draft/development) afterwards would otherwise keep surfacing
        # in the report's agent panel and prompt-box selection — places the
        # active-agents selector would never offer them.
        from app.services.data_source_service import DataSourceService
        live_data_sources = await DataSourceService().filter_live_data_sources(
            db, report.data_sources, current_user, organization
        )

        # Detect app version for routing
        app_version = await self._detect_app_version(db, report.id)

        report_schema = ReportSchema(
            agent_folder_id=report.agent_folder_id,
            agent_folder_ids=report_folder_ids(report),
            id=report.id,
            title=report.title,
            status=report.status,
            slug=report.slug,
            report_type=report.report_type,
            user=user_schema,
            cron_schedule=report.cron_schedule,
            refresh_on_view=bool(getattr(report, "refresh_on_view", False)),
            created_at=report.created_at,
            updated_at=report.updated_at,
            last_activity_at=report.last_activity_at,
            last_run_at=report.last_run_at,
            app_version=app_version,
            data_sources=live_data_sources,
            external_platform=report.external_platform,
            theme_name=report.theme_name,
            theme_overrides=report.theme_overrides,
            mode=getattr(report, "mode", "chat"),
            # Report-level LLM override (null = user/org default resolves at run time)
            model_id=getattr(report, "model_id", None),
            reasoning_effort=getattr(report, "reasoning_effort", None),
            harness_id=getattr(report, "harness_id", None),
            permission_mode=getattr(report, "permission_mode", None),
            follow_ups=getattr(report, "follow_ups", None),
            suggest_instructions=getattr(report, "suggest_instructions", None),
            tools=getattr(report, "tools", None),
            # Agent focus (subset of attached agents whose full schema is in context)
            focused_data_source_ids=getattr(report, "focused_data_source_ids", None) or [],
            # Conversation sharing
            conversation_share_enabled=bool(getattr(report, "conversation_share_enabled", False)),
            conversation_share_token=getattr(report, "conversation_share_token", None),
            # Sharing visibility
            artifact_visibility=getattr(report, "artifact_visibility", "none") or "none",
            conversation_visibility=getattr(report, "conversation_visibility", "none") or "none",
            conversation_include_data=bool(getattr(report, "conversation_include_data", False)),
            shared_run_identity=getattr(report, "shared_run_identity", "viewer") or "viewer",
            include_data_tab=bool(getattr(report, "include_data_tab", True)),
            show_widget_info=bool(getattr(report, "show_widget_info", False)),
            artifact_chat_enabled=bool(getattr(report, "artifact_chat_enabled", False)),
            artifact_chat_data_source_ids=getattr(report, "artifact_chat_data_source_ids", None),
            artifact_chat_model_id=getattr(report, "artifact_chat_model_id", None),
            artifact_shared_user_ids=[
                str(s.user_id) for s in (report.shares or [])
                if s.share_type == 'artifact' and s.user_id and s.deleted_at is None
            ],
            conversation_shared_user_ids=[
                str(s.user_id) for s in (report.shares or [])
                if s.share_type == 'conversation' and s.user_id and s.deleted_at is None
            ],
            artifact_shared_group_ids=[
                str(s.group_id) for s in (report.shares or [])
                if s.share_type == 'artifact' and s.group_id and s.deleted_at is None
            ],
            conversation_shared_group_ids=[
                str(s.group_id) for s in (report.shares or [])
                if s.share_type == 'conversation' and s.group_id and s.deleted_at is None
            ],
            # Scheduled rerun notification subscribers
            notification_subscribers=getattr(report, "notification_subscribers", None),
            # Per-user starred state
            is_starred=is_starred,
            # Trigger provenance (⚡ indicator)
            webhook_id=getattr(report, "webhook_id", None),
            # Scheduled-run provenance (🕐 indicator)
            scheduled_prompt_id=getattr(report, "scheduled_prompt_id", None),
            watch_id=getattr(report, "watch_id", None),
            # Project (folder) membership — powers the prompt-box chip
            project_id=getattr(report, "project_id", None),
            project=report.project if getattr(report, "project_id", None) else None,
        )
        # Credential shape drives the share dialog: user-scoped sources show
        # the 'run on my behalf' toggle (hidden otherwise — it's a no-op on
        # system-only credentials), RLS presence disables it.
        # The run sources are resolved once for both flags.
        from app.services.viewer_data_policy import (
            _any_rls_relation, _any_user_scoped_connection, report_run_data_source_ids,
        )
        run_source_ids = await report_run_data_source_ids(db, str(report.id))
        report_schema.has_rls = await _any_rls_relation(db, run_source_ids)
        report_schema.has_user_scoped = await _any_user_scoped_connection(db, run_source_ids)
        from app.services.public_sharing_policy import public_sharing_allowed
        report_schema.public_sharing_allowed = await public_sharing_allowed(db, report.organization_id)

        # Summary counts (for auto-opening sidebar) — COUNT queries, not
        # len(relationship): loading report.queries would drag in every step
        # version's data via Query.steps' selectin cascade.
        qc_result = await db.execute(
            select(func.count(Query.id)).where(
                Query.report_id == report.id,
                Query.deleted_at.is_(None),
            )
        )
        report_schema.query_count = qc_result.scalar() or 0
        # Count ARTIFACTS (parent identities), not version rows — the list
        # path derives the same field from report.artifacts (parents), and a
        # dashboard edited four times is still one artifact.
        from app.models.artifact import Artifact as ArtifactParent
        ac_result = await db.execute(
            select(func.count(ArtifactParent.id)).where(
                ArtifactParent.report_id == report.id,
                ArtifactParent.deleted_at.is_(None),
            )
        )
        report_schema.artifact_count = ac_result.scalar() or 0
        sp_result = await db.execute(
            select(func.count(ScheduledPrompt.id)).where(
                ScheduledPrompt.report_id == report.id,
                ScheduledPrompt.is_active.is_(True),
                ScheduledPrompt.deleted_at.is_(None),
            )
        )
        sp_count = sp_result.scalar() or 0
        report_schema.has_scheduled_prompts = sp_count > 0
        report_schema.scheduled_prompt_count = sp_count

        # Instruction count
        from app.models.instruction import Instruction
        from app.models.agent_execution import AgentExecution
        ic_result = await db.execute(
            select(func.count(Instruction.id))
            .join(AgentExecution, Instruction.agent_execution_id == AgentExecution.id)
            .where(
                AgentExecution.report_id == report.id,
                Instruction.deleted_at == None,
            )
        )
        report_schema.instruction_count = ic_result.scalar() or 0

        # Webhook count (active, non-deleted)
        from app.models.webhook import Webhook
        wh_result = await db.execute(
            select(func.count(Webhook.id)).where(
                Webhook.report_id == report.id,
                Webhook.deleted_at == None,
                Webhook.is_active == True,
            )
        )
        report_schema.webhook_count = wh_result.scalar() or 0

        # Enrich fork lineage
        await self._enrich_fork_lineage(db, report, report_schema)
        # Phase 9: what the conversation's dashboard now holds (sharing, schedule).
        from app.services import conversation_dashboard
        return await conversation_dashboard.as_report_schema(db, report, report_schema)

    async def _assert_can_enter_training_mode(
        self,
        db: AsyncSession,
        current_user: User,
        organization: Organization,
        training_ds_ids: list[str], folder_id: str | list[str] | None = None,
    ) -> None:
        """Gate for putting a report into training mode.

        Shared by create (mode picked on the home prompt box) and update (mode
        picked inside a report) so both entry points enforce the same contract:

        - The org flag ``enable_training_mode`` must be on (400 otherwise).
        - Per-agent authorization: entering training mode is the agent-admin
          capability, not an org-wide one. The actor must be able to manage
          instructions on EVERY agent (data source) the report is attached to —
          via full_admin / org-level manage_instructions, or a per-data_source
          ``manage`` grant (which implies manage_instructions). A plain member
          (view only) on the agent is denied, even if they manage some other
          agent (403).
        """
        # Reuse the settings already eager-loaded on the request-scoped
        # organization instead of issuing another query.
        org_settings = organization.settings
        if org_settings:
            enable_training_mode = org_settings.get_config("enable_training_mode")
            training_mode_disabled = False
            if enable_training_mode is not None:
                if hasattr(enable_training_mode, 'value'):
                    training_mode_disabled = enable_training_mode.value is False
                elif isinstance(enable_training_mode, dict):
                    training_mode_disabled = enable_training_mode.get('value') is False
            else:
                # Default to disabled if not set
                training_mode_disabled = True
            if training_mode_disabled:
                raise HTTPException(
                    status_code=400,
                    detail="Training mode is not enabled for this organization"
                )
        from app.core.permission_resolver import resolve_permissions
        resolved = await resolve_permissions(
            db, str(current_user.id), str(organization.id)
        )
        from app.services.model_training import access
        grants = access.training_grants(org_settings)

        def allowed(kind, resource):
            return any(resolved.has_resource_permission(kind, resource, perm) for perm in grants)

        folders = ([folder_id] if isinstance(folder_id, str) else folder_id) or []
        can_train = all(allowed("folder", fid) for fid in folders) and all(
            allowed("data_source", ds) for ds in training_ds_ids
        )
        if not training_ds_ids and not folders:
            can_train = resolved.has_org_permission("manage_instructions") or any(resolved.has_any_resource_permission(perm, "data_source") for perm in grants)
        if not can_train and not training_ds_ids and not folders:
            # Agent managers can train against BOW history without attaching
            # a business source. The source applies their manage scope.
            from app.core.console_access import resolve_console_scope
            try:
                await resolve_console_scope(db, organization, current_user)
                can_train = True
            except HTTPException:
                pass
        if not can_train:
            raise HTTPException(
                status_code=403,
                detail="You need manage access on this agent to enter training mode",
            )

    async def create_report(self, db: AsyncSession, report_data: ReportCreate, current_user: User, organization: Organization) -> ReportSchema:
        folders = list(dict.fromkeys(report_data.agent_folder_ids if report_data.agent_folder_ids is not None
                                    else ([report_data.agent_folder_id] if report_data.agent_folder_id else [])))
        from app.services.folder_service import require_report_folder
        for fid in folders:
            await require_report_folder(db, organization, current_user, fid, report_data.mode)
        file_uuids = report_data.files or []
        del report_data.files
        data_source_ids = report_data.data_sources or []
        del report_data.data_sources
        project_id = report_data.project_id
        del report_data.project_id
        # A report can only be tied to an external platform (Slack, Teams,
        # email) of its own organization.
        if report_data.external_platform_id:
            from app.models.external_platform import ExternalPlatform
            owned_platform = (await db.execute(
                select(ExternalPlatform).where(
                    ExternalPlatform.id == str(report_data.external_platform_id),
                    ExternalPlatform.organization_id == str(organization.id),
                )
            )).scalar_one_or_none()
            if owned_platform is None:
                raise HTTPException(status_code=404, detail="External platform not found")
        # Mode is optional on create; None must not reach the ORM (it would
        # write NULL past the column default). Gated below once the effective
        # agent list is known (project defaults may fill it in).
        requested_mode = report_data.mode or 'chat'
        del report_data.mode
        # Report-level LLM override from the composer. Popped like the fields
        # above so it never reaches the ORM unvalidated via Report(**dict) —
        # it is set below, after the same strict check the update path runs.
        requested_model_id = report_data.model_id
        del report_data.model_id
        requested_reasoning_effort = report_data.reasoning_effort
        del report_data.reasoning_effort
        requested_harness_id = report_data.harness_id
        del report_data.harness_id
        requested_permission_mode = report_data.permission_mode
        del report_data.permission_mode

        # Create the report object
        report = Report(**report_data.model_dump(exclude={"agent_folder_ids", "agent_folder_id", "broadcast_delivery_id"}))
        report.set_scope_folders(folders)
        # Creating inside a project requires view access on it (member-level).
        # Project defaults (agents/files) are copied onto the new report here —
        # they then flow through the exact same access filters as explicitly
        # attached ones, so a default never grants data access the creator
        # doesn't already have.
        if project_id:
            from app.services.project_service import project_service
            project = await project_service.get_project_for_view(
                db, project_id, current_user, organization
            )
            report.project_id = str(project.id)
            # Project default agents apply only when the creator didn't pick
            # agents explicitly — an explicit selection overrides the defaults
            # instead of being union-ed with them.
            if not data_source_ids and report.agent_folder_id is None:
                data_source_ids = await project_service.get_default_data_source_ids(db, project.id)
            # Project FILES are not copied: they are inherited live at
            # context-build time (FilesContextBuilder / file tools), so
            # adding or removing a file on the project applies to every
            # report in it, including ones created before the change.
        # Training mode straight from the home prompt box: same gate as
        # switching an existing report (org flag + manage_instructions on every
        # attached agent). Checked before anything is written so a denied
        # request leaves no half-created chat report behind.
        if requested_mode == 'training':
            await self._assert_can_enter_training_mode(
                db, current_user, organization, [str(x) for x in data_source_ids], folders
            )
        report.mode = requested_mode
        # Same gate as ReportUpdate.model_id: the creator must actually be able
        # to use the model, so a hand-rolled payload can't pin one they have no
        # grant for. Checked here, before anything is written, for the same
        # reason the training gate is.
        if requested_model_id:
            from app.services.llm_service import LLMService
            await LLMService().validate_model_for_user(
                db, organization, current_user, requested_model_id, agents=data_source_ids
            )
            report.model_id = requested_model_id
        report.reasoning_effort = requested_reasoning_effort
        # Same gate as the update path: a harness this person could not run
        # with is refused here, not silently ignored at the first message.
        if requested_harness_id:
            from app.services.harness_service import harness_service
            await harness_service.require_pickable(
                db, organization, current_user, requested_harness_id, data_source_ids)
            report.harness_id = requested_harness_id
        if requested_permission_mode:
            await self._assert_permission_mode_allowed(db, organization, requested_permission_mode)
            report.permission_mode = requested_permission_mode
        # Ensure a default theme is set for new reports
        if getattr(report, 'theme_name', None) in (None, ''):
            report.theme_name = 'default'
        report.user_id = current_user.id
        report.organization_id = organization.id
        await self._set_slug_for_report(db, report)
        db.add(report)
        
        # Flush to get report.id without committing (stays in same transaction)
        await db.flush()
        
        # Refresh to initialize relationships for async access
        await db.refresh(report, ["files", "data_sources"])

        # Create dashboard layout in the same transaction
        empty_layout = DashboardLayoutVersion(
            report_id=report.id,
            name="",
            version=1,
            is_active=True,
            theme_name=report.theme_name,
            theme_overrides=report.theme_overrides or {},
            blocks=[],
        )
        db.add(empty_layout)

        # Associate files only if there are any (skip unnecessary query).
        # Same gate as data sources below: attaching makes a file readable
        # through this report, so only files the creator may already see go on
        # (org-scoped; anything else is dropped).
        if file_uuids:
            from app.services.file_access_service import filter_viewable_files
            files = await filter_viewable_files(db, current_user, organization, file_uuids)
            report.files.extend(files)

        # Associate data sources only if there are any (skip unnecessary query)
        if data_source_ids:
            ds_result = await db.execute(
                select(DataSource)
                .options(
                    selectinload(DataSource.connections),
                    selectinload(DataSource.data_source_memberships),
                    selectinload(DataSource.files),
                )
                .filter(
                    DataSource.id.in_(data_source_ids),
                    DataSource.organization_id == organization.id,
                )
            )
            data_sources = ds_result.scalars().all()
            # Access gate: only attach data sources the creator is actually
            # allowed to see. Report attachments are a trusted snapshot consumed
            # downstream without re-checking, so an unfiltered attach here lets a
            # user pin a private source they have no access to and then query it.
            from app.services.data_source_service import DataSourceService
            ds_service = DataSourceService()
            data_sources = await ds_service.filter_user_visible_data_sources(
                db, list(data_sources), current_user, organization
            )
            # Don't attach user_required sources the creator can't actually use
            # (no personal creds, no system fallback) — they'd only break
            # create/inspect-data tools at run time. Mirrors the per-execution
            # filtering in build_rich_context / get_context.
            data_sources, _skipped_unconnected = await ds_service.filter_user_usable_data_sources(
                db, list(data_sources), current_user
            )
            report.data_sources.extend(data_sources)

            # Snapshot data-source-attached files into the report so they
            # flow through report.files into FilesContextBuilder and the
            # planner. Dedup against files explicitly passed in file_uuids.
            existing_ids = {str(f.id) for f in report.files}
            for ds in data_sources:
                for f in ds.files:
                    if str(f.id) not in existing_ids:
                        report.files.append(f)
                        existing_ids.add(str(f.id))

        # Single commit for the entire transaction
        await db.commit()
        
        # Final refresh to load all relationships needed by ReportSchema
        await db.refresh(report, ["user", "widgets", "dashboard_layout_versions"])

        # Fire-and-forget telemetry (non-blocking)
        try:
            await telemetry.capture(
                "report_created",
                {
                    "report_id": str(report.id),
                    "status": report.status,
                    "count_files": len(file_uuids),
                    "count_data_sources": len(data_source_ids)
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        return ReportSchema.from_orm(report).copy(update={"user": UserSchema.from_orm(current_user)})

    @staticmethod
    async def _assert_permission_mode_allowed(db: AsyncSession, organization: Organization, mode: str) -> None:
        """Allow all can only be picked while the org switch is on. The run
        checks again (the switch may be turned off later)."""
        from app.services.tool_permission_mode import MODE_ALLOW_ALL, permission_settings
        if mode != MODE_ALLOW_ALL:
            return
        from app.services.organization_settings_service import OrganizationSettingsService
        settings = await OrganizationSettingsService().get_settings(db, organization, None)
        if not permission_settings(settings).allow_all_enabled:
            from app.errors import AppError, ErrorCode
            raise AppError.bad_request(ErrorCode.TOOL_PERMISSION_MODE_ALLOW_ALL_OFF,
                                       "'Allow all' is turned off for this organization.")

    async def update_report(self, db: AsyncSession, report_id: str, report_data: ReportUpdate, current_user: User, organization: Organization) -> Report:
        result = await db.execute(select(Report).filter(Report.id == report_id).filter(Report.report_type == 'regular'))
        report = result.scalar_one_or_none()

        if not report:
            raise HTTPException(status_code=404, detail="Report not found")
        
        from app.services import conversation_dashboard
        dashboard = await conversation_dashboard.require(db, report) \
            if report_data.status in ('published', 'draft') else None
        if dashboard is None:
            from app.services.bow_source_access import assert_shareable
            await assert_shareable(db, report.id, report_data.status == 'published')
            if report_data.status == 'published' and report.artifact_visibility != 'public':
                from app.services.public_sharing_policy import assert_public_sharing_allowed
                await assert_public_sharing_allowed(db, report.organization_id)
            if report_data.status == 'published':
                from app.services.org_sharing_policy import assert_may_widen
                await assert_may_widen(db, current_user, report.organization_id,
                                       previous=report.artifact_visibility, visibility='public')
        if report_data.status and dashboard is not None:
            # Phase 9: the conversation's status is its dashboard's sharing --
            # first: refused, nothing else sent with it is saved (the publish
            # it starts commits). The public-sharing policy is enforced in
            # dashboard_settings_service.set_sharing.
            await conversation_dashboard.assert_may(db, dashboard, current_user, *conversation_dashboard.share_needs(
                dashboard, "public" if report_data.status == 'published' else "none"))
            await conversation_dashboard.set_published(db, dashboard, report_data.status == 'published',
                                                       current_user=current_user, organization=organization)
        if report_data.title:
            report.title = report_data.title
        if report_data.status and dashboard is None:
            report.status = report_data.status
            # Sync artifact_visibility with legacy status field
            if report_data.status == 'published':
                report.artifact_visibility = 'public'
            elif report_data.status == 'draft':
                report.artifact_visibility = 'none'
        # Persist theme updates if present in payload
        if hasattr(report_data, 'theme_name') and report_data.theme_name is not None:
            report.theme_name = report_data.theme_name
        if hasattr(report_data, 'theme_overrides') and report_data.theme_overrides is not None:
            report.theme_overrides = report_data.theme_overrides
        scope_changed = bool({"agent_folder_ids", "agent_folder_id", "data_sources"} & report_data.model_fields_set)
        if report_data.agent_folder_ids is not None:
            folders = list(dict.fromkeys(report_data.agent_folder_ids))
        elif "agent_folder_id" in report_data.model_fields_set:
            folders = [report_data.agent_folder_id] if report_data.agent_folder_id else []
        elif report_data.data_sources is not None:
            folders = []
        else:
            folders = report_folder_ids(report)
        if scope_changed:
            from app.services.folder_service import require_report_folder
            for fid in folders:
                await require_report_folder(db, organization, current_user, fid, report_data.mode or report.mode)
        if (scope_changed or report_data.mode is not None) and (report_data.mode or report.mode) == "training":
            ids = report_data.data_sources if scope_changed else [ds.id for ds in report.data_sources]
            await self._assert_can_enter_training_mode(db, current_user, organization, ids or [], folders)
        if report_data.mode is not None:
            report.mode = report_data.mode
        # Persist report-level LLM override if present in payload.
        #   None          -> field omitted, leave the current value untouched
        #   "" (empty)    -> clear the override back to user/org default
        #   <model id>    -> set, after strict validation (the user setting it
        #                    must be able to use that model, mirroring the
        #                    per-user default write path)
        # Harness override, sentinel-aware like model_id.
        if getattr(report_data, 'harness_id', None) is not None:
            if report_data.harness_id == "":
                report.harness_id = None
            else:
                from app.services.harness_service import harness_service
                await harness_service.require_pickable(
                    db, organization, current_user, report_data.harness_id,
                    [str(d.id) for d in (report.data_sources or [])])
                report.harness_id = report_data.harness_id

        if hasattr(report_data, 'model_id') and report_data.model_id is not None:
            _old_model_id = report.model_id
            if report_data.model_id == "":
                report.model_id = None
            else:
                from app.services.llm_service import LLMService
                await LLMService().validate_model_for_user(
                    db, organization, current_user, report_data.model_id,
                    agents=[str(d.id) for d in (report.data_sources or [])],
                )
                report.model_id = report_data.model_id
            # Silent session event when the conversation's model override actually
            # changed. This is the explicit user pick (dropdown persist) — the
            # right llm_changed signal, unlike the Auto router varying per turn.
            if report.model_id != _old_model_id:
                try:
                    from app.models.llm_model import LLMModel
                    from app.services.session_event_service import SessionEventService
                    _new_model = await db.get(LLMModel, report.model_id) if report.model_id else None
                    await SessionEventService.emit_report_model_changed(
                        db, report=report, old_model_id=_old_model_id,
                        new_model=_new_model, user=current_user, commit=False,
                    )
                except Exception:
                    pass
        # Reasoning level stored beside model_id. None = omitted (unchanged),
        # "" = clear back to Default.
        if getattr(report_data, 'reasoning_effort', None) is not None:
            report.reasoning_effort = report_data.reasoning_effort or None
        # Permission mode: None = omitted (unchanged), "" = back to the org default.
        if getattr(report_data, 'permission_mode', None) is not None:
            if report_data.permission_mode:
                await self._assert_permission_mode_allowed(db, organization, report_data.permission_mode)
            report.permission_mode = report_data.permission_mode or None

        # Per-conversation API opt-outs: omitted = unchanged, null = back to
        # the org setting. tools merges by key; a null value clears that key.
        fields_set = getattr(report_data, "model_fields_set", set())
        for key in ("follow_ups", "suggest_instructions"):
            if key in fields_set:
                setattr(report, key, getattr(report_data, key))
        if "tools" in fields_set:
            if report_data.tools is None:
                report.tools = None
            else:
                merged = {**(report.tools or {}), **report_data.tools}
                report.tools = {k: v for k, v in merged.items() if v is not None} or None
        # Project membership (move). Sentinel-aware like model_id:
        #   None -> untouched, "" -> back to root, <id> -> move into project
        # (requires view access on the target). The route's owner_only gate
        # already guarantees only the report owner reaches this.
        if hasattr(report_data, 'project_id') and report_data.project_id is not None:
            if report_data.project_id == "":
                report.project_id = None
            else:
                from app.services.project_service import project_service
                project = await project_service.get_project_for_view(
                    db, report_data.project_id, current_user, organization
                )
                await project_service.assert_may_move_into(db, current_user, project, [report.project_id])
                report.project_id = str(project.id)
            from app.services.artifact_service import follow_conversation_project
            await follow_conversation_project(db, [str(report.id)], report.project_id)

        if scope_changed:
            report.set_scope_folders(folders)
            report.focused_data_source_ids = None
            if report_data.data_sources is None:
                report_data.data_sources = []
        # Replace data_sources associations if provided
        if hasattr(report_data, 'data_sources') and report_data.data_sources is not None:
            # Snapshot the user-VISIBLE scope before the change — never name a
            # source the acting user can't access.
            _old_visible = await self._report_visible_data_source_names(db, report, current_user, organization)
            await self.set_data_sources_for_report(db, report, report_data.data_sources, current_user, organization)
            try:
                # Only emit for genuine mid-conversation edits: a brand-new
                # report's setup/hydration PUT (which fires before any user turn)
                # must not log a scope change. Compare against the report's ACTUAL
                # (already access-filtered) new associations so removals the
                # server's access gate made are never attributed to the user, and
                # only user-visible sources are ever named.
                if await self._report_has_user_turn(db, report.id):
                    _new = await self._report_data_source_names(db, report.id)
                    _old_ids, _new_ids = set(_old_visible), set(_new)
                    _added = [_new[i] for i in (_new_ids - _old_ids)]
                    _removed = [_old_visible[i] for i in (_old_ids - _new_ids)]
                    if _added or _removed:
                        from app.services.session_event_service import SessionEventService
                        from app.ai.context.session_events import AGENT_SCOPE_CHANGED
                        await SessionEventService.emit_safe(
                            db, report=report, kind=AGENT_SCOPE_CHANGED, user=current_user, commit=False,
                            meta={"added": _added, "removed": _removed, "kind": "data_source"},
                        )
            except Exception:
                pass

        # Agent focus: the subset of attached agents whose FULL schema renders.
        #   None  -> field omitted, leave the current focus untouched
        #   []    -> clear the focus (revert to auto roster/seed behavior)
        #   [ids] -> set focus; ids are intersected with the currently-attached
        #            agents (an id that isn't attached is silently dropped rather
        #            than erroring, so a stale UI selection never breaks the save)
        if hasattr(report_data, 'focused_data_source_ids') and report_data.focused_data_source_ids is not None:
            attached_ids = {str(ds.id) for ds in (report.data_sources or [])}
            focus = [str(x) for x in report_data.focused_data_source_ids if str(x) in attached_ids]
            report.focused_data_source_ids = focus or None
            db.add(report)

        #await self._set_slug_for_report(db, report)

        await db.commit()
        await db.refresh(report)
        # Telemetry: report publish status changed
        try:
            await telemetry.capture(
                "report_published" if report.status == "published" else "report_unpublished",
                {
                    "report_id": str(report.id),
                    "status": report.status,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="report.updated",
                user_id=str(current_user.id),
                resource_type="report",
                resource_id=str(report.id),
                details={"title": report.title, "status": report.status},
            )
        except Exception:
            pass

        return report

    async def _rerun_target_steps(self, db: AsyncSession, query_ids: list[str]) -> tuple[list[tuple[str, str]], int]:
        """Which step a report rerun must re-execute for each query: the step
        it serves (served_steps.served_steps -- the step the dashboard
        renders). Returns (deduped (step_id, code) tuples, count of queries
        that resolved to no step at all); each of those is logged."""
        from app.services.served_steps import served_steps

        targets, unresolved = await served_steps(db, query_ids)
        for qid in unresolved:
            logger.warning(f"No step found for query {qid}; counting as failed")
        return targets, len(unresolved)

    async def _load_report_for_rerun(self, db: AsyncSession, report_id: str) -> Report:
        """Load a report for step re-execution without the mapper-level
        selectin cascade — a rerun only needs identity/notification columns
        plus the data sources and files that step code executes against. The
        full graph (every step version's data JSON, completions, artifact
        versions) must stay cold."""
        result = await db.execute(
            select(Report)
            .options(
                lazyload("*"),
                selectinload(Report.data_sources).options(
                    lazyload("*"),
                    selectinload(DataSource.connections).options(lazyload("*")),
                ),
                selectinload(Report.files).options(lazyload("*")),
            )
            .filter(Report.id == report_id)
        )
        report = result.unique().scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")
        return report

    async def _artifact_query_ids(
        self, db: AsyncSession, report_id: str, artifact_id: str | None = None,
        *, with_dependencies: bool = False,
    ) -> list[str]:
        """Resolve the query ids a report rerun must refresh.

        What a report renders is defined by its artifact: the requested one
        (interactive refresh of a selected dashboard) or the latest
        non-deleted one. Superseded artifact versions live on as rows, so
        collecting across all of them would rerun queries the dashboard no
        longer shows. (Dashboard-layout visualization blocks are deprecated
        and no longer consulted.)

        `with_dependencies` adds what the charts need without showing: a
        filter's option query and the steps they load (collect_dashboard_deps).
        A viewer whose snapshot is withheld sees only what their own run
        produced, so a filter whose option query has no chart would offer
        nothing."""
        from app.models.artifact import Artifact, ArtifactVersion
        artifact_stmt = (
            select(ArtifactVersion.content)
            .where(
                ArtifactVersion.report_id == str(report_id),
                ArtifactVersion.deleted_at.is_(None),
            )
            .order_by(ArtifactVersion.created_at.desc())
            .limit(1)
        )
        if artifact_id:
            # Explicit target may be any mode — docs refresh their embedded vizs too.
            artifact_stmt = artifact_stmt.where(ArtifactVersion.id == str(artifact_id))
        else:
            # Default rerun follows the latest DASHBOARD; a newer doc must not
            # silently change which queries a report rerun refreshes. Mode
            # lives on the parent — explicit join, not the column_property's
            # correlated subquery, on this hot path.
            artifact_stmt = artifact_stmt.join(
                Artifact, Artifact.id == ArtifactVersion.artifact_id
            ).where(Artifact.mode.in_(("page", "slides")))
        artifact_row = (await db.execute(artifact_stmt)).first()
        content = artifact_row[0] if artifact_row else None
        viz_ids = list(dict.fromkeys(
            str(v) for v in ((content or {}).get("visualization_ids") or []) if v
        ))

        query_ids: list[str] = []
        if viz_ids:
            viz_result = await db.execute(
                select(Visualization.query_id).where(
                    Visualization.id.in_(viz_ids),
                    Visualization.deleted_at.is_(None),
                )
            )
            query_ids = list(dict.fromkeys(str(q) for (q,) in viz_result.all() if q))
        if with_dependencies and query_ids:
            from types import SimpleNamespace

            from app.services.dashboard_copy import collect_dashboard_deps

            deps = await collect_dashboard_deps(db, SimpleNamespace(report_id=str(report_id), content=content))
            query_ids = list(dict.fromkeys([*query_ids, *(str(q) for q in deps.hidden_query_ids)]))
        return query_ids

    async def rerun_report_steps(
        self,
        db: AsyncSession,
        report_id: str,
        current_user: User,
        organization: Organization,
        artifact_id: str | None = None,
        notify_subscribers: bool = False,
        regenerate_thumbnail: bool = True,
        refresh_trigger: str | None = None,
        triggered_by_user_id: str | None = None,
    ) -> dict:
        """Rerun the queries behind the report's dashboard (`artifact_id`: a
        version; default its newest dashboard). With `refresh_trigger`
        (schedule | view | manual) the run is a row of that dashboard's
        refresh history (dashboard_refresh_history), how it went included;
        without one, or with no dashboard, nothing is recorded."""
        from app.services import dashboard_refresh_history as history

        run_id = None
        if refresh_trigger:
            try:
                dashboard = await history.dashboard_of_rerun(db, report_id, artifact_id)
            except Exception:
                logger.warning(f"Refresh history: no dashboard resolved for report {report_id}", exc_info=True)
                dashboard = None
            if dashboard is not None:
                run_id = await history.start(
                    artifact_id=dashboard[0], organization_id=dashboard[1], trigger=refresh_trigger,
                    run_as_user_id=str(current_user.id) if current_user is not None else None,
                    triggered_by_user_id=triggered_by_user_id, report_id=str(report_id),
                )
        try:
            # Query tag: "report_refresh.schedule" / ".view" / ".manual", so a
            # warehouse admin can tell a scheduled refresh from a person.
            from app.data_sources.query_tag import query_tag_defaults
            with query_tag_defaults(
                source=f"report_refresh.{refresh_trigger}" if refresh_trigger else "report_refresh",
                report_id=report_id,
                org_id=getattr(organization, "id", None),
                user_id=getattr(current_user, "id", None),
            ):
                result = await self._rerun_report_steps(
                    db, report_id, current_user, organization, artifact_id=artifact_id,
                    notify_subscribers=notify_subscribers, regenerate_thumbnail=regenerate_thumbnail,
                )
        except BaseException as e:
            # Cancelled too (a BaseException): the row ends, never "running".
            await history.finish(run_id, status="failed",
                                 error=str(getattr(e, "detail", None) or e) or "The refresh was stopped")
            raise
        if run_id:
            status, reason = history.draft_outcome(
                result["steps_total"], result["steps_succeeded"], result["steps_failed"])
            source, why = result.get("first_error") or (None, None)
            await history.finish(run_id, status=status, skip_reason=reason, error=why, error_source=source,
                                 steps_total=result["steps_total"], steps_succeeded=result["steps_succeeded"],
                                 steps_failed=result["steps_failed"])
        return result

    async def _rerun_report_steps(
        self,
        db: AsyncSession,
        report_id: str,
        current_user: User,
        organization: Organization,
        artifact_id: str | None = None,
        notify_subscribers: bool = False,
        regenerate_thumbnail: bool = True,
    ) -> dict:
        logger.info(f"Executing report rerun for report_id: {report_id}")
        report = await self._load_report_for_rerun(db, report_id)

        query_ids = await self._artifact_query_ids(db, report_id, artifact_id)

        steps_total = 0
        steps_succeeded = 0
        steps_failed = 0
        # The first failure, for the refresh history: (step id or None, label
        # or None, reason, the step's code). A connection that could not be
        # built is named instead only when that step's code uses it.
        first_failure = None
        connection_errors: list[tuple[str, str]] = []

        if query_ids:
            # Build data-source clients once for the whole run instead of per
            # step — client construction resolves credentials (and for ODBC
            # sources pays a connection handshake) per data source.
            from app.services.data_source_service import DataSourceService
            from app.ai.tools.implementations.agent_focus_common import resolve_run_agents
            ds_service = DataSourceService()
            db_clients = {}
            # Auto (an unattached report) is a mode, not an empty set: resolve
            # it against the run user's accessible agents exactly like the
            # interactive path does, so saved step code that references
            # "<Agent>:<Connection>" client keys finds them on rerun too.
            run_agents = await resolve_run_agents(db, organization, current_user, report)
            for data_source in run_agents:
                try:
                    ds_clients = await ds_service.construct_clients(db, data_source, current_user=current_user)
                    db_clients.update(ds_clients)
                except Exception as e:
                    # Steps that need this source fail (and are counted) at
                    # execution time; other sources' steps still run.
                    logger.warning(f"Failed to construct clients for data source {data_source.id}: {e}; continuing")
                    connection_errors.append((data_source.name or str(data_source.id), str(e)))

            # Resolve org context once — every step shares it.
            org_settings = await organization.get_settings(db) if organization else None

            # Queries that resolved to no runnable step still count: their
            # charts cannot refresh, and a green "refreshed" over stale data
            # is the bug this rerun rewrite exists to fix.
            targets, unrunnable = await self._rerun_target_steps(db, query_ids)
            for step_id, code in targets:
                if not code or not str(code).strip():
                    logger.warning(f"Step code is empty for step {step_id}; counting as failed")
                    steps_total += 1
                    steps_failed += 1
                    first_failure = first_failure or (step_id, None, "The query has no code", None)
                    continue
                steps_total += 1
                try:
                    logger.info(f"Rerunning step {step_id} (report {report_id})")
                    # Run as the report run's user (interactive caller, or the
                    # schedule creator for scheduled runs) so user_required
                    # connections resolve their creds / admin fallback.
                    await self.widget_service.step_service.rerun_step(
                        db, step_id, current_user=current_user,
                        report=report, db_clients=db_clients,
                        organization=organization, organization_settings=org_settings,
                    )
                    steps_succeeded += 1
                except Exception as e:
                    steps_failed += 1
                    logger.warning(f"Failed to rerun step {step_id}: {e}; continuing")
                    first_failure = first_failure or (step_id, None, str(getattr(e, "detail", None) or e), code)
            if unrunnable > 0:
                steps_total += unrunnable
                steps_failed += unrunnable
                first_failure = first_failure or (None, None, "A query has no version that can run", None)
        else:
            # Legacy fallback for pre-artifact reports: rerun last step for
            # each published widget
            published_widgets = await self.widget_service.get_published_widgets_for_report(db, report_id)
            for widget in published_widgets:
                steps_total += 1
                try:
                    logger.info(f"Running widget {widget.id} for report {report_id}")
                    await self.widget_service.run_widget_step(db, widget, current_user, organization)
                    steps_succeeded += 1
                except Exception as e:
                    steps_failed += 1
                    logger.warning(f"Failed to run widget {widget.id}: {e}; continuing")
                    first_failure = first_failure or (None, getattr(widget, "title", None),
                                                      str(getattr(e, "detail", None) or e), None)
                    continue

        # Update last_run_at on the already-loaded ORM model — but only when
        # the run actually produced something (or there was nothing to run).
        # A fully-failed run must not stamp the report as fresh: the artifact
        # would show stale data under a new timestamp, and the refresh-on-view
        # staleness gate would then suppress retries for a whole interval.
        if steps_total == 0 or steps_succeeded > 0:
            report.last_run_at = datetime.utcnow()
        await db.commit()
        first_error = await self._describe_rerun_failure(db, first_failure, connection_errors)

        # Regenerate the artifact thumbnail in background — only when some
        # step actually produced fresh data (it boots a headless browser).
        # Refresh-on-view passes regenerate_thumbnail=False: that path is driven
        # by page traffic, and a headless browser per viewer is by far the most
        # expensive thing in the request.
        if steps_succeeded > 0 and regenerate_thumbnail:
            from app.services.thumbnail_service import ThumbnailService
            thumbnail_service = ThumbnailService()
            asyncio.create_task(thumbnail_service.regenerate_for_report(report_id))

        # Notify subscribers — scheduled runs only (interactive Refresh must
        # not spam "your scheduled report ran"), and only when something ran.
        if notify_subscribers and steps_succeeded > 0 and report.notification_subscribers:
            from app.services.notification_service import notification_service
            from app.settings.config import settings as app_settings
            from app.dependencies import _locale_from_org
            report_url = f"{app_settings.bow_config.base_url}/r/{report_id}"
            # notify-first: durable in-app row for user subscribers (collapsed per
            # report so repeated runs refresh one entry). Email follows.
            try:
                from app.services.inbox_service import inbox_service
                user_ids = [str(s.get("id")) for s in report.notification_subscribers
                            if s.get("type") == "user" and s.get("id")]
                if user_ids:
                    await inbox_service.notify_users(
                        db, organization_id=str(report.organization_id), user_ids=user_ids,
                        source="schedule", type="scheduled_run",
                        title=f'"{report.title or "Untitled"}" ran',
                        body="Your scheduled report ran.",
                        link=f"/reports/{report_id}",
                        subject={"kind": "report", "report_id": str(report_id),
                                 "i18n": {"report": report.title or "Untitled", "variant": "short"}},
                        group_key=f"schedule:{report_id}",
                    )
            except Exception:
                logger.warning("scheduled-report in-app notification failed", exc_info=True)
            asyncio.create_task(
                notification_service.send_scheduled_report_results(
                    report_id=report_id,
                    report_title=report.title or "Untitled Report",
                    subscribers=report.notification_subscribers,
                    report_url=report_url,
                    locale=_locale_from_org(organization),
                )
            )

        logger.info(
            f"Completed report rerun for report_id: {report_id} "
            f"({steps_succeeded}/{steps_total} steps succeeded, {steps_failed} failed)"
        )
        if steps_total == 0:
            message = "No report steps to rerun"
        elif steps_failed == 0:
            message = f"Reran {steps_succeeded} report step{'s' if steps_succeeded != 1 else ''}"
        else:
            message = f"Reran {steps_succeeded}/{steps_total} report steps ({steps_failed} failed)"
        return {
            "message": message,
            "steps_total": steps_total,
            "steps_succeeded": steps_succeeded,
            "steps_failed": steps_failed,
            "last_run_at": report.last_run_at,
            # For the refresh history (rerun_report_steps): (source, reason);
            # not in the route's response.
            "first_error": first_error,
        }

    async def _describe_rerun_failure(self, db: AsyncSession, failure,
                                      connection_errors) -> tuple[str | None, str] | None:
        """The first failure of a rerun as (query or connection, reason), as
        Publish's run names it. A connection that could not be built is the
        cause only when the failed query's code uses it: generated code
        addresses clients by "<data source name>:<connection>", so its name
        is in the code. A broken connection the query does not use is not
        blamed for it."""
        if failure is None:
            return None
        step_id, label, reason, code = failure
        for name, connection_reason in connection_errors:
            # The client key, quoted: "Orders:" -- not the word in a query's SQL.
            if code and name and (f"'{name}:" in code or f'"{name}:' in code):
                return name, connection_reason
        if step_id and not label:
            try:
                row = (await db.execute(
                    select(Query.title, Step.title).select_from(Step)
                    .outerjoin(Query, Query.id == Step.query_id)
                    .where(Step.id == str(step_id))
                )).first()
                label = (row[0] or row[1]) if row else None
            except Exception:
                logger.warning(f"Refresh history: no title for step {step_id}", exc_info=True)
        return label or None, reason

    async def viewer_rerun_report_steps(self, db: AsyncSession, report_id: str, current_user: User,
                                        *args, **kwargs) -> dict:
        """See `_viewer_rerun_report_steps`; this only tags the run's warehouse
        queries as a viewer's refresh (app/data_sources/query_tag.py)."""
        from app.data_sources.query_tag import query_tag_defaults
        with query_tag_defaults(source="viewer_refresh", report_id=report_id,
                                user_id=getattr(current_user, "id", None)):
            return await self._viewer_rerun_report_steps(db, report_id, current_user, *args, **kwargs)

    async def viewer_run_setup(self, db: AsyncSession, report, current_user: User, *,
                               admitted_editor: bool = False) -> dict:
        """Whose credentials run a non-owner's run of the conversation's
        dashboard, and the clients built under them (once per run; a run job
        builds it for one step). See _viewer_rerun_report_steps."""
        identity, credential_user = await self.viewer_run_identity(
            db, report, current_user, admitted_editor=admitted_editor)
        return await self._viewer_run_clients(db, report, current_user, identity, credential_user)

    async def viewer_run_identity(self, db: AsyncSession, report, current_user: User, *,
                                  admitted_editor: bool = False) -> tuple[str, User]:
        """Who may run a non-owner's run, and as whom: ('viewer' | 'creator',
        the credential user). Refuses strangers to creator credentials. Reads
        the database only -- no data-source client is built here, so a caller
        that only gates (queueing run jobs) answers at once."""
        identity = report.shared_run_identity if report.shared_run_identity in ('viewer', 'creator') else 'viewer'
        from app.services.bow_source_access import report_access
        if admitted_editor or await report_access(db, report.id):
            identity = "viewer"
        # Defense in depth: RLS reports always run under the viewer's own
        # identity. set_visibility blocks setting creator mode on them, but a
        # relation could gain rls_enabled after the fact — never resolve the
        # owner's slice for a viewer here.
        if identity == 'creator':
            from app.services.viewer_data_policy import has_rls_relations
            if await has_rls_relations(db, str(report.id)):
                identity = 'viewer'
        if identity == 'creator':
            # Creator-credential runs are limited to members of the report's
            # org or explicit share recipients — a 'public' dashboard must not
            # let any signed-in stranger trigger warehouse queries under the
            # owner's credentials.
            from app.models.membership import Membership
            from app.models.report_share import ReportShare
            member = (await db.execute(
                select(Membership.id).where(
                    Membership.user_id == current_user.id,
                    Membership.organization_id == report.organization_id,
                    Membership.deleted_at.is_(None),
                ).limit(1)
            )).first()
            if not member:
                shared = (await db.execute(
                    select(ReportShare).where(
                        ReportShare.report_id == report.id,
                        ReportShare.user_id == current_user.id,
                        ReportShare.share_type == 'artifact',
                        ReportShare.deleted_at.is_(None),
                    )
                )).scalar_one_or_none()
                if not shared:
                    raise HTTPException(status_code=403, detail="Running on behalf of the creator requires organization membership")
            credential_user = await db.get(User, str(report.user_id))
            if not credential_user:
                raise HTTPException(status_code=404, detail="Report owner not found")
        else:
            credential_user = current_user
        return identity, credential_user

    async def viewer_run_agents(self, db: AsyncSession, report, credential_user: User) -> tuple:
        """The agents a non-owner's run executes against, as
        (organization, agents). Refuses (409) an unattached report none of
        whose agents this identity may use. Reads the database only, so the
        queue route refuses here, before anything is queued, as it did when
        it built every client."""
        from app.ai.tools.implementations.agent_focus_common import resolve_run_agents

        organization = await db.get(Organization, str(report.organization_id))
        # Auto (an unattached report) resolves like the interactive path — the
        # credential user's accessible agents — instead of to an empty set.
        attached = list(getattr(report, "data_sources", None) or [])
        try:
            return organization, await resolve_run_agents(db, organization, credential_user, report)
        except HTTPException as e:
            # None of the report's agents is usable by this identity. That is
            # a per-source outcome for the viewer gate, not a failed run.
            if e.status_code != 409 or not attached:
                raise
            return organization, []

    async def _viewer_run_clients(self, db: AsyncSession, report, current_user: User, identity: str,
                                  credential_user: User) -> dict:
        organization, run_agents = await self.viewer_run_agents(db, report, credential_user)
        org_settings = await organization.get_settings(db) if organization else None

        # Build clients once for the whole run under the resolved identity.
        # A source that fails (e.g. the viewer has no stored credentials for
        # a user_required connection) is reported; steps on other sources
        # still run.
        from app.services.data_source_service import DataSourceService
        ds_service = DataSourceService()
        db_clients: dict = {}
        data_source_errors: list[dict] = []

        def _source_error(name: str, ds_id: str, e: Exception) -> dict:
            from app.services.access_errors import source_error_code

            detail = str(getattr(e, 'detail', None) or str(e))
            # Machine-readable cause so the viewer gate can offer the right
            # action: connect their credential vs. request access vs. retry.
            return {"data_source": name, "data_source_id": ds_id, "code": source_error_code(e), "error": detail}

        # Each connection builds on its own: a viewer missing one connection's
        # credential still gets the data source's other connections. Those
        # per-connection failures are reported below, naming the connection.
        connection_errors: list = []
        attached = list(getattr(report, "data_sources", None) or [])
        # A pinned agent this identity can't use (no access, deleted or
        # disabled) is left out of the run. Name it, so the gate can offer
        # "ask an admin" instead of showing a silently broken dashboard.
        running = {str(ds.id) for ds in run_agents}
        for data_source in attached:
            if str(data_source.id) not in running:
                from app.services.access_errors import NO_ACCESS_CODE
                data_source_errors.append({
                    "data_source": data_source.name, "data_source_id": str(data_source.id),
                    "code": NO_ACCESS_CODE, "error": "You do not have access to this data source",
                })
        for data_source in run_agents:
            try:
                # Rows filter for the viewer whose result this is, also when
                # the owner's credentials run it.
                ds_clients = await ds_service.construct_clients(
                    db, data_source, current_user=credential_user,
                    connection_errors=connection_errors, row_filter_user=current_user,
                )
                db_clients.update(ds_clients)
            except Exception as e:
                logger.warning(f"Viewer rerun: failed to construct clients for data source {data_source.id}: {e}; continuing")
                # Its steps still get a client that fails with the cause, not
                # a bare missing key (construct_clients attaches the stand-ins).
                db_clients.update(getattr(e, "unavailable_clients", None) or {})
                data_source_errors.append(_source_error(data_source.name, str(data_source.id), e))
        for ce in connection_errors:
            logger.warning(
                f"Viewer rerun: connection {ce['connection_id']} of data source "
                f"{ce['data_source_id']} unavailable: {ce['error']}; continuing"
            )
            data_source_errors.append({
                **_source_error(ce["data_source_name"], ce["data_source_id"], ce["error"]),
                "connection_name": ce["connection_name"],
            })

        return {"identity": identity, "credential_user": credential_user, "organization": organization,
                "org_settings": org_settings, "db_clients": db_clients, "data_source_errors": data_source_errors}

    async def run_owner_step(self, db: AsyncSession, report_id: str, step_id: str, current_user: User,
                             organization: Organization) -> str:
        """One step of the conversation's dashboard, refreshed by its owner
        (a run job's unit of work): the shared rows, as rerun_report_steps
        writes them for that step. Returns 'success' or raises."""
        from app.services.data_source_service import DataSourceService
        from app.ai.tools.implementations.agent_focus_common import resolve_run_agents

        report = await self._load_report_for_rerun(db, report_id)
        if str(current_user.id) != str(report.user_id):
            raise HTTPException(status_code=403, detail="Only the conversation's owner refreshes its shared rows")
        ds_service = DataSourceService()
        db_clients: dict = {}
        for data_source in await resolve_run_agents(db, organization, current_user, report):
            try:
                db_clients.update(await ds_service.construct_clients(db, data_source, current_user=current_user))
            except Exception as e:
                logger.warning(f"Run job: failed to construct clients for data source {data_source.id}: {e}")
        org_settings = await organization.get_settings(db) if organization else None
        await self.widget_service.step_service.rerun_step(
            db, step_id, current_user=current_user, report=report, db_clients=db_clients,
            organization=organization, organization_settings=org_settings,
        )
        return "success"

    async def run_viewer_step(self, db: AsyncSession, report_id: str, step_id: str, current_user: User) -> dict:
        """One step for a non-owner (a run job's unit of work): the reader's
        own row, as _viewer_rerun_report_steps writes it for that step."""
        report = await self._load_report_for_rerun(db, report_id)
        await self._check_visibility(db, report, 'artifact_visibility', current_user)
        if str(current_user.id) == str(report.user_id):
            raise HTTPException(status_code=400, detail="Report owners refresh via the report rerun endpoint")
        setup = await self.viewer_run_setup(db, report, current_user)
        row = await self.widget_service.step_service.run_step_to_user_result(
            db, step_id, run_user=current_user, credential_user=setup["credential_user"],
            executed_as=setup["identity"], report=report, db_clients=setup["db_clients"],
            organization=setup["organization"], organization_settings=setup["org_settings"],
        )
        return {"status": row.status, "reason": row.status_reason, "executed_as": setup["identity"],
                "credential_user_id": str(setup["credential_user"].id),
                "data_source_errors": setup["data_source_errors"]}

    async def _viewer_rerun_report_steps(
        self,
        db: AsyncSession,
        report_id: str,
        current_user: User,
        artifact_id: str | None = None,
        only_identity_scoped: bool = False,
        admitted_editor: bool = False,
        query_ids: list[str] | None = None,
    ) -> dict:
        """Re-execute a shared artifact's steps for a viewer.

        `query_ids` (collab01's draft run): exactly the queries the version on
        screen needs. Without it, the artifact's charts plus what they need
        without showing (filter option queries, loaded steps).

        `admitted_editor` (collab01): a dashboard editor previewing a version
        made in someone else's conversation. The caller opened the dashboard's
        draft door instead of this conversation's sharing, and the run is
        always the caller's own credentials.

        `only_identity_scoped` limits the run to steps whose rows depend on
        who runs them (step_identity_scope) — the per-recipient email render
        (report_bursting) needs exactly those; every other step serves the
        shared snapshot to this viewer anyway, so re-running it per recipient
        would only multiply warehouse load.

        Unlike rerun_report_steps (owner refresh), results land in the
        viewer's own step_user_results rows — the shared Step.data snapshot
        and report.last_run_at are never touched, so one viewer's run cannot
        change what the owner or other viewers see.

        report.shared_run_identity decides whose data-source credentials
        execute the saved step code: 'viewer' = the caller's own, 'creator' =
        on behalf of the report owner (opt-in via the share dialog). The
        executed code is always the step's stored code — viewers cannot
        inject anything — and access is gated by the artifact's share
        visibility, so this never widens who can see the report.
        """
        logger.info(f"Executing viewer rerun for report_id: {report_id} user: {current_user.id}")
        report = await self._load_report_for_rerun(db, report_id)

        # Must be allowed to view the shared artifact (owner/shared/internal/public)
        if not admitted_editor:
            await self._check_visibility(db, report, 'artifact_visibility', current_user)

        if str(current_user.id) == str(report.user_id):
            # The owner's refresh updates the shared snapshot via
            # POST /reports/{id}/rerun; keeping the two paths separate avoids
            # an owner accidentally producing a private copy of their own data.
            raise HTTPException(status_code=400, detail="Report owners refresh via the report rerun endpoint")

        setup = await self.viewer_run_setup(db, report, current_user, admitted_editor=admitted_editor)
        identity, credential_user = setup["identity"], setup["credential_user"]
        organization, org_settings = setup["organization"], setup["org_settings"]
        db_clients, data_source_errors = setup["db_clients"], setup["data_source_errors"]

        steps_total = 0
        steps_succeeded = 0
        steps_failed = 0

        if query_ids is None:
            query_ids = await self._artifact_query_ids(db, report_id, artifact_id, with_dependencies=True)
        targets, unrunnable = await self._rerun_target_steps(db, query_ids)
        if only_identity_scoped:
            from app.services.report_bursting import identity_scoped_step_ids
            scoped = await identity_scoped_step_ids(db, [sid for sid, _ in targets])
            targets = [(sid, code) for sid, code in targets if sid in scoped]
            # A query with no step renders nothing for anyone — not this
            # viewer's failure.
            unrunnable = 0
        for step_id, code in targets:
            steps_total += 1
            if not code or not str(code).strip():
                logger.warning(f"Step code is empty for step {step_id}; counting as failed")
                steps_failed += 1
                continue
            try:
                row = await self.widget_service.step_service.run_step_to_user_result(
                    db, step_id,
                    run_user=current_user, credential_user=credential_user,
                    executed_as=identity,
                    report=report, db_clients=db_clients,
                    organization=organization, organization_settings=org_settings,
                )
                if row.status == 'success':
                    steps_succeeded += 1
                else:
                    steps_failed += 1
            except Exception as e:
                # run_step_to_user_result persists execution errors on the
                # row; anything raised here is infrastructural.
                steps_failed += 1
                logger.warning(f"Viewer rerun failed for step {step_id}: {e}; continuing")
        if unrunnable > 0:
            steps_total += unrunnable
            steps_failed += unrunnable

        try:
            await audit_service.log(
                db=db,
                organization_id=str(report.organization_id),
                action="report.viewer_rerun",
                user_id=str(current_user.id),
                resource_type="report",
                resource_id=str(report_id),
                details={
                    "executed_as": identity,
                    "artifact_id": artifact_id,
                    "steps_total": steps_total,
                    "steps_succeeded": steps_succeeded,
                    "steps_failed": steps_failed,
                },
            )
        except Exception:
            pass

        logger.info(
            f"Completed viewer rerun for report_id: {report_id} "
            f"({steps_succeeded}/{steps_total} steps succeeded, {steps_failed} failed)"
        )
        if steps_total == 0:
            message = "No report steps to run"
        elif steps_failed == 0:
            message = f"Ran {steps_succeeded} report step{'s' if steps_succeeded != 1 else ''}"
        else:
            message = f"Ran {steps_succeeded}/{steps_total} report steps ({steps_failed} failed)"
        return {
            "message": message,
            "steps_total": steps_total,
            "steps_succeeded": steps_succeeded,
            "steps_failed": steps_failed,
            "executed_as": identity,
            "last_run_at": datetime.utcnow(),
            "data_source_errors": data_source_errors,
        }

    async def _delete_scheduled_prompts_for_reports(self, db: AsyncSession, report_ids: list[str]) -> None:
        """Soft-delete any active scheduled prompts attached to the given reports and
        remove their APScheduler jobs. Used when reports are archived so that nested
        scheduled tasks no longer fire."""
        if not report_ids:
            return

        result = await db.execute(
            select(ScheduledPrompt)
            .filter(ScheduledPrompt.report_id.in_(report_ids))
            .filter(ScheduledPrompt.deleted_at == None)
        )
        scheduled_prompts = result.scalars().all()
        if not scheduled_prompts:
            return

        now = datetime.utcnow()
        for sp in scheduled_prompts:
            sp.deleted_at = now
            try:
                scheduler.remove_job(job_id=f"scheduled_prompt_{sp.id}")
            except JobLookupError:
                pass
            except Exception:
                logger.warning(f"Failed to remove scheduler job for scheduled prompt {sp.id}", exc_info=True)

        logger.info(f"Deleted {len(scheduled_prompts)} scheduled prompt(s) for archived report(s): {report_ids}")

    async def _cancel_checkins_for_reports(self, db: AsyncSession, report_ids) -> None:
        """Archived reports: cancel their pending agent check-ins
        (cancelled:report_deleted) and remove the checkin:* jobs."""
        try:
            from app.services.checkin_service import checkin_service
            await checkin_service.cancel_for_reports(db, list(report_ids or []))
        except Exception:
            logger.warning(f"Failed to cancel check-ins for archived report(s): {report_ids}", exc_info=True)

    async def archive_report(self, db: AsyncSession, report_id: str, current_user: User, organization: Organization) -> Report:
        result = await db.execute(select(Report).filter(Report.id == report_id).filter(Report.report_type == 'regular'))
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # Its published dashboards stay live, the others go with it (phase 7).
        from app.services.dashboard_lifecycle import settle_dashboards
        report.status = 'archived'
        await settle_dashboards(db, [str(report.id)])
        await self._delete_scheduled_prompts_for_reports(db, [str(report.id)])
        await db.commit()
        await self._cancel_checkins_for_reports(db, [str(report.id)])
        await db.refresh(report)

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="report.archived",
                user_id=str(current_user.id),
                resource_type="report",
                resource_id=str(report.id),
                details={"title": report.title},
            )
        except Exception:
            pass

        return report

    async def publish_report(self, db: AsyncSession, report_id: str, current_user: User, organization: Organization) -> Report:
        result = await db.execute(select(Report).filter(Report.id == report_id).filter(Report.report_type == 'regular'))
        report = result.scalar_one_or_none()

        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        from app.services import conversation_dashboard
        dashboard = await conversation_dashboard.require(db, report)
        if dashboard is not None:
            # Phase 9: the toggle shares the dashboard publicly, or makes it private.
            await conversation_dashboard.assert_may(db, dashboard, current_user, *conversation_dashboard.share_needs(
                dashboard, "none" if conversation_dashboard.is_published(dashboard) else "public"))
            await conversation_dashboard.set_published(db, dashboard, not conversation_dashboard.is_published(dashboard),
                                                       current_user=current_user, organization=organization)
            await db.refresh(report)
            return await conversation_dashboard.as_report_schema(db, report)

        from app.services.bow_source_access import assert_shareable
        await assert_shareable(db, report.id, report.status != 'published')
        if report.status != 'published' and report.artifact_visibility != 'public':
            from app.services.public_sharing_policy import assert_public_sharing_allowed
            await assert_public_sharing_allowed(db, report.organization_id)
        if report.status != 'published':
            from app.services.org_sharing_policy import assert_may_widen
            await assert_may_widen(db, current_user, report.organization_id,
                                   previous=report.artifact_visibility, visibility='public')
        if report.status == 'published':
            report.status = 'draft'
            report.artifact_visibility = 'none'
        else:
            report.status = 'published'
            report.artifact_visibility = 'public'

        await db.commit()
        await db.refresh(report)
        # Telemetry: report publish status changed
        try:
            await telemetry.capture(
                "report_published" if report.status == "published" else "report_unpublished",
                {
                    "report_id": str(report.id),
                    "status": report.status,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="report.published" if report.status == "published" else "report.unpublished",
                user_id=str(current_user.id),
                resource_type="report",
                resource_id=str(report.id),
                details={"title": report.title, "status": report.status},
            )
        except Exception:
            pass

        return report

    async def set_report_star(
        self,
        db: AsyncSession,
        report_id: str,
        current_user: User,
        organization: Organization,
        starred: bool,
    ) -> dict:
        """Star or unstar a report for the current user.

        Starring is per-user, so each user maintains their own set of starred
        reports independently. A report can be starred by any user who can view
        it (including reports shared with them read-only). Returns the resulting
        starred state.
        """
        from app.models.report_star import ReportStar

        result = await db.execute(
            select(Report).filter(
                Report.id == report_id,
                Report.organization_id == organization.id,
                Report.report_type == 'regular',
            )
        )
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # Look up any existing star row, including soft-deleted ones, so we
        # reuse it rather than violating the (report_id, user_id) uniqueness.
        existing_result = await db.execute(
            select(ReportStar).filter(
                ReportStar.report_id == report_id,
                ReportStar.user_id == current_user.id,
            )
        )
        existing = existing_result.scalar_one_or_none()

        if starred:
            if existing is None:
                try:
                    async with db.begin_nested():
                        db.add(ReportStar(report_id=report_id, user_id=current_user.id))
                except IntegrityError:
                    # A double click: the other request starred it first.
                    pass
            elif existing.deleted_at is not None:
                existing.deleted_at = None
        else:
            if existing is not None and existing.deleted_at is None:
                existing.deleted_at = datetime.utcnow()

        await db.commit()

        return {"id": str(report_id), "is_starred": starred}

    async def mark_report_viewed(
        self,
        db: AsyncSession,
        report_id: str,
        current_user: User,
        organization: Organization,
    ) -> dict:
        """Bump the current user's last-viewed watermark for a report.

        Called (debounced) when the report page is opened and when new
        messages land while it is open, so the unread badge clears in every
        other surface/tab. Per-user, like starring.
        """
        from app.models.report_view import ReportView

        # Only whether it is one: its id, not the conversation's graph (its
        # steps' rows).
        result = await db.execute(
            select(Report.id).filter(
                Report.id == report_id,
                Report.organization_id == organization.id,
                # Conversations held through an outside app list with the
                # person's reports (get_reports), so their unread dot clears too.
                or_(Report.report_type == 'regular',
                    and_(Report.report_type == 'artifact_chat', Report.origin_app_type.isnot(None),
                         Report.user_id == str(current_user.id))),
            )
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Report not found")

        now = datetime.utcnow()
        # Plain strings only past this point: rollback() expires every ORM
        # instance in the session (current_user included), and reading an
        # expired attribute afterwards raises MissingGreenlet.
        user_id = str(current_user.id)
        report_id = str(report_id)
        existing_result = await db.execute(
            select(ReportView).filter(
                ReportView.report_id == report_id,
                ReportView.user_id == user_id,
            )
        )
        existing = existing_result.scalar_one_or_none()
        if existing is not None:
            existing.last_viewed_at = now
            existing.deleted_at = None
        else:
            db.add(ReportView(report_id=report_id, user_id=user_id, last_viewed_at=now))
        try:
            await db.commit()
        except IntegrityError:
            # Two tabs can race the first insert into the (report, user)
            # unique row; the loser retries as an update.
            await db.rollback()
            retry = await db.execute(
                select(ReportView).filter(
                    ReportView.report_id == report_id,
                    ReportView.user_id == user_id,
                )
            )
            row = retry.scalar_one_or_none()
            if row is not None:
                row.last_viewed_at = now
                row.deleted_at = None
                try:
                    await db.commit()
                except OperationalError:
                    await db.rollback()
        except OperationalError:
            # Lock/busy timeout under concurrent writers (agent run, refresh
            # rerun). The watermark is debounced and re-sent on the next
            # viewed ping — dropping this write beats a 500.
            await db.rollback()

        return {"id": report_id, "viewed_at": now.isoformat()}

    async def derive_activity_sets(self, db: AsyncSession, visible_ids: list[str]) -> dict:
        """Org-level activity facts for a bounded set of report ids.

        Everything here is viewer-independent (running/queued/error/clarify and
        which users a pending confirmation is addressed to); callers compose
        the per-user view (unread watermark, whose confirmation counts as
        "waiting for you"). Shared by GET /reports/activity and the live
        activity watcher, so both derive state identically.
        """
        from app.models.completion import Completion
        from app.models.completion_block import CompletionBlock
        from app.models.tool_execution import ToolExecution
        from app.models.tool_confirmation import ToolConfirmation

        empty = {
            'running_ids': set(), 'queued_ids': set(), 'error_ids': set(),
            'clarify_ids': set(), 'confirmation_user_ids': {},
        }
        if not visible_ids:
            return empty

        # a) Live completions: running / queued.
        live_result = await db.execute(
            select(Completion.report_id, Completion.status).filter(
                Completion.report_id.in_(visible_ids),
                Completion.status.in_(['in_progress', 'queued']),
                Completion.deleted_at.is_(None),
            )
        )
        running_ids: set[str] = set()
        queued_ids: set[str] = set()
        for rid, status in live_result.all():
            (running_ids if status == 'in_progress' else queued_ids).add(str(rid))

        # b) Latest completion per report — error flag + clarify detection.
        rn = func.row_number().over(
            partition_by=Completion.report_id,
            order_by=Completion.created_at.desc(),
        ).label('rn')
        latest_sub = (
            select(Completion.id, Completion.report_id, Completion.status, Completion.role, rn)
            .filter(
                Completion.report_id.in_(visible_ids),
                Completion.deleted_at.is_(None),
                Completion.message_type != 'context_compaction',
            )
            .subquery()
        )
        latest_result = await db.execute(
            select(latest_sub.c.id, latest_sub.c.report_id, latest_sub.c.status, latest_sub.c.role)
            .where(latest_sub.c.rn == 1)
        )
        error_ids: set[str] = set()
        # Latest turn is a finished system reply — candidate for a pending
        # clarify form (an answered clarify has a newer user completion).
        clarify_candidates: dict[str, str] = {}  # completion_id -> report_id
        for cid, rid, status, role in latest_result.all():
            if role != 'system':
                continue
            if status == 'error':
                error_ids.add(str(rid))
            elif status in ('success', 'completed'):
                clarify_candidates[str(cid)] = str(rid)

        # c) Clarify: the run pauses by *finishing* the turn with a clarify
        # tool block, so "awaiting user" = latest completion contains one.
        clarify_ids: set[str] = set()
        if clarify_candidates:
            clarify_result = await db.execute(
                select(CompletionBlock.completion_id)
                .join(ToolExecution, ToolExecution.id == CompletionBlock.tool_execution_id)
                .filter(
                    CompletionBlock.completion_id.in_(list(clarify_candidates.keys())),
                    ToolExecution.tool_name == 'clarify',
                )
            )
            for (cid,) in clarify_result.all():
                clarify_ids.add(clarify_candidates[str(cid)])

        # d) Pending tool confirmations ('ask' policy), with their target user.
        now = datetime.utcnow()
        conf_result = await db.execute(
            select(ToolConfirmation.report_id, ToolConfirmation.user_id).filter(
                ToolConfirmation.report_id.in_(visible_ids),
                ToolConfirmation.status == ToolConfirmation.STATUS_PENDING,
                or_(ToolConfirmation.expires_at.is_(None), ToolConfirmation.expires_at > now),
                ToolConfirmation.deleted_at.is_(None),
            )
        )
        confirmation_user_ids: dict[str, set[str]] = {}
        for rid, uid in conf_result.all():
            if rid and uid:
                confirmation_user_ids.setdefault(str(rid), set()).add(str(uid))

        return {
            'running_ids': running_ids, 'queued_ids': queued_ids,
            'error_ids': error_ids, 'clarify_ids': clarify_ids,
            'confirmation_user_ids': confirmation_user_ids,
        }

    async def _visible_to_user_clause(self, db: AsyncSession, current_user: User, organization: Organization):
        """SQL clause for reports someone OTHER than the owner may see: shared
        with them (directly or via a group), public/internal, or in a project
        they can view. Callers OR in ownership themselves."""
        from app.models.report_share import ReportShare
        from app.services.project_service import project_service
        from app.services import dashboard_legacy
        user_group_ids = self._user_group_ids_subquery(
            current_user.id, organization.id
        )

        def shared_with_user(share_type):
            return Report.id.in_(
                select(ReportShare.report_id).where(
                    ReportShare.share_type == share_type,
                    or_(
                        ReportShare.user_id == current_user.id,
                        ReportShare.group_id.in_(user_group_ids),
                    ),
                    ReportShare.deleted_at.is_(None),
                )
            )
        visible_project_ids = await project_service.get_visible_project_ids(
            db, current_user, organization
        )
        # The dashboard's sharing once one took over the conversation's link
        # (phase 9), and for every dashboard on its own; the conversation's old
        # artifact setting only where none did.
        taken_over = dashboard_legacy.link_taken_over()
        visibility_terms = [
            and_(~taken_over, Report.artifact_visibility.in_(['public', 'internal'])),
            and_(~taken_over, shared_with_user('artifact')),
            dashboard_legacy.dashboard_visible_to(current_user.id, user_group_ids),
            Report.conversation_visibility.in_(['public', 'internal']),
            shared_with_user('conversation'),
        ]
        if visible_project_ids:
            visibility_terms.append(Report.project_id.in_(visible_project_ids))
        return or_(*visibility_terms)

    async def get_reports_activity(
        self,
        db: AsyncSession,
        ids: list[str],
        current_user: User,
        organization: Organization,
    ) -> dict:
        """Live status for a set of reports the client is rendering as a list.

        Returns one row per visible report: activity state (awaiting_user /
        running / queued / idle) plus viewer-relative unread and error flags.
        Everything is derived with a handful of batched queries — the reports
        list deliberately never walks Report.completions (see get_reports),
        and neither does this.
        """
        from app.models.report_view import ReportView
        from app.schemas.report_schema import ReportActivitySchema

        ids = list(dict.fromkeys(ids))[:100]
        if not ids:
            return {"activity": []}

        # Authorization boundary: ids are client-supplied, so only reports in
        # the caller's org that they own or may see survive — otherwise any
        # member could poll a private report's live status by id.
        from app.core.permission_resolver import resolve_permissions, FULL_ADMIN
        conditions = [
            Report.id.in_(ids),
            Report.organization_id == organization.id,
            Report.deleted_at.is_(None),
        ]
        resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
        if FULL_ADMIN not in resolved.org_permissions:
            conditions.append(or_(
                Report.user_id == current_user.id,
                await self._visible_to_user_clause(db, current_user, organization),
            ))
        reports_result = await db.execute(
            select(Report.id, Report.last_activity_at, Report.created_at).filter(*conditions)
        )
        report_rows = reports_result.all()
        if not report_rows:
            return {"activity": []}
        visible_ids = [str(r.id) for r in report_rows]

        sets = await self.derive_activity_sets(db, visible_ids)
        running_ids = sets['running_ids']
        queued_ids = sets['queued_ids']
        error_ids = sets['error_ids']
        # Awaiting = clarify (anyone may answer) + confirmations addressed to
        # THIS user (someone else's pending approval reads as running here,
        # which the in_progress completion already provides).
        awaiting_ids = set(sets['clarify_ids'])
        awaiting_ids.update(
            rid for rid, uids in sets['confirmation_user_ids'].items()
            if str(current_user.id) in uids
        )

        # e) Unread: activity newer than this user's watermark (no row = never
        # opened = unread).
        views_result = await db.execute(
            select(ReportView.report_id, ReportView.last_viewed_at).filter(
                ReportView.report_id.in_(visible_ids),
                ReportView.user_id == current_user.id,
                ReportView.deleted_at.is_(None),
            )
        )
        viewed_at = {str(rid): ts for rid, ts in views_result.all()}

        activity = []
        for row in report_rows:
            rid = str(row.id)
            last_activity = row.last_activity_at or row.created_at
            seen = viewed_at.get(rid)
            unread = seen is None or (last_activity is not None and last_activity > seen)
            if rid in awaiting_ids:
                state = 'awaiting_user'
            elif rid in running_ids:
                state = 'running'
            elif rid in queued_ids:
                state = 'queued'
            else:
                state = 'idle'
            activity.append(ReportActivitySchema(
                id=rid,
                state=state,
                unread=bool(unread),
                error=rid in error_ids,
                last_activity_at=row.last_activity_at,
            ))
        return {"activity": activity}

    async def get_public_report(self, db: AsyncSession, report_id: str, user=None) -> ReportSchema:
        # Load only what ReportSchema serializes. Report's mapper-level
        # lazy="selectin" relationships would otherwise hydrate the entire
        # report graph — every step version's data JSON, every artifact
        # version, the chat history — just to render report metadata.
        result = await db.execute(
            select(Report)
            .options(
                lazyload("*"),
                selectinload(Report.additional_folders),
                # UserSchema serializes external_user_mappings — load it, the
                # top-level wildcard turned User's own eager defaults off too.
                selectinload(Report.user).selectinload(User.external_user_mappings),
                selectinload(Report.external_platform),
                selectinload(Report.widgets).options(lazyload("*")),
                selectinload(Report.dashboard_layout_versions).options(lazyload("*")),
                selectinload(Report.data_sources).options(
                    lazyload("*"),
                    selectinload(DataSource.connections).options(lazyload("*")),
                ),
                # ReportSchema serializes `project`. It is lazy="joined" on the
                # mapper, but the wildcard above turned that off — without an
                # explicit load, serializing a report that sits inside a project
                # lazy-loads on the async session and raises MissingGreenlet.
                selectinload(Report.project).options(lazyload("*")),
            )
            .filter(Report.id == report_id)
        )
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # Check artifact visibility (replaces old status == 'published' check)
        await self._check_visibility(db, report, 'artifact_visibility', user)
        from app.services.viewer_data_policy import report_has_company_policy
        if await report_has_company_policy(db, report.id, report.organization_id):
            raise HTTPException(status_code=404, detail="Stored report unavailable")
        
        schema = ReportSchema.from_orm(report)
        # Enrich fork lineage
        await self._enrich_fork_lineage(db, report, schema)
        # Attach minimal general settings from organization settings
        try:
            from app.models.organization_settings import OrganizationSettings
            settings_result = await db.execute(select(OrganizationSettings).filter(OrganizationSettings.organization_id == report.organization_id))
            settings = settings_result.scalar_one_or_none()
            if settings and isinstance(settings.config, dict):
                general = settings.config.get("general", {}) or {}
                schema.general = ReportSchema.PublicGeneralSettings(
                    ai_analyst_name=general.get("ai_analyst_name", "AI Analyst"),
                    bow_credit=general.get("bow_credit", True),
                    icon_url=general.get("icon_url")
                )
        except Exception:
            pass

        return schema

    async def get_public_queries(self, db: AsyncSession, report_id: str, artifact_id: str | None = None, user=None):
        """Get queries for a shared report.

        If artifact_id is provided, only returns queries for visualizations used by that artifact.
        """
        # Verify report exists and check artifact visibility.
        # lazyload("*") everywhere below — these endpoints only serve small
        # payloads; without it the mapper-level lazy="selectin" cascade
        # hydrates every step version's data JSON on each request.
        result = await db.execute(
            select(Report).options(lazyload("*")).where(Report.id == report_id)
        )
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Not found")
        await self._check_visibility(db, report, 'artifact_visibility', user)
        from app.services.viewer_data_policy import report_has_company_policy
        if await report_has_company_policy(db, report.id, report.organization_id):
            raise HTTPException(status_code=404, detail="Stored report unavailable")

        # If artifact_id provided, filter to only queries used by that artifact
        query_ids_filter = None
        if artifact_id:
            from app.models.artifact import ArtifactVersion
            artifact_result = await db.execute(
                select(ArtifactVersion).options(lazyload("*")).where(
                    ArtifactVersion.id == artifact_id,
                    ArtifactVersion.report_id == report_id,
                    ArtifactVersion.deleted_at.is_(None)
                )
            )
            artifact = artifact_result.scalar_one_or_none()
            if artifact and artifact.content:
                visualization_ids = artifact.content.get("visualization_ids", [])
                if visualization_ids:
                    # Get query_ids from visualizations
                    viz_result = await db.execute(
                        select(Visualization.query_id).where(Visualization.id.in_(visualization_ids))
                    )
                    query_ids_filter = [row[0] for row in viz_result.all() if row[0]]

        # Fetch queries that have a successful step, eagerly load visualizations.
        # lazyload("*") stops Query.steps (every version, full data) / widget /
        # report from cascading; PublicQuerySchema needs none of them.
        query_stmt = (
            select(Query)
            .join(Step, Step.id == Query.default_step_id)
            .options(
                lazyload("*"),
                selectinload(Query.visualizations).options(lazyload("*")),
            )
            .where(
                Query.report_id == report_id,
                Query.deleted_at.is_(None),
                Step.status == 'success',
            )
        )

        # Apply artifact filter if present
        if query_ids_filter is not None:
            query_stmt = query_stmt.where(Query.id.in_(query_ids_filter))

        queries_result = await db.execute(query_stmt)
        queries = queries_result.scalars().all()

        from app.schemas.query_schema import PublicQuerySchema
        return [PublicQuerySchema.model_validate(q) for q in queries]

    async def get_public_step(self, db: AsyncSession, report_id: str, query_id: str, user=None):
        """Get the default step for a query in a shared report."""
        # Verify report exists and check artifact visibility.
        # lazyload("*") on every select here: PublicStepSchema serves the
        # step's own columns; without it the selectin cascade re-hydrates
        # the whole report graph (all step versions' data) per request.
        result = await db.execute(
            select(Report).options(lazyload("*")).where(Report.id == report_id)
        )
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Not found")
        await self._check_visibility(db, report, 'artifact_visibility', user)
        from app.services.viewer_data_policy import report_has_company_policy
        if await report_has_company_policy(db, report.id, report.organization_id):
            raise HTTPException(status_code=404, detail="Stored report unavailable")

        # Fetch query and verify it belongs to this report
        query_result = await db.execute(
            select(Query).options(lazyload("*"))
            .where(Query.id == query_id, Query.report_id == report_id, Query.deleted_at.is_(None))
        )
        query = query_result.scalar_one_or_none()
        if not query:
            raise HTTPException(status_code=404, detail="Not found")

        await self._set_public_code_visibility(db, report, user)
        public_step = await self._build_public_step(db, report, query, user)
        if public_step is None:
            raise HTTPException(status_code=404, detail="Not found")
        return public_step

    async def get_public_queries_with_steps(
        self, db: AsyncSession, report_id: str, artifact_id: str | None = None, user=None,
    ):
        """get_public_queries + each query's public default step in one response.

        The shared page used to fetch the query list and then one step per
        query — a second network round trip on every load. Each step here is
        built by the same _build_public_step the per-step route uses, so what
        a reader may see (own run > shared snapshot > withheld, code and
        applied_params redaction) is decided by exactly the same code.
        """
        queries = await self.get_public_queries(db, report_id, artifact_id=artifact_id, user=user)
        if not queries:
            return []
        # get_public_queries already verified the report and its visibility.
        report = (await db.execute(
            select(Report).options(lazyload("*")).where(Report.id == report_id)
        )).scalar_one()
        query_rows = (await db.execute(
            select(Query).options(lazyload("*"))
            .where(Query.id.in_([q.id for q in queries]), Query.report_id == report_id)
        )).scalars().all()
        by_id = {str(q.id): q for q in query_rows}

        await self._set_public_code_visibility(db, report, user)
        from app.schemas.query_schema import PublicQueryWithStepSchema
        out = []
        for q in queries:
            row = by_id.get(str(q.id))
            step = await self._build_public_step(db, report, row, user) if row is not None else None
            out.append(PublicQueryWithStepSchema(**q.model_dump(), default_step=step))
        return out

    async def _set_public_code_visibility(self, db: AsyncSession, report, user) -> None:
        # Code visibility on the published-report path.
        #
        # These routes are undecorated and take an OPTIONAL user, so they never
        # go through requires_permission and would otherwise inherit the deny
        # default — silently stopping published reports from showing code.
        #
        # But defaulting it to permissive outright is a bypass: a signed-in
        # member whose role withholds `view_code` could just open the shared
        # link and read the SQL there. So the decision splits on identity —
        # anonymous readers hold no role and keep the pre-existing behavior;
        # a signed-in reader is held to the role they actually have.
        from app.core.code_visibility import can_view_code, set_code_visibility
        from app.core.permission_resolver import resolve_permissions

        if user is not None and getattr(report, "organization_id", None):
            resolved = await resolve_permissions(
                db, str(user.id), str(report.organization_id)
            )
            set_code_visibility(can_view_code(resolved))
        else:
            set_code_visibility(True)

    async def _build_public_step(self, db: AsyncSession, report, query, user):
        """The PublicStepSchema a given reader may see for `query`, or None.

        Callers must already have checked the report's artifact visibility and
        set code visibility (_set_public_code_visibility).
        """
        # Get the default step (or latest successful step if no default)
        step = None
        if query.default_step_id:
            step_result = await db.execute(
                select(Step).options(lazyload("*"))
                .where(Step.id == query.default_step_id, Step.status == 'success')
            )
            step = step_result.scalar_one_or_none()

        if not step:
            # Fallback to latest successful step
            step_result = await db.execute(
                select(Step).options(lazyload("*"))
                .where(Step.query_id == query.id, Step.status == 'success')
                .order_by(Step.created_at.desc())
                .limit(1)
            )
            step = step_result.scalar_one_or_none()

        if not step:
            return None

        from app.schemas.step_schema import PublicStepSchema

        # Convert view to dict if it's not already
        view_dict = step.view if isinstance(step.view, dict) else (step.view.dict() if step.view else {})

        # What this reader may see (own run > shared snapshot > withheld) is
        # decided in one place — resolve_step_data. Withheld readers also get
        # no code: the SQL leaks schema/table/filter details even without rows.
        from app.services.viewer_data_policy import resolve_step_data
        resolution = await resolve_step_data(db, step, report, user)

        # applied_params holds the values the snapshot was materialized with,
        # identity values included — same trust boundary as `code` and `data`
        # above, and this route serves anonymous readers.
        from app.services.viewer_data_policy import redact_applied_params
        applied_params = redact_applied_params(
            getattr(step, "applied_params", None),
            getattr(query, "parameters", None),
            withheld=resolution.withheld,
        )

        return PublicStepSchema(
            id=step.id,
            title=step.title,
            type=step.type,
            code="" if resolution.withheld else step.code,
            data_model=step.data_model or {},
            data=resolution.data,
            view=view_dict,
            viewer_result=resolution.viewer_result,
            snapshot_withheld=resolution.withheld,
            applied_params=applied_params,
        )

    async def get_public_artifacts(self, db: AsyncSession, report_id: str, user=None):
        """List artifacts for a shared report."""
        # Verify report exists and check artifact visibility.
        # lazyload("*"): this endpoint returns artifact metadata only; the
        # visibility check needs one report row, and Artifact.report would
        # otherwise selectin-cascade the whole graph back in.
        result = await db.execute(
            select(Report).options(lazyload("*")).where(Report.id == report_id)
        )
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Not found")
        await self._check_visibility(db, report, 'artifact_visibility', user)
        from app.services.viewer_data_policy import report_has_company_policy
        if await report_has_company_policy(db, report.id, report.organization_id):
            raise HTTPException(status_code=404, detail="Stored report unavailable")

        # Fetch artifacts for this report
        from app.models.artifact import ArtifactVersion
        artifacts_result = await db.execute(
            select(ArtifactVersion).options(lazyload("*"))
            .where(ArtifactVersion.report_id == report_id, ArtifactVersion.deleted_at.is_(None))
            .order_by(ArtifactVersion.created_at.desc())
        )
        artifacts = artifacts_result.scalars().all()

        from app.schemas.artifact_schema import ArtifactListSchema
        return [ArtifactListSchema.model_validate(a) for a in artifacts]

    async def get_public_artifact(self, db: AsyncSession, report_id: str, artifact_id: str, user=None):
        """Get a specific artifact for a shared report."""
        # Verify report exists and check artifact visibility (row only — see
        # get_public_artifacts).
        result = await db.execute(
            select(Report).options(lazyload("*")).where(Report.id == report_id)
        )
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Not found")
        await self._check_visibility(db, report, 'artifact_visibility', user)
        from app.services.viewer_data_policy import report_has_company_policy
        if await report_has_company_policy(db, report.id, report.organization_id):
            raise HTTPException(status_code=404, detail="Stored report unavailable")

        # Fetch the artifact and verify it belongs to this report
        from app.models.artifact import ArtifactVersion
        artifact_result = await db.execute(
            select(ArtifactVersion).options(lazyload("*"))
            .where(
                ArtifactVersion.id == artifact_id,
                ArtifactVersion.report_id == report_id,
                ArtifactVersion.deleted_at.is_(None)
            )
        )
        artifact = artifact_result.scalar_one_or_none()
        if not artifact:
            raise HTTPException(status_code=404, detail="Not found")

        from app.schemas.artifact_schema import ArtifactSchema
        return ArtifactSchema.model_validate(artifact)

    async def _search_encrypted_completions(
        self, db: AsyncSession, organization_id, search: str
    ) -> list[str]:
        """Report ids whose *encrypted* completions contain ``search``.

        The SQL search in get_reports casts Completion.prompt/completion to text
        and ILIKEs them; a row stored as a ciphertext envelope (enterprise
        data_encryption) never matches that way. Only enveloped rows are
        hydrated here — the column type decrypts them — and tested with the
        same case-insensitive substring rule, over the serialized JSON like the
        SQL cast. Plaintext rows stay on the SQL path, so this costs nothing on
        an instance that has never encrypted.
        """
        from app.models.completion import Completion
        from app.ee.encryption import envelope_marker_expr

        rows = (await db.execute(
            select(Completion.report_id, Completion.prompt, Completion.completion)
            .join(Report, Report.id == Completion.report_id)
            .where(
                Report.organization_id == organization_id,
                or_(
                    envelope_marker_expr(Completion.prompt),
                    envelope_marker_expr(Completion.completion),
                ),
            )
        )).all()
        needle = search.lower()
        hits: set[str] = set()
        for report_id, prompt, completion in rows:
            for value in (prompt, completion):
                if value is None:
                    continue
                try:
                    haystack = json.dumps(value, ensure_ascii=False)
                except (TypeError, ValueError):
                    haystack = str(value)
                if needle in haystack.lower():
                    hits.add(str(report_id))
                    break
        return sorted(hits)

    async def _attach_origins(self, db, reports, schemas) -> None:
        """Name the outside app each listed conversation came through."""
        from app.core import request_origin

        pairs = [(r.origin_app_type, r.origin_app_id) for r in reports if getattr(r, "origin_app_type", None)]
        if not pairs:
            return
        known = await request_origin.names(db, pairs)
        for report, schema in zip(reports, schemas):
            schema.origin_app = request_origin.describe(report.origin_app_type, report.origin_app_id, known)

    async def get_reports(
        self,
        db: AsyncSession,
        current_user: User,
        organization: Organization,
        page: int = 1,
        limit: int = 10,
        filter: str = "my",
        search: str | None = None,
        scheduled: bool | None = None,
        status: str | None = None,
        data_source_id: str | None = None,
        mode: str | None = None,
        has_artifacts: str | None = None,
        view: str | None = None,
        artifact_mode: str | None = None,
        project_id: str | None = None,
    ):
        from app.services import dashboard_legacy
        with tracer.start_as_current_span("get_reports") as span:

            span.set_attribute("user.id", str(current_user.name))
            span.set_attribute("org.id", str(organization.name))
            # Calculate offset
            offset = (page - 1) * limit

            # Build filter conditions based on filter parameter
            base_conditions = [
                Report.organization_id == organization.id,
                Report.status != 'archived',
            ]

            from app.services.bow_source_access import visible_reports_clause
            base_conditions.append(await visible_reports_clause(db, organization.id, current_user))
            # Conversations the person held in an app embedded elsewhere (a host
            # application) or through an OAuth app list with their own; other
            # app conversations stay inside their app.
            base_conditions.append(or_(
                Report.report_type == 'regular',
                and_(Report.report_type == 'artifact_chat', Report.origin_app_type.isnot(None),
                     Report.user_id == current_user.id),
            ))

            # Optional filter by mode (chat/deep/training)
            if mode and mode in ('chat', 'training'):
                base_conditions.append(Report.mode == mode)

            # Optional filter by project (folder). 'none' = personal root list
            # (reports not in any project); a project id = that project only,
            # after checking the caller can actually view it (404 otherwise —
            # ids of private projects must not leak).
            from app.services.project_service import project_service
            if project_id == 'none':
                base_conditions.append(Report.project_id.is_(None))
            elif project_id:
                target_project = await project_service.get_project_for_view(
                    db, project_id, current_user, organization
                )
                base_conditions.append(Report.project_id == str(target_project.id))

            visible_to_user = await self._visible_to_user_clause(db, current_user, organization)

            if filter == "my":
                # Show only reports owned by current user
                base_conditions.append(Report.user_id == current_user.id)
            elif filter == "shared":
                # Show reports shared with the user but NOT owned by them
                base_conditions.append(visible_to_user)
                base_conditions.append(Report.user_id != current_user.id)
            elif filter == "published":
                # Legacy: show shared/published reports visible to the user
                base_conditions.append(visible_to_user)
            else:
                # Default: show reports user can view (owned OR visible)
                base_conditions.append(
                    or_(Report.user_id == current_user.id, visible_to_user)
                )

            # Optional search on report title and completion content
            if search:
                from app.models.completion import Completion
                search_conditions = [
                    Report.title.ilike(f"%{search}%"),
                    Report.id.in_(
                        select(Completion.report_id).where(
                            or_(
                                cast(Completion.prompt, SAString).ilike(f"%{search}%"),
                                cast(Completion.completion, SAString).ilike(f"%{search}%"),
                            )
                        )
                    ),
                ]
                # Completions written under enterprise data_encryption are
                # ciphertext in SQL, so the ILIKE above cannot see them. Match
                # those in Python after the ORM has decrypted them.
                encrypted_hits = await self._search_encrypted_completions(
                    db, organization.id, search
                )
                if encrypted_hits:
                    search_conditions.append(Report.id.in_(encrypted_hits))
                base_conditions.append(or_(*search_conditions))

            # Optional filter by scheduled status (report-level cron OR active scheduled prompts)
            # A conversation with dashboards is scheduled by them (phase 9).
            scheduled_itself = or_(
                and_(dashboard_legacy.speaks_for_itself(), Report.cron_schedule.isnot(None)),
                dashboard_legacy.has_scheduled_dashboard(),
            )
            if scheduled is True:
                # ScheduledPrompt is imported at module scope; a local re-import
                # here would make the name function-local for all of get_reports
                # and UnboundLocalError the later use (the artifact-modes branch).
                base_conditions.append(
                    or_(
                        scheduled_itself,
                        Report.id.in_(
                            select(ScheduledPrompt.report_id).where(
                                ScheduledPrompt.is_active == True,
                                ScheduledPrompt.deleted_at == None,
                            )
                        ),
                    )
                )
            elif scheduled is False:
                base_conditions.append(~scheduled_itself)
                base_conditions.append(
                    ~Report.id.in_(
                        select(ScheduledPrompt.report_id).where(
                            ScheduledPrompt.is_active == True,
                            ScheduledPrompt.deleted_at == None,
                        )
                    )
                )

            # Optional filter by report status (draft/published)
            # (shared = a shared dashboard; the conversation's own status where
            # it has none -- phase 9)
            if status in ('draft', 'published'):
                shared = dashboard_legacy.counts_as_shared()
                base_conditions.append(shared if status == 'published' else ~shared)

            # Optional filter by data source
            if data_source_id:
                base_conditions.append(
                    Report.id.in_(
                        select(report_data_source_association.c.report_id).where(
                            report_data_source_association.c.data_source_id == data_source_id
                        )
                    )
                )

            # Optional filter by artifact presence
            if has_artifacts == 'yes':
                from app.models.artifact import Artifact
                base_conditions.append(
                    Report.id.in_(
                        select(Artifact.report_id).where(
                            Artifact.report_id.isnot(None),
                            Artifact.deleted_at.is_(None),
                        )
                    )
                )
            elif has_artifacts == 'no':
                from app.models.artifact import Artifact
                base_conditions.append(
                    ~Report.id.in_(
                        select(Artifact.report_id).where(
                            Artifact.report_id.isnot(None),
                            Artifact.deleted_at.is_(None),
                        )
                    )
                )

            # Optional filter by artifact mode ('page' / 'slides' / 'doc')
            if artifact_mode in ("page", "slides", "doc"):
                from app.models.artifact import Artifact
                base_conditions.append(
                    Report.id.in_(
                        select(Artifact.report_id).where(
                            Artifact.mode == artifact_mode,
                            Artifact.deleted_at.is_(None),
                        )
                    )
                )

            # Per-user starred reports: surface starred reports first.
            # Computed in SQL (not client-side) because the list is paginated.
            from app.models.report_star import ReportStar
            starred_report_ids_subq = select(ReportStar.report_id).where(
                ReportStar.user_id == current_user.id,
                ReportStar.deleted_at.is_(None),
            )
            is_starred_order = case(
                (Report.id.in_(starred_report_ids_subq), 1),
                else_=0,
            )

            # Base query for filtering
            base_query = select(Report).where(*base_conditions)

            # Count total items
            count_query = select(func.count(Report.id)).where(*base_conditions)

            total_result = await db.execute(count_query)
            total = total_result.scalar()

            # ── Minimal view (sidebar / recent-reports on every page) ──────────
            # The sidebar only renders title, star and the artifact-mode icon. It
            # does NOT use widgets/data_sources/queries/completions. Serving the
            # full ReportSchema here means hydrating the whole Report
            # lazy="selectin" object graph (widgets/queries/steps/completions/…)
            # for every row — a per-page cascade. The minimal path noloads every
            # relationship except `user`, and derives artifact_modes from one
            # batched query, so it never touches that graph.
            if view == "minimal":
                from app.models.artifact import Artifact
                from app.schemas.report_schema import PaginationMeta, ReportListResponse
                m_query = (
                    base_query.options(noload("*"), selectinload(Report.user))
                    .order_by(
                        is_starred_order.desc(),
                        func.coalesce(Report.last_activity_at, Report.created_at).desc(),
                    )
                    .offset(offset)
                    .limit(limit)
                )
                reports = (await db.execute(m_query)).scalars().all()
                report_ids = [str(r.id) for r in reports]

                starred_ids: set[str] = set()
                modes_by_report: dict[str, set[str]] = {}
                # Reports with an active scheduled prompt. Batched here because
                # the minimal path skips the per-row has_scheduled_prompts compute.
                scheduled_report_ids: set[str] = set()
                # Project minis for the folder tint/tooltip on sidebar rows.
                # One batched query over the page's distinct project ids —
                # noload("*") above keeps the relationship itself unloaded.
                projects_by_id: dict[str, ProjectMiniSchema] = {}
                project_ids = {str(r.project_id) for r in reports if getattr(r, "project_id", None)}
                if project_ids:
                    from app.models.project import Project
                    for p in (await db.execute(
                        select(Project).where(Project.id.in_(project_ids))
                    )).scalars().all():
                        projects_by_id[str(p.id)] = ProjectMiniSchema.from_orm(p)
                if report_ids:
                    starred_ids = {
                        str(row[0]) for row in (await db.execute(
                            select(ReportStar.report_id).where(
                                ReportStar.report_id.in_(report_ids),
                                ReportStar.user_id == current_user.id,
                                ReportStar.deleted_at.is_(None),
                            )
                        )).all()
                    }
                    for rid, am_mode in (await db.execute(
                        select(Artifact.report_id, Artifact.mode).where(
                            Artifact.report_id.in_(report_ids),
                            Artifact.deleted_at.is_(None),
                        )
                    )).all():
                        modes_by_report.setdefault(str(rid), set()).add(am_mode)
                    scheduled_report_ids = {
                        str(row[0]) for row in (await db.execute(
                            select(ScheduledPrompt.report_id).where(
                                ScheduledPrompt.report_id.in_(report_ids),
                                ScheduledPrompt.is_active.is_(True),
                                ScheduledPrompt.deleted_at.is_(None),
                            ).distinct()
                        )).all()
                    }

                dashboard_fields = await dashboard_legacy.list_fields(db, report_ids)
                report_schemas = []
                for report in reports:
                    rs = ReportSchema.from_orm(report)  # heavy fields stay [] / None (noload)
                    for field, value in dashboard_fields.get(str(report.id), {}).items():
                        setattr(rs, field, value)
                    rs.user = UserSchema.from_orm(report.user)
                    rs.is_starred = str(report.id) in starred_ids
                    rs.artifact_modes = list(modes_by_report.get(str(report.id), set()))
                    rs.has_scheduled_prompts = str(report.id) in scheduled_report_ids
                    if getattr(report, "project_id", None):
                        rs.project = projects_by_id.get(str(report.project_id))
                    report_schemas.append(rs)

                total_pages = (total + limit - 1) // limit
                meta = PaginationMeta(
                    total=total, page=page, limit=limit, total_pages=total_pages,
                    has_next=page < total_pages, has_prev=page > 1,
                )
                span.add_event("get_reports done (minimal)")
                await self._attach_origins(db, reports, report_schemas)
                return ReportListResponse(reports=report_schemas, meta=meta)

            # Suppress DataSource's lazy="selectin" cascade (reports →
            # widgets/queries/completions/…) that would otherwise fire per
            # loaded Report.data_sources. We don't lazyload at Report level
            # because that propagates into Report.user and breaks
            # UserSchema.external_user_mappings serialization.
            query = base_query.options(
                selectinload(Report.user),
                selectinload(Report.widgets),
                selectinload(Report.data_sources).options(
                    lazyload("*"),
                    selectinload(DataSource.connections).options(lazyload("*")),
                ),
                selectinload(Report.artifacts),
                # These relationships are NOT fields on ReportSchema, so they are
                # never serialized — but the model declares them lazy="selectin",
                # so without this they'd each fire a batched query on every list
                # load (completions especially: the full conversation history for
                # all rows). noload them; output is byte-identical, the cascade
                # is gone. (Per-relationship noload, not lazyload("*"), so it
                # doesn't propagate into Report.user and break UserSchema.)
                noload(Report.completions),
                noload(Report.visualizations),
                noload(Report.text_widgets),
                noload(Report.files),
                noload(Report.shares),
                noload(Report.stars),
                # Only counted (query_count / scheduled_prompt_count), never
                # serialized — hydrating every Query/ScheduledPrompt row just to
                # call len() is wasteful. noload here; counts come from the
                # batched GROUP BY queries below.
                noload(Report.queries),
                noload(Report.scheduled_prompts),
            ).order_by(
                is_starred_order.desc(),
                # Sort by real conversation activity (new message / finalized agent
                # turn), not creation time. Coalesce so reports that predate the
                # column — or have no activity yet — fall back to created_at.
                func.coalesce(Report.last_activity_at, Report.created_at).desc(),
            ).offset(offset).limit(limit)

            result = await db.execute(query)
            span.add_event("query executed")
            reports = result.scalars().all()
            span.add_event("query result loaded into memory ")

            # Batch-fetch instruction counts for training reports
            report_ids = [str(r.id) for r in reports]

            # Batch-fetch which of the loaded reports the user has starred
            starred_ids: set[str] = set()
            if report_ids:
                starred_result = await db.execute(
                    select(ReportStar.report_id).where(
                        ReportStar.report_id.in_(report_ids),
                        ReportStar.user_id == current_user.id,
                        ReportStar.deleted_at.is_(None),
                    )
                )
                starred_ids = {str(row[0]) for row in starred_result.all()}

            instruction_counts: dict[str, int] = {}
            if report_ids:
                from app.models.instruction import Instruction
                from app.models.agent_execution import AgentExecution
                ic_query = (
                    select(
                        AgentExecution.report_id,
                        func.count(Instruction.id),
                    )
                    .join(AgentExecution, Instruction.agent_execution_id == AgentExecution.id)
                    .where(
                        AgentExecution.report_id.in_(report_ids),
                        Instruction.deleted_at == None,
                    )
                    .group_by(AgentExecution.report_id)
                )
                ic_result = await db.execute(ic_query)
                instruction_counts = {str(row[0]): row[1] for row in ic_result.all()}

            webhook_counts: dict[str, int] = {}
            if report_ids:
                from app.models.webhook import Webhook
                wh_query = (
                    select(Webhook.report_id, func.count(Webhook.id))
                    .where(
                        Webhook.report_id.in_(report_ids),
                        Webhook.deleted_at == None,
                        Webhook.is_active == True,
                    )
                    .group_by(Webhook.report_id)
                )
                wh_result = await db.execute(wh_query)
                webhook_counts = {str(row[0]): row[1] for row in wh_result.all()}

            # Batch query_count (matches len(report.queries) — the relationship
            # has no soft-delete filter, so count every row for the report).
            query_counts: dict[str, int] = {}
            if report_ids:
                from app.models.query import Query
                qc_result = await db.execute(
                    select(Query.report_id, func.count(Query.id))
                    .where(Query.report_id.in_(report_ids))
                    .group_by(Query.report_id)
                )
                query_counts = {str(row[0]): row[1] for row in qc_result.all()}

            # Batch active scheduled-prompt count (is_active AND not deleted).
            active_sp_counts: dict[str, int] = {}
            if report_ids:
                sp_result = await db.execute(
                    select(ScheduledPrompt.report_id, func.count(ScheduledPrompt.id))
                    .where(
                        ScheduledPrompt.report_id.in_(report_ids),
                        ScheduledPrompt.is_active == True,
                        ScheduledPrompt.deleted_at.is_(None),
                    )
                    .group_by(ScheduledPrompt.report_id)
                )
                active_sp_counts = {str(row[0]): row[1] for row in sp_result.all()}

            # Batch the thumbnail pick: thumbnails live on VERSION rows (the
            # parent Artifact rows loaded on report.artifacts have none). One
            # query for the page, then per report the same selection key as
            # before — prefer the dashboard (page mode), then newest.
            thumbs_by_report: dict[str, str] = {}
            if report_ids:
                from app.models.artifact import Artifact, ArtifactVersion
                th_result = await db.execute(
                    select(
                        ArtifactVersion.report_id,
                        ArtifactVersion.thumbnail_path,
                        Artifact.mode,
                        ArtifactVersion.created_at,
                    )
                    .join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
                    .where(
                        ArtifactVersion.report_id.in_(report_ids),
                        ArtifactVersion.thumbnail_path.isnot(None),
                    )
                )
                best: dict[str, tuple] = {}
                for rid, thumb_path, art_mode, created in th_result.all():
                    key = (art_mode != 'page', -(created.timestamp() if created else 0))
                    rid = str(rid)
                    if rid not in best or key < best[rid][0]:
                        best[rid] = (key, thumb_path)
                thumbs_by_report = {rid: pick[1] for rid, pick in best.items()}
                # Someone else's conversation, read through its published
                # dashboard: the release's picture, never the draft's (phase 9).
                others = [str(r.id) for r in reports if str(r.user_id) != str(current_user.id)]
                for rid, path in (await dashboard_legacy.published_pictures(db, others, current_user)).items():
                    thumbs_by_report[rid] = path

            # Convert to schemas
            # Lifecycle-filter each report's attached data sources (same rules
            # as get_report); resolve the caller's publish visibility once for
            # the whole page instead of per report.
            from app.services.data_source_service import DataSourceService
            ds_service = DataSourceService()
            publish_visibility = await ds_service._publish_visibility(db, current_user, organization)
            # A conversation with dashboards shows their sharing and schedule
            # (phase 9), not its own old columns.
            dashboard_fields = await dashboard_legacy.list_fields(db, report_ids)
            report_schemas = []
            for report in reports:
                report_schema = ReportSchema.from_orm(report)
                report_schema.user = UserSchema.from_orm(report.user)
                for field, value in dashboard_fields.get(str(report.id), {}).items():
                    setattr(report_schema, field, value)

                live_data_sources = await ds_service.filter_live_data_sources(
                    db, report.data_sources, current_user, organization,
                    visibility=publish_visibility,
                )
                # Manually build data_sources with type computed from connection
                report_schema.data_sources = [
                    DataSourceReportSchema(
                        id=str(ds.id),
                        name=ds.name,
                        organization_id=str(ds.organization_id),
                        created_at=ds.created_at,
                        updated_at=ds.updated_at,
                        description=ds.description,
                        summary=ds.summary,
                        is_active=ds.is_active,
                        is_public=ds.is_public,
                        owner_user_id=str(ds.owner_user_id) if ds.owner_user_id else None,
                        use_llm_sync=ds.use_llm_sync,
                        publish_status=getattr(ds, "publish_status", "published") or "published",
                        reliability_status=getattr(ds, "reliability_status", "training") or "training",
                        icon=getattr(ds, "icon", None),
                        max_permission_mode=ds.max_permission_mode,
                        # Compute type from first connection
                        type=ds.connections[0].type if ds.connections else None,
                    )
                    for ds in live_data_sources
                ]

                # Summary counts (from batched GROUP BY queries above)
                report_schema.query_count = query_counts.get(str(report.id), 0)
                # Live parents only — same rule as the detail path's COUNT.
                live_artifacts = [a for a in (report.artifacts or []) if a.deleted_at is None]
                report_schema.artifact_count = len(live_artifacts)

                # Active scheduled prompts (from batch query)
                active_sp_count = active_sp_counts.get(str(report.id), 0)
                report_schema.has_scheduled_prompts = active_sp_count > 0
                report_schema.scheduled_prompt_count = active_sp_count

                # Instruction count (from batch query)
                report_schema.instruction_count = instruction_counts.get(str(report.id), 0)

                # Webhook count (from batch query)
                report_schema.webhook_count = webhook_counts.get(str(report.id), 0)

                # Starred state for the current user
                report_schema.is_starred = str(report.id) in starred_ids

                # Compute unique artifact modes for this report (parents)
                report_schema.artifact_modes = list(set(
                    a.mode for a in live_artifacts if a.mode
                ))

                # Thumbnail URL from the batched version-row pick above.
                # thumbnail_path is like "thumbnails/{version_id}.png",
                # served via /thumbnails/{filename}.
                thumb_path = thumbs_by_report.get(str(report.id))
                if thumb_path:
                    filename = thumb_path.split("/")[-1] if "/" in thumb_path else thumb_path
                    report_schema.thumbnail_url = f"/thumbnails/{filename}"

                report_schemas.append(report_schema)
            span.add_event("report schemas ready")

            # Calculate pagination metadata
            total_pages = (total + limit - 1) // limit  # Ceiling division
            has_next = page < total_pages
            has_prev = page > 1

            from app.schemas.report_schema import PaginationMeta, ReportListResponse

            meta = PaginationMeta(
                total=total,
                page=page,
                limit=limit,
                total_pages=total_pages,
                has_next=has_next,
                has_prev=has_prev
            )
            span.add_event("get_reports done")
            await self._attach_origins(db, reports, report_schemas)
            return ReportListResponse(reports=report_schemas, meta=meta)

    async def bulk_archive_reports(
        self,
        db: AsyncSession,
        report_ids: list[str],
        current_user: User,
        organization: Organization,
    ):
        """
        Archive multiple reports in a single operation.
        Only affects regular reports in the current organization that the user owns.
        """
        if not report_ids:
            return {"archived": 0}

        # Only allow archiving reports the user owns within the org and that are not already archived
        stmt = (
            select(Report)
            .where(
                Report.id.in_(report_ids),
                Report.organization_id == organization.id,
                Report.user_id == current_user.id,
                Report.report_type == "regular",
                Report.status != "archived",
            )
        )
        result = await db.execute(stmt)
        reports = result.scalars().all()
        from app.services.dashboard_lifecycle import settle_dashboards

        count = 0
        archived_ids = []
        for report in reports:
            report.status = "archived"
            archived_ids.append(str(report.id))
            count += 1

        if count:
            await settle_dashboards(db, archived_ids)
            await self._delete_scheduled_prompts_for_reports(db, archived_ids)
            await db.commit()
            await self._cancel_checkins_for_reports(db, archived_ids)

            # Audit log
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="report.bulk_archived",
                    user_id=str(current_user.id),
                    resource_type="report",
                    details={"count": count, "report_ids": archived_ids},
                )
            except Exception:
                pass

        return {"archived": count}

    @staticmethod
    async def _enrich_fork_lineage(db: AsyncSession, report: Report, schema: "ReportSchema"):
        """Populate fork lineage fields on a ReportSchema from the Report model."""
        forked_from_id = getattr(report, "forked_from_id", None)
        forked_from_artifact_id = getattr(report, "forked_from_artifact_id", None)
        if forked_from_artifact_id and not forked_from_id:
            # A fork from a published dashboard (phase 8): its title and owner.
            from app.models.artifact import Artifact
            from app.models.user import User

            schema.forked_from_artifact_id = str(forked_from_artifact_id)
            source = (await db.execute(
                select(Artifact.title, Artifact.owner_id).where(Artifact.id == str(forked_from_artifact_id))
            )).first()
            if source:
                schema.forked_from_title = source[0]
                owner = await db.get(User, str(source[1])) if source[1] else None
                if owner:
                    schema.forked_from_user_name = owner.name or owner.email
        if forked_from_id:
            schema.forked_from_id = forked_from_id
            from app.models.user import User
            # lazyload("*"): only the parent's title and owner name are read —
            # don't cascade the parent report's whole graph.
            result = await db.execute(
                select(Report)
                .options(lazyload("*"), selectinload(Report.user).options(lazyload("*")))
                .where(Report.id == forked_from_id)
            )
            parent = result.scalar_one_or_none()
            if parent:
                schema.forked_from_title = parent.title
                if parent.user:
                    schema.forked_from_user_name = parent.user.name or parent.user.email

    async def _set_slug_for_report(self, db: AsyncSession, report: Report):
        # title is optional on create — a missing/empty one must not 500 here.
        title_slug = (report.title or "untitled").replace(" ", "-").lower()
        title_slug = "".join(e for e in title_slug if e.isalnum() or e == "-")

        _uuid = uuid.uuid4().hex[:4]

        while (await db.execute(select(Report).filter(Report.slug == (title_slug + "-" + _uuid)))).scalar_one_or_none():
            _uuid = uuid.uuid4().hex[:6]
        else:
            title_slug = title_slug + "-" + _uuid
            report.slug = title_slug

    async def _associate_files_with_report(self, db: AsyncSession, report: Report, file_ids: list[str]):
        # Fetch the files asynchronously
        result = await db.execute(select(File).filter(File.id.in_(file_ids)))
        files = result.scalars().all()
        
        report.files.extend(files)

        await db.commit()

        # Create association table entries
        return report

    async def _associate_data_sources_with_report(self, db: AsyncSession, report: Report, data_source_ids: list[str]):
        # Fetch the data sources asynchronously with memberships preloaded
        result = await db.execute(
            select(DataSource)
            .options(selectinload(DataSource.data_source_memberships))
            .filter(DataSource.id.in_(data_source_ids))
        )
        data_sources = result.scalars().all()
        
        report.data_sources.extend(data_sources)
        await db.commit()  

        return report

    async def _report_data_source_names(self, db: AsyncSession, report_id: str) -> dict:
        """{data_source_id: name} currently attached to the report. Post
        set_data_sources this is already access-filtered (the actual persisted
        set), so it's safe to name."""
        from app.models.data_source import DataSource
        rows = (await db.execute(
            select(DataSource.id, DataSource.name)
            .join(report_data_source_association,
                  report_data_source_association.c.data_source_id == DataSource.id)
            .where(report_data_source_association.c.report_id == str(report_id))
        )).all()
        return {str(i): n for (i, n) in rows}

    async def _report_visible_data_source_names(self, db: AsyncSession, report, current_user, organization) -> dict:
        """{id: name} of the report's currently-attached sources that the acting
        user is allowed to see — so a scope-change event never leaks the name of
        a source the user has no access to."""
        from app.models.data_source import DataSource
        rows = (await db.execute(
            select(DataSource)
            .options(selectinload(DataSource.data_source_memberships))
            .join(report_data_source_association,
                  report_data_source_association.c.data_source_id == DataSource.id)
            .where(report_data_source_association.c.report_id == str(report.id))
        )).scalars().all()
        if current_user is not None and organization is not None:
            from app.services.data_source_service import DataSourceService
            rows = await DataSourceService().filter_user_visible_data_sources(
                db, list(rows), current_user, organization
            )
        return {str(ds.id): ds.name for ds in rows}

    async def _report_has_user_turn(self, db: AsyncSession, report_id: str) -> bool:
        """True once the report has ≥1 user completion — i.e. a real
        conversation, not just the initial greeting / setup. Gates
        agent_scope_changed so a brand-new report's hydration PUT is silent."""
        from app.models.completion import Completion
        row = (await db.execute(
            select(Completion.id)
            .where(Completion.report_id == str(report_id), Completion.role == 'user')
            .limit(1)
        )).first()
        return row is not None

    async def set_data_sources_for_report(self, db: AsyncSession, report: Report, data_source_ids: list[str], current_user: User = None, organization: Organization = None) -> Report:
        """Replace a report's data source associations atomically with the provided ids.

        When current_user/organization are provided, the requested ids are
        filtered to the data sources that user is allowed to see — otherwise a
        user could pin a private source they have no access to and query it.
        """
        from sqlalchemy import delete
        from app.models.data_source_file_association import data_source_file_association

        # Delete existing associations directly via SQL to avoid ORM state tracking issues
        await db.execute(
            delete(report_data_source_association).where(
                report_data_source_association.c.report_id == report.id
            )
        )

        # Expire and refresh the relationship so ORM sees it as empty (avoids MissingGreenlet on lazy load)
        db.expire(report, ["data_sources"])
        await db.refresh(report, ["data_sources"])

        # Remove files that were snapshotted onto the report from data sources
        # that are no longer attached. We only drop a file when it (a) belongs to
        # some data source (so user-uploaded files, which belong to none, are
        # spared), (b) does not belong to any data source that remains attached,
        # and (c) was snapshotted, not produced/mentioned during a chat
        # (completion_id IS NULL). This mirrors the add-only snapshot below.
        remaining_ds_files = (
            select(data_source_file_association.c.file_id)
            .where(data_source_file_association.c.data_source_id.in_(data_source_ids))
        )
        files_owned_by_any_ds = select(data_source_file_association.c.file_id)
        await db.execute(
            delete(report_file_association).where(
                report_file_association.c.report_id == report.id,
                report_file_association.c.completion_id.is_(None),
                report_file_association.c.file_id.in_(files_owned_by_any_ds),
                report_file_association.c.file_id.notin_(remaining_ds_files),
            )
        )
        # Expire so the ORM re-reads report.files before the snapshot add below.
        db.expire(report, ["files"])

        if data_source_ids:
            # Load all requested data sources (scoped to the org when known)
            ds_filters = [DataSource.id.in_(data_source_ids)]
            if organization is not None:
                ds_filters.append(DataSource.organization_id == organization.id)
            result = await db.execute(
                select(DataSource)
                .options(
                    selectinload(DataSource.data_source_memberships),
                    selectinload(DataSource.files),
                )
                .filter(*ds_filters)
            )
            new_data_sources = result.scalars().all()

            # Access gate: drop sources the user isn't allowed to see.
            if current_user is not None and organization is not None:
                from app.services.data_source_service import DataSourceService
                new_data_sources = await DataSourceService().filter_user_visible_data_sources(
                    db, list(new_data_sources), current_user, organization
                )

            # Add new associations
            report.data_sources.extend(new_data_sources)

            # Snapshot any new files from these data sources into the
            # report (dedup against whatever's already attached).
            await db.refresh(report, ["files"])
            existing_ids = {str(f.id) for f in report.files}
            for ds in new_data_sources:
                for f in ds.files:
                    if str(f.id) not in existing_ids:
                        report.files.append(f)
                        existing_ids.add(str(f.id))

        await db.flush()
        return report
    

    async def _get_report_messages(self, report: Report):
        messages = report.completions

        context = []
        for completion in messages:
            context.append("====== START MESSAGE =======")
            if completion.role == 'user':
                context.append(f"role: {completion.role}\n content: {completion.prompt['content']}")
            else:
                context.append(f"role: {completion.role}\n content: {completion.completion['content']}")
            context.append("====== END MESSAGE =======")

        return "\n".join(context)

    def _parse_cron_expression(self, cron_expression: str) -> dict:
        # Gracefully handle unschedule values
        if not cron_expression:
            return None
        if isinstance(cron_expression, str) and cron_expression.strip().lower() in {"none", "null", "false"}:
            return None

        parts = cron_expression.split()
        if len(parts) == 6:
            second, minute, hour, day, month, day_of_week = parts
            return {
                'second': second,
                'minute': minute,
                'hour': hour,
                'day': day,
                'month': month,
                'day_of_week': cron_dow_to_apscheduler(day_of_week)
            }
        elif len(parts) == 5:
            minute, hour, day, month, day_of_week = parts
            return {
                'minute': minute,
                'hour': hour,
                'day': day,
                'month': month,
                'day_of_week': cron_dow_to_apscheduler(day_of_week)
            }
        else:
            raise ValueError("Invalid cron expression format")
    
    async def scheduled_rerun_report_steps(self, report_id: str, current_user_id: str, organization_id: str):
        # Claim this fire so only one worker/replica reruns the report and emails
        # subscribers (all workers run a scheduler against the shared job store).
        if not await asyncio.to_thread(claim_scheduled_run, f"report_{report_id}"):
            return
        from app.dependencies import async_session_maker
        async with async_session_maker() as db:
            # Fire-time guard. Archiving hides the conversation but does NOT
            # unpublish the artifact — a shared dashboard keeps being served
            # from /r/{id}, so its scheduled refresh must keep running. Only
            # when the report is archived AND the artifact is no longer
            # visible to anyone is the refresh pointless: skip the run and
            # self-unschedule so the job doesn't sit in the store forever.
            # Evaluated at fire time (not archive time) so every ordering —
            # archive-then-unpublish, unpublish-then-archive, jobs orphaned
            # before this guard existed — converges to the same outcome.
            guard_row = (await db.execute(
                select(Report).options(lazyload("*")).where(Report.id == report_id)
            )).scalar_one_or_none()
            visibility = (getattr(guard_row, 'artifact_visibility', 'none') or 'none') if guard_row else 'none'
            dead = guard_row is None or guard_row.deleted_at is not None or (
                guard_row.status == 'archived' and visibility not in ('public', 'internal', 'shared')
            )
            # Phase 9: a dashboard took this conversation over and holds its
            # schedule; a conversation job left behind (an old server during a
            # rolling upgrade) never runs beside it -- and leaves the
            # conversation's columns as they are (the migration's backup).
            from app.services.dashboard_legacy import is_link_taken_over
            taken_over = guard_row is not None and await is_link_taken_over(db, report_id)
            if dead or taken_over:
                try:
                    scheduler.remove_job(job_id=f"report_{report_id}")
                except JobLookupError:
                    pass
                except Exception:
                    logger.warning(f"Failed to remove refresh job for report {report_id}", exc_info=True)
                if guard_row is not None and not taken_over:
                    guard_row.cron_schedule = None
                    guard_row.notification_subscribers = None
                    await db.commit()
                logger.info(
                    f"Skipped scheduled refresh for report {report_id}: archived with no visible artifact; unscheduled."
                )
                return

            # Load current_user and organization here
            current_user = await db.get(User, current_user_id)
            organization = await db.get(Organization, organization_id)

            # The refresh runs the report's queries AS the scheduling user and
            # mails the results to subscribers. Re-check at fire time that the
            # user may still act here — a SCIM-deprovisioned (inactive) or
            # removed member must not keep querying with their credentials.
            # Skip without unscheduling, so reactivating the user resumes it.
            from app.core.permission_resolver import principal_can_act_in_org
            if organization is None or not await principal_can_act_in_org(db, current_user, str(organization_id)):
                logger.warning(
                    f"Skipped scheduled refresh for report {report_id}: user {current_user_id} "
                    f"is deactivated or no longer bound to org {organization_id}."
                )
                # A scheduled run that could not run is a row of its
                # dashboard's refresh history (refhist01), as the dashboard's
                # own schedule records it.
                from app.services import dashboard_refresh_history as history
                try:
                    dashboard = await history.dashboard_of_rerun(db, report_id, None)
                except Exception:
                    logger.warning(f"Refresh history: no dashboard resolved for report {report_id}", exc_info=True)
                    dashboard = None
                if dashboard is not None:
                    await history.skipped(artifact_id=dashboard[0], organization_id=dashboard[1],
                                          trigger="schedule", reason="no_runner", report_id=str(report_id))
                return

            # Now call rerun_report_steps with the fresh db and loaded objects
            await self.rerun_report_steps(db, report_id, current_user, organization, notify_subscribers=True,
                                          refresh_trigger="schedule")

    async def refresh_on_view_rerun(self, db: AsyncSession, report_id: str, user=None,
                                    artifact_id: str | None = None) -> dict:
        """Rerun a shared report's queries because a viewer opened /r/{id}.

        Reachable by anyone who can *view* the report (including anonymous
        visitors on a public one), so every guard here is load-bearing:

        * the report must have opted in via `refresh_on_view`;
        * `_check_visibility` decides who may trigger it, exactly as it decides
          who may read the page;
        * the staleness gate is the rate limit. The interval is a server-side
          constant, not an owner-settable field, so no configuration can push
          this above one rerun per REFRESH_ON_VIEW_MIN_INTERVAL_SECONDS per
          report no matter how much traffic the page gets;
        * the claim collapses the herd. The staleness gate alone races: N
          concurrent viewers all read the same stale `last_run_at` before any
          rerun commits, and all N fire. `claim_scheduled_run` settles it with a
          unique (job_id, bucket) insert, across workers and replicas.

        Losers of either guard get `skipped: True` and the page renders the data
        it already has — nobody waits on someone else's rerun.

        The rerun executes as the report OWNER, not the viewer: the viewer may
        be anonymous, and the queries need the owner's data-source credentials.
        This mirrors what the scheduled path already does.
        """
        result = await db.execute(
            select(Report).options(lazyload("*")).filter(Report.id == report_id)
        )
        report = result.scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        # Same gate as reading the page — 401/403/404 as appropriate.
        await self._check_visibility(db, report, 'artifact_visibility', user)

        def _skip(reason: str) -> dict:
            return {
                "message": f"Refresh on view skipped ({reason})",
                "skipped": True,
                "steps_total": 0,
                "steps_succeeded": 0,
                "steps_failed": 0,
                "last_run_at": report.last_run_at,
            }

        # Phase 9: a conversation with a dashboard follows that dashboard's
        # "refresh when opened" (the one open in the editor, by its version);
        # the conversation's column is the migration's backup.
        from app.services import conversation_dashboard
        dashboard = await conversation_dashboard.refresh_on_view_dashboard(db, report, artifact_id, user)
        enabled = dashboard.refresh_on_view if dashboard is not None else report.refresh_on_view
        if not enabled:
            return _skip("not enabled")

        # A fork of a delegated source is being filled in by hydrate_fork,
        # which runs every query under the forker's credentials and stamps
        # last_run_at when done — so this rerun would execute the same queries
        # a second time and write the same steps concurrently with it. Skip;
        # once hydration settles, its last_run_at keeps the staleness gate
        # below closed for the usual interval.
        # Checked for every report, not only those with forked_from_id: a Fork
        # of a published dashboard (phase 7) names no source conversation.
        from app.services.fork_service import fork_service
        if await fork_service.is_hydrating(db, str(report_id)):
            return _skip("fork hydrating")

        # An agent run in flight on this report owns its step graph: an owner
        # rerun underneath it races the agent's step writes (both sides fail)
        # and its commits expire the agent's cached ORM state mid-loop. Skip —
        # the agent's own run leaves the data fresh anyway. Age-bounded so an
        # orphaned in_progress row can't disable refresh-on-view forever.
        from datetime import timedelta as _td
        from app.models.completion import Completion as _Completion
        active = (await db.execute(
            select(func.count(_Completion.id)).where(
                _Completion.report_id == str(report_id),
                _Completion.role == 'system',
                _Completion.status == 'in_progress',
                _Completion.created_at >= datetime.utcnow() - _td(minutes=30),
            )
        )).scalar() or 0
        if active:
            return _skip("agent run in progress")

        # Staleness gate. last_run_at is written as naive UTC (datetime.utcnow).
        if report.last_run_at is not None:
            age = (datetime.utcnow() - report.last_run_at).total_seconds()
            if age < REFRESH_ON_VIEW_MIN_INTERVAL_SECONDS:
                return _skip("data is fresh")

        # The dashboard open on the page, not the conversation's newest one: a
        # conversation can hold several, and refreshing another ran (and failed)
        # queries this page never shows, filed under that other dashboard.
        version_id, version_refreshes = await conversation_dashboard.refresh_on_view_version(
            db, report, artifact_id, dashboard)
        if not version_refreshes:
            return _skip("not enabled")

        # A reader shown none of the owner's rows (every chart identity-scoped
        # or withheld: viewer identity on a user-scoped source, RLS) runs the
        # dashboard as themselves. The owner's rerun would show them nothing,
        # mark every reader's own results stale -- so each open ran their
        # queries a second time -- and compete with their run on the source.
        # Their open leaves the snapshot to the owner, as /d/{ref}/refresh does
        # for a published dashboard. Asked after the staleness gate (most opens
        # stop there, cheaply) and before the claim (a skip must not spend it).
        if user is None or str(user.id) != str(report.user_id):
            from app.services.served_steps import served_steps
            from app.services.viewer_data_policy import snapshot_shown_to_no_reader
            targets, _ = await served_steps(db, await self._artifact_query_ids(db, report_id, version_id))
            if await snapshot_shown_to_no_reader(db, str(report_id), [sid for sid, _ in targets], user):
                return _skip("readers run their own")

        # Single-flight across workers/replicas. Window matches the staleness
        # interval so a claim can never outlive the gate that admitted it.
        claimed = await asyncio.to_thread(
            claim_scheduled_run,
            f"report_view_{report_id}",
            REFRESH_ON_VIEW_MIN_INTERVAL_SECONDS,
        )
        if not claimed:
            return _skip("another refresh is in flight")

        owner = await db.get(User, str(report.user_id))
        organization = await db.get(Organization, str(report.organization_id))
        if owner is None or organization is None:
            return _skip("owner unavailable")

        run = await self.rerun_report_steps(
            db, report_id, owner, organization,
            artifact_id=version_id,
            notify_subscribers=False,      # a page view is not a scheduled run
            regenerate_thumbnail=False,    # no headless browser per viewer
            refresh_trigger="view",
        )
        run["skipped"] = False
        return run

    def _refresh_trigger_args(self, cron_expression, tz: str | None) -> dict | None:
        """APScheduler cron kwargs for a dashboard refresh: the cron fields, plus the
        org timezone when it has one (else APScheduler uses the server clock)."""
        params = self._parse_cron_expression(cron_expression)
        if params is not None and tz:
            params = {**params, "timezone": tz}
        return params

    async def register_schedule_timezones(self):
        """Move dashboard refresh jobs onto their org's current timezone. Call on app startup.

        A refresh job lives in the job store with the timezone it was registered
        with, and set_report_schedule only runs when the owner saves. Jobs saved
        before the org timezone was honoured (or before the org changed it) would
        otherwise keep firing on the old clock forever. Jobs already on the right
        timezone are left untouched, so a restart does not reset their next run.

        Best effort: if the reports/settings lookup fails, no job is touched — a
        failed read must never be mistaken for "this org has no timezone" and
        move a correct job onto the server clock.
        """
        from app.dependencies import async_session_maker

        prefix = "report_"
        jobs = [job for job in scheduler.get_jobs() if job.id.startswith(prefix)]
        if not jobs:
            return
        try:
            async with async_session_maker() as db:
                rows = (await db.execute(
                    select(Report.id, Report.cron_schedule, OrganizationSettings.config)
                    .outerjoin(OrganizationSettings, OrganizationSettings.organization_id == Report.organization_id)
                    # Every scheduled report rather than an IN list of job ids:
                    # no bound-parameter ceiling however many dashboards exist.
                    .where(Report.cron_schedule.isnot(None))
                )).all()
        except Exception:
            logger.exception("Could not read dashboard schedules; leaving refresh jobs on their current timezone")
            return
        found = {str(row.id): row for row in rows}

        moved = 0
        for job in jobs:
            report_id = job.id[len(prefix):]
            row = found.get(report_id)
            if row is None:
                continue
            try:
                tz = _org_timezone_from_config(row.config)
                params = self._refresh_trigger_args(row.cron_schedule, tz)
                if params is None:
                    continue
                if _tz_key(getattr(job.trigger, "timezone", "")) == _tz_key(tz or scheduler.timezone):
                    continue
                scheduler.reschedule_job(job.id, trigger="cron", **params)
                moved += 1
            except Exception:
                logger.exception(f"Failed to move refresh job for report {report_id} to its org timezone")
        logger.info(f"Moved {moved} of {len(jobs)} dashboard refresh jobs to their org timezone on startup")

    async def set_report_schedule(self, db: AsyncSession, report_id: str, cron_expression: str, current_user: User, organization: Organization, notification_subscribers: list = None, refresh_on_view: bool | None = None) -> Report:
        
        result = await db.execute(select(Report).filter(Report.id == report_id))
        report = result.scalar_one_or_none()
        
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")

        from app.services import conversation_dashboard
        dashboard = await conversation_dashboard.require(db, report, schedule=True)
        if dashboard is not None:
            # Phase 9: the dashboard's schedule (one job, the dashboard's); the
            # conversation's columns stay the migration's backup.
            from app.services import dashboard_settings_service
            from app.services.dashboard_access import CAP_SETTINGS

            await conversation_dashboard.assert_may(db, dashboard, current_user, CAP_SETTINGS)
            changes = {"cron_schedule": "" if cron_expression in (None, '', 'None') else cron_expression}
            if notification_subscribers is not None:
                changes["notification_subscribers"] = notification_subscribers
            if refresh_on_view is not None:
                changes["refresh_on_view"] = bool(refresh_on_view)
            await dashboard_settings_service.set_settings(db, dashboard, changes,
                                                          current_user=current_user, organization=organization)
            await db.refresh(report)
            return await conversation_dashboard.as_report_schema(db, report)

        # Fire at the chosen wall-clock time in the org's timezone (Settings →
        # General); without one, APScheduler uses the server clock as before.
        # Read before the old job is removed: if this read fails the request
        # fails and the existing schedule stays as it was.
        org_config = (await db.execute(
            select(OrganizationSettings.config)
            .where(OrganizationSettings.organization_id == report.organization_id)
        )).scalar_one_or_none()
        cron_expression_parsed = self._refresh_trigger_args(cron_expression, _org_timezone_from_config(org_config))

        try:
            # Try to remove existing job if it exists
            scheduler.remove_job(job_id=f"report_{report_id}")
        except JobLookupError:
            # Job doesn't exist yet, that's fine
            pass

        if cron_expression_parsed is not None:
            job = scheduler.add_job(
                func=self.scheduled_rerun_report_steps,
                trigger='cron',
                id=f"report_{report_id}",
                args=[report_id, current_user.id, organization.id],
                replace_existing=True,
                **cron_expression_parsed
            )
            logger.info(f"Scheduled new cron job for report {report_id}: {job}")
            next_run = job.trigger.get_next_fire_time(None, datetime.now(timezone.utc))
            logger.info(f"Next run time: {next_run}")
        
        # Update the cron expression in the report (normalize unschedule values to None)
        report.cron_schedule = None if cron_expression in (None, '', 'None') else cron_expression

        # Persist notification subscribers (clear if unscheduling)
        if cron_expression in (None, '', 'None'):
            report.notification_subscribers = None
        elif notification_subscribers is not None:
            report.notification_subscribers = notification_subscribers

        # Refresh-on-view is deliberately NOT cleared when unscheduling: it is a
        # separate capability that happens to share this modal, and a report can
        # refresh on view with no cron at all. Only an explicit value changes it.
        if refresh_on_view is not None:
            report.refresh_on_view = bool(refresh_on_view)

        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(report, "notification_subscribers")

        await db.commit()
        await db.refresh(report)
        # Telemetry: report schedule changed
        try:
            await telemetry.capture(
                "report_scheduled" if cron_expression is not None else "report_unscheduled",
                {
                    "report_id": str(report.id),
                    "status": "scheduled" if cron_expression is not None else "unscheduled",
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="report.scheduled" if report.cron_schedule else "report.unscheduled",
                user_id=str(current_user.id),
                resource_type="report",
                resource_id=str(report.id),
                details={"title": report.title, "cron_schedule": report.cron_schedule},
            )
        except Exception:
            pass

        return report

    async def toggle_conversation_share(
        self, 
        db: AsyncSession, 
        report_id: str, 
        current_user: User, 
        organization: Organization
    ) -> dict:
        """Toggle conversation sharing for a report. Generates token if enabling."""
        result = await db.execute(select(Report).filter(Report.id == report_id))
        report = result.scalar_one_or_none()
        
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")
        
        # Toggle the enabled state
        new_enabled = not report.conversation_share_enabled
        
        from app.services.bow_source_access import assert_shareable
        await assert_shareable(db, report.id, new_enabled)
        if new_enabled and report.conversation_visibility != 'public':
            from app.services.public_sharing_policy import assert_public_sharing_allowed
            await assert_public_sharing_allowed(db, report.organization_id)
        if new_enabled:
            # Generate a new token if enabling and no token exists
            if not report.conversation_share_token:
                report.conversation_share_token = uuid.uuid4().hex
            report.conversation_share_enabled = True
            if report.conversation_visibility != 'public':
                report.conversation_include_data = False
            report.conversation_visibility = 'public'
        else:
            # Keep the token but disable sharing (allows re-enabling with same URL)
            report.conversation_share_enabled = False
            report.conversation_visibility = 'none'
        
        await db.commit()
        await db.refresh(report)
        
        # Telemetry
        try:
            await telemetry.capture(
                "conversation_share_toggled",
                {
                    "report_id": str(report.id),
                    "enabled": report.conversation_share_enabled,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="report.share_toggled",
                user_id=str(current_user.id),
                resource_type="report",
                resource_id=str(report.id),
                details={"title": report.title, "share_enabled": report.conversation_share_enabled},
            )
        except Exception:
            pass

        return {
            "enabled": report.conversation_share_enabled,
            "token": report.conversation_share_token if report.conversation_share_enabled else None,
        }

    async def get_public_conversation(
        self,
        db: AsyncSession,
        share_token: str,
        limit: int = 10,
        before: str | None = None,
        user=None,
    ) -> dict:
        """Fetch a shared conversation by its token."""
        result = await db.execute(
            select(Report)
            .options(selectinload(Report.user))
            .filter(Report.conversation_share_token == share_token)
        )
        report = result.scalar_one_or_none()

        if not report:
            raise HTTPException(status_code=404, detail="Conversation not found")

        # Check conversation visibility
        await self._check_visibility(db, report, 'conversation_visibility', user)
        from app.services.viewer_data_policy import report_has_company_policy, report_reads_access_rules
        if await report_has_company_policy(db, report.id, report.organization_id):
            raise HTTPException(status_code=404, detail="Stored report unavailable")
        if (user is None or str(user.id) != str(report.user_id)) and await report_reads_access_rules(db, report.id):
            raise HTTPException(status_code=403, detail=ACCESS_RULES_SHARE_DETAIL)

        # PII display redaction: the same org redactor + helpers the owner's
        # timeline (CompletionService.get_completions_v2 → completion_v2
        # serializers) applies, scoped to the report's org — so a share link
        # can never show more than the owner view does. Parity is pinned by
        # tests/e2e/test_public_output_parity.py.
        from app.ai.llm.pii.display import display_redaction
        from app.dependencies import async_session_maker
        async with display_redaction(str(report.organization_id), async_session_maker):
            # Same rule as a published report: a signed-in reader is held to
            # their role, an anonymous one sees the code.
            await self._set_public_code_visibility(db, report, user)
            if not report.conversation_include_data:
                from app.core.code_visibility import set_code_visibility
                set_code_visibility(False)
            return await self._build_public_conversation(db, report, limit, before, user)

    async def _public_created_steps(self, db: AsyncSession, report, tool_executions, user) -> tuple[dict, set]:
        """The Steps a shared conversation's data tools made, as this reader may
        see them: ({tool_execution_id: {created_step_id, created_step,
        created_visualizations}}, {ids of tool executions withheld from them}).

        The cards render code and rows from the Step, and a share viewer has no
        session to fetch it with. Rows are the owner timeline's capped preview;
        who may see them is decided by resolve_step_data, as on the published
        report.
        """
        from sqlalchemy.orm import attributes
        from app.schemas.step_schema import PublicStepSchema
        from app.serializers.completion_v2 import _preview_step_data, step_data_for_ui, PREVIEW_ROWS
        from app.services.completion_service import STEP_CREATOR_TOOL_NAMES
        from app.services.report_payload_projection import hydrate_step_data_for_ui
        from app.services.viewer_data_policy import redact_applied_params, resolve_step_data

        creators = [
            te for te in tool_executions
            if te.created_step_id
            and (te.tool_name in STEP_CREATOR_TOOL_NAMES or te.tool_name == "describe_entity")
        ]
        if not creators:
            return {}, set()

        steps = {
            str(s.id): s for s in (await db.execute(
                select(Step).options(lazyload("*"), defer(Step.data))
                .where(Step.id.in_({str(te.created_step_id) for te in creators}))
            )).scalars().all()
        }
        await hydrate_step_data_for_ui(db, steps.values(), preview_rows=PREVIEW_ROWS)
        query_ids = {str(s.query_id) for s in steps.values() if s.query_id}
        parameters = {
            str(qid): params for qid, params in (await db.execute(
                select(Query.id, Query.parameters).where(Query.id.in_(query_ids))
            )).all()
        } if query_ids else {}
        viz_ids = {
            str(vid) for te in creators
            for vid in ((te.artifact_refs_json or {}).get("visualizations") or [])
        }
        visualizations = {
            str(v.id): v for v in (await db.execute(
                select(Visualization).options(lazyload("*")).where(Visualization.id.in_(viz_ids))
            )).scalars().all()
        } if viz_ids else {}

        public_steps: dict = {}
        withheld_steps: set = set()
        for step_id, step in steps.items():
            # resolve_step_data reads step.data; give it the preview instead of
            # loading a large deferred snapshot.
            attributes.set_committed_value(step, "data", step_data_for_ui(step))
            resolution = await resolve_step_data(db, step, report, user)
            if resolution.withheld:
                withheld_steps.add(step_id)
            view = step.view if isinstance(step.view, dict) else {}
            public_steps[step_id] = {
                **PublicStepSchema(
                    id=step_id,
                    title=step.title or "",
                    type=step.type or "",
                    code="" if resolution.withheld else step.code,
                    data_model=step.data_model or {},
                    data=_preview_step_data(resolution.data),
                    view=view,
                    viewer_result=resolution.viewer_result,
                    snapshot_withheld=resolution.withheld,
                    applied_params=redact_applied_params(
                        step.applied_params,
                        parameters.get(str(step.query_id)),
                        withheld=resolution.withheld,
                    ),
                ).model_dump(mode="json"),
                "status": step.status,
                "query_id": str(step.query_id) if step.query_id else None,
            }

        fields: dict = {}
        withheld: set = set()
        for te in creators:
            step_id = str(te.created_step_id)
            if step_id not in public_steps:
                continue
            if step_id in withheld_steps:
                withheld.add(str(te.id))
            refs = (te.artifact_refs_json or {}).get("visualizations") or []
            fields[str(te.id)] = {
                "created_step_id": step_id,
                "created_step": public_steps[step_id],
                "created_visualizations": [
                    {
                        "id": str(v.id),
                        "title": v.title,
                        "status": v.status,
                        "query_id": str(v.query_id) if v.query_id else None,
                        "view": v.view if isinstance(v.view, dict) else {},
                    }
                    for v in (visualizations.get(str(vid)) for vid in refs) if v is not None
                ] or None,
            }
        return fields, withheld

    async def _build_public_conversation(self, db: AsyncSession, report, limit: int, before: str | None, user=None) -> dict:
        from app.ai.llm.pii.display import (
            redact_deep_display,
            redact_prompt_display,
            redact_text_display,
        )

        # Fetch completions for this report
        from app.models.completion import Completion
        from app.models.completion_block import CompletionBlock
        from app.models.plan_decision import PlanDecision
        from app.models.tool_execution import ToolExecution
        from app.serializers.completion_v2 import project_tool_result_for_ui
        from app.services.report_payload_projection import hydrate_tool_results_for_ui
        # Read-time tolerance for rows persisted before the write-side sanitizer:
        # lone surrogates (e.g. pypdf output) crash JSONResponse's utf-8 encode,
        # which would 500 the whole shared page. Same guard the v2 serializer uses.
        from app.utils.json_sanitize import sanitize_json_strings
        from app.utils.request_metadata import without_request_metadata

        # Build query with pagination - fetch newest first, then reverse for display.
        #
        # Only the two roles the share page can render are transcript content:
        # 'user' prompts and 'system' replies. Silent session events
        # (role='event' — the ledger of out-of-band UI actions, see
        # app.ai.context.session_events) and machine trigger entries
        # (role='external') carry no prompt and no blocks in the sanitized
        # payload below, so every one of them used to arrive as a completion the
        # page rendered as an empty assistant bubble — AND consumed a slot in
        # the `limit` page, so a report with a busy event ledger paged in almost
        # no readable messages. Filtering here (not in the UI) keeps the page
        # size a count of visible messages.
        #
        # The second clause hides the internal machine trigger — the synthetic
        # prompt the agent answers for a webhook/scheduled run — exactly as
        # get_completions_v2 does for the owner-facing timeline.
        #
        # The third clause hides sub-agent children (docs/design/sub-agents.md
        # A3): a child runs on hidden completions of the same report with
        # trigger_source='sub_agent'. Its user row is already caught above; its
        # system row is the child's whole transcript and used to render on the
        # share page as an orphan assistant bubble. NULL-safe, like the
        # owner-facing timeline.
        completions_query = select(Completion).where(
            Completion.report_id == report.id,
            Completion.role.in_(("user", "system")),
            ~(
                (Completion.webhook_id.isnot(None) | Completion.trigger_source.isnot(None))
                & (Completion.role == "user")
            ),
            (Completion.trigger_source.is_(None)) | (Completion.trigger_source != "sub_agent"),
        )

        # If 'before' cursor provided, fetch older completions. The id
        # tiebreaker keeps pagination exact when several completions share a
        # created_at (bulk inserts, webhook bursts): a plain `created_at < ts`
        # filter either skips those rows or re-serves the same page forever.
        if before:
            cursor_result = await db.execute(
                select(Completion).where(Completion.id == before, Completion.report_id == report.id))
            cursor_completion = cursor_result.scalar_one_or_none()
            # Ignoring an unknown cursor would answer with the newest page
            # again, as if it were an older one.
            if cursor_completion is None:
                raise HTTPException(status_code=400, detail="`before` is not a message of this conversation")
            completions_query = completions_query.where(
                (Completion.created_at < cursor_completion.created_at)
                | (
                    (Completion.created_at == cursor_completion.created_at)
                    & (Completion.id < cursor_completion.id)
                )
            )

        # Order by newest first (id desc as tiebreaker for identical timestamps
        # so page boundaries are deterministic), limit, then we'll reverse
        completions_stmt = (
            completions_query
            .order_by(Completion.created_at.desc(), Completion.id.desc())
            .limit(limit + 1)  # Fetch one extra to check if there are more
        )
        completions_res = await db.execute(completions_stmt)
        fetched = list(completions_res.scalars().all())
        
        # Check if there are more older completions
        has_more = len(fetched) > limit
        if has_more:
            fetched = fetched[:limit]  # Remove the extra one
        
        # Reverse to get chronological order (oldest first)
        all_completions = list(reversed(fetched))
        
        # Get the cursor for the next page (oldest completion in this batch)
        next_before = all_completions[0].id if all_completions and has_more else None
        
        completion_ids = [c.id for c in all_completions]
        system_completion_ids = [c.id for c in all_completions if c.role == 'system']
        
        # Fetch blocks for system completions
        blocks: list = []
        pd_map: dict = {}
        te_map: dict = {}
        if system_completion_ids:
            blocks_join_stmt = (
                select(CompletionBlock, PlanDecision, ToolExecution)
                .options(lazyload("*"), defer(ToolExecution.result_json))
                .where(CompletionBlock.completion_id.in_(system_completion_ids))
                .outerjoin(PlanDecision, CompletionBlock.plan_decision_id == PlanDecision.id)
                .outerjoin(ToolExecution, CompletionBlock.tool_execution_id == ToolExecution.id)
                .order_by(CompletionBlock.completion_id.asc(), CompletionBlock.block_index.asc())
            )
            join_res = await db.execute(blocks_join_stmt)
            for row in join_res.all():
                b = row[0]
                pd = row[1]
                te = row[2]
                blocks.append(b)
                if pd is not None:
                    pd_map[pd.id] = pd
                if te is not None:
                    te_map[te.id] = te
            await hydrate_tool_results_for_ui(db, te_map.values())
        
        
        # Build per-completion block lists (sanitized)
        # Agents referenced by these tool executions, resolved once. The data
        # tools render their source icon from this; a shared conversation used to
        # ship no agents at all, so the same tool card that showed a snowflake
        # icon to the report's owner showed a generic one to everyone else.
        from app.serializers.completion_v2 import resolve_data_sources_for_tool_executions
        ds_by_te = await resolve_data_sources_for_tool_executions(db, list(te_map.values()))
        from app.core.code_visibility import code_visible_now, redact_tool_arguments, redact_tool_result
        from app.services.shared_conversation_data import drawn_result_ids, without_result_data
        include_data = bool(report.conversation_include_data)
        steps_by_te, withheld_te_ids = (
            await self._public_created_steps(db, report, list(te_map.values()), user)
            if include_data else ({}, set())
        )
        # A chart or table the answer itself shows is part of the answer: it
        # keeps the preview it draws from.
        drawn_te_ids = set() if include_data else drawn_result_ids(blocks, pd_map, te_map)
        # A running tool waiting on its owner's review shows as waiting, not
        # stuck. Only the state crosses — never the confirmation id or payload.
        from app.serializers.completion_v2 import running_tool_keys, running_tools_by_block, block_tool_execution
        from app.services.tool_confirmation_service import review_states_for_running_tools
        running_by_block = await running_tools_by_block(db, blocks)
        review_by_te = await review_states_for_running_tools(db, running_tool_keys(blocks, te_map, running_by_block))
        # Surface an unlinked running tool only when a review explains the pause.
        running_by_block = {k: v for k, v in running_by_block.items() if str(v.id) in review_by_te}

        completion_id_to_blocks: dict = {cid: [] for cid in completion_ids}
        for b in blocks:
            pd = pd_map.get(b.plan_decision_id) if b.plan_decision_id else None
            te = block_tool_execution(b, te_map, running_by_block)
            
            # Build sanitized block (no internal IDs, no user feedback)
            block_data = {
                "id": b.id,
                "block_index": b.block_index,
                # Steers render above the first block with loop_index >= the
                # steer's steering_loop_index.
                "loop_index": b.loop_index,
                "status": b.status,
                "content": redact_text_display(b.content),
                "reasoning": redact_text_display(b.reasoning),
                "started_at": b.started_at.isoformat() if b.started_at else None,
                "completed_at": b.completed_at.isoformat() if b.completed_at else None,
                # Which phase of the turn produced this block. 'knowledge_harness'
                # marks the post-analysis reflection sub-loop, which the UI lifts
                # out of the step stream into its own Knowledge card (the v2
                # serializer carries the same field). Without it the share page
                # had no way to tell the two apart and interleaved the harness's
                # search/create/edit steps into the answer.
                "phase": getattr(pd, "phase", None) if pd else None,
            }

            if pd:
                block_data["plan_decision"] = {
                    # The decision echoes the block text, so it gets the same mask.
                    "reasoning": redact_text_display(pd.reasoning),
                    "assistant": redact_text_display(pd.assistant),
                    "final_answer": redact_text_display(pd.final_answer),
                    "analysis_complete": pd.analysis_complete,
                }
            
            if te:
                # Sanitized tool execution - include results but strip internal IDs.
                #
                # arguments_json is the tool's INPUT and half of what every tool
                # card renders: the instruction/eval name it wrote, the query it
                # searched for, and the LLM-authored `title` the collapsed
                # step-group ticker labels itself with (useBlockGrouping reads
                # arguments_json.title). Without it the knowledge/eval cards
                # painted their chrome around blank text — the share view was
                # already serving the far more revealing result_json, so the
                # input was withheld to no one's benefit.
                # Project → PII-redact → code-redact, the order the owner
                # serializer uses. A step withheld from this reader takes its
                # code with it.
                withheld = str(te.id) in withheld_te_ids
                code_ok = code_visible_now() and not withheld
                result_json = redact_tool_result(
                    redact_deep_display(project_tool_result_for_ui(te.result_json)),
                    code_ok,
                    te.tool_name,
                )
                if withheld and isinstance(result_json, dict):
                    # The rows the step withholds are previewed here as well.
                    result_json = {
                        k: v for k, v in result_json.items()
                        if k not in ("data", "data_preview", "data_profile", "stats", "applied_params")
                    }
                if not include_data and str(te.id) not in drawn_te_ids:
                    result_json = without_result_data(result_json, te.tool_name)
                block_data["tool_execution"] = sanitize_json_strings({
                    "id": te.id,
                    "tool_name": te.tool_name,
                    "tool_action": te.tool_action,
                    "status": te.status,
                    "result_summary": te.result_summary,
                    "arguments_json": redact_tool_arguments(te.arguments_json, code_ok, te.tool_name),
                    "result_json": result_json,
                    "duration_ms": te.duration_ms,
                    **steps_by_te.get(str(te.id), {}),
                    # Id + resolved icon only: enough for the tool card's source
                    # icon, without naming the org's agents to a public viewer.
                    "data_sources": [
                        {"id": ds.id, "icon_token": ds.icon_token}
                        for ds in ds_by_te.get(str(te.id), [])
                    ] or None,
                    "review_state": (review_by_te.get(str(te.id)) or {}).get("state"),
                })
            
            completion_id_to_blocks[b.completion_id].append(block_data)
        
        # Assemble sanitized completions
        def public_prompt(c):
            if c.role == "user":
                # Request metadata (the calling app's per-question values) is
                # for this run's MCP servers, not for public share viewers.
                return redact_prompt_display(without_request_metadata(c.prompt))
            # A reply's prompt is internal; the page needs only the language it
            # was written in, for its direction and labels.
            locale = c.prompt.get("response_locale") if isinstance(c.prompt, dict) else None
            return {"response_locale": locale} if isinstance(locale, str) and locale else None

        sanitized_completions = []
        for c in all_completions:
            c_blocks = completion_id_to_blocks.get(c.id, [])
            c_blocks.sort(key=lambda x: x["block_index"])
            
            completion_data = {
                "id": c.id,
                "role": c.role,
                "status": c.status,
                "prompt": public_prompt(c),
                "completion_blocks": c_blocks if c.role == "system" else [],
                "created_at": c.created_at.isoformat() if c.created_at else None,
                # Steering rows ("Send now" while the agent ran) render inside
                # their parent turn, above the step that picked them up.
                "message_type": c.message_type,
                "parent_id": c.parent_id,
                "steering_applied_at": c.steering_applied_at.isoformat() if c.steering_applied_at else None,
                "steering_loop_index": c.steering_loop_index,
            }
            sanitized_completions.append(completion_data)
        
        return {
            "report_id": report.id,
            "title": report.title,
            "user_name": report.user.name if report.user else "Unknown",
            "completions": sanitized_completions,
            "created_at": report.created_at.isoformat() if report.created_at else None,
            "has_more": has_more,
            "next_before": next_before,
            # What the payload above was built with, so the page shows the code
            # affordances to a viewer who has no role of their own.
            "can_view_code": code_visible_now(),
            "include_data": include_data,
        }

    async def get_report_summary(
        self, db: AsyncSession, report_id: str, organization, current_user=None,
    ) -> dict:
        """Return all query tool executions and instruction mutations for a report,
        independent of completion pagination."""
        from app.models.completion import Completion
        from app.models.completion_block import CompletionBlock
        from app.models.tool_execution import ToolExecution
        from app.schemas.report_summary_schema import (
            SummaryToolExecutionSchema,
            SummaryInstructionItem,
        )
        from app.serializers.completion_v2 import (
            _extract_data_source_ids,
            step_data_for_ui,
            _tool_execution_schema_data,
        )
        from app.services.report_payload_projection import (
            hydrate_step_data_for_ui,
            hydrate_tool_results_for_ui,
        )

        # 1) Fetch all successful tool executions that created steps (queries)
        query_stmt = (
            select(ToolExecution, Completion.id.label("completion_id"))
            .options(lazyload("*"), defer(ToolExecution.result_json))
            .join(CompletionBlock, CompletionBlock.tool_execution_id == ToolExecution.id)
            .join(Completion, Completion.id == CompletionBlock.completion_id)
            .where(
                Completion.report_id == report_id,
                ToolExecution.status == "success",
                ToolExecution.created_step_id != None,
            )
            .order_by(CompletionBlock.created_at.asc())
            # What was built stays on the Summary after a rewind removes the
            # turn that built it (rewind keeps queries, lists, instructions).
            .execution_options(include_rewound=True)
        )
        query_res = await db.execute(query_stmt)
        query_rows = query_res.all()

        # 2) Batch-load steps
        step_ids = {row.ToolExecution.created_step_id for row in query_rows if row.ToolExecution.created_step_id}
        step_map: dict[str, Step] = {}
        if step_ids:
            step_res = await db.execute(
                select(Step)
                .options(lazyload("*"), defer(Step.data))
                .where(Step.id.in_(list(step_ids)))
            )
            for s in step_res.scalars().all():
                step_map[s.id] = s
        await hydrate_step_data_for_ui(
            db,
            step_map.values(),
            preview_rows=20,
        )
        await hydrate_tool_results_for_ui(
            db,
            [row.ToolExecution for row in query_rows],
            embedded_step_ids={str(step_id) for step_id in step_map},
        )

        # 3) Batch-resolve data sources
        all_ds_ids: list[str] = []
        te_to_ds_ids: dict[str, list[str]] = {}
        for row in query_rows:
            te = row.ToolExecution
            ds_ids = _extract_data_source_ids(te)
            if ds_ids:
                te_to_ds_ids[te.id] = ds_ids
                all_ds_ids.extend(ds_ids)

        ds_schema_map: dict[str, object] = {}
        if all_ds_ids:
            from app.models.data_source import DataSource as DS
            from app.models.connection import Connection
            from app.models.domain_connection import domain_connection
            from app.schemas.completion_v2_schema import ToolExecutionDataSourceSchema

            from app.schemas.agent_icon import resolve_agent_icon_token

            # Every connection, in the relationship's order — a multi-connection
            # agent's icon depends on all of them, not on whichever join row
            # came back first (see app.schemas.agent_icon).
            ds_rows = await db.execute(
                select(DS.id, DS.name, DS.icon, Connection.type, Connection.config)
                .join(domain_connection, domain_connection.c.data_source_id == DS.id)
                .join(Connection, Connection.id == domain_connection.c.connection_id)
                .where(DS.id.in_(list(set(all_ds_ids))))
                .order_by(Connection.created_at, Connection.id)
            )
            ds_conns: dict[str, list[dict]] = {}
            ds_names: dict[str, object] = {}
            ds_icons: dict[str, object] = {}
            for r in ds_rows:
                ds_id = str(r[0])
                ds_names.setdefault(ds_id, r[1])
                ds_icons.setdefault(ds_id, r[2])
                ds_conns.setdefault(ds_id, []).append({"type": r[3], "config": r[4]})
            for ds_id, conns in ds_conns.items():
                ds_schema_map[ds_id] = ToolExecutionDataSourceSchema(
                    id=ds_id,
                    name=ds_names[ds_id],
                    type=conns[0]["type"] if conns else None,
                    icon_token=resolve_agent_icon_token(ds_icons[ds_id], conns),
                )

        # 4) Build query schemas
        queries: list[SummaryToolExecutionSchema] = []
        seen_steps = set()
        for row in query_rows:
            te = row.ToolExecution
            step_id = te.created_step_id
            if step_id and step_id in seen_steps:
                continue
            if step_id:
                seen_steps.add(step_id)

            te_data = _tool_execution_schema_data(te)

            created_step_schema = None
            step_obj = step_map.get(step_id) if step_id else None
            if step_obj:
                step_dict = {
                    **step_obj.__dict__,
                    "data_model": getattr(step_obj, "data_model", None) or {},
                    "data": step_data_for_ui(step_obj),
                }
                created_step_schema = StepSchema.model_validate(step_dict)

            ds_list = None
            ds_ids_for_te = te_to_ds_ids.get(te.id)
            if ds_ids_for_te:
                ds_list = [ds_schema_map[did] for did in ds_ids_for_te if did in ds_schema_map] or None

            queries.append(SummaryToolExecutionSchema(
                **te_data,
                created_step=created_step_schema,
                data_sources=ds_list,
            ))

        # 5) Fetch instruction create/edit tool executions
        instr_stmt = (
            select(ToolExecution, Completion.id.label("completion_id"))
            .options(lazyload("*"), defer(ToolExecution.result_json))
            .join(CompletionBlock, CompletionBlock.tool_execution_id == ToolExecution.id)
            .join(Completion, Completion.id == CompletionBlock.completion_id)
            .where(
                Completion.report_id == report_id,
                ToolExecution.status == "success",
                ToolExecution.tool_name.in_(["create_instruction", "edit_instruction"]),
            )
            .order_by(CompletionBlock.created_at.asc())
            # What was built stays on the Summary after a rewind removes the
            # turn that built it (rewind keeps queries, lists, instructions).
            .execution_options(include_rewound=True)
        )
        instr_res = await db.execute(instr_stmt)
        instr_rows = instr_res.all()
        await hydrate_tool_results_for_ui(
            db,
            [row.ToolExecution for row in instr_rows],
        )

        instructions: list[SummaryInstructionItem] = []
        seen_instr_ids: dict[str, int] = {}  # instruction_id -> index in list
        created_here: set[str] = set()  # instructions this conversation created
        builds_of: dict[str, set[str]] = {}  # instruction_id -> this conversation's builds
        for row in instr_rows:
            te = row.ToolExecution
            completion_id = row.completion_id
            rj = te.result_json or {}
            if not rj.get("success") or not rj.get("instruction_id"):
                continue
            args = te.arguments_json or {}
            # arguments_json is a FULL model_dump (see
            # ProjectManager.start_tool_execution_from_models), so every optional
            # field is present as None. `.get(key, default)` therefore never
            # returns its default — it returns None — which is how a non-null
            # `category: str` here blew up whenever an edit didn't set one.
            # Read every optional arg with `or`, not a get-default.
            #
            # Prefer the RESULTING instruction text from result_json over
            # arguments_json["text"]: for an anchored edit the argument is a
            # snippet, so a title and line count derived from it describe the
            # fragment, not the instruction.
            text = rj.get("new_text") or rj.get("text") or args.get("text") or ""
            instr_id = rj["instruction_id"]
            is_edit = te.tool_name == "edit_instruction"
            if not is_edit:
                created_here.add(instr_id)
            if rj.get("build_id"):
                builds_of.setdefault(instr_id, set()).add(str(rj["build_id"]))

            existing_idx = seen_instr_ids.get(instr_id)
            prev = instructions[existing_idx] if existing_idx is not None else None
            title = text.split("\n")[0].replace("#", "").strip()[:60] if text else None

            item = SummaryInstructionItem(
                instruction_id=instr_id,
                title=(prev.title if prev is not None else None) or title or "Instruction",
                category=args.get("category") or (prev.category if prev is not None else None) or "general",
                is_edit=is_edit or (prev.is_edit if prev is not None else False),
                line_count=(
                    len([l for l in text.split("\n") if l.strip()]) if text
                    else (prev.line_count if prev is not None else 0)
                ),
                message_id=str(completion_id),
                build_id=rj.get("build_id"),
            )

            if existing_idx is not None:
                instructions[existing_idx] = item
            else:
                seen_instr_ids[instr_id] = len(instructions)
                instructions.append(item)

        # 6) Find the most recent draft / pending build referenced by these
        # training tool calls, so the pill can offer approve/discard.
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent
        from app.schemas.report_summary_schema import PendingTrainingBuildSchema
        pending_build = None
        build_ids = [i.build_id for i in instructions if i.build_id]
        if build_ids:
            build_res = await db.execute(
                select(InstructionBuild)
                .where(
                    InstructionBuild.id.in_(list(set(build_ids))),
                    InstructionBuild.status.in_(["draft", "pending_approval"]),
                    InstructionBuild.deleted_at == None,
                )
                .order_by(InstructionBuild.created_at.desc())
            )
            candidate_builds = build_res.scalars().all()
            # Pick the most recent build that still has staged contents. Accepting
            # each create_instruction individually (POST /instructions/{id}/
            # accept-staged) detaches only that instruction from the shared draft
            # while leaving the draft in `draft` status. Once every instruction has
            # been accepted the draft is an empty husk — status alone would still
            # report it as pending, so the publish pill would nag the user to
            # publish changes that are already live. Gate on live BuildContent rows
            # (not build status or the total_instructions counter) so an emptied
            # draft no longer surfaces as a pending training build.
            for build_obj in candidate_builds:
                content_res = await db.execute(
                    select(BuildContent.instruction_id)
                    .where(BuildContent.build_id == build_obj.id)
                )
                content_ids = {str(cid) for (cid,) in content_res.all()}
                if not content_ids:
                    continue
                pending_build = PendingTrainingBuildSchema(
                    id=str(build_obj.id),
                    status=build_obj.status,
                    total_instructions=len(content_ids),
                )
                break

        # Review state per row, read from the instruction itself — the same
        # sources the chat cards and the agent's Instructions page use. Membership
        # in the newest draft says nothing here: every training message gets its
        # own draft, each draft is a copy of ALL of main, and accepting publishes
        # a NEW build while the draft keeps its rows.
        instructions = await self._summary_instruction_states(
            db, organization, current_user, instructions, created_here, builds_of,
        )

        # 7) Agent Lists this conversation wrote to (submit_<list> calls run as
        # the submit_list gateway). One item per list; the chat card keeps the
        # per-record detail.
        from app.models.agent_list import AgentList
        from app.models.data_source import DataSource
        from app.services.report_summary_lists import aggregate_list_submissions

        list_res = await db.execute(
            select(ToolExecution, Completion.id.label("completion_id"))
            .options(lazyload("*"), defer(ToolExecution.result_json))
            .join(CompletionBlock, CompletionBlock.tool_execution_id == ToolExecution.id)
            .join(Completion, Completion.id == CompletionBlock.completion_id)
            .where(
                Completion.report_id == report_id,
                ToolExecution.status == "success",
                ToolExecution.tool_name == "submit_list",
            )
            .order_by(CompletionBlock.created_at.asc())
            # What was built stays on the Summary after a rewind removes the
            # turn that built it (rewind keeps queries, lists, instructions).
            .execution_options(include_rewound=True)
        )
        list_rows = list_res.all()
        await hydrate_tool_results_for_ui(db, [row.ToolExecution for row in list_rows])
        lists = aggregate_list_submissions(
            (row.ToolExecution.id, row.completion_id, row.ToolExecution.result_json)
            for row in list_rows
        )
        if lists:
            # Current name, and drop lists deleted since — their link would 404.
            live = {
                str(l.id): l for l in (await db.execute(
                    select(AgentList).where(
                        AgentList.id.in_([i.list_id for i in lists]),
                        AgentList.deleted_at.is_(None),
                    )
                )).scalars().all()
            }
            lists = [i for i in lists if i.list_id in live]
            agent_names = {
                str(ds_id): name for ds_id, name in (await db.execute(
                    select(DataSource.id, DataSource.name).where(
                        DataSource.id.in_([str(live[i.list_id].data_source_id) for i in lists])
                    )
                )).all()
            }
            for item in lists:
                lst = live[item.list_id]
                item.list_name = lst.name
                item.data_source_id = str(lst.data_source_id)
                item.agent_name = agent_names.get(item.data_source_id)

        # Sub-agents: one row per delegated child across the report's recent waves.
        sub_agents: list = []
        try:
            from app.services.sub_agent_service import sub_agent_service
            data = await sub_agent_service.list_for_report(db, report_id, limit_waves=20)
            for w in data.get("waves") or []:
                for r in w.get("sub_agents") or []:
                    sub_agents.append({
                        "sub_agent_id": r["sub_agent_id"], "wave_id": w["id"], "wave_status": w["status"],
                        "message_id": r.get("parent_completion_id"), "title": r.get("title"),
                        "status": r.get("status"), "outcome": r.get("outcome"), "confidence": r.get("confidence"),
                        "summary": r.get("summary"), "steps_used": r.get("steps_used"),
                        "tokens": r.get("tokens"), "model": r.get("model"), "profile": r.get("profile"),
                        "started_at": r.get("started_at"), "finished_at": r.get("finished_at"),
                        "child_execution_id": r.get("child_execution_id"),
                    })
        except Exception:
            logger.debug("summary: sub-agents unavailable", exc_info=True)

        return {
            "queries": queries,
            "instructions": instructions,
            "lists": lists,
            "sub_agents": sub_agents,
            "pending_training_build": pending_build.model_dump() if pending_build else None,
        }

    async def _summary_instruction_states(
        self, db: AsyncSession, organization, current_user, instructions,
        created_here: set, builds_of: dict,
    ) -> list:
        """Set ``state`` on each summary row and drop rows with nothing to say.

        - pending: a create from this conversation that still exists and never
          went live, or an instruction with a live review change — the same
          sweep that puts the dot on the agent's Instructions page. (The sweep
          alone misses a create in an org that has no main build yet, i.e. one
          whose first instructions come from this training session.)
        - rejected: a create whose instruction was deleted before it ever went
          live (rejecting a create deletes it), or an edit whose only recorded
          verdicts on this conversation's builds are rejects.
        - accepted: everything else that is still around.

        A deleted instruction that was live at some point (accepted, then
        deleted later — or an existing one this conversation only edited) is
        dropped: whatever happened to it, it was not this conversation's verdict.
        """
        if not instructions:
            return instructions
        from app.models.instruction import Instruction
        from app.models.instruction_build import InstructionBuild
        from app.models.build_content import BuildContent
        from app.services.instruction_service import (
            InstructionService, SETTLED_HUNK_KEY, VOIDED_HUNK_KEY,
        )

        ids = [i.instruction_id for i in instructions]
        rows = {
            str(r.id): r for r in (await db.execute(
                select(Instruction.id, Instruction.title, Instruction.category, Instruction.deleted_at)
                .where(Instruction.id.in_(ids), Instruction.organization_id == str(organization.id))
            )).all()
        }
        live_ids = [iid for iid, r in rows.items() if r.deleted_at is None]
        gone_ids = [iid for iid in ids if iid not in live_ids]

        pending_ids: set = set()
        if live_ids:
            pending_ids = {str(i) for i in await InstructionService().get_pending_change_instruction_ids(
                db, organization, current_user, candidate_ids=live_ids, verify=False,
            )}

        # Ever published = carried by a build that went live.
        created_ids = [iid for iid in ids if iid in created_here]
        was_live: set = set()
        if created_ids:
            was_live = {str(i) for (i,) in (await db.execute(
                select(BuildContent.instruction_id).distinct()
                .join(InstructionBuild, InstructionBuild.id == BuildContent.build_id)
                .where(
                    BuildContent.instruction_id.in_(created_ids),
                    InstructionBuild.organization_id == str(organization.id),
                    or_(InstructionBuild.is_main.is_(True), InstructionBuild.status == "approved"),
                )
            )).all()}

        # Per-hunk verdicts recorded on this conversation's builds (the rows of
        # build.rejected_hunks carry `action` — see InstructionService.build_verdict).
        verdict_build_ids = {b for iid in live_ids if iid not in pending_ids for b in builds_of.get(iid, ())}
        hunk_rows: dict = {}
        if verdict_build_ids:
            for bid, rejected_hunks in (await db.execute(
                select(InstructionBuild.id, InstructionBuild.rejected_hunks)
                .where(InstructionBuild.id.in_(list(verdict_build_ids)))
            )).all():
                hunk_rows[str(bid)] = rejected_hunks or []

        out = []
        for item in instructions:
            iid = item.instruction_id
            row = rows.get(iid)
            if iid in gone_ids:
                if iid not in created_here or iid in was_live:
                    continue
                item.state = "rejected"
            elif iid in pending_ids or (iid in created_here and iid not in was_live):
                item.state = "pending"
            else:
                actions = {
                    r.get("action")
                    for bid in builds_of.get(iid, ())
                    for r in hunk_rows.get(bid, [])
                    if r.get("instruction_id") == iid
                    and r.get("key") not in (SETTLED_HUNK_KEY, VOIDED_HUNK_KEY)
                }
                item.state = "rejected" if "reject" in actions and "accept" not in actions else "accepted"
            if row is not None:
                item.title = row.title or item.title
                item.category = row.category or item.category
            out.append(item)
        return out
