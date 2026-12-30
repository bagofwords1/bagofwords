"""Secrets: who may create, edit and use one, and which a run gets.

A secret (app/models/secret.py) is personal or the organization's.

Personal
  Every member keeps their own, with no permission. Only its owner sees,
  edits or uses it.

Organization
  create_secrets   organization permission: make a secret. The creator gets
                   ``manage`` on it.
  manage_secrets   organization permission: edit and share every organization
                   secret (implies create).
  manage / use     per-secret grants to a user, group or role (``secret`` in
                   core/permissions_registry). ``manage`` implies ``use``.
  is_org_wide      every member may use it, with no grant.

Nobody reads a value back: not its owner, not an admin. It can be replaced or
deleted. The only reader is the agent runtime (app/ai/secrets.py), for the
person the run belongs to.

Which secrets a run gets (``usable_for``): the person's own, then the
organization secrets they may use. A personal secret wins over an organization
secret of the same name.
"""
from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy import delete as sa_delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.secret import SCOPE_ORG, SCOPE_PERSONAL, Secret, SecretUse
from app.schemas.secret_schema import (
    MySecrets, SecretAccess, SecretCreate, SecretGrant, SecretPrincipal, SecretSchema,
    SecretUpdate, SecretUseSchema, SharedSecretSchema,
)

logger = logging.getLogger(__name__)

RESOURCE = "secret"
USE = "use"
MANAGE = "manage"
PRINCIPALS = ("user", "group", "role")
CREATE_SECRETS = "create_secrets"
MANAGE_SECRETS = "manage_secrets"

# What the agent writes and an environment variable can be called.
NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
# Names a run's environment must keep for itself.
RESERVED_NAMES = frozenset({
    "PATH", "HOME", "USER", "SHELL", "PWD", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL",
    "PYTHONPATH", "PYTHONHOME", "LD_PRELOAD", "LD_LIBRARY_PATH", "IFS",
})
MAX_PER_NAMESPACE = 200


def normalize_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", (name or "").strip()).strip("_").upper()
    if not cleaned or not NAME_RE.match(cleaned) or cleaned in RESERVED_NAMES or cleaned.startswith("BOW_"):
        raise AppError.bad_request(
            ErrorCode.SECRET_NAME_INVALID,
            "Use capital letters, digits and underscores, starting with a letter, e.g. STRIPE_API_KEY.",
        )
    return cleaned


class SecretService:

    # ── permissions ──────────────────────────────────────────────────────

    async def _resolved(self, db: AsyncSession, organization, user):
        from app.core.permission_resolver import resolve_permissions
        return await resolve_permissions(db, str(user.id), str(organization.id))

    async def can_create_org(self, db: AsyncSession, organization, user) -> bool:
        return (await self._resolved(db, organization, user)).has_org_permission(CREATE_SECRETS)

    def _can_manage(self, resolved, user, secret: Secret) -> bool:
        if secret.scope == SCOPE_PERSONAL:
            return str(secret.owner_user_id) == str(user.id)
        return resolved.has_resource_permission(RESOURCE, str(secret.id), MANAGE)

    async def require_manage(self, db: AsyncSession, organization, user, secret: Secret) -> None:
        if not self._can_manage(await self._resolved(db, organization, user), user, secret):
            # A personal secret of someone else does not exist for the caller.
            if secret.scope == SCOPE_PERSONAL:
                raise AppError.not_found(ErrorCode.SECRET_NOT_FOUND, "Secret not found.")
            raise AppError.forbidden(ErrorCode.SECRET_FORBIDDEN, "You cannot change this secret.")

    # ── reads ────────────────────────────────────────────────────────────

    async def get(self, db: AsyncSession, organization, secret_id: Optional[str]) -> Optional[Secret]:
        if not secret_id:
            return None
        rows = await db.execute(select(Secret).where(
            Secret.id == str(secret_id), Secret.organization_id == str(organization.id)))
        return rows.scalars().one_or_none()

    async def require(self, db: AsyncSession, organization, secret_id: str) -> Secret:
        secret = await self.get(db, organization, secret_id)
        if secret is None:
            raise AppError.not_found(ErrorCode.SECRET_NOT_FOUND, "Secret not found.")
        return secret

    async def _user_names(self, db: AsyncSession, user_ids: Sequence[Optional[str]]) -> Dict[str, str]:
        from app.models.user import User
        ids = sorted({str(i) for i in user_ids if i})
        if not ids:
            return {}
        rows = await db.execute(select(User.id, User.name, User.email).where(User.id.in_(ids)))
        return {str(uid): (name or email or "") for uid, name, email in rows.all()}

    def _schema(self, secret: Secret, names: Dict[str, str], *, can_manage: bool,
                shared_with: Optional[List[str]] = None) -> SecretSchema:
        return SecretSchema(
            id=str(secret.id), scope=secret.scope, name=secret.name, description=secret.description,
            is_org_wide=bool(secret.is_org_wide), owner_user_id=secret.owner_user_id,
            owner_name=names.get(str(secret.owner_user_id)) if secret.owner_user_id else None,
            value_updated_at=secret.value_updated_at,
            value_updated_by_name=names.get(str(secret.value_updated_by_user_id)) if secret.value_updated_by_user_id else None,
            last_used_at=secret.last_used_at, created_at=secret.created_at, can_manage=can_manage,
            shared_with=shared_with or [],
        )

    async def to_schema(self, db: AsyncSession, secret: Secret, *, can_manage: bool) -> SecretSchema:
        names = await self._user_names(db, [secret.owner_user_id, secret.value_updated_by_user_id])
        return self._schema(secret, names, can_manage=can_manage)

    async def _org_secrets(self, db: AsyncSession, organization) -> List[Secret]:
        rows = await db.execute(
            select(Secret).where(Secret.organization_id == str(organization.id), Secret.scope == SCOPE_ORG)
            .order_by(func.lower(Secret.name)))
        return list(rows.scalars().all())

    async def _personal_secrets(self, db: AsyncSession, organization, user) -> List[Secret]:
        rows = await db.execute(
            select(Secret).where(
                Secret.organization_id == str(organization.id), Secret.scope == SCOPE_PERSONAL,
                Secret.owner_user_id == str(user.id),
            ).order_by(func.lower(Secret.name)))
        return list(rows.scalars().all())

    async def _grants(self, db: AsyncSession, organization, secret_ids: Sequence[str]) -> Dict[str, list]:
        from app.models.resource_grant import ResourceGrant
        ids = [str(i) for i in secret_ids]
        if not ids:
            return {}
        rows = await db.execute(select(ResourceGrant).where(
            ResourceGrant.organization_id == str(organization.id),
            ResourceGrant.resource_type == RESOURCE,
            ResourceGrant.resource_id.in_(ids),
            ResourceGrant.deleted_at.is_(None),
            ResourceGrant.principal_type.in_(PRINCIPALS),
        ))
        out: Dict[str, list] = {}
        for grant in rows.scalars().all():
            if grant.permissions:
                out.setdefault(str(grant.resource_id), []).append(grant)
        return out

    async def _principal_names(self, db: AsyncSession, grants: Sequence) -> Dict[Tuple[str, str], str]:
        from app.models.group import Group
        from app.models.role import Role
        names: Dict[Tuple[str, str], str] = {}
        by_type: Dict[str, List[str]] = {}
        for g in grants:
            by_type.setdefault(g.principal_type, []).append(str(g.principal_id))
        for uid, name in (await self._user_names(db, by_type.get("user", []))).items():
            names[("user", uid)] = name
        if by_type.get("group"):
            for gid, name in (await db.execute(
                    select(Group.id, Group.name).where(Group.id.in_(by_type["group"])))).all():
                names[("group", str(gid))] = name
        if by_type.get("role"):
            for rid, name in (await db.execute(
                    select(Role.id, Role.name).where(Role.id.in_(by_type["role"])))).all():
                names[("role", str(rid))] = name
        return names

    async def list_org(self, db: AsyncSession, organization, user) -> List[SecretSchema]:
        """The organization secrets the caller can edit."""
        resolved = await self._resolved(db, organization, user)
        secrets = [s for s in await self._org_secrets(db, organization) if self._can_manage(resolved, user, s)]
        grants = await self._grants(db, organization, [s.id for s in secrets])
        principal_names = await self._principal_names(db, [g for gs in grants.values() for g in gs])
        user_names = await self._user_names(
            db, [i for s in secrets for i in (s.owner_user_id, s.value_updated_by_user_id)])
        out = []
        for s in secrets:
            shared = sorted(
                {principal_names.get((g.principal_type, str(g.principal_id)), "")
                 for g in grants.get(str(s.id), [])
                 if not (g.principal_type == "user" and str(g.principal_id) == str(s.owner_user_id))} - {""},
                key=str.lower)
            out.append(self._schema(s, user_names, can_manage=True, shared_with=shared))
        return out

    async def _my_principals(self, db: AsyncSession, organization, user) -> Tuple[set, set]:
        """(group ids, role ids) the person holds in the organization."""
        from sqlalchemy import and_
        from app.models.group import Group
        from app.models.group_membership import GroupMembership
        from app.models.role_assignment import RoleAssignment
        org_id, user_id = str(organization.id), str(user.id)
        groups = {str(r[0]) for r in (await db.execute(
            select(GroupMembership.group_id).join(Group, Group.id == GroupMembership.group_id).where(
                GroupMembership.user_id == user_id, GroupMembership.deleted_at.is_(None),
                Group.deleted_at.is_(None), Group.organization_id == org_id))).all()}
        conditions = [and_(RoleAssignment.principal_type == "user", RoleAssignment.principal_id == user_id)]
        if groups:
            conditions.append(and_(RoleAssignment.principal_type == "group",
                                   RoleAssignment.principal_id.in_(groups)))
        roles = {str(r[0]) for r in (await db.execute(
            select(RoleAssignment.role_id).where(
                or_(*conditions), RoleAssignment.organization_id == org_id,
                RoleAssignment.deleted_at.is_(None)))).all()}
        return groups, roles

    async def _usable_org(self, db: AsyncSession, organization, user) -> List[Secret]:
        resolved = await self._resolved(db, organization, user)
        return [
            s for s in await self._org_secrets(db, organization)
            if s.is_org_wide or resolved.has_resource_permission(RESOURCE, str(s.id), USE)
        ]

    async def mine(self, db: AsyncSession, organization, user) -> MySecrets:
        """What a person's profile shows: their own secrets, and the
        organization's they may use."""
        personal = await self._personal_secrets(db, organization, user)
        own_names = {s.name for s in personal}
        usable = await self._usable_org(db, organization, user)
        grants = await self._grants(db, organization, [s.id for s in usable])
        principal_names = await self._principal_names(db, [g for gs in grants.values() for g in gs])
        groups, roles = await self._my_principals(db, organization, user)
        shared: List[SharedSecretSchema] = []
        for s in usable:
            via, via_name = "admin", None
            if s.is_org_wide:
                via = "everyone"
            else:
                mine_grants = grants.get(str(s.id), [])
                direct = [g for g in mine_grants if g.principal_type == "user" and str(g.principal_id) == str(user.id)]
                by_group = [g for g in mine_grants if g.principal_type == "group" and str(g.principal_id) in groups]
                by_role = [g for g in mine_grants if g.principal_type == "role" and str(g.principal_id) in roles]
                if direct:
                    # Its creator, or someone handed `manage`, runs it; the
                    # rest were given it to use.
                    via = "admin" if any(MANAGE in (g.permissions or []) for g in direct) else "direct"
                elif by_group:
                    via, via_name = "group", principal_names.get(("group", str(by_group[0].principal_id)))
                elif by_role:
                    via, via_name = "role", principal_names.get(("role", str(by_role[0].principal_id)))
            shared.append(SharedSecretSchema(
                id=str(s.id), name=s.name, description=s.description, via=via, via_name=via_name,
                shadowed=s.name in own_names,
            ))
        names = await self._user_names(db, [str(user.id)])
        return MySecrets(
            personal=[self._schema(s, names, can_manage=True) for s in personal],
            shared=shared,
            can_create_org=await self.can_create_org(db, organization, user),
        )

    async def usable_for(self, db: AsyncSession, organization, user) -> List[Secret]:
        """The secrets a run of this person gets, one per name: their own
        first, then the organization's they may use."""
        by_name: Dict[str, Secret] = {}
        for s in await self._usable_org(db, organization, user):
            by_name[s.name] = s
        for s in await self._personal_secrets(db, organization, user):
            by_name[s.name] = s
        return sorted(by_name.values(), key=lambda s: s.name)

    # ── writes ───────────────────────────────────────────────────────────

    @staticmethod
    def _scope_key(scope: str, user) -> str:
        return "org" if scope == SCOPE_ORG else str(user.id)

    async def _name_taken(self, db: AsyncSession, organization, scope_key: str, name: str,
                          except_id: Optional[str] = None) -> bool:
        stmt = select(Secret.id).where(
            Secret.organization_id == str(organization.id), Secret.scope_key == scope_key, Secret.name == name)
        if except_id:
            stmt = stmt.where(Secret.id != str(except_id))
        return (await db.execute(stmt.limit(1))).first() is not None

    @staticmethod
    def _clean_value(value: str) -> str:
        # A pasted key usually carries a trailing newline; inner whitespace is kept.
        cleaned = (value or "").strip("\r\n")
        if not cleaned.strip():
            raise AppError.bad_request(ErrorCode.SECRET_VALUE_INVALID, "Enter a value.")
        if "\x00" in cleaned:
            raise AppError.bad_request(ErrorCode.SECRET_VALUE_INVALID, "The value cannot contain a null character.")
        return cleaned

    async def create(self, db: AsyncSession, organization, user, data: SecretCreate) -> Secret:
        scope = data.scope
        if scope == SCOPE_ORG and not await self.can_create_org(db, organization, user):
            raise AppError.forbidden(ErrorCode.SECRET_FORBIDDEN, "You cannot create organization secrets.")
        name = normalize_name(data.name)
        scope_key = self._scope_key(scope, user)
        if await self._name_taken(db, organization, scope_key, name):
            raise AppError.conflict(ErrorCode.SECRET_NAME_TAKEN, "A secret with this name already exists.")
        count = (await db.execute(select(func.count(Secret.id)).where(
            Secret.organization_id == str(organization.id), Secret.scope_key == scope_key))).scalar() or 0
        if count >= MAX_PER_NAMESPACE:
            raise AppError.bad_request(ErrorCode.SECRET_VALUE_INVALID,
                                       f"At most {MAX_PER_NAMESPACE} secrets can be kept here.")
        secret = Secret(
            organization_id=str(organization.id), scope=scope, scope_key=scope_key,
            owner_user_id=str(user.id), name=name, description=(data.description or "").strip() or None,
            is_org_wide=bool(data.is_org_wide) if scope == SCOPE_ORG else False,
        )
        secret.set_value(self._clean_value(data.value), str(user.id))
        db.add(secret)
        await db.flush()
        if scope == SCOPE_ORG:
            from app.core.permission_resolver import invalidate_rbac_memo
            from app.models.resource_grant import ResourceGrant
            db.add(ResourceGrant(
                organization_id=str(organization.id), resource_type=RESOURCE, resource_id=str(secret.id),
                principal_type="user", principal_id=str(user.id), permissions=[MANAGE],
            ))
            await db.flush()
            invalidate_rbac_memo(db, str(user.id), str(organization.id))
        await db.commit()
        return await self.require(db, organization, secret.id)

    async def update(self, db: AsyncSession, organization, user, secret: Secret, data: SecretUpdate) -> Secret:
        await self.require_manage(db, organization, user, secret)
        fields = data.model_dump(exclude_unset=True)
        if fields.get("name") is not None:
            name = normalize_name(fields["name"])
            if name != secret.name:
                if await self._name_taken(db, organization, secret.scope_key, name, except_id=secret.id):
                    raise AppError.conflict(ErrorCode.SECRET_NAME_TAKEN, "A secret with this name already exists.")
                secret.name = name
        if "description" in fields:
            secret.description = (fields["description"] or "").strip() or None
        if fields.get("is_org_wide") is not None and secret.scope == SCOPE_ORG:
            secret.is_org_wide = bool(fields["is_org_wide"])
        if fields.get("value") is not None:
            secret.set_value(self._clean_value(fields["value"]), str(user.id))
        db.add(secret)
        await db.commit()
        return await self.require(db, organization, secret.id)

    async def delete(self, db: AsyncSession, organization, user, secret: Secret) -> None:
        from app.models.resource_grant import ResourceGrant
        await self.require_manage(db, organization, user, secret)
        await db.execute(sa_delete(ResourceGrant).where(
            ResourceGrant.resource_type == RESOURCE, ResourceGrant.resource_id == str(secret.id)))
        # A real delete: the ciphertext goes with the row. The use log stays.
        await db.execute(sa_delete(Secret).where(Secret.id == str(secret.id)))
        await db.commit()

    # ── access (organization secrets) ────────────────────────────────────

    @staticmethod
    def _require_org(secret: Secret) -> None:
        if secret.scope != SCOPE_ORG:
            raise AppError.bad_request(ErrorCode.SECRET_ACCESS_INVALID, "A personal secret cannot be shared.")

    async def get_access(self, db: AsyncSession, organization, secret: Secret) -> SecretAccess:
        self._require_org(secret)
        grants = (await self._grants(db, organization, [secret.id])).get(str(secret.id), [])
        names = await self._principal_names(db, grants)
        out = [
            SecretGrant(
                principal_type=g.principal_type, principal_id=str(g.principal_id),
                permission=MANAGE if MANAGE in (g.permissions or []) else USE,
                name=names.get((g.principal_type, str(g.principal_id))),
            )
            for g in grants
        ]
        owner = str(secret.owner_user_id or "")
        out.sort(key=lambda g: (
            not (g.principal_type == "user" and g.principal_id == owner),
            g.permission != MANAGE, g.principal_type, (g.name or "").lower()))
        return SecretAccess(is_org_wide=bool(secret.is_org_wide), grants=out)

    async def access_candidates(self, db: AsyncSession, organization) -> List[SecretPrincipal]:
        """The organization's people, groups and roles, for the share picker.
        Only a secret's managers read this (the route checks)."""
        from app.models.group import Group
        from app.models.membership import Membership
        from app.models.role import Role
        from app.models.user import User
        org_id = str(organization.id)
        out: List[SecretPrincipal] = []
        users = await db.execute(
            select(User.id, User.name, User.email).join(Membership, Membership.user_id == User.id)
            .where(Membership.organization_id == org_id, Membership.deleted_at.is_(None)))
        for uid, name, email in users.all():
            out.append(SecretPrincipal(principal_type="user", principal_id=str(uid), name=name or email or str(uid)))
        groups = await db.execute(
            select(Group.id, Group.name).where(Group.organization_id == org_id, Group.deleted_at.is_(None)))
        for gid, name in groups.all():
            out.append(SecretPrincipal(principal_type="group", principal_id=str(gid), name=name or str(gid)))
        roles = await db.execute(select(Role.id, Role.name).where(
            or_(Role.organization_id == org_id, Role.organization_id.is_(None)), Role.deleted_at.is_(None)))
        for rid, name in roles.all():
            out.append(SecretPrincipal(principal_type="role", principal_id=str(rid), name=name or str(rid)))
        order = {"role": 0, "group": 1, "user": 2}
        out.sort(key=lambda p: (order[p.principal_type], p.name.lower()))
        return out

    async def set_access(self, db: AsyncSession, organization, user, secret: Secret,
                         grants: Sequence[SecretGrant]) -> SecretAccess:
        """Replace who may use or edit the secret. Its creator keeps
        ``manage``: a secret nobody can edit could not be fixed or deleted."""
        from app.core.permission_resolver import invalidate_rbac_memo
        from app.models.resource_grant import ResourceGrant
        from app.services.rbac_service import principals_in_org
        self._require_org(secret)
        await self.require_manage(db, organization, user, secret)

        wanted: Dict[tuple, str] = {}
        for g in grants:
            wanted[(g.principal_type, str(g.principal_id))] = g.permission
        for principal_type in PRINCIPALS:
            ids = [pid for (ptype, pid) in wanted if ptype == principal_type]
            if ids and set(ids) - await principals_in_org(db, str(organization.id), principal_type, ids):
                raise AppError(ErrorCode.SECRET_ACCESS_INVALID,
                               "A person, group or role is not in this organization.", status_code=404)
        if secret.owner_user_id:
            wanted[("user", str(secret.owner_user_id))] = MANAGE

        rows = await db.execute(select(ResourceGrant).where(
            ResourceGrant.resource_type == RESOURCE, ResourceGrant.resource_id == str(secret.id),
            ResourceGrant.principal_type.in_(PRINCIPALS)))
        existing = {(g.principal_type, str(g.principal_id)): g for g in rows.scalars().all()}
        touched_users = set()
        for key, grant in existing.items():
            if key not in wanted:
                await db.delete(grant)
                if key[0] == "user":
                    touched_users.add(key[1])
        for key, permission in wanted.items():
            grant = existing.get(key)
            if grant is None:
                db.add(ResourceGrant(
                    organization_id=str(organization.id), resource_type=RESOURCE, resource_id=str(secret.id),
                    principal_type=key[0], principal_id=key[1], permissions=[permission],
                ))
            elif grant.deleted_at is not None or list(grant.permissions or []) != [permission]:
                grant.deleted_at = None
                grant.permissions = [permission]
                db.add(grant)
            else:
                continue
            if key[0] == "user":
                touched_users.add(key[1])
        await db.commit()
        for uid in touched_users:
            invalidate_rbac_memo(db, uid, str(organization.id))
        return await self.get_access(db, organization, secret)

    # ── use log ──────────────────────────────────────────────────────────

    async def uses(self, db: AsyncSession, organization, secret: Secret, limit: int = 50) -> List[SecretUseSchema]:
        rows = await db.execute(
            select(SecretUse).where(
                SecretUse.organization_id == str(organization.id), SecretUse.secret_id == str(secret.id))
            .order_by(SecretUse.created_at.desc()).limit(max(1, min(int(limit), 200))))
        uses = list(rows.scalars().all())
        names = await self._user_names(db, [u.user_id for u in uses])
        return [
            SecretUseSchema(
                id=str(u.id), user_name=names.get(str(u.user_id)) if u.user_id else None,
                tool_name=u.tool_name, channel=u.channel, target=u.target, report_id=u.report_id,
                created_at=u.created_at,
            )
            for u in uses
        ]


secret_service = SecretService()
