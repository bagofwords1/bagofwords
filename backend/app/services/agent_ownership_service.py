"""Handing an agent (a data source) to a new owner.

``data_sources.owner_user_id`` is more than a label: the resolver gives the
owner ``manage`` on their agent whatever grants say, an agent's "limited
access" folder setting needs an owner who is still an active member, the
owner may switch a connection's query identity, and owning any agent makes a
member a Builder for seat counting. So the owner has to be someone who can
hold all of that, and a change of owner keeps the same invariants creation
does (``DataSourceService.create_data_source``): the owner always holds a
``manage`` grant on the agent beside the ownership itself.

Who may hand an agent over: its owner, or a full admin, so an agent whose
owner left can be recovered. Another manager of the agent may not: ownership
is the one thing a manager grant does not include.

Unlike an automation (``automation_transfer_service``), an agent does not run
as its owner, so the change is immediate and needs no acceptance. The new
owner is told in their inbox. The previous owner keeps ``manage`` through an
ordinary grant, which the new owner can then change or remove; nothing they
could do is taken away by the transfer itself.

The change and its audit row commit together. A seat cap the new owner's
Builder seat would exceed is refused by the seat guard at commit
(``app.core.seats``), and then nothing of the transfer is kept.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError
from app.errors.codes import ErrorCode
from app.models.data_source import DataSource
from app.models.data_source_membership import DataSourceMembership, PRINCIPAL_TYPE_USER
from app.models.organization import Organization
from app.models.resource_grant import ResourceGrant
from app.models.user import User

logger = logging.getLogger(__name__)

AUDIT_ACTION = "data_source.ownership_transferred"


@dataclass
class TransferResult:
    data_source: DataSource
    owner_user_id: str
    previous_owner_user_id: Optional[str]
    changed: bool


async def _is_full_admin(db: AsyncSession, user: User, organization_id: str) -> bool:
    from app.core.permission_resolver import FULL_ADMIN, resolve_permissions

    resolved = await resolve_permissions(db, str(user.id), str(organization_id))
    return FULL_ADMIN in resolved.org_permissions


async def can_own_agent(db: AsyncSession, user: Optional[User], organization_id: str) -> bool:
    """A person who is an active member of the organization.

    Service accounts are refused: they hold no membership, which the folder
    "limited access" rule requires of an agent's owner, and nobody signs in
    as one to look after the agent.
    """
    from app.core.permission_resolver import principal_can_act_in_org

    if user is None or getattr(user, "is_service_account", False):
        return False
    return await principal_can_act_in_org(db, user, str(organization_id))


async def _ensure_manage_grant(db: AsyncSession, data_source: DataSource, user_id: str) -> None:
    """Give ``user_id`` a ``manage`` grant on the agent, keeping any they hold.

    Writes the RBAC grant and the legacy membership row together, as every
    other membership path does (``DataSourceService._create_memberships``).
    """
    grant = (await db.execute(
        select(ResourceGrant).where(
            ResourceGrant.organization_id == str(data_source.organization_id),
            ResourceGrant.resource_type == "data_source",
            ResourceGrant.resource_id == str(data_source.id),
            ResourceGrant.principal_type == PRINCIPAL_TYPE_USER,
            ResourceGrant.principal_id == str(user_id),
            ResourceGrant.deleted_at.is_(None),
        ).order_by(ResourceGrant.created_at)
    )).scalars().first()
    if grant is None:
        db.add(ResourceGrant(
            organization_id=str(data_source.organization_id),
            resource_type="data_source",
            resource_id=str(data_source.id),
            principal_type=PRINCIPAL_TYPE_USER,
            principal_id=str(user_id),
            permissions=["manage"],
        ))
    else:
        perms = grant.permissions if isinstance(grant.permissions, list) else []
        if "manage" not in perms:
            # A new list, so the JSON column registers the change.
            grant.permissions = [*perms, "manage"]

    legacy = (await db.execute(
        select(DataSourceMembership.id).where(
            DataSourceMembership.data_source_id == str(data_source.id),
            DataSourceMembership.principal_type == PRINCIPAL_TYPE_USER,
            DataSourceMembership.principal_id == str(user_id),
        ).limit(1)
    )).scalar_one_or_none()
    if legacy is None:
        db.add(DataSourceMembership(
            data_source_id=str(data_source.id),
            principal_type=PRINCIPAL_TYPE_USER,
            principal_id=str(user_id),
        ))


async def transfer_agent_ownership(
    db: AsyncSession,
    *,
    data_source_id: str,
    new_owner_id: str,
    actor: User,
    organization: Organization,
    request: Optional[Request] = None,
) -> TransferResult:
    org_id = str(organization.id)
    data_source = (await db.execute(
        select(DataSource).where(
            DataSource.id == str(data_source_id),
            DataSource.organization_id == org_id,
            DataSource.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if data_source is None:
        raise AppError.not_found(ErrorCode.DATA_SOURCE_NOT_FOUND, "Agent not found")

    previous = str(data_source.owner_user_id) if data_source.owner_user_id else None
    if previous != str(actor.id) and not await _is_full_admin(db, actor, org_id):
        raise AppError.forbidden(
            ErrorCode.DATA_SOURCE_TRANSFER_FORBIDDEN,
            "Only the agent's owner or an organization admin can transfer it",
        )

    target = await db.get(User, str(new_owner_id))
    if not await can_own_agent(db, target, org_id):
        raise AppError.bad_request(
            ErrorCode.DATA_SOURCE_TRANSFER_INVALID_TARGET,
            "The new owner must be an active member of this organization",
        )
    target_id = str(target.id)

    if previous == target_id:
        return TransferResult(data_source, target_id, previous, changed=False)

    data_source.owner_user_id = target_id
    await _ensure_manage_grant(db, data_source, target_id)
    # Whatever the previous owner could do, they can still do, now through a
    # grant the new owner controls. Someone who already left gets nothing.
    if previous is not None and await can_own_agent(db, await db.get(User, previous), org_id):
        await _ensure_manage_grant(db, data_source, previous)

    from app.ee.audit.service import audit_service

    await audit_service.log(
        db, org_id, AUDIT_ACTION, str(actor.id), "data_source", str(data_source.id),
        details={"from_user_id": previous, "to_user_id": target_id, "name": data_source.name},
        request=request, commit=False, outcome="success",
    )
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    await _notify_new_owner(db, data_source, target_id, actor)
    return TransferResult(data_source, target_id, previous, changed=True)


async def _notify_new_owner(db: AsyncSession, data_source: DataSource, user_id: str, actor: User) -> None:
    try:
        from app.services.inbox_service import inbox_service

        actor_name = actor.name or actor.email or ""
        name = data_source.name
        await inbox_service.notify_users(
            db, organization_id=str(data_source.organization_id), user_ids=[user_id],
            source="share", type="agent_ownership",
            title=f"{actor_name} made you the owner of {name}",
            body=f"You can now manage {name}, its members and its settings.",
            actor_user_id=str(actor.id),
            link=f"/agents/{data_source.id}",
            subject={
                "kind": "data_source", "data_source_id": str(data_source.id),
                "i18n": {"agent": name, "actor": actor_name},
            },
            group_key=f"agent_ownership:{data_source.id}:{user_id}",
        )
    except Exception:
        logger.warning("agent ownership transfer: notification failed", exc_info=True)
