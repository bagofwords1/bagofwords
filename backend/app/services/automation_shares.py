"""Who an automation is shared with: the automation_shares rows, for any kind.

Shared scheduled tasks use these today (automation_type 'scheduled_task');
shared triggers are meant to use them unchanged. Each helper takes the kind
and the automation's id, never a model, so the kinds stay independent.
"""
from __future__ import annotations

from typing import Iterable, Tuple

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.automation_share import AutomationShare
from app.models.group import Group


def _user_groups(user_id, organization_id):
    from app.services.report_service import ReportService
    return ReportService._user_group_ids_subquery(user_id, organization_id)


def granted_ids(automation_type: str, user_id: str, organization_id: str):
    """Subquery: ids of automations of this kind shared with the user directly
    or through one of their groups (membership in the org is checked apart)."""
    return select(AutomationShare.automation_id).where(
        AutomationShare.automation_type == automation_type,
        AutomationShare.organization_id == str(organization_id),
        AutomationShare.deleted_at.is_(None),
        or_(AutomationShare.user_id == str(user_id),
            AutomationShare.group_id.in_(_user_groups(user_id, organization_id))),
    )


async def principals(db: AsyncSession, automation_type: str, automation_id: str) -> Tuple[set, set]:
    """(user ids, group ids) it is shared with."""
    rows = (await db.execute(
        select(AutomationShare.user_id, AutomationShare.group_id).where(
            AutomationShare.automation_type == automation_type,
            AutomationShare.automation_id == str(automation_id),
            AutomationShare.deleted_at.is_(None),
        )
    )).all()
    return ({str(u) for u, _ in rows if u}, {str(g) for _, g in rows if g})


async def replace(db: AsyncSession, automation_type: str, automation_id: str, organization_id: str,
                  user_ids: Iterable[str], group_ids: Iterable[str]) -> None:
    """Make the shares exactly these people and groups (validated by the caller)."""
    existing = list((await db.execute(
        select(AutomationShare).where(
            AutomationShare.automation_type == automation_type,
            AutomationShare.automation_id == str(automation_id),
        )
    )).scalars().all())
    for s in existing:
        await db.delete(s)
    await db.flush()
    for uid in user_ids:
        db.add(AutomationShare(organization_id=str(organization_id), automation_type=automation_type,
                               automation_id=str(automation_id), user_id=str(uid)))
    for gid in group_ids:
        db.add(AutomationShare(organization_id=str(organization_id), automation_type=automation_type,
                               automation_id=str(automation_id), group_id=str(gid)))
    await db.flush()


async def reached_user_ids(db: AsyncSession, automation_type: str, automation_id: str,
                           organization_id: str, visibility: str) -> set:
    """Live members of the organization the automation reaches: everyone for
    'internal', the people and the members of the groups it is shared with
    for 'shared', nobody for anything else."""
    from app.models.group_membership import GroupMembership
    from app.models.membership import Membership

    members = select(Membership.user_id).where(
        Membership.organization_id == str(organization_id),
        Membership.user_id.isnot(None), Membership.deleted_at.is_(None),
    )
    if visibility == "internal":
        return {str(u) for u in (await db.execute(members)).scalars().all()}
    if visibility != "shared":
        return set()
    of_this = (
        AutomationShare.automation_type == automation_type,
        AutomationShare.automation_id == str(automation_id),
        AutomationShare.deleted_at.is_(None),
    )
    direct = select(AutomationShare.user_id).where(*of_this, AutomationShare.user_id.isnot(None))
    via_groups = select(GroupMembership.user_id).join(Group, Group.id == GroupMembership.group_id).where(
        GroupMembership.group_id.in_(select(AutomationShare.group_id).where(
            *of_this, AutomationShare.group_id.isnot(None))),
        GroupMembership.user_id.isnot(None), GroupMembership.deleted_at.is_(None),
        Group.deleted_at.is_(None), Group.organization_id == str(organization_id),
    )
    shared = {str(u) for u in (await db.execute(direct.union(via_groups))).scalars().all()}
    if not shared:
        return set()
    return {str(u) for u in (await db.execute(members.where(Membership.user_id.in_(shared)))).scalars().all()}
