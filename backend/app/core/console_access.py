"""Who may open the monitoring console, and over which agents.

Every ``/console/*`` endpoint used to require org-level ``manage_settings``,
which made monitoring an admin-only surface. But the person who most needs to
see an agent's runs, failures and spend is whoever *manages that agent*, so the
gate is two-tier:

* org admins keep the org-wide view — ``manage_settings``, the
  ``full_admin_access`` wildcard, or ``manage_connections`` (org-wide
  data-source governance, the same permission that unlocks the admin
  "show all agents" listing);
* anyone holding ``manage`` on at least one agent gets in, scoped to exactly
  those agents (the same permission that scopes the review feed and the inbox);
* everyone else is denied.

``ConsoleScope`` carries that decision. ``data_source_ids is None`` means
"org-wide, no filtering"; a list means "only these agents". Routes push the
caller's own agent filter through ``scoped_params`` so a scoped manager can
narrow their view but never widen it past their grants.
"""
from typing import List, Optional

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.permission_resolver import (
    assert_principal_belongs_to_org,
    resolve_permissions,
)
from app.dependencies import get_async_db, get_current_organization
from app.models.organization import Organization
from app.models.user import User
from app.schemas.console_schema import MetricsQueryParams
from app.settings.config import settings

# Org permissions that grant the org-wide console. Holding either means the
# caller already governs every agent in the org, so scoping them to a subset
# would only hide data they can reach elsewhere.
CONSOLE_ADMIN_PERMISSIONS = ("manage_settings", "manage_connections")
# Per-agent grant that makes someone an "agent manager" (mirrors review_service
# and inbox_service, so all three surfaces agree on who manages an agent).
AGENT_MANAGE_PERMISSION = "manage"


class ConsoleScope:
    """The agents a console caller may see.

    ``data_source_ids is None`` → org-wide (admin). A list → only those agents.
    """

    __slots__ = ("data_source_ids", "user", "organization", "readable_folders")

    def __init__(self, data_source_ids: Optional[List[str]] = None, user=None, organization=None) -> None:
        self.readable_folders = []
        self.user, self.organization = user, organization
        self.data_source_ids = data_source_ids

    @property
    def is_org_wide(self) -> bool:
        return self.data_source_ids is None

    def resolve_ids(self, requested: Optional[str]) -> Optional[str]:
        """Narrow a caller-supplied comma-separated agent filter to this scope.

        Returns the comma-separated filter the service should apply, or None for
        "no filter" (only possible org-wide). A scoped caller asking exclusively
        for agents they don't manage is a 403 rather than a silent widening —
        returning an empty filter would read as "all agents" downstream.
        """
        req = [ds.strip() for ds in (requested or "").split(",") if ds.strip()]
        if self.data_source_ids is None:
            return ",".join(req) if req else None
        if not req:
            return ",".join(self.data_source_ids)
        allowed = set(self.data_source_ids)
        narrowed = [ds for ds in req if ds in allowed]
        if not narrowed:
            raise HTTPException(
                status_code=403,
                detail="You don't manage any of the requested agents",
            )
        return ",".join(narrowed)

    def scoped_params(self, params: MetricsQueryParams) -> MetricsQueryParams:
        """A copy of ``params`` carrying both the clamped agent filter and the
        scope itself. Always overwrites ``scope_data_source_ids`` so a client
        can't smuggle one in through the query string."""
        scoped = params.model_copy(update={
            "data_source_ids": self.resolve_ids(params.data_source_ids),
            "scope_data_source_ids": (
                None if self.data_source_ids is None else ",".join(self.data_source_ids)
            ),
        })

        scoped._folder_report_ids = self.readable_folders
        scoped._owner_id = str(self.user.id) if self.user is not None and self.data_source_ids is not None else None
        # Who is asking, org-wide callers included: a run private to someone
        # else shows them its metadata only (app/services/private_content.py).
        scoped._viewer_id = str(self.user.id) if self.user is not None else None
        return scoped

    async def assert_report_visible(self, db: AsyncSession, report_id: str) -> None:
        """Guard a per-report drill-down (trace modal, conversation replay).

        All-of-its-agents: a report is visible only when EVERY agent it draws on
        is in scope. A trace replays the whole conversation — generated SQL,
        tool arguments, results — and nothing below the report carries agent
        attribution, so a report that also draws on an agent you don't manage
        cannot be shown without exposing that agent's data. A report with no
        agent at all is likewise not attributable to anything you manage.

        Matches the list filter (see ConsoleService._reports_in_scope), so every
        row a manager can see in the table can also be opened.
        """
        from app.services.folder_monitoring import historic_folder_reports, can_open
        from sqlalchemy.orm import lazyload
        from app.models.report import Report
        report = await db.scalar(select(Report).options(lazyload("*")).where(Report.id == report_id, Report.id.in_(historic_folder_reports())))
        if report:
            if (self.user and report.organization_id == self.organization.id and
                    await can_open(db, report, self.user, self.organization, self.data_source_ids)):
                return
            raise HTTPException(403, "Trace unavailable")
        if self.is_org_wide:
            return
        from app.services.folder_monitoring import reports_in_scope
        visible = await db.scalar(
            select(Report.id).where(Report.id == report_id, Report.id.in_(reports_in_scope(self.data_source_ids)))
        )
        if visible is None:
            raise HTTPException(
                status_code=403,
                detail="You don't manage every agent behind this report",
            )

    async def visible_run_ids(self, db: AsyncSession, report_id: str) -> Optional[set]:
        """The runs of a report this caller may open, or None for all of them.

        A scoped manager sees the report's runs up to (not including) the first
        one that reached an agent they don't manage; see
        folder_monitoring.visible_runs. Folder reports additionally need the
        folder gate (``can_open``) on the report as a whole.
        """
        if self.is_org_wide:
            from app.services.folder_monitoring import historic_folder_reports, can_open
            from sqlalchemy.orm import lazyload
            from app.models.report import Report
            report = await db.scalar(select(Report).options(lazyload("*")).where(
                Report.id == report_id, Report.id.in_(historic_folder_reports())))
            if report and not (self.user and report.organization_id == self.organization.id and
                               await can_open(db, report, self.user, self.organization, None)):
                return set()
            return None
        from app.services.folder_monitoring import historic_folder_reports, can_open, visible_runs
        from app.models.agent_execution import AgentExecution
        from app.models.report import Report
        from sqlalchemy.orm import lazyload
        report = await db.scalar(select(Report).options(lazyload("*")).where(
            Report.id == report_id, Report.id.in_(historic_folder_reports())))
        if report and not (self.user and report.organization_id == self.organization.id and
                           await can_open(db, report, self.user, self.organization, self.data_source_ids)):
            return set()
        return set(await db.scalars(select(AgentExecution.id).where(
            AgentExecution.report_id == report_id,
            AgentExecution.id.in_(visible_runs(self.data_source_ids)),
        )))

    async def assert_report_partly_visible(self, db: AsyncSession, report_id: str) -> Optional[set]:
        """Gate the conversation replay: at least one run must be visible.
        Returns the visible run ids (None = all) for the caller to filter by."""
        runs = await self.visible_run_ids(db, report_id)
        if runs is not None and not runs:
            raise HTTPException(status_code=403, detail="Trace unavailable")
        return runs

    async def assert_run_visible(self, db: AsyncSession, execution_id: str, report_id: str) -> None:
        """Gate a single run's drill-down (its trace, its context snapshots)."""
        runs = await self.visible_run_ids(db, report_id)
        if runs is not None and str(execution_id) not in {str(r) for r in runs}:
            raise HTTPException(status_code=403, detail="Trace unavailable")


async def console_identity(
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(current_user),
) -> ConsoleScope:
    """Console gate + scope resolution, used in place of ``@requires_permission``.

    Replays the membership/verification checks the permission decorator does,
    then answers the console's own question: org-wide, a specific set of agents,
    or 403.
    """
    scope, resolved = await _resolve_console_access(db, organization, user)

    # Console routes skip ``@requires_permission``, which is what normally
    # publishes the code-visibility decision; without it the serializers
    # default to deny and redact code from every trace, even for admins.
    # Set here, not in resolve_console_scope: that one also runs inside agent
    # and query execution, where this request-scoped flag must not be touched.
    from app.core.code_visibility import set_code_visibility, can_view_code
    set_code_visibility(can_view_code(resolved))
    return scope


async def trace_identity(
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    user: User = Depends(current_user),
) -> ConsoleScope:
    """Only for trace routes which project protected query history on the server."""
    from app.core.code_visibility import set_code_visibility, can_view_code
    scope, resolved = await _resolve_console_access(db, organization, user, projected_trace=True)
    set_code_visibility(can_view_code(resolved))
    return scope


async def console_scope(scope: ConsoleScope = Depends(console_identity), db: AsyncSession = Depends(get_async_db)) -> ConsoleScope:
    from app.services.folder_monitoring import readable_reports
    scope.readable_folders = await readable_reports(db, scope.organization, scope.user, scope.data_source_ids)
    return scope


async def resolve_console_scope(db: AsyncSession, organization: Organization, user: User) -> ConsoleScope:
    """Authenticated scope shared by HTTP and built-in source execution."""
    scope, _ = await _resolve_console_access(db, organization, user)
    return scope


def _managed_agent_ids(resolved) -> list:
    return sorted(
        rid
        for (rtype, rid), perms in resolved.resource_permissions.items()
        if rtype == "data_source" and AGENT_MANAGE_PERMISSION in perms
    )


async def passes_org_gates(db: AsyncSession, organization: Organization, user: User) -> bool:
    """The organization's gates resolve_console_scope applies before asking
    about monitoring access: company-content withholding, email
    verification, membership."""
    if getattr(organization, "withhold_unverified_company_content", False) is True:
        return False
    if not user.is_verified and settings.bow_config.features.verify_emails:
        return False
    try:
        await assert_principal_belongs_to_org(db, user, organization.id)
    except HTTPException:
        return False
    return True


async def has_console_access(db: AsyncSession, organization: Organization, user: User) -> bool:
    """Whether resolve_console_scope would admit this user, asked without its
    side effects: no audit entry and no commit for a user who has none. For
    callers that only decide what to show (bow_client.monitoring_hint)."""
    if not await passes_org_gates(db, organization, user):
        return False
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    return any(resolved.has_org_permission(p) for p in CONSOLE_ADMIN_PERMISSIONS) or bool(_managed_agent_ids(resolved))


async def can_view_report_trace(db: AsyncSession, organization: Organization, user: User, report_id: str) -> bool:
    """Whether the report page should offer ``user`` the agent trace of report ``report_id``.

    Mirrors the trace routes (``trace_identity`` + the report gates of
    ``ConsoleScope``) without their side effects: no access-denied audit entry
    for the many readers who manage no agent. Folder conversations follow
    ``folder_monitoring.can_open`` (author, or folder access plus managing every
    agent it used); a pinned-agent report needs every pinned agent managed,
    unless it is the viewer's own.
    """
    if not user.is_verified and settings.bow_config.features.verify_emails:
        return False
    try:
        await assert_principal_belongs_to_org(db, user, organization.id)
    except HTTPException:
        return False
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    if any(resolved.has_org_permission(p) for p in CONSOLE_ADMIN_PERMISSIONS):
        managed = None
    else:
        ids = _managed_agent_ids(resolved)
        if not ids:
            return False
        from app.services.folder_monitoring import ScopeIds
        managed = ScopeIds(ids, owner_id=user.id)

    from sqlalchemy.orm import lazyload
    from app.services.folder_monitoring import historic_folder_reports, can_open
    from app.models.report import Report
    from app.models.report_data_source_association import report_data_source_association as pins
    report = await db.scalar(select(Report).options(lazyload("*")).where(
        Report.id == report_id, Report.organization_id == organization.id))
    if report is None:
        return False
    is_folder = await db.scalar(select(Report.id).where(
        Report.id == report.id, Report.id.in_(historic_folder_reports())))
    if is_folder:
        return await can_open(db, report, user, organization, managed)
    if managed is None or (report.user_id and str(report.user_id) == str(user.id)):
        return True
    # Every pinned agent, live or not: the trace route counts them all.
    pinned = {str(i) for i in await db.scalars(
        select(pins.c.data_source_id).where(pins.c.report_id == report.id))}
    return bool(pinned) and pinned <= set(managed)


async def training_history_scope(db, organization, user):
    """Model trainers can curate scoped history without gaining console access."""
    scope, _ = await _resolve_console_access(db, organization, user, training_history=True)
    return scope


async def _resolve_console_access(db: AsyncSession, organization: Organization, user: User, *, projected_trace=False, training_history=False):
    if not projected_trace and getattr(organization, "withhold_unverified_company_content", False) is True:
        raise HTTPException(status_code=403, detail="Stored session monitoring unavailable")
    if not user.is_verified and settings.bow_config.features.verify_emails:
        raise HTTPException(status_code=403, detail="User is not verified")
    await assert_principal_belongs_to_org(db, user, organization.id)

    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    if any(resolved.has_org_permission(p) for p in CONSOLE_ADMIN_PERMISSIONS):
        return ConsoleScope(None, user, organization), resolved

    managed = _managed_agent_ids(resolved)
    from app.services.model_training import access
    if training_history and access.enabled(organization.settings):
        managed = sorted(set(managed) | {
            rid for (kind, rid), grants in resolved.resource_permissions.items()
            if kind == "data_source" and "train_models" in grants
        })
    if not managed:
        from app.core.permissions_decorator import _audit_access_denied
        await _audit_access_denied(
            db, user, organization, CONSOLE_ADMIN_PERMISSIONS[0], "console"
        )
        raise HTTPException(status_code=403, detail="Permission denied")
    from app.services.folder_monitoring import ScopeIds
    return ConsoleScope(ScopeIds(managed, owner_id=user.id), user, organization), resolved
