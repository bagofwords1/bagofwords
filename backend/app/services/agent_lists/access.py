"""Access rules for lists: they follow the owning agent (DataSource).

view   -> any user who can VIEW the agent (org grant, resource grant, or the
          agent is public within the org)
manage -> any user who can MANAGE the agent (org grant or resource grant; the
          agent's owner holds a manage grant)

Mirrors ``requires_resource_permission`` so route checks and runtime checks
(tool registration, bow.<agent>.lists tables) can never disagree.
"""
from typing import Iterable, List, Set

from sqlalchemy import select

from app.core.permission_resolver import FULL_ADMIN, resolve_permissions
from app.models.data_source import DataSource


async def _resolved(db, user, organization):
    return await resolve_permissions(db, str(user.id), str(organization.id))


def _allowed(resolved, ds: DataSource, permission: str) -> bool:
    if FULL_ADMIN in resolved.org_permissions:
        return True
    if resolved.has_org_permission(permission):
        return True
    if resolved.has_resource_permission("data_source", str(ds.id), permission):
        return True
    if permission == "view" and getattr(ds, "is_public", False):
        return True
    return False


async def can_access_agent(db, user, organization, ds: DataSource, permission: str) -> bool:
    if user is None or organization is None or ds is None:
        return False
    if str(ds.organization_id) != str(organization.id):
        return False
    return _allowed(await _resolved(db, user, organization), ds, permission)


async def can_submit_to_list(db, user, organization, ds: DataSource, agent_list) -> bool:
    """Agent submissions follow the edit rule (MANAGE on the agent) unless the
    list opts in to submissions from anyone who can use (VIEW) the agent."""
    if await can_access_agent(db, user, organization, ds, "manage"):
        return True
    return bool(getattr(agent_list, "allow_viewer_submissions", False)) and await can_access_agent(
        db, user, organization, ds, "view"
    )


async def viewable_agent_ids(db, user, organization, data_source_ids: Iterable[str]) -> Set[str]:
    """Subset of ``data_source_ids`` the user may view (org-scoped)."""
    ids: List[str] = [str(i) for i in data_source_ids if i]
    if not ids or user is None or organization is None:
        return set()
    rows = (await db.execute(
        select(DataSource).where(
            DataSource.id.in_(ids),
            DataSource.organization_id == str(organization.id),
        )
    )).scalars().all()
    resolved = await _resolved(db, user, organization)
    return {str(ds.id) for ds in rows if _allowed(resolved, ds, "view")}


async def report_list_scope_ids(db, user, organization, report) -> set[str]:
    """Agents whose lists a report's runs may write to: the agents attached to
    the report plus, for a folder-scoped report, every agent in the folder
    branches this user can see. Both the ``submit_<list>`` registry and the
    ``submit_list`` gateway use this, so the tool a run is offered is always
    one the gateway accepts.

    Folder agents are resolved at run time (agent_focus_common), never stored
    as report attachments, so reading only the attachment table left a
    folder-only report with no list tools. Access to each agent is still
    checked by the caller (``viewable_agent_ids`` / ``can_submit_to_list``).
    """
    from fastapi import HTTPException

    from app.models.report import ReportAdditionalFolder
    from app.models.report_data_source_association import report_data_source_association
    from app.services.folder_service import training_curator_only, visible_branch

    if report is None or user is None or organization is None:
        return set()
    report_id = str(report.id)
    scope = {str(r[0]) for r in (await db.execute(
        select(report_data_source_association.c.data_source_id)
        .where(report_data_source_association.c.report_id == report_id)
    )).all()}
    primary = getattr(report, "agent_folder_id", None)
    if not primary:
        return scope
    # Read the extra folders here rather than through the relationship: the
    # gateway runs on its own session, where the report object is detached.
    folder_ids = [primary, *sorted(str(r[0]) for r in (await db.execute(
        select(ReportAdditionalFolder.folder_id).where(ReportAdditionalFolder.report_id == report_id)
    )).all())]
    branch: set[str] = set()
    mode = getattr(report, "mode", None)
    for fid in folder_ids:
        if await training_curator_only(db, organization.id, str(user.id), fid, mode):
            continue
        try:
            branch |= await visible_branch(db, organization.id, str(user.id), fid)
        except HTTPException:
            continue  # folder deleted or no longer visible to this user
    if branch:
        scope |= {str(i) for i in (await db.execute(
            select(DataSource.id).where(
                DataSource.organization_id == str(organization.id),
                DataSource.folder_id.in_(sorted(branch)),
            )
        )).scalars().all()}
    return scope
