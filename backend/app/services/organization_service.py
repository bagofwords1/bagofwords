import csv
import io
import re
import uuid
from datetime import datetime, timedelta
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from app.models.organization import Organization
from app.models.membership import Membership
from app.schemas.organization_schema import OrganizationCreate, OrganizationSchema, OrganizationAndRoleSchema, OrganizationUpdate
from app.schemas.organization_schema import MembershipCreate, MembershipSchema, MembershipUpdate
from app.schemas.organization_schema import (
    MembershipImportRow,
    MembershipImportSummary,
    MembershipImportReport,
    MEMBERSHIP_NOTE_MAX_LENGTH,
    ORGANIZATION_NAME_MAX_LENGTH,
)
from app.services.organization_settings_service import OrganizationSettingsService
from app.schemas.user_schema import UserSchema
from app.models.user import User
from typing import List, TYPE_CHECKING
from sqlalchemy.orm import selectinload
from fastapi import HTTPException
from app.errors import AppError, ErrorCode
from sqlalchemy import delete, update
from app.services.llm_service import LLMService
from app.services.test_suite_service import TestSuiteService
from app.services.skill_catalog_service import SkillCatalogService
from app.settings.config import settings
from typing import Optional
from app.settings.logging_config import get_logger
from app.core.telemetry import telemetry, derive_org_domain
from app.core.user_lifecycle import (
    deactivate_user_if_orphaned,
    is_instance_admin_account,
    reactivate_user_for_membership,
    revoke_member_org_access,
)

if TYPE_CHECKING:  # names used only in annotations
    from app.schemas.organization_schema import MyAccessSchema, RoleSummarySchema

logger = get_logger(__name__)

# How long an invite link stays valid. Resending rotates the token and resets
# this window.
INVITE_EXPIRY_DAYS = 14


class OrganizationService:

    def __init__(self):
        self.llm_service = LLMService()
        self.organization_settings_service = OrganizationSettingsService()
        self.test_suite_service = TestSuiteService()
        self.skill_catalog_service = SkillCatalogService()

    async def create_organization(self, db: AsyncSession, organization_data: OrganizationCreate, current_user: User) -> OrganizationSchema:

        from app.core.instance_admin import additional_organization_refusal, organization_count
        from sqlalchemy.exc import IntegrityError

        # The first organization of a deployment is free for any signed-in
        # user (first-run). Every later one is an instance-level decision.
        if await organization_count(db) > 0:
            refusal = additional_organization_refusal(current_user)
            if refusal is not None:
                raise refusal

        name = (organization_data.name or "").strip()
        if not name:
            raise AppError.bad_request(ErrorCode.ORGANIZATION_NAME_REQUIRED, "Organization name is required")
        if len(name) > ORGANIZATION_NAME_MAX_LENGTH:
            raise AppError.bad_request(
                ErrorCode.ORGANIZATION_NAME_TOO_LONG,
                f"Organization name must be at most {ORGANIZATION_NAME_MAX_LENGTH} characters",
                max=ORGANIZATION_NAME_MAX_LENGTH,
            )
        name_taken = AppError.conflict(
            ErrorCode.ORGANIZATION_NAME_TAKEN, "An organization with this name already exists", name=name,
        )
        if (await db.execute(select(Organization.id).where(Organization.name == name))).first():
            raise name_taken

        first_admin_email = (organization_data.first_admin_email or "").strip().lower() or None

        organization = Organization(name=name, description=organization_data.description)
        db.add(organization)
        try:
            await db.commit()
        except IntegrityError:
            # Lost a race for the same (unique) name.
            await db.rollback()
            raise name_taken
        await db.refresh(organization)

        # Telemetry: organization created
        try:
            await telemetry.capture(
                "organization_created",
                {
                    "organization_id": str(organization.id),
                    "name_length": len((organization.name or "").strip()),
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
            domain = derive_org_domain(getattr(current_user, "email", None))
            if domain:
                await telemetry.group_identify("organization", str(organization.id), {"domain": domain})
        except Exception:
            pass

        await self.organization_settings_service.create_default_settings(db, organization, current_user)
        await self.add_member(
            db, MembershipCreate(role="admin", user_id=current_user.id, organization_id=organization.id),
            current_user, enforce_role_guard=False,
        )
        await self.llm_service.set_default_models_from_config(db, organization, current_user)
        await self.test_suite_service.ensure_default_for_org(db, organization.id, current_user)

        # Create RBAC role_assignment for the admin system role
        await self._assign_system_role(db, organization.id, str(current_user.id), "admin")

        # Pre-built skills flagged default_enabled start on. After the role
        # assignment: installing goes through the normal instruction path,
        # which resolves the creator's permissions to auto-publish the build.
        try:
            await self.skill_catalog_service.ensure_defaults_for_org(db, organization, current_user)
        except Exception:
            # A default skill is a convenience — never a reason org creation fails.
            logger.exception("default skill install failed for new org %s", organization.id)

        result = OrganizationSchema.from_orm(organization)
        if first_admin_email:
            result.first_admin_invite_status = await self._invite_first_admin(
                db, str(organization.id), first_admin_email, current_user
            )
        return result

    async def _invite_first_admin(self, db: AsyncSession, organization_id: str, email: str, current_user: User) -> str:
        """Invite ``email`` as an admin of a just-created organization, through
        the same path as the members page. The organization already exists, so
        a failed invite is reported in the status instead of failing creation;
        the creator can send it again from the members page."""
        if email == (getattr(current_user, "email", "") or "").strip().lower():
            return "already_member"
        try:
            membership = await self.add_member(
                db,
                MembershipCreate(organization_id=organization_id, email=email, role="admin"),
                current_user,
            )
        except Exception:
            await db.rollback()
            logger.warning("first admin invite failed for new org %s", organization_id, exc_info=True)
            return "not_invited"
        if membership.user_id:
            return "added"
        return membership.invite_email_status or "skipped_no_smtp"

    async def _assign_system_role(self, db: AsyncSession, org_id: str, user_id: str, role_name: str) -> None:
        """Assign a system role to a user via role_assignments (RBAC path)."""
        from app.models.role_assignment import RoleAssignment
        from app.core.permission_resolver import resolve_assignable_system_role

        try:
            # Honor a per-org override of the role, so a member in an org that
            # has customized `member` gets the customized set, not the default.
            system_role = await resolve_assignable_system_role(db, org_id, role_name)
            if not system_role:
                return
            # Check if assignment already exists
            existing = await db.execute(
                select(RoleAssignment).where(
                    RoleAssignment.organization_id == org_id,
                    RoleAssignment.role_id == system_role.id,
                    RoleAssignment.principal_type == "user",
                    RoleAssignment.principal_id == user_id,
                )
            )
            if existing.scalar_one_or_none():
                return
            assignment = RoleAssignment(
                organization_id=org_id,
                role_id=system_role.id,
                principal_type="user",
                principal_id=user_id,
            )
            db.add(assignment)
            await db.commit()
        except Exception:
            await db.rollback()
            # Don't break org creation if RBAC tables don't exist yet (pre-migration)

    async def _sync_system_role_assignment(self, db: AsyncSession, org_id: str, user_id: str, role_name: str) -> None:
        """Switch a user's system-role assignment to ``role_name`` (RBAC path).

        Removes any existing system-role (admin/member) assignments for this user
        in this org and adds the one for ``role_name``. Does NOT commit — the
        caller commits as part of its own transaction. Used to keep RBAC in sync
        when the legacy ``update_member`` path changes ``Membership.role``.
        """
        from app.models.role import Role
        from app.models.role_assignment import RoleAssignment
        from app.core.permission_resolver import resolve_assignable_system_role

        # Clear the user's existing built-in-role assignments: both the global
        # system rows AND this org's editable overrides of them (e.g. a member
        # override), so switching member↔admin never leaves a stale override
        # assignment behind.
        sys_role_ids = list((await db.execute(
            select(Role.id).where(
                Role.is_system == True,
                Role.organization_id.is_(None),
                Role.deleted_at.is_(None),
            )
        )).scalars().all())
        override_ids = list((await db.execute(
            select(Role.id).where(
                Role.organization_id == org_id,
                Role.overrides_system_role.isnot(None),
                Role.deleted_at.is_(None),
            )
        )).scalars().all())
        clear_ids = sys_role_ids + override_ids
        if clear_ids:
            await db.execute(
                delete(RoleAssignment).where(
                    RoleAssignment.organization_id == org_id,
                    RoleAssignment.principal_type == "user",
                    RoleAssignment.principal_id == user_id,
                    RoleAssignment.role_id.in_(clear_ids),
                )
            )
        target = await resolve_assignable_system_role(db, org_id, role_name)
        if target:
            db.add(RoleAssignment(
                organization_id=org_id,
                role_id=target.id,
                principal_type="user",
                principal_id=user_id,
            ))

    async def get_organization(self, db: AsyncSession, organization_id: str, current_user: User) -> OrganizationSchema:
        result = await db.execute(select(Organization).where(Organization.id == organization_id))
        return result.scalar_one_or_none()
    
    async def get_members(self, db: AsyncSession, organization: Organization, current_user: User) -> List[MembershipSchema]:
        from app.models.group_membership import GroupMembership

        result = await db.execute(
            select(Membership)
            .options(selectinload(Membership.user))
            .where(Membership.organization_id == organization.id)
            # Exclude soft-deleted rows: the dedup migration and the invite-accept
            # path retire duplicate memberships by setting deleted_at, and those
            # must not reappear in the member list (which is how the duplicate
            # showed up as the user listed twice).
            .where(Membership.deleted_at.is_(None))
        )
        memberships = result.scalars().all()

        from app.core.permission_resolver import resolve_permissions, FULL_ADMIN

        # Member attributes can name accounts in other systems (Qlik user ids,
        # employee ids); only full admins — who alone may edit them — read them.
        from app.services.member_attributes import can_manage_attributes
        can_see_attributes = await can_manage_attributes(
            db, getattr(current_user, "id", None), organization.id
        )

        from app.core.permissions_registry import APP_USER_ROLE, WORKSPACE_ACCESS
        from app.models.host_application import HostApplication

        host_ids = {m.created_via_host_application_id for m in memberships if m.created_via_host_application_id}
        host_names = {}
        if host_ids:
            host_names = {str(i): n for i, n in (await db.execute(
                select(HostApplication.id, HostApplication.name).where(HostApplication.id.in_(host_ids))
            )).all()}

        from app.core.seats import classify_org_seats
        seat_types = await classify_org_seats(db, organization.id)

        schemas = []
        for membership in memberships:
            schema = MembershipSchema.from_orm(membership)
            schema.seat_type = seat_types.get(str(membership.id))
            schema.created_via_host_application = host_names.get(str(membership.created_via_host_application_id))
            if not can_see_attributes:
                schema.custom_attributes = None
            if membership.user_id:
                # Registered user: direct ('user' principal) + group-inherited.
                schema.roles = await self._resolve_member_roles(
                    db, organization.id,
                    direct_principal_type="user",
                    direct_principal_id=membership.user_id,
                    group_filter=GroupMembership.user_id == membership.user_id,
                )
                # Derive the coarse `role` label from RBAC so it never disagrees
                # with the member's effective permissions (the legacy
                # Membership.role column drifted on role changes).
                resolved = await resolve_permissions(db, str(membership.user_id), str(organization.id))
                # Three labels: an admin, a workspace member, or an app user
                # (a member whose roles and groups carry no access_workspace).
                if FULL_ADMIN in resolved.org_permissions:
                    schema.role = "admin"
                elif WORKSPACE_ACCESS in resolved.org_permissions:
                    schema.role = "member"
                else:
                    schema.role = APP_USER_ROLE
            else:
                # Pending invite: direct ('membership' principal) +
                # group-inherited via pending group memberships.
                schema.roles = await self._resolve_member_roles(
                    db, organization.id,
                    direct_principal_type="membership",
                    direct_principal_id=membership.id,
                    group_filter=GroupMembership.membership_id == membership.id,
                )
            schemas.append(schema)
        return schemas

    async def _resolve_member_roles(
        self, db: AsyncSession, organization_id: str,
        direct_principal_type: str, direct_principal_id: str, group_filter,
    ) -> List["RoleSummarySchema"]:
        """Resolve a member's direct + group-inherited roles.

        Works for both registered users (principal_type='user', groups joined
        by user_id) and pending invites (principal_type='membership', groups
        joined by membership_id).
        """
        from app.models.role_assignment import RoleAssignment
        from app.models.group_membership import GroupMembership
        from app.models.group import Group
        from app.schemas.organization_schema import RoleSummarySchema

        # Direct role assignments
        ra_result = await db.execute(
            select(RoleAssignment)
            .options(selectinload(RoleAssignment.role))
            .where(
                RoleAssignment.organization_id == organization_id,
                RoleAssignment.principal_type == direct_principal_type,
                RoleAssignment.principal_id == direct_principal_id,
                RoleAssignment.deleted_at.is_(None),
            )
        )
        assignments = ra_result.scalars().all()
        roles = [
            RoleSummarySchema(id=a.role.id, name=a.role.name, source="direct")
            for a in assignments if a.role
        ]

        # Group-inherited role assignments
        gm_result = await db.execute(
            select(GroupMembership.group_id, Group.name)
            .join(Group, Group.id == GroupMembership.group_id)
            .where(
                group_filter,
                Group.organization_id == organization_id,
                GroupMembership.deleted_at.is_(None),
                Group.deleted_at.is_(None),
            )
        )
        member_groups = gm_result.all()  # [(group_id, group_name), ...]

        if member_groups:
            group_ids = [g[0] for g in member_groups]
            group_names = {g[0]: g[1] for g in member_groups}
            seen_role_ids = {r.id for r in roles}

            group_ra_result = await db.execute(
                select(RoleAssignment)
                .options(selectinload(RoleAssignment.role))
                .where(
                    RoleAssignment.organization_id == organization_id,
                    RoleAssignment.principal_type == "group",
                    RoleAssignment.principal_id.in_(group_ids),
                    RoleAssignment.deleted_at.is_(None),
                )
            )
            for a in group_ra_result.scalars().all():
                if a.role and a.role.id not in seen_role_ids:
                    group_name = group_names.get(a.principal_id, "unknown")
                    roles.append(RoleSummarySchema(
                        id=a.role.id,
                        name=a.role.name,
                        source=f"group:{group_name}",
                    ))
                    seen_role_ids.add(a.role.id)

        return roles
    
    async def get_user_access(self, db: AsyncSession, organization: Organization, user: User) -> "MyAccessSchema":
        """The user's roles (direct and group-inherited) and groups in this org."""
        from app.models.group import Group
        from app.models.group_membership import GroupMembership
        from app.schemas.organization_schema import MyAccessSchema, MyGroupSchema

        roles = await self._resolve_member_roles(
            db, organization.id,
            direct_principal_type="user",
            direct_principal_id=user.id,
            group_filter=GroupMembership.user_id == user.id,
        )
        groups = (await db.execute(
            select(Group)
            .join(GroupMembership, GroupMembership.group_id == Group.id)
            .where(
                GroupMembership.user_id == user.id,
                GroupMembership.deleted_at.is_(None),
                Group.organization_id == organization.id,
                Group.deleted_at.is_(None),
            )
            .order_by(Group.name)
        )).scalars().all()
        return MyAccessSchema(
            roles=roles,
            groups=[MyGroupSchema.model_validate(g) for g in groups],
        )

    async def get_member(self, db: AsyncSession, membership_id: str, organization_id: str, current_user: User) -> MembershipSchema:
        result = await db.execute(
            select(Membership)
            .options(selectinload(Membership.user))
            .where(Membership.id == membership_id, Membership.organization_id == organization_id)
        )
        return result.scalar_one_or_none()
    

    async def _count_org_memberships(self, db: AsyncSession, organization_id) -> int:
        """Count all memberships in an org — active members and pending invites alike.

        Thin wrapper over the shared seat helper (single source of truth), kept for
        the CSV-import projection that counts once and tracks its own running total.
        """
        from app.core.seats import count_org_memberships
        return await count_org_memberships(db, organization_id)

    async def _enforce_user_limit(self, db: AsyncSession, organization_id, adding: int = 1) -> None:
        """Raise 402 if adding `adding` member(s) would exceed the license seat cap.

        No-op when unlicensed/unset (max_users == -1 → unlimited).
        """
        from app.core.seats import enforce_seat_limit
        await enforce_seat_limit(db, organization_id, adding)

    async def add_member(
        self, db: AsyncSession, membership_data: MembershipCreate, current_user: User,
        *, enforce_role_guard: bool = True,
    ) -> MembershipSchema:
        """Invite/add a member with ``membership_data.role``.

        ``enforce_role_guard`` applies the same escalation rule as member role
        updates (#1305/#1328): a non-full-admin may only invite with a role whose
        permissions they already hold, so ``manage_members`` can't mint admins.
        Only org bootstrap (the creator becoming the first admin, before any
        membership exists to resolve) passes ``False``.
        """
        org_id = str(membership_data.organization_id)
        # Normalize the invite email to lowercase so it reliably matches the email
        # an SSO/OIDC provider returns at login (Entra/Okta casing is out of our control).
        membership_data.email = (membership_data.email or "").strip().lower() or None
        # An invite is bound to its address: without one, anyone holding the link
        # could use it. Only a direct add by user id has no email.
        if membership_data.email or not membership_data.user_id:
            if not self._is_invitable_email(membership_data.email):
                raise AppError.bad_request(ErrorCode.MEMBERSHIP_EMAIL_INVALID, "Enter a valid email address")
        role_ids = list(dict.fromkeys(membership_data.role_ids or []))
        group_ids = list(dict.fromkeys(membership_data.group_ids or []))

        # Resolve the org-wide default when the caller didn't pick a role
        # explicitly (the "Add member" modal pre-fills from here; an API caller
        # that omits role gets the org default). Falls back to "member".
        if not role_ids and not (membership_data.role or "").strip():
            from app.services.organization_settings_service import resolve_default_member_role
            membership_data.role = await resolve_default_member_role(db, org_id)

        # Validate every role and group up front, before anything is written,
        # so a bad id or a denied grant leaves no half-made invite behind.
        invite_roles = await self._resolve_invite_roles(db, org_id, membership_data, role_ids)
        invite_groups = await self._resolve_invite_groups(db, org_id, group_ids)

        if enforce_role_guard:
            await self._assert_can_invite_with_access(
                db, org_id, current_user, membership_data.role or "member",
                invite_roles, invite_groups,
            )
        #check if email is already a user
        # if it is, add user_id to membership and remove email
        # then, check if user (or email) already maps to a membership in this organization
        # if it does, raise an error
        from app.services.member_attributes import normalize_custom_attributes
        membership_data.custom_attributes = normalize_custom_attributes(membership_data.custom_attributes) or None
        membership_exists = await self._is_email_already_in_organization(db, membership_data.email, membership_data.organization_id)
        if membership_exists:
            raise HTTPException(status_code=400, detail="Already a member with this email")

        # Enforce per-organization seat cap from the enterprise license (if any).
        # Checked after the duplicate guard so re-adding an existing email still
        # 400s rather than being masked by a seat-limit 402.
        await self._enforce_user_limit(db, membership_data.organization_id)
        
        user = await db.execute(
            select(User).where(func.lower(User.email) == (membership_data.email or "").strip().lower())
        )
        user = user.scalar_one_or_none()

        # Store the email for invitation before potentially setting it to None
        invitation_email = membership_data.email

        # An existing account joins directly: adding someone who already has an
        # account (in this or another organization) makes them a member right
        # away, with no invite to accept. Only an instance administrator's
        # account still joins by accepting an invite — an organization never
        # places it in itself. An unknown account id is left to the insert.
        is_self = lambda u: str(u.id) == str(getattr(current_user, "id", ""))  # noqa: E731
        target = user
        if target is None and membership_data.user_id:
            target = await db.get(User, str(membership_data.user_id))
        if target is not None and not is_self(target):
            if is_instance_admin_account(target) and not getattr(current_user, "is_superuser", False):
                raise AppError.forbidden(
                    ErrorCode.ORGANIZATION_MEMBER_INSTANCE_ADMIN,
                    "This account is an instance administrator. Only an instance "
                    "administrator can add it to an organization.",
                )
            if is_instance_admin_account(target):
                target_email = (target.email or "").strip().lower()
                if user is None and await self._is_email_already_in_organization(
                    db, target_email, membership_data.organization_id
                ):
                    raise HTTPException(status_code=400, detail="Already a member with this email")
                user = None
                membership_data.user_id = None
                membership_data.email = target_email
                invitation_email = target_email
            else:
                user = target

        if user:
            membership_data.user_id = user.id
            membership_data.email = None
            # Re-inviting someone who was deactivated when their last membership
            # was removed restores their login — that reversibility is the whole
            # reason removal deactivates instead of deleting.
            await reactivate_user_for_membership(db, str(user.id), org_id)

        membership = Membership(**membership_data.dict(exclude={"role_ids", "group_ids"}))
        if membership.user_id is None:
            # Pending (unregistered) invite → stamp a 14-day expiry on the invite
            # link. invite_token is auto-generated by the model default. Invites
            # (user_id NULL) aren't constrained by the unique index, so a plain
            # insert is fine.
            membership.invite_expires_at = datetime.utcnow() + timedelta(days=INVITE_EXPIRY_DAYS)
            db.add(membership)
        else:
            # Existing user: race-safe insert (shared helper) so a concurrent add
            # or SSO-provision of the same (user, org) returns the existing row
            # instead of a 500 from the partial unique index.
            from app.core.permission_resolver import insert_membership_if_absent
            membership, _created = await insert_membership_if_absent(db, membership)

        # Chosen roles and groups ride in the same commit as the membership.
        # A registered user is addressed as a 'user' principal; a pending
        # invite as its membership (rewritten onto the user at registration).
        if invite_roles or invite_groups:
            await db.flush()
            await self._stage_invite_access(db, org_id, membership, invite_roles, invite_groups)

        await db.commit()
        await db.refresh(membership)
        
        # Reload the membership with the user relationship
        result = await db.execute(
            select(Membership)
            .options(selectinload(Membership.user))
            .where(Membership.id == membership.id)
        )
        membership_with_user = result.scalar_one()
        # Telemetry: organization member invited/added
        try:
            await telemetry.capture(
                "organization_member_added",
                {
                    "organization_id": str(membership_with_user.organization_id),
                    "membership_id": str(membership_with_user.id),
                    "role": membership_with_user.role,
                    "user_id": str(membership_with_user.user_id) if membership_with_user.user_id else None,
                },
                user_id=current_user.id,
                org_id=membership_with_user.organization_id,
            )
            member_email = invitation_email or getattr(membership_with_user.user, "email", None)
            domain = derive_org_domain(member_email)
            if domain:
                await telemetry.group_identify(
                    "organization", str(membership_with_user.organization_id), {"domain": domain}
                )
        except Exception:
            pass
        
        # Send invitation email immediately, but reliably: awaited (so we know
        # the real outcome), retried on transient SMTP errors, and timeout-bounded
        # so a hung relay can't block the request. The outcome is surfaced on the
        # response so the admin UI can warn instead of silently "succeeding".
        # Only pending invites get a sign-up email (existing users already have
        # an account). The link carries the invite token so the recipient can
        # be verified at registration time.
        invite_email_status: Optional[str] = None
        if invitation_email and membership_with_user.user_id is None:
            invite_email_status = await self._send_invitation_email(
                db,
                str(membership_with_user.organization_id),
                invitation_email,
                membership_with_user.invite_token,
            )

        # Create RBAC role_assignment if user_id is set (legacy single-role
        # path; explicit role_ids were already assigned above).
        if membership_with_user.user_id and membership_data.role and not invite_roles:
            await self._assign_system_role(db, membership_data.organization_id, membership_with_user.user_id, membership_data.role)

        schema = MembershipSchema.from_orm(membership_with_user)
        schema.invite_email_status = invite_email_status
        return schema
    
    async def get_user_organizations(self, db: AsyncSession, current_user: User) -> List[OrganizationAndRoleSchema]:
        from app.core.permission_resolver import resolve_permissions_bulk

        result = await db.execute(
            select(Organization, Membership.role)
            .join(Membership)
            .where(Membership.user_id == current_user.id)
            .where(Membership.deleted_at.is_(None))
        )
        results = result.all()
        org_ids = [org.id for org, _ in results]
        # Load settings for these orgs to extract icon_url
        from app.models.organization_settings import OrganizationSettings
        settings_map = {}
        if org_ids:
            sres = await db.execute(select(OrganizationSettings).where(OrganizationSettings.organization_id.in_(org_ids)))
            for s in sres.scalars().all():
                settings_map[s.organization_id] = s

        # Resolve RBAC permissions for ALL orgs in a constant number of queries
        # (was ~3 queries × N orgs, serialized — the dominant whoami cost).
        uid = str(current_user.id)
        resolved_by_org = await resolve_permissions_bulk(db, uid, [str(o) for o in org_ids])

        # License + usage-limit checks are org-independent here — hoist out of the
        # loop so we don't re-check (and, when quotas are enabled, batch) per org.
        from app.ee.license import has_feature
        is_enterprise = has_feature("custom_roles")

        from app.services.usage_policy_service import usage_policy_service
        formatted = []
        for org, role in results:
            icon_url = None
            ai_analyst_name = "AI Analyst"  # Default value
            org_settings = settings_map.get(org.id)
            if org_settings and isinstance(org_settings.config, dict):
                general = org_settings.config.get('general') or {}
                icon_url = general.get('icon_url')
                ai_analyst_name = general.get('ai_analyst_name') or "AI Analyst"

            resolved = resolved_by_org.get(str(org.id))
            if resolved is None:
                from app.core.permission_resolver import ResolvedPermissions
                resolved = ResolvedPermissions()

            # Build resource_permissions dict for frontend
            resource_perms = {}
            for (res_type, res_id), perms in resolved.resource_permissions.items():
                key = f"{res_type}:{res_id}"
                resource_perms[key] = sorted(perms)

            # Derive the coarse `role` label from RBAC (the source of truth) so it
            # can never disagree with the resolved permissions. `role` (from the
            # legacy Membership.role column) was returned verbatim before, which
            # drifted from RBAC on role changes.
            from app.core.permission_resolver import FULL_ADMIN
            from app.core.permission_resolver import has_workspace_access
            from app.core.permissions_registry import APP_USER_ROLE
            if FULL_ADMIN in resolved.org_permissions:
                derived_role = "admin"
            elif has_workspace_access(resolved.org_permissions, programmatic=False):
                # The label, not this request's access: an app user with
                # `access_api` stays an app user, whoever reads the list.
                derived_role = "member"
            else:
                derived_role = APP_USER_ROLE

            # Usage quota: when usage_limits is off (the common case) this issues
            # no queries and returns the disabled summary cheaply.
            usage_quota = await usage_policy_service.get_user_quota_summary(
                db, str(org.id), uid,
            )

            formatted.append(OrganizationAndRoleSchema(
                id=org.id,
                name=org.name,
                description=org.description,
                role=derived_role,  # backward compat, now derived from RBAC
                roles=resolved.role_names,
                permissions=sorted(resolved.org_permissions),
                resource_permissions=resource_perms,
                is_enterprise=is_enterprise,
                icon_url=icon_url,
                ai_analyst_name=ai_analyst_name,
                usage_quota=usage_quota,
            ))
        return formatted


    async def remove_member(self, db: AsyncSession, organization_id, membership_id: str, current_user: User, organization: Organization) -> None:
        from app.core.permission_resolver import assert_full_admin_exists

        membership = await self.get_member(db, membership_id, organization_id, current_user)
        if not membership:
            raise HTTPException(status_code=404, detail="Membership not found")
        # Read off the row before it is deleted below, so nothing downstream has
        # to touch a deleted instance.
        removed_user_id = str(membership.user_id) if membership.user_id else None
        if membership.user_id:
            # RBAC lockout prevention: ensure at least one user keeps full_admin_access
            await assert_full_admin_exists(db, organization_id, exclude_user_id=membership.user_id)
            # Revoke the standing artifacts that would otherwise let the removed
            # user keep acting in the org without a membership: verified external
            # platform links (Teams/Slack/WhatsApp/email) and their scheduled
            # prompts. The execution-time membership checks are the real gate;
            # this proactively tears down convenience access at removal time and
            # stops departed members' schedules from firing at all.
            await self._revoke_departed_member_access(
                db, organization_id, str(membership.user_id)
            )
            # Memory is per user per org: removing the membership deletes it.
            from app.services.memory_service import memory_service
            await memory_service.delete_for_membership(db, str(organization_id), str(membership.user_id))
            # Roles, groups, grants, API keys and triggers held here end with
            # the membership, so a later re-invite starts from the invited role.
            await revoke_member_org_access(db, str(organization_id), str(membership.user_id))
        else:
            # Pending invite: clean up any pre-assigned RBAC keyed by this
            # membership. Done explicitly (not via FK cascade) so it holds on
            # SQLite, where foreign-key enforcement is off by default.
            from app.models.role_assignment import RoleAssignment
            from app.models.group_membership import GroupMembership
            from app.models.usage_policy import UsagePolicyAssignment
            await db.execute(
                delete(RoleAssignment).where(
                    RoleAssignment.organization_id == organization_id,
                    RoleAssignment.principal_type == "membership",
                    RoleAssignment.principal_id == membership_id,
                )
            )
            await db.execute(
                delete(GroupMembership).where(GroupMembership.membership_id == membership_id)
            )
            await db.execute(
                delete(UsagePolicyAssignment).where(
                    UsagePolicyAssignment.organization_id == organization_id,
                    UsagePolicyAssignment.principal_type == "membership",
                    UsagePolicyAssignment.principal_id == membership_id,
                )
            )

        await db.execute(delete(Membership).where(Membership.id == membership_id))

        # Make the removal real without destroying what they built: a user left
        # with no membership at all keeps a working login (JWTs, OAuth tokens
        # and API keys all outlive the membership row), which reads to an admin
        # like the removal didn't take. Deactivating closes every one of those
        # paths while their reports, queries and audit trail stay intact, and
        # re-inviting them undoes it. See app/core/user_lifecycle.
        if removed_user_id:
            await deactivate_user_if_orphaned(db, removed_user_id)

        await db.commit()

    async def _revoke_departed_member_access(
        self, db: AsyncSession, organization_id: str, user_id: str
    ) -> None:
        """Tear down a removed user's standing access artifacts in this org.

        - Unverify their external-platform mappings (Teams/Slack/WhatsApp/email)
          so an already-linked chat identity can no longer send queries; the
          next message re-enters the verify flow, which will fail without a
          membership.
        - Deactivate their scheduled prompts on reports in this org and drop the
          APScheduler jobs, so nothing keeps firing as the departed user.

        Best-effort and self-contained: a failure here must not block the
        membership removal itself (the execution-time checks still gate access).
        """
        from app.models.external_user_mapping import ExternalUserMapping
        from app.models.scheduled_prompt import ScheduledPrompt
        from app.models.report import Report

        try:
            await db.execute(
                update(ExternalUserMapping)
                .where(
                    ExternalUserMapping.organization_id == organization_id,
                    ExternalUserMapping.app_user_id == user_id,
                )
                .values(is_verified=False)
            )
        except Exception:
            logger.warning("Failed to unverify external mappings for removed member", exc_info=True)

        sp_ids: list[str] = []
        try:
            result = await db.execute(
                select(ScheduledPrompt.id)
                .join(Report, ScheduledPrompt.report_id == Report.id)
                .where(
                    Report.organization_id == organization_id,
                    ScheduledPrompt.user_id == user_id,
                    ScheduledPrompt.deleted_at == None,
                    ScheduledPrompt.is_active == True,
                )
            )
            sp_ids = [str(r) for r in result.scalars().all()]
            if sp_ids:
                await db.execute(
                    update(ScheduledPrompt)
                    .where(ScheduledPrompt.id.in_(sp_ids))
                    .values(is_active=False)
                )
        except Exception:
            logger.warning("Failed to deactivate scheduled prompts for removed member", exc_info=True)

        try:
            from app.services.watch_service import pause_for_departed
            await pause_for_departed(db, organization_id, user_id)
        except Exception:
            logger.warning("Failed to pause watches for removed member", exc_info=True)

        await db.commit()

        # Drop the cron jobs after the DB state is committed. Import locally to
        # avoid a module-level dependency on the scheduler from org management.
        for sp_id in sp_ids:
            try:
                from app.services.scheduled_prompt_service import scheduled_prompt_service
                scheduled_prompt_service._remove_job(sp_id)
            except Exception:
                logger.warning(f"Failed to remove cron job for scheduled prompt {sp_id}", exc_info=True)
        try:
            from app.services.wait_service import wait_service
            wait_service.cancel_waits_for_user(str(user_id), str(organization_id))
        except Exception:
            logger.warning("Failed to cancel pending waits for removed member", exc_info=True)

    async def _system_role_permissions(self, db: AsyncSession, role_name: str) -> list:
        """Permissions of the system role a legacy ``Membership.role`` string maps to.

        Only system roles are materialized from the role string (see
        ``_assign_system_role`` / ``_sync_system_role_assignment`` and the
        invite-accept path in core/auth.py), so an unknown name grants nothing.
        """
        from app.models.role import Role

        return (await db.execute(
            select(Role.permissions).where(
                Role.name == role_name,
                Role.is_system == True,
                Role.organization_id.is_(None),
                Role.deleted_at.is_(None),
            )
        )).scalar_one_or_none() or []

    async def _assert_can_set_member_role(
        self, db: AsyncSession, organization_id: str, current_user: Optional[User],
        membership: Membership, new_role: str,
    ) -> None:
        """Apply rbac_service's escalation guard to a legacy role-string change."""
        from app.services.rbac_service import rbac_service

        actor_id = str(current_user.id) if current_user is not None else None
        target_user_id = str(membership.user_id) if membership.user_id else None
        await rbac_service._assert_not_self(
            db, organization_id, actor_id, target_user_id, action="member.role_change"
        )
        role_perms = await self._system_role_permissions(db, new_role)
        await rbac_service._assert_can_grant(
            db, organization_id, actor_id, permissions=role_perms, action="member.role_change"
        )

    async def _resolve_invite_roles(
        self, db: AsyncSession, organization_id: str, membership_data: MembershipCreate,
        role_ids: List[str],
    ) -> list:
        """Roles an invite assigns as RBAC rows, validated; sets the legacy ``role``.

        - ``role_ids`` given: every id must be a live system role or one of this
          org's roles (else 404). The legacy ``Membership.role`` column is set to
          the "primary" one: ``admin`` if chosen, else the first built-in, else
          the first role's name. A non-built-in name there is inert: the invite
          accept path only materializes built-ins from it.
        - Only the legacy ``role`` string: a built-in name keeps the existing
          path (returns ``[]``). A name matching one of the org's custom roles is
          turned into that role, so it is actually granted instead of being
          silently dropped. Any other name is rejected.
        """
        from app.models.role import Role
        from app.core.permission_resolver import resolve_assignable_system_role
        from sqlalchemy import or_

        if role_ids:
            rows = (await db.execute(
                select(Role).where(
                    Role.id.in_(role_ids),
                    or_(Role.organization_id == organization_id, Role.organization_id.is_(None)),
                    Role.deleted_at.is_(None),
                )
            )).scalars().all()
            by_id = {r.id: r for r in rows}
            missing = [rid for rid in role_ids if rid not in by_id]
            if missing:
                raise AppError.not_found(ErrorCode.ROLE_NOT_FOUND, "Role not found")
            roles = [by_id[rid] for rid in role_ids]

            def builtin(r):
                return r.overrides_system_role or (r.name if r.is_system else None)

            builtins = [builtin(r) for r in roles if builtin(r)]
            if "admin" in builtins:
                membership_data.role = "admin"
            elif builtins:
                membership_data.role = builtins[0]
            else:
                membership_data.role = roles[0].name
            return roles

        role_name = (membership_data.role or "member").strip()
        if await resolve_assignable_system_role(db, organization_id, role_name):
            return []
        custom = (await db.execute(
            select(Role).where(
                Role.organization_id == organization_id,
                Role.name == role_name,
                Role.deleted_at.is_(None),
            )
        )).scalars().first()
        if custom is None:
            raise AppError.not_found(ErrorCode.ROLE_NOT_FOUND, "Role not found")
        return [custom]

    async def _resolve_invite_groups(
        self, db: AsyncSession, organization_id: str, group_ids: List[str],
    ) -> list:
        """Groups an invite joins, validated (enterprise-gated, like the group routes)."""
        if not group_ids:
            return []
        from app.ee.license import has_feature
        from app.services.rbac_service import rbac_service

        if not has_feature("custom_roles"):
            raise AppError.forbidden(ErrorCode.ENTERPRISE_REQUIRED, "Groups require an enterprise license")
        # _get_editable_group 404s an unknown group and refuses a SCIM-managed one.
        return [await rbac_service._get_editable_group(db, organization_id, gid) for gid in group_ids]

    async def _assert_can_invite_with_access(
        self, db: AsyncSession, organization_id: str, current_user: Optional[User],
        role: str, roles: list, groups: list,
    ) -> None:
        """Same grant rule as ``_assert_can_set_member_role``, for a new membership.

        Everything the invite confers counts: the chosen roles (or the legacy
        built-in role) and every role/grant carried by the chosen groups. The
        roles are materialized immediately (an existing user) or on invite
        acceptance (a pending email), so inviting as ``admin`` is granting
        ``full_admin_access``. Denials are audited as ``member.invite.denied``;
        full admins pass unrestricted.
        """
        from app.services.rbac_service import rbac_service

        actor_id = str(current_user.id) if current_user is not None else None
        if actor_id is None:
            return
        permissions: set = set()
        resource_grants: list = []
        if roles:
            for r in roles:
                permissions.update(r.permissions or [])
            grants_by_role = await rbac_service._fetch_role_grants(db, [r.id for r in roles])
            for grants in grants_by_role.values():
                resource_grants.extend(grants)
        else:
            permissions.update(await self._system_role_permissions(db, role))
        for g in groups:
            permissions.update(await rbac_service._group_role_permissions(db, organization_id, g.id))
            resource_grants.extend(await rbac_service._group_resource_grants(db, organization_id, g.id))
        await rbac_service._assert_can_grant(
            db, organization_id, actor_id,
            permissions=sorted(permissions), resource_grants=resource_grants,
            action="member.invite",
        )

    async def _stage_invite_access(
        self, db: AsyncSession, organization_id: str, membership: Membership,
        roles: list, groups: list,
    ) -> None:
        """Add the invite's role assignments and group memberships (no commit).

        A re-added user can still hold user-principal rows from an earlier
        membership (removal only clears pending-principal rows), so existing
        rows are skipped rather than tripping the unique constraints.
        """
        from app.models.role_assignment import RoleAssignment
        from app.models.group_membership import GroupMembership

        if membership.user_id:
            principal_type, principal_id = "user", str(membership.user_id)
            group_col = GroupMembership.user_id
        else:
            principal_type, principal_id = "membership", str(membership.id)
            group_col = GroupMembership.membership_id

        held_roles = set((await db.execute(
            select(RoleAssignment.role_id).where(
                RoleAssignment.organization_id == organization_id,
                RoleAssignment.principal_type == principal_type,
                RoleAssignment.principal_id == principal_id,
                RoleAssignment.deleted_at.is_(None),
            )
        )).scalars().all())
        for r in roles:
            if r.id not in held_roles:
                db.add(RoleAssignment(
                    organization_id=organization_id, role_id=r.id,
                    principal_type=principal_type, principal_id=principal_id,
                ))

        held_groups = set((await db.execute(
            select(GroupMembership.group_id).where(group_col == principal_id)
        )).scalars().all())
        for g in groups:
            if g.id in held_groups:
                continue
            if principal_type == "user":
                db.add(GroupMembership(group_id=g.id, user_id=principal_id))
            else:
                db.add(GroupMembership(group_id=g.id, membership_id=principal_id))

    async def update_member(self,db: AsyncSession, membership_id: str, organization_id: str, membership_data: MembershipUpdate, current_user: User, organization: Organization) -> MembershipSchema:
        from app.core.permission_resolver import assert_full_admin_exists

        membership = await self.get_member(db, membership_id, organization_id, current_user)
        if not membership:
            raise HTTPException(status_code=404, detail="Membership not found")

        # Escalation guard (same rule as the RBAC routes, #1305): a non-full-admin
        # can't change their own role, nor grant a role wider than their own.
        if membership_data.role is not None and membership_data.role != membership.role:
            await self._assert_can_set_member_role(
                db, organization_id, current_user, membership, membership_data.role
            )

        # RBAC lockout prevention: whenever we mutate a membership's role field,
        # verify at least one user still holds full_admin_access in the org.
        if membership.user_id and membership_data.role and membership_data.role != membership.role:
            await assert_full_admin_exists(db, organization_id, exclude_user_id=membership.user_id)

        update = membership_data.dict(exclude_unset=True)
        role_changed = (
            "role" in update
            and update["role"] is not None
            and update["role"] != membership.role
            and membership.user_id is not None
        )
        new_role = update.get("role")
        if "role" in update and update["role"] is not None:
            membership.role = update["role"]
        if "note" in update:
            membership.note = update["note"]
        if "custom_attributes" in update and update["custom_attributes"] is not None:
            from app.services.member_attributes import normalize_custom_attributes
            membership.custom_attributes = normalize_custom_attributes(update["custom_attributes"]) or None
        # Keep RBAC (the source of truth) in sync with the legacy role change so
        # this path can't leave the two stores diverged (a "demoted" admin must
        # actually lose full_admin_access, not just have the string flipped).
        if role_changed:
            await self._sync_system_role_assignment(
                db, organization_id, str(membership.user_id), new_role
            )
            from app.core.permissions_registry import APP_USER_ROLE
            if new_role != APP_USER_ROLE:
                # Given the workspace: their "request full access" is answered.
                from app.services.app_launcher import resolve_requests
                await resolve_requests(db, organization_id, str(membership.user_id))
        await db.commit()

        # Reload with the user relationship so MembershipSchema serialization
        # doesn't trigger an async lazy-load in a session that's already done.
        result = await db.execute(
            select(Membership)
            .options(selectinload(Membership.user))
            .where(Membership.id == membership.id)
        )
        return MembershipSchema.from_orm(result.scalar_one())

    async def resend_invite(self, db: AsyncSession, membership_id: str, organization_id: str) -> MembershipSchema:
        """Rotate the invite token, reset the 14-day expiry, and re-send the email.

        Pending invites only (a registered member has no invite to resend). The
        old link stops working as soon as the token is rotated.
        """
        membership = await self.get_member(db, membership_id, organization_id, None)
        if not membership:
            raise HTTPException(status_code=404, detail="Membership not found")
        if membership.user_id is not None or not membership.email:
            raise HTTPException(status_code=400, detail="This member has already registered; nothing to resend")

        membership.invite_token = str(uuid.uuid4())
        membership.invite_expires_at = datetime.utcnow() + timedelta(days=INVITE_EXPIRY_DAYS)
        await db.commit()
        await db.refresh(membership)

        status = await self._send_invitation_email(
            db, str(membership.organization_id), membership.email, membership.invite_token
        )

        result = await db.execute(
            select(Membership).options(selectinload(Membership.user)).where(Membership.id == membership.id)
        )
        schema = MembershipSchema.from_orm(result.scalar_one())
        schema.invite_email_status = status
        return schema

    async def get_invite_link(self, db: AsyncSession, membership_id: str, organization_id: str) -> dict:
        """Return the tokenized sign-up link for a pending invite (admin use).

        Lets an admin copy/share the link directly (handy when SMTP is off) and
        is the proof-of-invite the recipient presents at registration. If the
        invite has already expired, the token is regenerated and the 14-day
        window reset so the copied link is always usable (no email is sent —
        that's what Resend does). A still-valid link is returned untouched so we
        don't invalidate one that was already emailed.
        """
        from urllib.parse import quote

        membership = await self.get_member(db, membership_id, organization_id, None)
        if not membership:
            raise HTTPException(status_code=404, detail="Membership not found")
        if membership.user_id is not None or not membership.email:
            raise HTTPException(status_code=400, detail="This member has already registered; no invite link")

        expires = membership.invite_expires_at
        regenerated = False
        if not membership.invite_token or (expires is not None and expires < datetime.utcnow()):
            membership.invite_token = str(uuid.uuid4())
            membership.invite_expires_at = datetime.utcnow() + timedelta(days=INVITE_EXPIRY_DAYS)
            await db.commit()
            await db.refresh(membership)
            regenerated = True

        token = membership.invite_token
        url = (
            f"{settings.bow_config.base_url}/users/sign-up"
            f"?token={quote(token or '')}&email={quote(membership.email)}"
        )
        return {
            "token": token,
            "email": membership.email,
            "url": url,
            "invite_expires_at": membership.invite_expires_at,
            "regenerated": regenerated,
        }

    async def update_organization(self, db: AsyncSession, organization: Organization, data: OrganizationUpdate, current_user: User) -> OrganizationSchema:
        """Update organization basic fields like name/description."""
        update = data.dict(exclude_unset=True)
        if 'name' in update and update['name']:
            organization.name = update['name']
        if 'description' in update:
            organization.description = update['description']
        await db.commit()
        await db.refresh(organization)
        return OrganizationSchema.from_orm(organization)
    
    async def _is_email_already_in_organization(self, db: AsyncSession, email: str, organization_id: str) -> bool:
        email_norm = (email or "").strip().lower()
        user = await db.execute(select(User).where(func.lower(User.email) == email_norm))
        user = user.scalar_one_or_none()
        if user:
            membership = await db.execute(select(Membership).where(Membership.user_id == user.id, Membership.organization_id == organization_id))
            membership = membership.scalars().first()
            if membership:
                return membership
            # A registered user can also hold a pending invite here (they
            # belong to another organization and have not accepted yet), so
            # fall through to the email check instead of answering "no".

        email_membership = await db.execute(select(Membership).where(func.lower(Membership.email) == email_norm, Membership.organization_id == organization_id))
        email_membership = email_membership.scalars().first()
        if email_membership:
            return email_membership 
        
        return False
    
    async def _active_admin_count(self, db: AsyncSession, organization: Organization, current_user: User) -> int:
        """Count active users holding full_admin_access in the org (via RBAC resolver)."""
        from app.core.permission_resolver import resolve_permissions, FULL_ADMIN

        memberships = await self.get_members(db, organization, current_user)
        count = 0
        for m in memberships:
            if not m.user_id:
                continue
            resolved = await resolve_permissions(db, str(m.user_id), str(organization.id))
            if FULL_ADMIN in resolved.org_permissions:
                count += 1
        return count
    
    async def _send_invitation_email(
        self,
        db: AsyncSession,
        organization_id: str,
        email: str,
        token: Optional[str] = None,
    ) -> str:
        """Send the invite email now, reliably. Returns "sent", "failed" or
        "skipped_no_smtp".

        Awaited (not fire-and-forget) so the caller knows the real outcome,
        with a couple of retries for transient SMTP blips and a per-attempt
        timeout so a hung relay can't stall the invite request. The link carries
        the invite token (proof of inbox ownership at registration).

        ``db`` + ``organization_id`` are required, not optional: without them the
        notification service cannot see the organization's own SMTP server and
        every invite silently leaves through the global bow-config relay.
        """
        from urllib.parse import quote
        from app.services.notification_service import notification_service
        from app.services.email_client_resolver import is_outbound_available
        from app.services.email_copy import invite_email

        if not await is_outbound_available(db, organization_id, purpose="system"):
            return "skipped_no_smtp"

        params = f"email={quote(email)}"
        if token:
            params = f"token={quote(token)}&{params}"
        sign_up_url = f"{settings.bow_config.base_url}/users/sign-up?{params}"
        subject, body = invite_email(sign_up_url)
        result = await notification_service.send_custom_email(
            recipients=[email],
            subject=subject,
            body=body,
            subtype="plain",
            retries=2,
            timeout=15,
            db=db,
            organization_id=organization_id,
            purpose="system",
        )
        if result.status != "sent":
            logger.error("Invitation email to %s failed: %s", email, result.error)
        else:
            logger.info("Invitation email to %s sent via %s", email, result.source)
        return result.status


    async def get_organization_members(self, db: AsyncSession, current_user: User, organization: Organization) -> List[UserSchema]:
        # should get list of users via membership table
        result = await db.execute(select(Membership).where(Membership.organization_id == organization.id, Membership.deleted_at.is_(None)))
        memberships = result.scalars().all()
        user_ids = [membership.user_id for membership in memberships if membership.user_id is not None]
        result = await db.execute(select(User).where(User.id.in_(user_ids)))
        users = result.scalars().all()
        return [UserSchema.from_orm(user) for user in users]

    async def get_organization_groups(self, db: AsyncSession, organization: Organization) -> List[dict]:
        """Minimal group directory for share pickers: id, name, member count."""
        from app.models.group import Group
        from app.models.group_membership import GroupMembership

        groups = (await db.execute(
            select(Group).where(
                Group.organization_id == str(organization.id),
                Group.deleted_at.is_(None),
            ).order_by(Group.name)
        )).scalars().all()
        if not groups:
            return []

        count_rows = (await db.execute(
            select(GroupMembership.group_id, func.count(GroupMembership.id))
            .where(
                GroupMembership.group_id.in_([str(g.id) for g in groups]),
                GroupMembership.deleted_at.is_(None),
            )
            .group_by(GroupMembership.group_id)
        )).all()
        counts = {str(gid): cnt for gid, cnt in count_rows}

        return [
            {
                "id": str(g.id),
                "name": g.name,
                "description": g.description,
                "member_count": counts.get(str(g.id), 0),
            }
            for g in groups
        ]

    # ------------------------------------------------------------------
    # Excel / CSV import of memberships
    # ------------------------------------------------------------------

    MEMBERSHIP_IMPORT_MAX_ROWS = 1000
    # Looser than EmailStr on purpose: internal domains (corp.local) are valid here.
    _EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")

    @classmethod
    def _is_invitable_email(cls, email: Optional[str]) -> bool:
        return bool(email) and len(email) <= 254 and cls._EMAIL_RE.fullmatch(email) is not None

    async def import_members(
        self,
        db: AsyncSession,
        organization: Organization,
        file_bytes: bytes,
        filename: str,
        dry_run: bool,
        current_user: User,
    ) -> MembershipImportReport:
        """Import memberships from .xlsx or .csv.

        Columns: `email` (required), `note` (optional), and any number of
        `attr.<key>` columns setting admin member attributes (e.g.
        `attr.qlik_user_id`). Other columns are ignored.
        Re-import is additive: existing roles/groups/status are never touched;
        the `note` is overwritten only when the file has a note column, and
        attribute cells are merged into the member's attributes (an empty cell
        leaves that attribute as it is). Invites are not re-sent for rows whose
        email already has a (pending or active) membership.
        """
        from app.services.member_attributes import (
            IMPORT_COLUMN_PREFIX,
            normalize_custom_attributes,
        )
        rows = self._parse_membership_import(file_bytes, filename)
        if any(k.startswith(IMPORT_COLUMN_PREFIX) for row in rows for k in row):
            from app.services.member_attributes import require_attribute_admin
            await require_attribute_admin(db, current_user.id, organization.id)
        report_rows: List[MembershipImportRow] = []
        summary = MembershipImportSummary()

        # Enterprise license seat cap. We track a running projection of how many *new*
        # members the import would create so the limit is reported up front — in the
        # dry-run preview and the real run alike — instead of failing row-by-row only
        # once writes start. -1 means unlimited. Existing members (updated/unchanged)
        # don't consume a new seat, so only freshly-created rows count toward it.
        from app.ee.license import get_max_users
        max_users = get_max_users()
        current_members = await self._count_org_memberships(db, organization.id) if max_users >= 0 else 0
        projected_new = 0

        for idx, raw in enumerate(rows, start=2):  # data starts at row 2 (header is row 1)
            email = (raw.get("email") or "").strip()
            note = raw.get("note")
            has_note_column = "note" in raw
            try:
                attrs = normalize_custom_attributes({
                    k[len(IMPORT_COLUMN_PREFIX):]: v
                    for k, v in raw.items()
                    if k.startswith(IMPORT_COLUMN_PREFIX)
                })
            except AppError as e:
                report_rows.append(MembershipImportRow(
                    row=idx, email=email or None, status="error", error=e.message,
                ))
                summary.errors += 1
                continue
            row_attrs = attrs or None
            if note is not None:
                note = str(note).strip() or None
                if note and len(note) > MEMBERSHIP_NOTE_MAX_LENGTH:
                    report_rows.append(MembershipImportRow(
                        row=idx, email=email, note=note, status="error",
                        error=f"Note exceeds {MEMBERSHIP_NOTE_MAX_LENGTH} characters",
                    ))
                    summary.errors += 1
                    continue

            if not email:
                report_rows.append(MembershipImportRow(
                    row=idx, email=None, status="error", error="Missing email",
                ))
                summary.errors += 1
                continue
            if not self._is_invitable_email(email):
                report_rows.append(MembershipImportRow(
                    row=idx, email=email, status="error", error="Invalid email format",
                ))
                summary.errors += 1
                continue

            existing = await self._find_membership_by_email(db, email, organization.id)
            if existing:
                note_changed = has_note_column and (existing.note or None) != (note or None)
                current_attrs = dict(existing.custom_attributes or {})
                merged_attrs = {**current_attrs, **attrs}
                attrs_changed = merged_attrs != current_attrs
                if not note_changed and not attrs_changed:
                    report_rows.append(MembershipImportRow(
                        row=idx, email=email, note=note, custom_attributes=row_attrs, status="unchanged",
                    ))
                    summary.unchanged += 1
                else:
                    if not dry_run:
                        if note_changed:
                            existing.note = note
                        if attrs_changed:
                            existing.custom_attributes = normalize_custom_attributes(merged_attrs) or None
                        await db.flush()
                    report_rows.append(MembershipImportRow(
                        row=idx, email=email, note=note, custom_attributes=row_attrs, status="updated",
                    ))
                    summary.updated += 1
                continue

            # New email — invite as a new pending membership.
            # Gate against the license seat cap using the running projection so the
            # overflow is reported identically in dry-run and real runs.
            if max_users >= 0 and current_members + projected_new >= max_users:
                report_rows.append(MembershipImportRow(
                    row=idx, email=email, note=note, status="error",
                    error=(
                        f"User limit reached for your license ({max_users}). "
                        "Contact sales to increase your seat count."
                    ),
                ))
                summary.errors += 1
                continue
            projected_new += 1

            if dry_run:
                report_rows.append(MembershipImportRow(
                    row=idx, email=email, note=note, custom_attributes=row_attrs, status="created",
                ))
                summary.created += 1
            else:
                try:
                    await self.add_member(
                        db,
                        MembershipCreate(
                            organization_id=organization.id,
                            email=email,
                            # None = the org's default member role, same as
                            # the Add-member modal (resolved in add_member).
                            role=None,
                            note=note,
                            custom_attributes=row_attrs,
                        ),
                        current_user,
                    )
                    report_rows.append(MembershipImportRow(
                        row=idx, email=email, note=note, custom_attributes=row_attrs, status="created",
                    ))
                    summary.created += 1
                except HTTPException as e:
                    report_rows.append(MembershipImportRow(
                        row=idx, email=email, note=note, status="error",
                        error=str(e.detail),
                    ))
                    summary.errors += 1

        if not dry_run:
            await db.commit()

        return MembershipImportReport(dry_run=dry_run, summary=summary, rows=report_rows)

    async def _find_membership_by_email(self, db: AsyncSession, email: str, organization_id: str) -> Optional[Membership]:
        """Find a membership in this org by email, whether the user has registered or not."""
        user_q = await db.execute(select(User).where(User.email == email))
        user = user_q.scalar_one_or_none()
        if user:
            m_q = await db.execute(
                select(Membership).where(
                    Membership.user_id == user.id,
                    Membership.organization_id == organization_id,
                )
            )
            membership = m_q.scalar_one_or_none()
            if membership:
                return membership

        m_q = await db.execute(
            select(Membership).where(
                Membership.email == email,
                Membership.organization_id == organization_id,
            )
        )
        return m_q.scalar_one_or_none()

    def _parse_membership_import(self, file_bytes: bytes, filename: str) -> List[dict]:
        """Parse .xlsx or .csv into a list of {email, note} dicts.

        Header row is required. Column matching is case-insensitive and
        whitespace-trimmed. Columns other than ``email`` and ``note`` are
        ignored. Raises HTTPException(400) on unparseable input or empty file.
        """
        name = (filename or "").lower()
        ext = name.rsplit(".", 1)[-1] if "." in name else ""

        if ext in ("xlsx", "xlsm"):
            try:
                from openpyxl import load_workbook
            except ImportError as e:
                raise HTTPException(status_code=500, detail=f"Excel parsing unavailable: {e}")
            try:
                wb = load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Failed to read xlsx: {e}")
            ws = wb.active
            rows_iter = ws.iter_rows(values_only=True)
            try:
                header = next(rows_iter)
            except StopIteration:
                raise HTTPException(status_code=400, detail="Empty file")
            header_map = self._build_header_map(header)
            self._require_email_column(header_map)
            data_rows = []
            for raw in rows_iter:
                if all(cell is None or (isinstance(cell, str) and not cell.strip()) for cell in raw):
                    continue
                data_rows.append({key: raw[idx] if idx < len(raw) else None for key, idx in header_map.items()})
                if len(data_rows) >= self.MEMBERSHIP_IMPORT_MAX_ROWS:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Import exceeds max {self.MEMBERSHIP_IMPORT_MAX_ROWS} rows",
                    )
            return data_rows

        if ext == "csv" or not ext:
            try:
                text = file_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = file_bytes.decode("latin-1")
            reader = csv.reader(io.StringIO(text))
            try:
                header = next(reader)
            except StopIteration:
                raise HTTPException(status_code=400, detail="Empty file")
            header_map = self._build_header_map(header)
            self._require_email_column(header_map)
            data_rows = []
            for raw in reader:
                if not any((c or "").strip() for c in raw):
                    continue
                data_rows.append({key: raw[idx] if idx < len(raw) else None for key, idx in header_map.items()})
                if len(data_rows) >= self.MEMBERSHIP_IMPORT_MAX_ROWS:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Import exceeds max {self.MEMBERSHIP_IMPORT_MAX_ROWS} rows",
                    )
            return data_rows

        raise HTTPException(status_code=400, detail=f"Unsupported file type: .{ext}")

    @staticmethod
    def _build_header_map(header_row) -> dict:
        """Map known column names (case-insensitive) to their column indexes.

        ``attr.<key>`` columns map to ``attr.<key>`` with the key's own case
        kept (attribute names are case-sensitive; only the prefix is not).
        """
        from app.services.member_attributes import IMPORT_COLUMN_PREFIX
        mapping = {}
        for idx, name in enumerate(header_row or []):
            if name is None:
                continue
            raw_name = str(name).strip()
            key = raw_name.lower()
            if key in ("email", "note") and key not in mapping:
                mapping[key] = idx
            elif key.startswith(IMPORT_COLUMN_PREFIX) and len(raw_name) > len(IMPORT_COLUMN_PREFIX):
                attr_key = IMPORT_COLUMN_PREFIX + raw_name[len(IMPORT_COLUMN_PREFIX):].strip()
                if attr_key not in mapping:
                    mapping[attr_key] = idx
        return mapping

    @staticmethod
    def _require_email_column(header_map: dict) -> None:
        if "email" not in header_map:
            raise HTTPException(
                status_code=400,
                detail="Missing required 'email' column in header row",
            )
