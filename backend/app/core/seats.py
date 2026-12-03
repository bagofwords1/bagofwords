# Seat limits for organization memberships.
#
# The enterprise license can cap members per organization three ways:
#   - ``max_users``          overall cap (active members + pending invites)
#   - ``max_builder_users``  Builder seats
#   - ``max_regular_users``  Regular seats
# -1 (or an omitted claim) means unlimited for each. They apply together.
#
# Seat types
# ----------
# A membership is **Regular** when its effective permissions (the same union the
# permission resolver builds: roles, custom roles, groups, direct/role/group
# resource grants, agent ownership) stay within ``REGULAR_ORG_PERMISSIONS`` and
# ``REGULAR_RESOURCE_PERMISSIONS`` below — i.e. the member can use the workspace
# and query agents but not build or administer anything. Every other membership
# is a **Builder**: org admins, any other org permission, any agent/connection
# management grant, folder management, LLM provider management, group managers.
# Because Regular is an allowlist, a permission added later counts as Builder
# until someone deliberately adds it here. ``seat_type`` is the one rule; the
# bulk counter ``classify_org_seats`` applies the same rule to a whole org in a
# constant number of queries (it never resolves permissions member by member).
#
# Every membership holds exactly one seat, so ``total == builder + regular``.
# Service accounts have no Membership and hold no seat. Pending invites hold a
# seat already, typed by the role(s) and groups staged on the invite.
#
# Membership-creating paths enforce the overall cap up front:
#   - admin invite / CSV import      (app.services.organization_service)
#   - domain signup + chat provision (app.core.auth)
#   - LDAP group sync                (app.ee.ldap.sync_service)
#   - SCIM provisioning              (app.ee.scim.service)
#   - OIDC group sync                (app.ee.oidc.group_sync_service)
#
# Semantics ("block only truly new members"): only the creation of a *new*
# membership beyond the cap is refused. Existing members already count toward the
# total and are never re-added, so a re-login or re-sync of someone already in the
# org always passes — nobody is ever removed or locked out by the cap.

from dataclasses import dataclass
from typing import Dict, Optional

from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException


async def count_org_memberships(db: AsyncSession, organization_id) -> int:
    """Count live memberships in an org — active members and pending invites alike.

    Pending invites (user_id is NULL) count too, so the seat cap can't be bypassed
    by leaving invites unaccepted. Soft-deleted rows are excluded (membership
    removal is a hard delete today, so this matches the live total either way).
    """
    from app.models.membership import Membership

    result = await db.execute(
        select(func.count(Membership.id)).where(
            Membership.organization_id == organization_id,
            Membership.deleted_at.is_(None),
        )
    )
    return result.scalar() or 0


async def seats_remaining(db: AsyncSession, organization_id) -> Optional[int]:
    """Seats still available under the license cap, or ``None`` if unlimited.

    Returns ``None`` when no active license cap applies (``max_users == -1``).
    Otherwise returns ``max(0, cap - current_members)``; ``0`` means the org is full.
    """
    from app.ee.license import get_max_users

    max_users = get_max_users()
    if max_users < 0:
        return None
    current = await count_org_memberships(db, organization_id)
    return max(0, max_users - current)


async def has_seat_for(db: AsyncSession, organization_id, adding: int = 1) -> bool:
    """True if ``adding`` new membership(s) fit under the license seat cap.

    Always True when unlicensed/unset (unlimited). Use this on auto-provisioning
    paths that should degrade gracefully (skip/deny) rather than surface an error.
    """
    remaining = await seats_remaining(db, organization_id)
    if remaining is None:
        return True
    return adding <= remaining


async def enforce_seat_limit(db: AsyncSession, organization_id, adding: int = 1) -> None:
    """Raise HTTP 402 if ``adding`` member(s) would exceed the license seat cap.

    No-op when unlicensed/unset (unlimited). Use this on paths that surface the cap
    to a caller as an error (admin invite, SCIM provisioning).
    """
    if await has_seat_for(db, organization_id, adding):
        return

    from app.ee.license import get_max_users

    max_users = get_max_users()
    raise HTTPException(
        status_code=402,
        detail=(
            f"User limit reached for your license ({max_users}). "
            "Contact sales to increase your seat count."
        ),
    )


# ── Seat types ─────────────────────────────────────────────────────────────

SEAT_BUILDER = "builder"
SEAT_REGULAR = "regular"


def _regular_org_permissions() -> frozenset:
    from app.core.permissions_registry import DEFAULT_MEMBER_PERMISSIONS

    # The default member role (baseline + access_workspace, view_code,
    # run_custom_code) plus agent sandboxes: using the product, not building it.
    return frozenset(DEFAULT_MEMBER_PERMISSIONS) | {"use_agent_sandbox"}


REGULAR_ORG_PERMISSIONS: frozenset = _regular_org_permissions()

# Resource grants a Regular member may hold, by resource type. A grant with an
# empty permission list (plain agent membership: "may query this agent") is
# Regular too. Folder `view` expands to folder `browse` and agent `query` in the
# resolver; both are listed so a resolved set classifies the same as a raw one.
REGULAR_RESOURCE_PERMISSIONS: Dict[str, frozenset] = {
    "data_source": frozenset({"view", "view_schema", "query"}),
    "folder": frozenset({"view", "browse"}),
    "project": frozenset({"view", "manage"}),
    "sandbox_environment": frozenset({"use"}),
    "llm_model": frozenset({"use"}),
}


def _is_regular(org_permissions, resource_permissions) -> bool:
    """The allowlist test shared by ``seat_type`` and ``classify_org_seats``.

    ``resource_permissions`` is an iterable of ``(resource_type, perms)``.
    """
    if not set(org_permissions or ()) <= REGULAR_ORG_PERMISSIONS:
        return False
    for resource_type, perms in resource_permissions:
        allowed = REGULAR_RESOURCE_PERMISSIONS.get(resource_type, frozenset())
        if not set(perms or ()) <= allowed:
            return False
    return True


def seat_type(resolved) -> str:
    """Seat type of one member from their ``ResolvedPermissions``."""
    items = ((rtype, perms) for (rtype, _rid), perms in (resolved.resource_permissions or {}).items())
    return SEAT_REGULAR if _is_regular(resolved.org_permissions, items) else SEAT_BUILDER


def _classify_org_seats_sync(session, organization_id) -> Dict[str, str]:
    """membership id → seat type for every live membership of an org.

    Runs on a *sync* Session (call through ``AsyncSession.run_sync`` or from a
    session event) so the commit-time guard can use it too. Seven queries
    regardless of org size. Mirrors the parts of ``_resolve_permissions_inner``
    that can change a seat type; expansions that only ever add allowlisted
    permissions (folder view → agent query, group default model → model use)
    or that only follow from a grant that is already Builder (connection
    ``manage_data_sources`` → agent ``manage``) are not repeated.
    """
    from app.core.permission_resolver import FULL_ADMIN, GROUP_MANAGER_PERMISSION
    from app.core.permissions_registry import DEFAULT_MEMBER_PERMISSIONS
    from app.models.data_source import DataSource
    from app.models.group import Group
    from app.models.group_membership import GroupMembership
    from app.models.membership import Membership
    from app.models.resource_grant import ResourceGrant
    from app.models.role import Role
    from app.models.role_assignment import RoleAssignment

    org_id = str(organization_id)
    members = session.execute(
        select(Membership.id, Membership.user_id, Membership.role).where(
            Membership.organization_id == org_id, Membership.deleted_at.is_(None),
        )
    ).all()
    if not members:
        return {}

    groups = {
        str(gid): ext for gid, ext in session.execute(
            select(Group.id, Group.external_provider).where(
                Group.organization_id == org_id, Group.deleted_at.is_(None),
            )
        ).all()
    }
    groups_by_user: Dict[str, set] = {}
    groups_by_membership: Dict[str, set] = {}
    if groups:
        for gid, uid, mid in session.execute(
            select(GroupMembership.group_id, GroupMembership.user_id, GroupMembership.membership_id).where(
                GroupMembership.group_id.in_(list(groups)), GroupMembership.deleted_at.is_(None),
            )
        ).all():
            if uid:
                groups_by_user.setdefault(str(uid), set()).add(str(gid))
            if mid:
                groups_by_membership.setdefault(str(mid), set()).add(str(gid))

    roles: Dict[str, list] = {}
    system_role_by_name: Dict[str, str] = {}
    override_by_name: Dict[str, str] = {}
    for rid, name, perms, role_org, is_system, overrides in session.execute(
        select(Role.id, Role.name, Role.permissions, Role.organization_id, Role.is_system,
               Role.overrides_system_role).where(
            (Role.organization_id == org_id) | Role.organization_id.is_(None),
            Role.deleted_at.is_(None),
        )
    ).all():
        roles[str(rid)] = perms if isinstance(perms, list) else []
        if role_org is None and is_system:
            system_role_by_name[name] = str(rid)
        if role_org is not None and overrides:
            override_by_name[overrides] = str(rid)

    ra_by_principal: Dict[tuple, set] = {}
    for role_id, ptype, pid in session.execute(
        select(RoleAssignment.role_id, RoleAssignment.principal_type, RoleAssignment.principal_id).where(
            RoleAssignment.organization_id == org_id, RoleAssignment.deleted_at.is_(None),
        )
    ).all():
        if str(role_id) in roles:  # live roles only, as the resolver's join
            ra_by_principal.setdefault((ptype, str(pid)), set()).add(str(role_id))

    grants_by_principal: Dict[tuple, list] = {}
    group_manager_grants: Dict[str, set] = {}  # user id → group ids
    for rtype, rid, ptype, pid, perms in session.execute(
        select(ResourceGrant.resource_type, ResourceGrant.resource_id, ResourceGrant.principal_type,
               ResourceGrant.principal_id, ResourceGrant.permissions).where(
            ResourceGrant.organization_id == org_id, ResourceGrant.deleted_at.is_(None),
        )
    ).all():
        perms = perms if isinstance(perms, list) else []
        if rtype == "group":
            # Only the authoritative group-manager tier survives resolution
            # (apply_group_manager_grants): a user-held manage_members grant
            # on a live, hand-managed group the user is in.
            if ptype == "user" and GROUP_MANAGER_PERMISSION in perms:
                group_manager_grants.setdefault(str(pid), set()).add(str(rid))
            continue
        grants_by_principal.setdefault((ptype, str(pid)), []).append((rtype, perms))

    owners = {
        str(uid) for (uid,) in session.execute(
            select(DataSource.owner_user_id).where(
                DataSource.organization_id == org_id,
                DataSource.deleted_at.is_(None),
                DataSource.owner_user_id.isnot(None),
            ).distinct()
        ).all()
    }

    def _system_role_id(name: str) -> Optional[str]:
        # resolve_assignable_system_role: a per-org override wins.
        return override_by_name.get(name) or system_role_by_name.get(name)

    out: Dict[str, str] = {}
    for mid, uid, legacy_role in members:
        mid = str(mid)
        if uid:
            uid = str(uid)
            if uid in owners:
                out[mid] = SEAT_BUILDER
                continue
            member_groups = groups_by_user.get(uid, set())
            role_ids = set(ra_by_principal.get(("user", uid), set()))
            for gid in member_groups:
                role_ids |= ra_by_principal.get(("group", gid), set())
            org_perms: set = set()
            for rid in role_ids:
                org_perms.update(roles[rid])
            if not role_ids:
                # The resolver's transitional legacy-role net.
                if legacy_role == "admin":
                    org_perms.add(FULL_ADMIN)
                elif legacy_role == "member":
                    override = override_by_name.get("member")
                    org_perms.update(roles[override] if override else DEFAULT_MEMBER_PERMISSIONS)
            principals = [("user", uid)] + [("group", g) for g in member_groups] + [("role", r) for r in role_ids]
            managed = {
                g for g in group_manager_grants.get(uid, set())
                if g in member_groups and groups.get(g) is None
            }
            if managed:
                out[mid] = SEAT_BUILDER
                continue
        else:
            # Pending invite: what acceptance will grant — the built-in role
            # named on the invite (ensure_system_role_assignment, built-ins
            # only), roles staged on the invite, and its staged groups.
            member_groups = groups_by_membership.get(mid, set())
            role_ids = set(ra_by_principal.get(("membership", mid), set()))
            sys_role = _system_role_id(legacy_role or "member")
            if sys_role:
                role_ids.add(sys_role)
            for gid in member_groups:
                role_ids |= ra_by_principal.get(("group", gid), set())
            org_perms = set()
            for rid in role_ids:
                org_perms.update(roles[rid])
            principals = [("group", g) for g in member_groups] + [("role", r) for r in role_ids]
        grant_items = [item for p in principals for item in grants_by_principal.get(p, [])]
        out[mid] = SEAT_REGULAR if _is_regular(org_perms, grant_items) else SEAT_BUILDER
    return out


async def classify_org_seats(db: AsyncSession, organization_id) -> Dict[str, str]:
    """membership id → ``"builder"`` | ``"regular"`` for every live membership."""
    return await db.run_sync(lambda s: _classify_org_seats_sync(s, organization_id))


@dataclass(frozen=True)
class SeatUsage:
    builder: int = 0
    regular: int = 0

    @property
    def total(self) -> int:
        return self.builder + self.regular


@dataclass(frozen=True)
class SeatLimits:
    """License seat caps; -1 means unlimited."""
    total: int = -1
    builder: int = -1
    regular: int = -1

    @property
    def any(self) -> bool:
        return self.total >= 0 or self.builder >= 0 or self.regular >= 0


def current_seat_limits() -> SeatLimits:
    from app.ee.license import get_max_builder_users, get_max_regular_users, get_max_users

    return SeatLimits(total=get_max_users(), builder=get_max_builder_users(), regular=get_max_regular_users())


def _usage_from(classes: Dict[str, str]) -> SeatUsage:
    builders = sum(1 for v in classes.values() if v == SEAT_BUILDER)
    return SeatUsage(builder=builders, regular=len(classes) - builders)


def _org_seat_usage_sync(session, organization_id) -> SeatUsage:
    return _usage_from(_classify_org_seats_sync(session, organization_id))


async def org_seat_usage(db: AsyncSession, organization_id) -> SeatUsage:
    """Builder / Regular / total seats an org uses right now."""
    return _usage_from(await classify_org_seats(db, organization_id))
