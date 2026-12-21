"""Who may see a file.

`manage_files` is a baseline permission every org member holds, so it only
says "this person may work with files at all" — it says nothing about WHICH
files. Without this module every member could list, download and re-attach any
file in the organization, including uploads sitting in other users' private
reports.

A non-admin may see a file when any of these holds:

1. they uploaded it;
2. it is in the library of an agent (data source) they can access;
3. it is a default file of a project they can view;
4. it is attached to a report whose conversation they can view (owner,
   project collaborator, or the conversation is shared with them);
5. it is embedded in an artifact of a report whose conversation OR artifact
   they can view, and the report's owner can see it by 1-4 — a dashboard
   shared internally shows its embedded images, but not every upload that sits
   in the chat behind it, and an owner cannot grant a file they can't see.

Full admins see every file in the org.

The org-wide listing (`visible_files_clause`) covers 1-3 only: it backs the file
picker, and a file reached through someone else's report is read through that
report (`GET /reports/{id}/files`), not surfaced in the picker.
"""
from __future__ import annotations

from collections.abc import Iterable

from fastapi import HTTPException
from sqlalchemy import String, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.ee.encryption import envelope_marker_expr

from app.core.permission_resolver import (
    FULL_ADMIN,
    get_accessible_data_source_ids,
    resolve_permissions,
)
from app.models.data_source import DataSource
from app.models.data_source_file_association import data_source_file_association
from app.models.file import File, report_file_association
from app.models.organization import Organization
from app.models.project import project_file_association
from app.models.report import Report
from app.models.user import User


async def is_full_admin(db: AsyncSession, user: User, organization: Organization) -> bool:
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    return FULL_ADMIN in resolved.org_permissions


async def _accessible_data_source_ids(
    db: AsyncSession, user: User, organization: Organization
) -> set[str]:
    """Agents the user can open: explicit grants/memberships plus public ones."""
    _, granted = await get_accessible_data_source_ids(db, str(user.id), str(organization.id))
    public = await db.execute(
        select(DataSource.id).where(
            DataSource.organization_id == str(organization.id),
            DataSource.is_public.is_(True),
        )
    )
    return {str(x) for x in granted} | {str(r[0]) for r in public.all()}


async def _visible_project_ids(
    db: AsyncSession, user: User, organization: Organization
) -> list[str]:
    from app.services.project_service import project_service
    return await project_service.get_visible_project_ids(db, user, organization)


def _private_report_files(user: User):
    """Ids of files attached to a report that holds a run private to someone
    other than ``user`` (a personal mailbox's attachments, say)."""
    from app.models.agent_execution import AgentExecution
    from app.services.private_content import hidden_clause

    return (
        select(report_file_association.c.file_id)
        .where(report_file_association.c.report_id.in_(
            select(AgentExecution.report_id).where(
                AgentExecution.report_id.is_not(None), hidden_clause(str(user.id), AgentExecution))
        ))
    )


async def visible_files_clause(
    db: AsyncSession, user: User, organization: Organization
):
    """WHERE clause for the files a user may list (rules 1-3), or None for a
    full admin, who may list every file in the org."""
    from app.services.viewer_data_policy import org_has_company_policy
    if await org_has_company_policy(db, organization.id):
        ordinary = File.source_kind.in_(("upload", "connector"))
    else:
        ordinary = or_(File.source_kind.is_(None), File.source_kind != "artifact_resource")
    if await is_full_admin(db, user, organization):
        # Every file in the org, except those of a conversation that used
        # someone else's private connection (app/services/private_content.py).
        return ordinary & or_(File.user_id == str(user.id), File.id.notin_(_private_report_files(user)))

    conditions = [(File.user_id == str(user.id)) & File.owner_folder_id.is_(None)]

    rights = await resolve_permissions(db, str(user.id), str(organization.id))
    folders = [rid for (kind, rid), perms in rights.resource_permissions.items()
               if kind == "folder" and perms & {"manage_files", "view", "manage"}]
    if folders:
        conditions.append(File.owner_folder_id.in_(folders))

    ds_ids = await _accessible_data_source_ids(db, user, organization)
    if ds_ids:
        conditions.append(File.id.in_(
            select(data_source_file_association.c.file_id).where(
                data_source_file_association.c.data_source_id.in_(ds_ids)
            )
        ))

    project_ids = await _visible_project_ids(db, user, organization)
    if project_ids:
        conditions.append(File.id.in_(
            select(project_file_association.c.file_id).where(
                project_file_association.c.project_id.in_(project_ids)
            )
        ))

    return ordinary & or_(*conditions)


CONVERSATION = ("conversation_visibility",)
CONVERSATION_OR_ARTIFACT = ("conversation_visibility", "artifact_visibility")


async def user_can_view_report(
    db: AsyncSession, user: User, organization: Organization, report: Report,
    surfaces: tuple[str, ...] = CONVERSATION,
) -> bool:
    """Read access to a report for file purposes: its owner, a full admin, or
    anyone the visibility of one of `surfaces` (or the report's project)
    admits. Same rules as the shared-report routes (_check_visibility)."""
    if str(report.organization_id) != str(organization.id):
        return False
    if str(report.user_id) == str(user.id):
        return True
    if await is_full_admin(db, user, organization):
        from app.services import private_content
        if not await private_content.admin_read_blocked(db, report.id, user):
            return True
    from app.services.report_service import ReportService
    checker = ReportService()
    for field in surfaces:
        try:
            await checker._check_visibility(db, report, field, user)
            return True
        except HTTPException:
            continue
    return False


def user_owns_report(user: User, report: Report | None) -> bool:
    """Write access to a report's files: owner only, matching every other
    report mutation (completions, report updates)."""
    return report is not None and str(report.user_id) == str(user.id)


async def _any_viewable_report(
    db: AsyncSession, user: User, organization: Organization, report_ids: Iterable[str],
    surfaces: tuple[str, ...],
) -> bool:
    ids = list({str(r) for r in report_ids if r})
    if not ids:
        return False
    reports = (await db.execute(
        select(Report).options(lazyload("*")).where(
            Report.id.in_(ids),
            Report.organization_id == str(organization.id),
        )
    )).scalars().all()
    for report in reports:
        if await user_can_view_report(db, user, organization, report, surfaces):
            return True
    return False


async def user_can_view_file(
    db: AsyncSession, user: User, organization: Organization, file: File
) -> bool:
    if file is None or str(file.organization_id) != str(organization.id):
        return False
    if file.source_kind == "artifact":
        from app.services.viewer_data_policy import org_has_company_policy
        if await org_has_company_policy(db, organization.id):
            return False
    if file.source_kind == 'artifact_resource':
        return False  # Only artifact-scoped services can authorize/decrypt these bytes.
    # 1. Their own upload.
    if not file.owner_folder_id and str(file.user_id or "") == str(user.id):
        return True
    if await is_full_admin(db, user, organization):
        in_private_report = await db.scalar(
            select(File.id).where(File.id == str(file.id), File.id.in_(_private_report_files(user))))
        if in_private_report is None:
            return True
    if await _reachable_without_embeds(db, user, organization, file):
        return True
    # 5. Embedded in an artifact of a report the user can view.
    return await _embedded_in_viewable_artifact(db, user, organization, file)


async def _reachable_without_embeds(
    db: AsyncSession, user: User, organization: Organization, file: File
) -> bool:
    """Rules 2-4."""
    if file.owner_folder_id:
        rights = await resolve_permissions(db, str(user.id), str(organization.id))
        if any(rights.has_resource_permission("folder", file.owner_folder_id, p) for p in ("view", "manage_files")):
            return True
    # 2. Agent library.
    ds_ids = {str(r[0]) for r in (await db.execute(
        select(data_source_file_association.c.data_source_id).where(
            data_source_file_association.c.file_id == str(file.id)
        )
    )).all()}
    if ds_ids and ds_ids & await _accessible_data_source_ids(db, user, organization):
        return True

    # 3. Project defaults.
    project_ids = {str(r[0]) for r in (await db.execute(
        select(project_file_association.c.project_id).where(
            project_file_association.c.file_id == str(file.id)
        )
    )).all()}
    if project_ids and project_ids & set(await _visible_project_ids(db, user, organization)):
        return True

    # 4. Attached to a report whose conversation the user can view.
    report_ids = [r[0] for r in (await db.execute(
        select(report_file_association.c.report_id).where(
            report_file_association.c.file_id == str(file.id)
        )
    )).all()]
    return await _any_viewable_report(db, user, organization, report_ids, CONVERSATION)


def _embedded_ids(content) -> set[str]:
    """File ids an artifact version embeds: dashboards list them under
    content.files[].id, docs under content.file_ids. Anything else in the
    content (code, markdown text) is not an embed."""
    if not isinstance(content, dict):
        return set()
    ids = {str(f.get("id")) for f in (content.get("files") or []) if isinstance(f, dict)}
    ids |= {str(f) for f in (content.get("file_ids") or []) if isinstance(f, (str, int))}
    return ids


async def revoked_embeds(db: AsyncSession, artifact_ids) -> dict[str, set[str]]:
    """Per artifact: file ids no version of it may share any more.

    edit_artifact's remove_file_ids records ``detached_file_ids`` on the new
    version. A file detached by any version stays revoked for the whole
    artifact (older versions still list it under ``files``) until the latest
    completed version attaches it again.
    """
    from app.models.artifact import ArtifactVersion

    ids = {str(a) for a in artifact_ids or () if a}
    if not ids:
        return {}
    rows = (await db.execute(
        select(ArtifactVersion.artifact_id, ArtifactVersion.version, ArtifactVersion.status, ArtifactVersion.content)
        .where(ArtifactVersion.artifact_id.in_(list(ids)), ArtifactVersion.deleted_at.is_(None))
    )).all()
    detached: dict[str, set[str]] = {}
    latest: dict[str, tuple] = {}
    for artifact_id, version, status, content in rows:
        aid = str(artifact_id)
        if isinstance(content, dict) and content.get("detached_file_ids"):
            detached.setdefault(aid, set()).update(str(f) for f in content.get("detached_file_ids") or [])
        if status == "completed" and (aid not in latest or (version or 0) > latest[aid][0]):
            latest[aid] = (version or 0, content)
    return {
        aid: gone - _embedded_ids(latest.get(aid, (0, {}))[1])
        for aid, gone in detached.items()
    }


async def _embedded_in_viewable_artifact(
    db: AsyncSession, user: User, organization: Organization, file: File
) -> bool:
    """Rule 5. An embed is a delegation by the report's owner: it only extends
    a file the OWNER may already see (rules 1-4) to the report's viewers.
    Artifact content is writable by its owner through several paths (agent
    tools, PATCH /artifacts), so writing someone else's file id into your own
    dashboard must not be a way to read it."""
    from app.models.artifact import ArtifactVersion

    # Cheap prefilter in SQL (the id is a UUID, so a substring match on the
    # serialized JSON is portable across sqlite and postgres), then the real
    # structural check in Python. Only reports someone besides their owner can
    # open are scanned (plus the caller's own), so a request never walks every
    # artifact in the org.
    rows = (await db.execute(
        select(ArtifactVersion.report_id, ArtifactVersion.artifact_id, ArtifactVersion.content)
        .join(Report, Report.id == ArtifactVersion.report_id)
        .where(
            ArtifactVersion.organization_id == str(organization.id),
            or_(
                Report.user_id == str(user.id),
                Report.project_id.isnot(None),
                Report.artifact_visibility.in_(("public", "internal", "shared")),
                Report.conversation_visibility.in_(("public", "internal", "shared")),
            ),
            or_(
                cast(ArtifactVersion.content, String).contains(str(file.id)),
                # An encrypted version (enterprise data_encryption) is opaque to
                # the substring prefilter; let it through to the structural
                # check below, where the ORM has decrypted it.
                envelope_marker_expr(ArtifactVersion.content),
            ),
        )
    )).all()
    embeds = [(str(rid), str(aid)) for rid, aid, content in rows if str(file.id) in _embedded_ids(content)]
    revoked = await revoked_embeds(db, {aid for _, aid in embeds}) if embeds else {}
    report_ids = {rid for rid, aid in embeds if str(file.id) not in revoked.get(aid, set())}
    if not report_ids:
        return False

    reports = (await db.execute(
        select(Report).options(lazyload("*")).where(
            Report.id.in_(report_ids),
            Report.organization_id == str(organization.id),
        )
    )).scalars().all()
    for report in reports:
        if not await user_can_view_report(db, user, organization, report, CONVERSATION_OR_ARTIFACT):
            continue
        owner = await db.get(User, str(report.user_id))
        if owner is not None and await _owner_can_view_file(db, owner, organization, file):
            return True
    return False


async def _owner_can_view_file(
    db: AsyncSession, owner: User, organization: Organization, file: File
) -> bool:
    """Rules 1-4 for the report owner (never rule 5, so embeds can't chain)."""
    if (not file.owner_folder_id and str(file.user_id or "") == str(owner.id)) or await is_full_admin(db, owner, organization):
        return True
    return await _reachable_without_embeds(db, owner, organization, file)


async def get_viewable_file_or_404(
    db: AsyncSession, user: User, organization: Organization, file_id: str
) -> File:
    """Load a file the user may view. 404 (not 403) when they may not, so file
    ids belonging to other users don't leak their existence."""
    file = (await db.execute(
        select(File).where(
            File.id == str(file_id),
            File.organization_id == str(organization.id),
        )
    )).scalar_one_or_none()
    if file is None or not await user_can_view_file(db, user, organization, file):
        raise HTTPException(status_code=404, detail="File not found")
    return file


async def filter_viewable_files(
    db: AsyncSession, user: User, organization: Organization, file_ids: Iterable[str]
) -> list[File]:
    """The subset of `file_ids` the user may view, as File rows (org-scoped)."""
    ids = list({str(f) for f in file_ids if f})
    if not ids:
        return []
    files = (await db.execute(
        select(File).where(
            File.id.in_(ids),
            File.organization_id == str(organization.id),
        )
    )).scalars().all()
    return [f for f in files if await user_can_view_file(db, user, organization, f)]



async def run_principal(db: AsyncSession, user: User | None, report: Report | None) -> User | None:
    """Who an agent run acts as for file access: its user, or — for runs with
    none (schedules, inbound email, external platforms) — the report owner."""
    if user is not None and getattr(user, "id", None):
        return user
    owner_id = getattr(report, "user_id", None) if report is not None else None
    return await db.get(User, str(owner_id)) if owner_id else None


async def run_viewable_file_ids(
    db: AsyncSession,
    *,
    user: User | None,
    report: Report | None,
    organization: Organization | None,
    file_ids: Iterable[str],
) -> set[str]:
    """The subset of `file_ids` an agent run may reference (embed, attach,
    copy out). A file id reaching a tool comes from the model, so it is
    checked against the same rule as the HTTP routes rather than trusted
    because it happens to exist in the org."""
    if organization is None:
        return set()
    principal = await run_principal(db, user, report)
    if principal is None:
        return set()
    files = await filter_viewable_files(db, principal, organization, file_ids)
    return {str(f.id) for f in files}
