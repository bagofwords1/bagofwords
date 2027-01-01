"""
RBAC service — CRUD for roles, groups, role assignments, and resource grants.
"""
import logging
from typing import List, Optional
from sqlalchemy import select, and_, or_, delete, func, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from fastapi import HTTPException

from app.models.role import Role
from app.models.group import Group
from app.models.group_membership import GroupMembership
from app.models.role_assignment import RoleAssignment
from app.models.resource_grant import ResourceGrant
from app.models.user import User  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (oauth_account, user, user_connection_credentials, user_data_source_credentials)
from app.models.membership import Membership
from app.core.permission_resolver import (
    assert_full_admin_exists, resolve_permissions, invalidate_rbac_memo, FULL_ADMIN, GROUP_MANAGER_PERMISSION,
)
from app.core.permissions_registry import APP_USER_ROLE, WORKSPACE_ACCESS
from app.errors import AppError, ErrorCode
from app.schemas.rbac_schema import (
    RoleCreate, RoleUpdate, RoleSchema, RoleResourceGrantInput, RoleResourceGrantOutput,
    GroupCreate, GroupUpdate, GroupSchema, GroupMemberSchema,
    RoleAssignmentCreate, RoleAssignmentSchema,
    ResourceGrantCreate, ResourceGrantUpdate, ResourceGrantSchema, GROUP_RESOURCE_TYPE,
    LLM_PROVIDER_RESOURCE_TYPE, DEDICATED_GRANT_RESOURCE_TYPES,
)

logger = logging.getLogger(__name__)

# Built-in system roles an enterprise org may customize by materializing an
# editable per-org override (see RBACService._materialize_system_role_override).
# `member` and `app_user`; `admin` stays locked, since editing it carries
# full-admin lockout risk.
CUSTOMIZABLE_SYSTEM_ROLES = frozenset({"member", APP_USER_ROLE})

# Names reserved for the built-in roles: a custom role may not take one, so the
# built-ins (and their per-org overrides) stay unambiguous in the UI and in the
# unique (organization_id, name) index.
RESERVED_ROLE_NAMES = frozenset({"member", "admin", APP_USER_ROLE})

# What makes an app user an app user: the role never carries the workspace (nor
# full admin, which includes it). Granting either would turn every app user of
# the org into a workspace member while their membership still says app_user;
# the way to give one person the workspace is to change their role.
APP_USER_FORBIDDEN_PERMISSIONS = frozenset({WORKSPACE_ACCESS, FULL_ADMIN})


async def assert_name_available(
    db: AsyncSession, model, org_id: str, name: str, taken: ErrorCode, exclude_id: Optional[str] = None,
) -> None:
    """409 when another live ``model`` row of the organization has this name,
    ignoring case: names that differ only in case look the same in a picker.

    The organization row stays locked until the caller commits (Postgres), so
    two requests cannot both find the name free."""
    from app.models.organization import Organization

    # key_share: do not block inserts that only reference the organization.
    await db.execute(select(Organization.id).where(Organization.id == org_id).with_for_update(key_share=True))
    stmt = select(model.id).where(
        model.organization_id == org_id,
        func.lower(model.name) == name.lower(),
        model.deleted_at.is_(None),
    )
    if exclude_id is not None:
        stmt = stmt.where(model.id != exclude_id)
    if (await db.execute(stmt.limit(1))).first() is not None:
        raise AppError.conflict(taken, f"The name '{name}' is already taken", name=name)


async def principals_in_org(db: AsyncSession, org_id: str, principal_type: str, principal_ids) -> set:
    """The subset of ``principal_ids`` that belong to the organization.

    - ``user``: a live membership, or a service account of the organization.
    - ``group``: a live group of the organization.
    - ``role``: a role of the organization, or a built-in (system) role.
    - ``membership``: a membership row (pending invite) of the organization.
    """
    ids = [str(p) for p in (principal_ids or []) if p]
    if not ids:
        return set()
    org_id = str(org_id)
    if principal_type == "user":
        from app.models.service_account import ServiceAccount
        members = await db.execute(
            select(Membership.user_id).where(
                Membership.user_id.in_(ids),
                Membership.organization_id == org_id,
                Membership.deleted_at.is_(None),
            )
        )
        accounts = await db.execute(
            select(ServiceAccount.user_id).where(
                ServiceAccount.user_id.in_(ids),
                ServiceAccount.organization_id == org_id,
                ServiceAccount.deleted_at.is_(None),
            )
        )
        return {str(r[0]) for r in members.all()} | {str(r[0]) for r in accounts.all()}
    if principal_type == "group":
        stmt = select(Group.id).where(
            Group.id.in_(ids), Group.organization_id == org_id, Group.deleted_at.is_(None),
        )
    elif principal_type == "role":
        stmt = select(Role.id).where(
            Role.id.in_(ids),
            or_(Role.organization_id == org_id, Role.organization_id.is_(None)),
            Role.deleted_at.is_(None),
        )
    elif principal_type == "membership":
        stmt = select(Membership.id).where(
            Membership.id.in_(ids), Membership.organization_id == org_id, Membership.deleted_at.is_(None),
        )
    else:
        return set()
    return {str(r[0]) for r in (await db.execute(stmt)).all()}


async def assert_principal_in_org(db: AsyncSession, org_id: str, principal_type: str, principal_id: str) -> None:
    """404 unless the principal belongs to the organization."""
    if str(principal_id) not in await principals_in_org(db, org_id, principal_type, [principal_id]):
        raise HTTPException(status_code=404, detail=f"{str(principal_type).capitalize()} not found")


async def delete_grants_on(db: AsyncSession, org_id: str, resource_type: str, resource_id: str) -> None:
    """Remove every grant on one resource, in the caller's transaction: grants
    name their resource by type and id, with no foreign key to clear them."""
    await db.execute(delete(ResourceGrant).where(
        ResourceGrant.organization_id == str(org_id),
        ResourceGrant.resource_type == resource_type,
        ResourceGrant.resource_id == str(resource_id),
    ).execution_options(synchronize_session=False))


def _refuse_group_grant(grant) -> None:
    """Group-manager grants change only through promote/demote, and provider
    manager grants only through the LLM provider's managers routes."""
    if grant.resource_type == GROUP_RESOURCE_TYPE:
        raise HTTPException(status_code=422, detail="Group managers are set on the group itself")
    if grant.resource_type == LLM_PROVIDER_RESOURCE_TYPE:
        raise HTTPException(status_code=422, detail="Provider managers are set on the LLM provider itself")


class RBACService:

    # ── Escalation guard ─────────────────────────────────────────────────

    async def _assert_can_grant(
        self, db: AsyncSession, org_id: str, actor_id: Optional[str], *,
        permissions=(), resource_grants=(), action: str, folder_requires_manage: bool = True,
    ) -> None:
        """Deny granting anything the acting user does not already hold.

        ``manage_members`` lets a delegate manage people, not mint privileges:
        a non-full-admin may only grant org permissions and resource grants
        that are a subset of their own effective permissions. ``actor_id=None``
        means an internal/system caller and skips the check.

        ``folder_requires_manage`` (default) demands `manage` on any folder the
        grant touches, the rule for org-wide delegates who share folders. A
        group manager passes ``False``: they add people to a group whose
        folder access they already hold, so each permission is checked at the
        level the group carries it ("Can query" stays "Can query").
        """
        from app.models.folder import Folder

        folders = [g for g in resource_grants if g.resource_type == "folder"]
        if folders:
            ids = {g.resource_id for g in folders}
            existing = set(await db.scalars(select(Folder.id).where(
                Folder.organization_id == org_id, Folder.deleted_at.is_(None), Folder.id.in_(ids)
            )))
            if existing != ids:
                raise HTTPException(403, "Folder unavailable")
            from app.core.permissions_registry import RESOURCE_PERMISSIONS
            if any(not g.permissions or set(g.permissions) - set(RESOURCE_PERMISSIONS["folder"]) for g in folders):
                raise HTTPException(422, "Invalid folder access level")
        if actor_id is None:
            return
        resolved = await resolve_permissions(db, actor_id, org_id)
        if FULL_ADMIN in resolved.org_permissions:
            return
        missing = sorted({p for p in permissions if not resolved.has_org_permission(p)})
        for g in resource_grants:
            if (folder_requires_manage and g.resource_type == "folder"
                    and not resolved.has_resource_permission("folder", g.resource_id, "manage")):
                missing.append("folder.manage")
            for p in g.permissions or []:
                if not resolved.has_resource_permission(g.resource_type, g.resource_id, p):
                    missing.append(f"{g.resource_type}:{g.resource_id}:{p}")
        if missing:
            await self._deny(db, org_id, actor_id, action, {"missing_permissions": missing})
            raise HTTPException(
                status_code=403,
                detail="You cannot grant permissions you do not hold",
            )

    async def _assert_not_self(
        self, db: AsyncSession, org_id: str, actor_id: Optional[str], target_user_id: Optional[str],
        *, action: str,
    ) -> None:
        """Non-full-admins may not change their own roles or group memberships."""
        if actor_id is None or target_user_id != actor_id:
            return
        resolved = await resolve_permissions(db, actor_id, org_id)
        if FULL_ADMIN in resolved.org_permissions:
            return
        await self._deny(db, org_id, actor_id, action, {"reason": "self_grant"})
        raise HTTPException(status_code=403, detail="You cannot change your own access")

    async def _deny(self, db: AsyncSession, org_id: str, actor_id: str, action: str, details: dict) -> None:
        try:
            from app.ee.audit.service import audit_service
            await audit_service.log(
                db=db, organization_id=org_id, action=f"{action}.denied",
                user_id=actor_id, resource_type="rbac", details=details,
            )
        except Exception:
            logger.debug("Failed to audit denied RBAC grant", exc_info=True)

    async def _group_role_permissions(self, db: AsyncSession, org_id: str, group_id: str) -> set:
        result = await db.execute(
            select(Role.permissions)
            .join(RoleAssignment, RoleAssignment.role_id == Role.id)
            .where(
                RoleAssignment.organization_id == org_id,
                RoleAssignment.principal_type == "group",
                RoleAssignment.principal_id == group_id,
                RoleAssignment.deleted_at.is_(None),
                Role.deleted_at.is_(None),
            )
        )
        perms: set = set()
        for row in result.scalars().all():
            perms.update(row or [])
        return perms

    async def _group_resource_grants(self, db: AsyncSession, org_id: str, group_id: str) -> list:
        result = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.organization_id == org_id,
                ResourceGrant.principal_type == "group",
                ResourceGrant.principal_id == group_id,
                ResourceGrant.deleted_at.is_(None),
            )
        )
        return list(result.scalars().all())

    # ── Roles ────────────────────────────────────────────────────────────

    async def list_roles(self, db: AsyncSession, org_id: str, include_system: bool = True, actor_id: Optional[str] = None) -> List[RoleSchema]:
        conditions = [Role.deleted_at.is_(None)]
        if include_system:
            conditions.append(
                or_(Role.organization_id == org_id, Role.organization_id.is_(None))
            )
        else:
            conditions.append(Role.organization_id == org_id)

        result = await db.execute(select(Role).where(*conditions).order_by(Role.is_system.desc(), Role.name))
        roles = list(result.scalars().all())
        # Hide a global system row that this org has overridden with an editable
        # copy, so the member role appears exactly once (the editable override),
        # not twice. Keyed on the override's base name, not on display name.
        overridden = {
            r.overrides_system_role for r in roles if r.overrides_system_role
        }
        if overridden:
            roles = [
                r for r in roles
                if not (r.is_system and r.organization_id is None and r.name in overridden)
            ]
        # Bulk fetch role-scoped resource grants
        role_ids = [r.id for r in roles]
        grants_by_role = await self._fetch_role_grants(db, role_ids)
        if actor_id and any(g.resource_type == "folder" for grants in grants_by_role.values() for g in grants):
            rights = await resolve_permissions(db, actor_id, org_id)
            for grants in grants_by_role.values():
                grants[:] = [g for g in grants if g.resource_type != "folder"
                             or rights.has_resource_permission("folder", g.resource_id, "manage")]
        return [self._role_to_schema(r, grants_by_role.get(r.id, [])) for r in roles]


    @staticmethod
    def _validate_permissions(permissions) -> list:
        """Reject permission strings the registry does not define.

        Roles previously took the caller's list verbatim into a JSON column, so
        a typo ("mange_members") produced a role that silently granted nothing
        and looked correct in the editor. Validating here makes the registry an
        enforced contract rather than a naming convention.
        """
        from app.core.permissions_registry import ALL_PERMISSIONS

        perms = list(permissions or [])
        valid = ALL_PERMISSIONS | {FULL_ADMIN}
        unknown = sorted({p for p in perms if p not in valid})
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown permission(s): {', '.join(unknown)}",
            )
        return perms

    @staticmethod
    async def _flush_name(db: AsyncSession, name: str, taken: ErrorCode) -> None:
        """Write a new name now; the unique (organization_id, name) constraint
        covers writers that skip ``assert_name_available`` (directory sync)."""
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise AppError.conflict(taken, f"The name '{name}' is already taken", name=name) from None

    @staticmethod
    def _assert_role_name_allowed(name: str) -> None:
        if (name or "").strip().lower() in RESERVED_ROLE_NAMES:
            raise HTTPException(
                status_code=422,
                detail=f"'{name}' is a reserved built-in role name",
            )

    async def create_role(
        self, db: AsyncSession, org_id: str, data: RoleCreate, actor_id: Optional[str] = None,
    ) -> RoleSchema:
        self._assert_role_name_allowed(data.name)
        await self._assert_can_grant(
            db, org_id, actor_id, permissions=data.permissions or [],
            resource_grants=data.resource_grants or [], action="role.create",
        )
        await assert_name_available(db, Role, org_id, data.name, ErrorCode.ROLE_NAME_TAKEN)
        role = Role(
            organization_id=org_id,
            name=data.name,
            description=data.description,
            permissions=self._validate_permissions(data.permissions),
            is_system=False,
        )
        db.add(role)
        await self._flush_name(db, data.name, ErrorCode.ROLE_NAME_TAKEN)
        await self._sync_role_grants(db, org_id, role.id, data.resource_grants or [])
        await db.commit()
        await db.refresh(role)
        grants = (await self._fetch_role_grants(db, [role.id])).get(role.id, [])
        return self._role_to_schema(role, grants)

    async def update_role(
        self, db: AsyncSession, org_id: str, role_id: str, data: RoleUpdate,
        actor_id: Optional[str] = None,
    ) -> RoleSchema:
        role = await self._get_role(db, org_id, role_id)

        # Escalation guard runs first, before any materialization side effect:
        # a forbidden edit must not leave a freshly-created override behind.
        await self._assert_can_grant(
            db, org_id, actor_id, permissions=data.permissions or [],
            resource_grants=data.resource_grants or [], action="role.update",
        )

        builtin = role.overrides_system_role or (role.name if role.is_system else None)
        if builtin == APP_USER_ROLE and data.permissions is not None:
            forbidden = sorted(APP_USER_FORBIDDEN_PERMISSIONS & set(data.permissions))
            if forbidden:
                raise AppError.bad_request(
                    ErrorCode.ROLE_APP_USER_NO_WORKSPACE,
                    f"The app_user role cannot grant: {', '.join(forbidden)}. "
                    "Change a person's role to give them the workspace.",
                )

        if role.is_system:
            # Only the built-in `member` and `app_user` roles are customizable.
            # Editing one materializes a per-org editable override and applies
            # the edit to that copy; `admin` stays locked.
            if role.name not in CUSTOMIZABLE_SYSTEM_ROLES:
                raise HTTPException(status_code=403, detail="Cannot modify system roles")
            role = await self._materialize_system_role_override(db, org_id, role)
            role_id = role.id

        # Reject unknown strings before the lockout check reasons about them.
        if data.permissions is not None:
            self._validate_permissions(data.permissions)

        # If removing full_admin_access, check lockout
        if data.permissions is not None:
            had_full_admin = isinstance(role.permissions, list) and FULL_ADMIN in role.permissions
            will_have_full_admin = FULL_ADMIN in data.permissions
            if had_full_admin and not will_have_full_admin:
                await assert_full_admin_exists(db, org_id, exclude_role_id=role_id)

        # An override of a built-in role keeps its canonical name, so the legacy
        # resolver net and the provisioning paths keep resolving it by name;
        # only permissions and description are customizable.
        if data.name is not None and not role.overrides_system_role and data.name != role.name:
            if data.name.lower() != role.name.lower():
                self._assert_role_name_allowed(data.name)
            await assert_name_available(
                db, Role, org_id, data.name, ErrorCode.ROLE_NAME_TAKEN, exclude_id=role.id)
            role.name = data.name
            await self._flush_name(db, data.name, ErrorCode.ROLE_NAME_TAKEN)
        if data.description is not None:
            role.description = data.description
        if data.permissions is not None:
            role.permissions = self._validate_permissions(data.permissions)
            flag_modified(role, "permissions")

        if data.resource_grants is not None:
            previous = (await self._fetch_role_grants(db, [role.id])).get(role.id, [])
            await self._assert_can_grant(db, org_id, actor_id, resource_grants=[
                grant for grant in previous if grant.resource_type == "folder"
            ], action="role.update")
            await self._sync_role_grants(db, org_id, role.id, data.resource_grants)

        await db.commit()
        await db.refresh(role)
        grants = (await self._fetch_role_grants(db, [role.id])).get(role.id, [])
        return self._role_to_schema(role, grants)

    async def _materialize_system_role_override(
        self, db: AsyncSession, org_id: str, system_role: Role,
    ) -> Role:
        """Return this org's editable override of a built-in system role,
        creating it on first use.

        The global system row (``organization_id IS NULL``) is shared by every
        org and must never be edited in place. Instead the first edit copies it
        into an org-scoped, ``is_system=False`` row tagged with
        ``overrides_system_role`` and re-points this org's existing assignments
        (users, groups and pending invites alike) from the global row to the
        copy, so the admin's edits reach current members immediately. Idempotent:
        a second edit finds and reuses the existing override. Does NOT commit —
        the caller's transaction commits.
        """
        existing = (await db.execute(
            select(Role).where(
                Role.organization_id == org_id,
                Role.overrides_system_role == system_role.name,
                Role.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if existing is not None:
            return existing

        override = Role(
            organization_id=org_id,
            name=system_role.name,
            description=system_role.description,
            permissions=list(system_role.permissions or []),
            is_system=False,
            overrides_system_role=system_role.name,
        )
        db.add(override)
        await db.flush()

        # Re-point every current assignment of the global row in THIS org to the
        # override. Covers principal_type user/group/membership in one statement.
        await db.execute(
            update(RoleAssignment)
            .where(
                RoleAssignment.organization_id == org_id,
                RoleAssignment.role_id == system_role.id,
                RoleAssignment.deleted_at.is_(None),
            )
            .values(role_id=override.id)
        )
        return override

    async def _sync_role_grants(
        self, db: AsyncSession, org_id: str, role_id: str,
        grants: List[RoleResourceGrantInput],
    ) -> None:
        """Replace all role-scoped resource grants for the given role."""
        # Hard-delete existing role grants for this role (idempotent replace)
        await db.execute(
            delete(ResourceGrant).where(
                ResourceGrant.organization_id == org_id,
                ResourceGrant.principal_type == "role",
                ResourceGrant.principal_id == role_id,
            )
        )
        for g in grants:
            db.add(ResourceGrant(
                organization_id=org_id,
                resource_type=g.resource_type,
                resource_id=g.resource_id,
                principal_type="role",
                principal_id=role_id,
                permissions=list(g.permissions or []),
            ))
        await db.flush()

    async def _fetch_role_grants(
        self, db: AsyncSession, role_ids: List[str],
    ) -> dict:
        """Return {role_id: [RoleResourceGrantOutput, ...]}."""
        if not role_ids:
            return {}
        result = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.principal_type == "role",
                ResourceGrant.principal_id.in_(role_ids),
                ResourceGrant.deleted_at.is_(None),
            )
        )
        out: dict = {}
        for g in result.scalars().all():
            out.setdefault(g.principal_id, []).append(RoleResourceGrantOutput(
                resource_type=g.resource_type,
                resource_id=g.resource_id,
                permissions=list(g.permissions or []),
            ))
        return out

    def _role_to_schema(self, role: Role, grants: List[RoleResourceGrantOutput]) -> RoleSchema:
        # A built-in `member`/`app_user` row is editable (the edit materializes
        # an override) but never deletable; its override is editable but not
        # deletable either (there is no "delete the member role"); every other
        # system role is neither; ordinary custom roles are both.
        is_customizable_builtin = role.is_system and role.name in CUSTOMIZABLE_SYSTEM_ROLES
        is_override = bool(role.overrides_system_role)
        return RoleSchema(
            id=role.id,
            name=role.name,
            description=role.description,
            permissions=list(role.permissions or []),
            resource_grants=grants,
            organization_id=role.organization_id,
            is_system=role.is_system,
            overrides_system_role=role.overrides_system_role,
            is_editable=(not role.is_system) or is_customizable_builtin,
            is_deletable=(not role.is_system) and not is_override,
        )

    async def delete_role(self, db: AsyncSession, org_id: str, role_id: str, actor_id: Optional[str] = None) -> None:
        role = await self._get_role(db, org_id, role_id)
        if role.is_system:
            raise HTTPException(status_code=403, detail="Cannot delete system roles")
        if role.overrides_system_role:
            # A customized built-in (e.g. the member override) can be re-edited
            # but not removed — deleting it would strand this org's assignments.
            raise HTTPException(
                status_code=403,
                detail="Cannot delete a built-in role; edit its permissions instead",
            )

        # If role had full_admin_access, check lockout
        if isinstance(role.permissions, list) and FULL_ADMIN in role.permissions:
            await assert_full_admin_exists(db, org_id, exclude_role_id=role_id)

        previous = (await self._fetch_role_grants(db, [role.id])).get(role.id, [])
        await self._assert_can_grant(db, org_id, actor_id, resource_grants=[
            grant for grant in previous if grant.resource_type == "folder"
        ], action="role.delete")
        # Drop role-scoped resource grants
        await db.execute(
            delete(ResourceGrant).where(
                ResourceGrant.principal_type == "role",
                ResourceGrant.principal_id == role_id,
            )
        )
        await db.delete(role)
        await db.commit()

    async def _get_role(self, db: AsyncSession, org_id: str, role_id: str) -> Role:
        result = await db.execute(
            select(Role).where(
                Role.id == role_id,
                or_(Role.organization_id == org_id, Role.organization_id.is_(None)),
                Role.deleted_at.is_(None),
            )
        )
        role = result.scalar_one_or_none()
        if not role:
            raise HTTPException(status_code=404, detail="Role not found")
        return role

    # ── Groups ───────────────────────────────────────────────────────────

    async def list_groups(self, db: AsyncSession, org_id: str) -> List[GroupSchema]:
        result = await db.execute(
            select(Group)
            .where(Group.organization_id == org_id, Group.deleted_at.is_(None))
            .order_by(Group.name)
        )
        groups = result.scalars().all()
        if not groups:
            return []

        group_ids = [g.id for g in groups]
        memberships_result = await db.execute(
            select(
                GroupMembership.group_id,
                GroupMembership.user_id,
                GroupMembership.membership_id,
            )
            .where(
                GroupMembership.group_id.in_(group_ids),
                GroupMembership.deleted_at.is_(None),
            )
        )
        users_by_group: dict[str, list[str]] = {g.id: [] for g in groups}
        pending_by_group: dict[str, list[str]] = {g.id: [] for g in groups}
        for group_id, user_id, membership_id in memberships_result.all():
            if user_id:
                users_by_group[group_id].append(user_id)
            elif membership_id:
                pending_by_group[group_id].append(membership_id)

        managers_by_group = await self._managers_by_group(db, org_id, groups, users_by_group)

        schemas = []
        for g in groups:
            schema = GroupSchema.model_validate(g)
            schema.manager_user_ids = sorted(managers_by_group.get(g.id, ()))
            schema.member_user_ids = users_by_group[g.id]
            schema.member_membership_ids = pending_by_group[g.id]
            schema.member_count = len(schema.member_user_ids) + len(schema.member_membership_ids)
            schemas.append(schema)
        return schemas

    async def create_group(self, db: AsyncSession, org_id: str, data: GroupCreate) -> GroupSchema:
        await assert_name_available(db, Group, org_id, data.name, ErrorCode.GROUP_NAME_TAKEN)
        group = Group(
            organization_id=org_id,
            name=data.name,
            description=data.description,
        )
        db.add(group)
        await self._flush_name(db, data.name, ErrorCode.GROUP_NAME_TAKEN)
        await db.commit()
        await db.refresh(group)
        schema = GroupSchema.model_validate(group)
        schema.member_count = 0
        return schema

    async def update_group(self, db: AsyncSession, org_id: str, group_id: str, data: GroupUpdate) -> GroupSchema:
        group = await self._get_editable_group(db, org_id, group_id)
        if data.name is not None and data.name != group.name:
            await assert_name_available(
                db, Group, org_id, data.name, ErrorCode.GROUP_NAME_TAKEN, exclude_id=group.id)
            group.name = data.name
            await self._flush_name(db, data.name, ErrorCode.GROUP_NAME_TAKEN)
        if data.description is not None:
            group.description = data.description
        await db.commit()
        await db.refresh(group)
        return GroupSchema.model_validate(group)

    async def delete_group(self, db: AsyncSession, org_id: str, group_id: str) -> None:
        group = await self._get_editable_group(db, org_id, group_id)
        # Dashboard grants go with the group. Their foreign key cascades on
        # Postgres only; SQLite does not enforce it here.
        from sqlalchemy import delete
        from app.models.artifact_release import ArtifactShare
        await db.execute(delete(ArtifactShare).where(ArtifactShare.group_id == group.id))
        await db.execute(delete(ResourceGrant).where(
            ResourceGrant.organization_id == org_id,
            ResourceGrant.resource_type == GROUP_RESOURCE_TYPE,
            ResourceGrant.resource_id == group.id,
        ))
        await db.delete(group)
        await db.commit()

    async def list_group_members(self, db: AsyncSession, org_id: str, group_id: str) -> List[GroupMemberSchema]:
        group = await self._get_group(db, org_id, group_id)
        result = await db.execute(
            select(GroupMembership)
            .options(
                selectinload(GroupMembership.user),
                selectinload(GroupMembership.membership),
            )
            .where(
                GroupMembership.group_id == group_id,
                GroupMembership.deleted_at.is_(None),
            )
        )
        memberships = result.scalars().all()
        managers = (await self._managers_by_group(
            db, org_id, [group], {group_id: [m.user_id for m in memberships if m.user_id]}
        )).get(group_id, set())
        out: List[GroupMemberSchema] = []
        for m in memberships:
            if m.user_id:
                out.append(GroupMemberSchema(
                    user_id=m.user_id,
                    user_name=m.user.name if m.user else None,
                    user_email=m.user.email if m.user else None,
                    pending=False,
                    is_manager=m.user_id in managers,
                ))
            elif m.membership_id:
                out.append(GroupMemberSchema(
                    membership_id=m.membership_id,
                    user_email=m.membership.email if m.membership else None,
                    pending=True,
                ))
        return out

    async def add_group_member(
        self, db: AsyncSession, org_id: str, group_id: str,
        user_id: Optional[str] = None, membership_id: Optional[str] = None,
        actor_id: Optional[str] = None, as_manager: bool = False,
    ) -> None:
        if as_manager:
            await self._get_manageable_group(db, org_id, group_id)
        else:
            await self._get_editable_group(db, org_id, group_id)

        # Joining a group confers its roles and grants — same rule as assigning them.
        await self._assert_not_self(db, org_id, actor_id, user_id, action="group.member_add")
        if actor_id is not None:
            await self._assert_can_grant(
                db, org_id, actor_id,
                permissions=await self._group_role_permissions(db, org_id, group_id),
                resource_grants=await self._group_resource_grants(db, org_id, group_id),
                action="group.member_add", folder_requires_manage=not as_manager,
            )

        if bool(user_id) == bool(membership_id):
            raise HTTPException(status_code=400, detail="Provide exactly one of user_id or membership_id")

        if user_id:
            # Only users with a membership in this org may join its groups.
            member = await db.execute(
                select(Membership.id).where(
                    Membership.organization_id == org_id,
                    Membership.user_id == user_id,
                    Membership.deleted_at.is_(None),
                )
            )
            if member.first() is None:
                raise HTTPException(status_code=404, detail="User not found")
            existing = await db.execute(
                select(GroupMembership).where(
                    GroupMembership.group_id == group_id,
                    GroupMembership.user_id == user_id,
                )
            )
            if existing.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="User is already a member of this group")
            db.add(GroupMembership(group_id=group_id, user_id=user_id))
            # Joining always starts as a member: drop any manager grant left from
            # an earlier membership, whatever path left it behind.
            await self._drop_manager_grant(db, org_id, group_id, user_id)
        else:
            # Pending invite — must be an unregistered membership in this org.
            await self._get_pending_membership(db, org_id, membership_id)
            existing = await db.execute(
                select(GroupMembership).where(
                    GroupMembership.group_id == group_id,
                    GroupMembership.membership_id == membership_id,
                )
            )
            if existing.scalar_one_or_none():
                raise HTTPException(status_code=409, detail="Member is already in this group")
            db.add(GroupMembership(group_id=group_id, membership_id=membership_id))

        await db.commit()

    async def remove_group_member(
        self, db: AsyncSession, org_id: str, group_id: str, principal_id: str,
        actor_id: Optional[str] = None, as_manager: bool = False,
    ) -> None:
        """Remove a group member by either user id or pending membership id.

        A group manager may remove members and leave the group themselves, but
        not remove another manager — only an org admin can, so managers can't
        push each other out.
        """
        if as_manager:
            group = await self._get_manageable_group(db, org_id, group_id)
            if principal_id != actor_id and principal_id in (await self._managers_by_group(
                db, org_id, [group], {group_id: [principal_id]}
            )).get(group_id, set()):
                await self._deny(db, org_id, actor_id, "group.member_remove", {"reason": "target_is_manager"})
                raise AppError.forbidden(
                    ErrorCode.GROUP_MANAGER_PROTECTED,
                    "Only an organization admin can remove a group manager.",
                )
        else:
            await self._get_editable_group(db, org_id, group_id)
        # Locked so a concurrent promotion of this member serializes with the
        # removal (see promote_group_manager).
        result = await db.execute(
            select(GroupMembership).where(
                GroupMembership.group_id == group_id,
                or_(
                    GroupMembership.user_id == principal_id,
                    GroupMembership.membership_id == principal_id,
                ),
            ).with_for_update()
        )
        gm = result.scalar_one_or_none()
        if not gm:
            raise HTTPException(status_code=404, detail="Group membership not found")
        removed_user_id = gm.user_id
        await db.delete(gm)
        if removed_user_id:
            # Managing ends with membership; re-joining later starts as a member.
            await self._drop_manager_grant(db, org_id, group_id, removed_user_id)
        await db.commit()

    # ── Group managers ───────────────────────────────────────────────────

    async def group_admin_mode(
        self, db: AsyncSession, org_id: str, actor_id: str, group_id: str, *, action: str,
        allow_manager: bool = True,
    ) -> bool:
        """Authorize a membership action on one group; return True when the
        actor acts as that group's manager rather than as an org-wide admin.

        Org-wide ``manage_members`` covers every group. Otherwise the actor must
        manage *this* group (``managed_group_ids`` is the source of truth, via
        the resolver). Anything else is a 403, audited.
        """
        resolved = await resolve_permissions(db, actor_id, org_id)
        if resolved.has_org_permission("manage_members"):
            return False
        if allow_manager and GROUP_MANAGER_PERMISSION in resolved.resource_permissions.get(
            (GROUP_RESOURCE_TYPE, str(group_id)), ()
        ):
            return True
        await self._deny(db, org_id, actor_id, action, {"reason": "not_group_manager", "group_id": str(group_id)})
        raise HTTPException(status_code=403, detail="You don't manage this group")

    async def _get_manageable_group(self, db: AsyncSession, org_id: str, group_id: str) -> Group:
        """A group whose membership a group manager may change: hand-managed only."""
        group = await self._get_group(db, org_id, group_id)
        if group.external_provider:
            raise AppError.conflict(
                ErrorCode.GROUP_MANAGED_EXTERNALLY,
                "This group is synced from your identity provider; change its members there.",
            )
        return group

    async def _managers_by_group(self, db: AsyncSession, org_id: str, groups, users_by_group: dict) -> dict:
        """group id → user ids that currently manage it (live members of a
        hand-managed group holding a user-level manager grant)."""
        eligible = {g.id for g in groups if not g.external_provider}
        if not eligible:
            return {}
        rows = (await db.execute(
            select(ResourceGrant.resource_id, ResourceGrant.principal_id, ResourceGrant.permissions).where(
                ResourceGrant.organization_id == org_id,
                ResourceGrant.resource_type == GROUP_RESOURCE_TYPE,
                ResourceGrant.resource_id.in_(eligible),
                ResourceGrant.principal_type == "user",
                ResourceGrant.deleted_at.is_(None),
            )
        )).all()
        out: dict[str, set] = {}
        for gid, uid, perms in rows:
            if isinstance(perms, list) and GROUP_MANAGER_PERMISSION in perms and uid in set(users_by_group.get(gid, ())):
                out.setdefault(gid, set()).add(uid)
        return out

    async def _drop_manager_grant(self, db: AsyncSession, org_id: str, group_id: str, user_id: str) -> None:
        await db.execute(delete(ResourceGrant).where(
            ResourceGrant.organization_id == org_id,
            ResourceGrant.resource_type == GROUP_RESOURCE_TYPE,
            ResourceGrant.resource_id == group_id,
            ResourceGrant.principal_type == "user",
            ResourceGrant.principal_id == user_id,
        ))
        invalidate_rbac_memo(db, user_id, org_id)

    async def promote_group_manager(
        self, db: AsyncSession, org_id: str, group_id: str, user_id: str, actor_id: Optional[str] = None,
        as_manager: bool = False,
    ) -> bool:
        """Make a registered member of a hand-managed group its manager.

        Returns False when they already were (the call is idempotent).

        A manager can admit people to the group, so promoting one is held to the
        same rule as adding a member: the actor must already hold everything the
        group carries (folder grants at `manage` for org-wide delegates, at the
        group's own level for a manager of the group).

        The member row is locked (FOR UPDATE) for the rest of the transaction,
        and ``remove_group_member`` locks the same row, so a promotion and a
        removal of the same person serialize: the grant is either written before
        the removal (which then deletes it) or the promotion finds no member.
        """
        group = await self._get_manageable_group(db, org_id, group_id)
        await self._assert_not_self(db, org_id, actor_id, user_id, action="group.manager_promote")
        if actor_id is not None:
            await self._assert_can_grant(
                db, org_id, actor_id,
                permissions=await self._group_role_permissions(db, org_id, group_id),
                resource_grants=await self._group_resource_grants(db, org_id, group_id),
                action="group.manager_promote", folder_requires_manage=not as_manager,
            )
        is_member = (await db.execute(
            select(GroupMembership.id)
            .join(Membership, and_(
                Membership.user_id == GroupMembership.user_id,
                Membership.organization_id == org_id,
                Membership.deleted_at.is_(None),
            ))
            .where(
                GroupMembership.group_id == group.id,
                GroupMembership.user_id == user_id,
                GroupMembership.deleted_at.is_(None),
            )
            .with_for_update(of=GroupMembership)
        )).first()
        if is_member is None:
            raise AppError(
                ErrorCode.GROUP_MANAGER_NOT_MEMBER,
                "Only registered members of the group can be made managers.",
                status_code=422,
            )
        existing = (await db.execute(select(ResourceGrant).where(
            ResourceGrant.organization_id == org_id,
            ResourceGrant.resource_type == GROUP_RESOURCE_TYPE,
            ResourceGrant.resource_id == group.id,
            ResourceGrant.principal_type == "user",
            ResourceGrant.principal_id == user_id,
            ResourceGrant.deleted_at.is_(None),
        ))).scalar_one_or_none()
        if existing is not None and GROUP_MANAGER_PERMISSION in (existing.permissions or []):
            return False
        if existing is not None:
            existing.permissions = [GROUP_MANAGER_PERMISSION]
            flag_modified(existing, "permissions")
        else:
            db.add(ResourceGrant(
                organization_id=org_id, resource_type=GROUP_RESOURCE_TYPE, resource_id=group.id,
                principal_type="user", principal_id=user_id, permissions=[GROUP_MANAGER_PERMISSION],
            ))
        invalidate_rbac_memo(db, user_id, org_id)
        await db.commit()
        return True

    async def demote_group_manager(self, db: AsyncSession, org_id: str, group_id: str, user_id: str) -> None:
        """Remove the manager role; the person stays a member of the group."""
        await self._get_group(db, org_id, group_id)
        await self._drop_manager_grant(db, org_id, group_id, user_id)
        await db.commit()

    async def _get_pending_membership(self, db: AsyncSession, org_id: str, membership_id: str) -> Membership:
        """Return a pending (unregistered) membership in this org, or 404/400."""
        result = await db.execute(
            select(Membership).where(
                Membership.id == membership_id,
                Membership.organization_id == org_id,
            )
        )
        membership = result.scalar_one_or_none()
        if not membership:
            raise HTTPException(status_code=404, detail="Membership not found")
        if membership.user_id:
            raise HTTPException(
                status_code=400,
                detail="Membership is already registered; use a user principal instead",
            )
        return membership

    async def _get_group(self, db: AsyncSession, org_id: str, group_id: str) -> Group:
        result = await db.execute(
            select(Group).where(
                Group.id == group_id,
                Group.organization_id == org_id,
                Group.deleted_at.is_(None),
            )
        )
        group = result.scalar_one_or_none()
        if not group:
            raise HTTPException(status_code=404, detail="Group not found")
        return group

    async def _get_editable_group(self, db: AsyncSession, org_id: str, group_id: str) -> Group:
        """A group the admin API may change: anything but a SCIM-pushed group.

        The IdP owns a SCIM group's name and members (app/ee/scim/group_service.py);
        a hand edit would be silently undone by the next push. Roles and grants
        on the group stay editable — that is how admins give it access.
        """
        group = await self._get_group(db, org_id, group_id)
        if group.external_provider == "scim":
            raise AppError.conflict(
                ErrorCode.GROUP_MANAGED_BY_SCIM,
                "This group is managed by your identity provider over SCIM; change it there.",
            )
        return group

    # ── Role Assignments ─────────────────────────────────────────────────

    async def list_role_assignments(
        self, db: AsyncSession, org_id: str,
        principal_type: Optional[str] = None,
        principal_id: Optional[str] = None,
    ) -> List[RoleAssignmentSchema]:
        stmt = (
            select(RoleAssignment)
            .options(selectinload(RoleAssignment.role))
            .where(
                RoleAssignment.organization_id == org_id,
                RoleAssignment.deleted_at.is_(None),
            )
        )
        if principal_type:
            stmt = stmt.where(RoleAssignment.principal_type == principal_type)
        if principal_id:
            stmt = stmt.where(RoleAssignment.principal_id == principal_id)

        result = await db.execute(stmt)
        assignments = result.scalars().all()
        return [
            RoleAssignmentSchema(
                id=a.id,
                organization_id=a.organization_id,
                role_id=a.role_id,
                principal_type=a.principal_type,
                principal_id=a.principal_id,
                role=RoleSchema.model_validate(a.role) if a.role else None,
            )
            for a in assignments
        ]

    async def create_role_assignment(
        self, db: AsyncSession, org_id: str, data: RoleAssignmentCreate,
        actor_id: Optional[str] = None,
    ) -> RoleAssignmentSchema:
        # Verify role exists
        role = await self._get_role(db, org_id, data.role_id)

        if data.principal_type == "user":
            await self._assert_not_self(db, org_id, actor_id, data.principal_id, action="role.assign")
        role_grants = (await self._fetch_role_grants(db, [role.id])).get(role.id, [])
        await self._assert_can_grant(
            db, org_id, actor_id, permissions=role.permissions or [],
            resource_grants=role_grants, action="role.assign",
        )

        if data.principal_type not in ("user", "group", "membership"):
            raise HTTPException(status_code=400, detail="Invalid principal_type")

        # A "membership" principal must point at a pending (unregistered)
        # invite in this org. Once the invitee registers the assignment is
        # rewritten to a "user" principal, so a membership principal that
        # already has a user_id is rejected as stale.
        if data.principal_type == "membership":
            await self._get_pending_membership(db, org_id, data.principal_id)
        else:
            # Users and groups must belong to this organization.
            await assert_principal_in_org(db, org_id, data.principal_type, data.principal_id)

        # Check for duplicate
        existing = await db.execute(
            select(RoleAssignment).where(
                RoleAssignment.organization_id == org_id,
                RoleAssignment.role_id == data.role_id,
                RoleAssignment.principal_type == data.principal_type,
                RoleAssignment.principal_id == data.principal_id,
                RoleAssignment.deleted_at.is_(None),
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Role assignment already exists")

        assignment = RoleAssignment(
            organization_id=org_id,
            role_id=data.role_id,
            principal_type=data.principal_type,
            principal_id=data.principal_id,
        )
        db.add(assignment)
        await db.commit()
        if data.principal_type == "user":
            from app.core.permission_resolver import sync_app_user_label
            await sync_app_user_label(db, org_id, str(data.principal_id))
            await db.commit()

        # Re-fetch with eagerly loaded role to avoid lazy-load issues
        result = await db.execute(
            select(RoleAssignment)
            .options(selectinload(RoleAssignment.role))
            .where(RoleAssignment.id == assignment.id)
        )
        assignment = result.scalar_one()
        role = assignment.role
        return RoleAssignmentSchema(
            id=assignment.id,
            organization_id=assignment.organization_id,
            role_id=assignment.role_id,
            principal_type=assignment.principal_type,
            principal_id=assignment.principal_id,
            role=RoleSchema.model_validate(role) if role else None,
        )

    async def delete_role_assignment(self, db: AsyncSession, org_id: str, assignment_id: str, actor_id: Optional[str] = None) -> None:
        result = await db.execute(
            select(RoleAssignment)
            .options(selectinload(RoleAssignment.role))
            .where(
                RoleAssignment.id == assignment_id,
                RoleAssignment.organization_id == org_id,
                RoleAssignment.deleted_at.is_(None),
            )
        )
        assignment = result.scalar_one_or_none()
        if not assignment:
            raise HTTPException(status_code=404, detail="Role assignment not found")

        grants = (await self._fetch_role_grants(db, [assignment.role_id])).get(assignment.role_id, [])
        await self._assert_can_grant(db, org_id, actor_id, resource_grants=[
            grant for grant in grants if grant.resource_type == "folder"
        ], action="role.unassign")
        # Check lockout if removing a role with full_admin_access from a direct user
        if assignment.principal_type == "user" and assignment.role:
            perms = assignment.role.permissions or []
            if FULL_ADMIN in perms:
                await assert_full_admin_exists(db, org_id, exclude_user_id=assignment.principal_id)

        principal_type, principal_id = assignment.principal_type, str(assignment.principal_id)
        await db.delete(assignment)
        await db.commit()
        if principal_type == "user":
            from app.core.permission_resolver import sync_app_user_label
            await sync_app_user_label(db, org_id, principal_id)
            await db.commit()

    # ── Resource Grants ──────────────────────────────────────────────────

    async def list_resource_grants(
        self, db: AsyncSession, org_id: str,
        resource_type: Optional[str] = None,
        resource_id: Optional[str] = None,
        principal_type: Optional[str] = None,
        principal_id: Optional[str] = None,
    ) -> List[ResourceGrantSchema]:
        stmt = select(ResourceGrant).where(
            ResourceGrant.organization_id == org_id,
            ResourceGrant.deleted_at.is_(None),
        )
        if resource_type:
            stmt = stmt.where(ResourceGrant.resource_type == resource_type)
        else:
            # Group-manager grants surface on the group (manager_user_ids), not
            # here: callers of this listing render resource access.
            # Provider-manager grants likewise surface on the provider.
            stmt = stmt.where(ResourceGrant.resource_type.notin_(DEDICATED_GRANT_RESOURCE_TYPES))
        if resource_id:
            stmt = stmt.where(ResourceGrant.resource_id == resource_id)
        if principal_type:
            stmt = stmt.where(ResourceGrant.principal_type == principal_type)
        if principal_id:
            stmt = stmt.where(ResourceGrant.principal_id == principal_id)

        result = await db.execute(stmt)
        grants = result.scalars().all()
        return [ResourceGrantSchema.model_validate(g) for g in grants]

    async def create_resource_grant(
        self, db: AsyncSession, org_id: str, data: ResourceGrantCreate
    ) -> ResourceGrantSchema:
        # The principal must belong to this organization.
        await assert_principal_in_org(db, org_id, data.principal_type, data.principal_id)

        # Check for duplicate
        existing = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.organization_id == org_id,
                ResourceGrant.resource_type == data.resource_type,
                ResourceGrant.resource_id == data.resource_id,
                ResourceGrant.principal_type == data.principal_type,
                ResourceGrant.principal_id == data.principal_id,
                ResourceGrant.deleted_at.is_(None),
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Resource grant already exists")

        grant = ResourceGrant(
            organization_id=org_id,
            resource_type=data.resource_type,
            resource_id=data.resource_id,
            principal_type=data.principal_type,
            principal_id=data.principal_id,
            permissions=data.permissions,
        )
        db.add(grant)
        await db.commit()
        await db.refresh(grant)
        return ResourceGrantSchema.model_validate(grant)

    async def update_resource_grant(
        self, db: AsyncSession, org_id: str, grant_id: str, data: ResourceGrantUpdate
    ) -> ResourceGrantSchema:
        result = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.id == grant_id,
                ResourceGrant.organization_id == org_id,
                ResourceGrant.deleted_at.is_(None),
            )
        )
        grant = result.scalar_one_or_none()
        if not grant:
            raise HTTPException(status_code=404, detail="Resource grant not found")
        _refuse_group_grant(grant)

        grant.permissions = data.permissions
        await db.commit()
        await db.refresh(grant)
        return ResourceGrantSchema.model_validate(grant)

    async def delete_resource_grant(self, db: AsyncSession, org_id: str, grant_id: str) -> None:
        result = await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.id == grant_id,
                ResourceGrant.organization_id == org_id,
                ResourceGrant.deleted_at.is_(None),
            )
        )
        grant = result.scalar_one_or_none()
        if not grant:
            raise HTTPException(status_code=404, detail="Resource grant not found")
        _refuse_group_grant(grant)

        await db.delete(grant)
        await db.commit()


rbac_service = RBACService()
