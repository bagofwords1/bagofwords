"""
Centralized RBAC permission resolver.

Resolves a user's effective permissions (org-level and resource-level)
by unioning all roles assigned directly or via groups.

The resolver is cached per-request on request.state to avoid repeated queries.
"""
import logging
from typing import Optional
from dataclasses import dataclass, field
from sqlalchemy import select, and_, or_, func
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException

from app.models.role import Role
from app.models.role_assignment import RoleAssignment
from app.models.resource_grant import ResourceGrant
from app.models.group import Group
from app.models.group_membership import GroupMembership

logger = logging.getLogger(__name__)

FULL_ADMIN = "full_admin_access"

# Org-level permissions that implicitly grant specific per-resource permissions.
# E.g. holding `manage_instructions` at the org level means the user can
# create/edit instructions on any data source, without needing per-DS grants.
# Likewise, `manage_connections` (org-level connection admin) implies the
# ability to create data sources/agents on any connection, so a connection
# admin doesn't need a per-connection `manage_data_sources` grant.
ORG_PERM_IMPLIES_RESOURCE: dict[str, dict[str, set[str]]] = {
    "manage_instructions": {"data_source": {"manage_instructions"}},
    "manage_entities":     {"data_source": {"create_entities"}},
    "manage_evals":        {"data_source": {"manage_evals"}},
    # Org connection-admin: manage every connection's config AND create agents
    # on any connection. It is deliberately NOT `manage_data_sources` — managing
    # *other people's* agents stays an explicit, opt-in per-connection grant.
    "manage_connections":  {"connection": {"manage_connection", "create_data_sources"}},
    # Org harness-admin: edit and use every harness.
    "manage_harnesses":    {"harness": {"manage", "use"}},
    # Org secrets-admin: edit and use every organization secret.
    "manage_secrets":      {"secret": {"manage", "use"}},
}

# Org-level permissions that imply OTHER org-level permissions. Expanded once,
# where the resolved set is built, so route checks, whoami and the frontend
# permission store all see the same closure — rather than every call site having
# to remember the pair.
ORG_PERM_IMPLIES_ORG: dict[str, set[str]] = {
    # Editing and executing code you are not allowed to read is not a coherent
    # state, so the edit permission carries the read permission with it.
    "run_custom_code": {"view_code"},
    # The org connection admin can create connections too.
    "manage_connections": {"create_connections"},
    # Approving a broadcast run means you can also define one; the org
    # broadcast admin can do both.
    "send_broadcasts": {"create_broadcasts"},
    "manage_broadcasts": {"create_broadcasts", "send_broadcasts"},
    # The org harness admin can create harnesses too.
    "manage_harnesses": {"create_harnesses"},
    # The org secrets admin can create secrets too.
    "manage_secrets": {"create_secrets"},
}


def expand_org_permissions(org_permissions: set) -> set:
    """Close an org-permission set over ORG_PERM_IMPLIES_ORG (one level)."""
    for held, implied in ORG_PERM_IMPLIES_ORG.items():
        if held in org_permissions:
            org_permissions.update(implied)
    return org_permissions


# A `manage` grant on a data source is the agent-owner/manager tier: it is a
# superset that implies the specific management permissions enforced across the
# agent's surfaces (instructions, entities, evals, membership). This is what
# lets a non-admin who creates/owns an agent fully manage *that* agent without
# extra per-permission grants, while still scoping them to their own agents —
# unlike the org-level `manage_*` perms which apply to every data source.
RESOURCE_PERM_IMPLIES: dict[str, dict[str, set[str]]] = {
    "data_source": {
        "manage": {
            "manage_instructions",
            "create_entities",
            "manage_evals",
            "train_models",
            "manage_models",
            "manage_members",
            "view",
            "view_schema",
        },
    },
    "connection": {
        # Managing all agents on a connection includes being able to create them.
        "manage_data_sources": {"create_data_sources"},
    },
    "llm_provider": {
        # A provider manager (resource grant set on the provider by an org LLM
        # admin) manages that provider and its models — not org-wide LLM
        # settings. Implying `manage_llm` on the provider lets the
        # resource-scoped route door admit them; each route then checks the
        # specific provider (app/routes/llm.py, _require_provider_manage).
        "manage": {"manage_llm"},
    },
    "project": {
        # Managing a project implies seeing it.
        "manage": {"view"},
    },
    "harness": {
        # Whoever can edit a harness can run with it.
        "manage": {"use"},
    },
    "secret": {
        # Whoever can edit a secret can use it.
        "manage": {"use"},
    },
}


def _grant_implies(resource_type: str, granted: set, permission: str) -> bool:
    """True if any held resource grant implies `permission` (e.g. `manage`)."""
    by_perm = RESOURCE_PERM_IMPLIES.get(resource_type, {})
    for held in granted:
        if permission in by_perm.get(held, set()):
            return True
    return False


@dataclass
class ResolvedPermissions:
    """Resolved effective permissions for a user within an organization."""

    org_permissions: set = field(default_factory=set)
    resource_permissions: dict = field(default_factory=dict)  # (resource_type, resource_id) -> set[str]
    role_names: list = field(default_factory=list)

    def has_org_permission(self, permission: str) -> bool:
        """Check if user has an org-level permission. full_admin_access bypasses."""
        return FULL_ADMIN in self.org_permissions or permission in self.org_permissions

    def has_resource_permission(self, resource_type: str, resource_id: str, permission: str) -> bool:
        """Check if user has a specific resource-level permission.

        Tiers: full_admin → implicit view/view_schema (any grant) →
        org-perm implications (ORG_PERM_IMPLIES_RESOURCE) → grant implications
        (RESOURCE_PERM_IMPLIES, e.g. `manage` ⇒ manage_instructions) →
        explicit grant.
        """
        if FULL_ADMIN in self.org_permissions:
            return True
        key = (resource_type, resource_id)
        # `view` and `view_schema` are implicit: any grant on the resource
        # implies the holder can see the resource and its schema. They are
        # no longer surfaced as explicit checkbox permissions.
        if resource_type == "data_source" and permission in ("view", "view_schema"):
            if key in self.resource_permissions:
                return True
        # Implied by an org-level admin permission
        for org_perm in self.org_permissions:
            implied = ORG_PERM_IMPLIES_RESOURCE.get(org_perm, {}).get(resource_type)
            if implied and permission in implied:
                return True
        granted = self.resource_permissions.get(key, set())
        # Implied by a superset grant on this resource (e.g. `manage`).
        if _grant_implies(resource_type, granted, permission):
            return True
        # Explicit grant
        return permission in granted

    def has_any_resource_permission(self, permission: str, resource_type: str | None = None) -> bool:
        """True if the user holds `permission` on at least one resource, via an
        explicit grant or a superset grant (e.g. `manage`).

        Used by resource-scoped route gating as a cheap pre-filter before the
        specific resource_id is checked in the route body — it must honour the
        same grant implications as ``has_resource_permission`` so an agent
        manager (holding only `manage`) isn't rejected at the door.
        """
        if FULL_ADMIN in self.org_permissions:
            return True
        for (rtype, _rid), perms in self.resource_permissions.items():
            if resource_type is not None and rtype != resource_type:
                continue
            if permission in perms or _grant_implies(rtype, perms, permission):
                return True
        return False

    def has_resource_membership(self, resource_type: str, resource_id: str) -> bool:
        """Binary check — is user a member of this resource at all? (non-enterprise path)"""
        if FULL_ADMIN in self.org_permissions:
            return True
        key = (resource_type, resource_id)
        return key in self.resource_permissions


async def principal_belongs_to_org(db: AsyncSession, user, org_id: str) -> bool:
    """Whether a principal is bound to an organization.

    Humans are bound via a ``Membership`` row. Service accounts have no
    ``Membership`` (so they consume no seat and never appear in member lists);
    they are bound via a ``ServiceAccount`` row whose ``organization_id``
    matches and which is not disabled/deleted.
    """
    from app.models.membership import Membership

    if getattr(user, "is_service_account", False):
        from app.models.service_account import ServiceAccount
        # Existence check (not scalar_one_or_none): same duplicate-tolerance as the
        # membership branch below, so two rows for the same (user, org) can never
        # turn this binding check into a MultipleResultsFound 500.
        result = await db.execute(
            select(ServiceAccount.id).where(
                ServiceAccount.user_id == str(user.id),
                ServiceAccount.organization_id == str(org_id),
                ServiceAccount.disabled_at.is_(None),
                ServiceAccount.deleted_at.is_(None),
            ).limit(1)
        )
        return result.first() is not None

    # Existence check, NOT scalar_one_or_none(): a user with two live membership
    # rows for the same org (a duplicate that provisioning paths could create —
    # see claim_pending_invite) would make scalar_one_or_none() raise
    # MultipleResultsFound, which 500s get_current_organization and every
    # org-scoped route that depends on it (the model list, completion, ...),
    # presenting to the user as "no available models" / unable to query. The
    # binding question only needs "does at least one row exist", so limit(1).
    result = await db.execute(
        select(Membership.id).where(
            Membership.user_id == str(user.id),
            Membership.organization_id == str(org_id),
            Membership.deleted_at.is_(None),
        ).limit(1)
    )
    return result.first() is not None


async def principal_can_act_in_org(db: AsyncSession, user, org_id: str) -> bool:
    """Whether background work may still run AS ``user`` in ``org_id``.

    Use this from deferred jobs (scheduled prompts, agent wake-ups), which run
    long after any request authenticated the user. It needs two things:

    - The org binding (``principal_belongs_to_org``). Covers removal from
      the members list and directory syncs.
    - An active login, for humans. SCIM DELETE deprovisions by setting
      ``is_active=False`` and keeps the membership row, so the binding alone
      misses it. Service accounts are inactive by construction, so for them
      the ``ServiceAccount`` binding (which honours ``disabled_at``) decides.
    """
    if user is None:
        return False
    if not getattr(user, "is_service_account", False) and not getattr(user, "is_active", False):
        return False
    return await principal_belongs_to_org(db, user, org_id)


async def assert_principal_belongs_to_org(db: AsyncSession, user, org_id: str) -> None:
    """Raise 403 unless ``user`` is bound to ``org_id`` (member or service account).

    The single membership invariant: whenever a user id and an org id both
    exist for a request/job, the principal must still be bound to that org.
    Enforced at every non-bootstrap entry point (HTTP org dependency, MCP auth,
    completion creation, scheduled-prompt execution, external-platform messages)
    so a removed member can't keep acting in the org via any surface that
    bypasses ``@requires_permission``.
    """
    if not await principal_belongs_to_org(db, user, org_id):
        raise HTTPException(status_code=403, detail="User is not a member of this organization")


def can_create_agents_somewhere(resolved: "ResolvedPermissions") -> bool:
    """True if the user may build an agent on at least one connection, or
    anywhere in the org.

    This is what gates a *connectionless* agent (instructions, files and a
    description; no data). It exposes no connection, and linking one later
    runs the per-connection ``create_data_sources`` check on that connection,
    so anyone trusted to build agents somewhere may create an empty one.
    Creating a *new* connection inline is a different capability and is not
    covered by this check.
    """
    if resolved.has_org_permission("create_data_source"):
        return True
    # Org perms that imply per-connection create_data_sources on every
    # connection (e.g. manage_connections).
    for org_perm in resolved.org_permissions:
        if "create_data_sources" in ORG_PERM_IMPLIES_RESOURCE.get(org_perm, {}).get("connection", set()):
            return True
    return resolved.has_any_resource_permission("create_data_sources", "connection")


def has_workspace_access(org_permissions, *, programmatic: Optional[bool] = None) -> bool:
    """Whether a resolved org permission set may use the BOW workspace (as
    opposed to only the artifacts shared with its holder).

    ``access_api`` counts as workspace access when the request is
    programmatic (an API key, or any credential on MCP; see
    request_origin.programmatic_request): an app user granted it uses the API
    as a member would and still sees only their apps in the browser.
    ``programmatic`` defaults to the current request's; pass False where the
    answer must not depend on how the caller signed in (the stored
    app_user/member label)."""
    from app.core.permissions_registry import API_ACCESS, WORKSPACE_ACCESS

    if FULL_ADMIN in org_permissions or WORKSPACE_ACCESS in org_permissions:
        return True
    if API_ACCESS not in org_permissions:
        return False
    if programmatic is None:
        from app.core.request_origin import programmatic_request
        programmatic = programmatic_request()
    return bool(programmatic)


async def resolve_assignable_system_role(
    db: AsyncSession, org_id: str, role_name: str,
) -> Optional[Role]:
    """Return the ``Role`` row an assignment for the built-in ``role_name`` in
    ``org_id`` should target.

    An enterprise org may customize a built-in role (``member`` or ``app_user``)
    by materializing an editable, org-scoped override (see
    ``rbac_service._materialize_system_role_override``). When such an override
    exists it is the role members of that org should hold, so that the admin's
    permission edits actually reach them; otherwise the global system row is the
    default shared by every org.

    This is the single point every assignment-creating path resolves through
    (invite acceptance, SCIM/LDAP/OIDC/SAML provisioning, service accounts, the
    org-service helpers), so a materialized override is honored everywhere.
    """
    override = (await db.execute(
        select(Role).where(
            Role.organization_id == org_id,
            Role.overrides_system_role == role_name,
            Role.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if override is not None:
        return override
    return (await db.execute(
        select(Role).where(
            Role.name == role_name,
            Role.is_system == True,
            Role.organization_id.is_(None),
            Role.deleted_at.is_(None),
        )
    )).scalar_one_or_none()


async def resolve_assignable_role(
    db: AsyncSession, org_id: str, role_name: str,
) -> Optional[Role]:
    """Return the ``Role`` an assignment for ``role_name`` in ``org_id`` should
    target, admitting a **custom, org-scoped role** as well as a system role.

    ``resolve_assignable_system_role`` resolves only built-in roles and their
    per-org overrides, so a provisioning path handed a custom role name — an
    org's own ``auto_invite_role`` in the sign-up policy, an OIDC mapping's
    role — got ``None`` and silently granted nothing, leaving the user with no
    real role. This wrapper falls back to a custom role of that exact name in
    the org, so every role an admin can pick for auto-provisioning actually
    reaches the user. A system role still wins on a name collision (it is
    resolved first), and a missing name still returns ``None``.
    """
    system = await resolve_assignable_system_role(db, org_id, role_name)
    if system is not None:
        return system
    return (await db.execute(
        select(Role).where(
            Role.organization_id == org_id,
            Role.name == role_name,
            Role.is_system == False,
            Role.deleted_at.is_(None),
        )
    )).scalar_one_or_none()


async def ensure_system_role_assignment(
    db: AsyncSession, org_id: str, user_id: str, role_name: str,
    *, allow_custom: bool = True,
) -> None:
    """Idempotently ensure ``user_id`` holds the role ``role_name`` in
    ``org_id`` (RBAC path). Does NOT commit — the caller commits.

    Used by provisioning paths (SCIM/LDAP/OIDC) that create a ``Membership`` so
    the user gets a real ``role_assignment`` instead of relying on the resolver's
    transitional legacy-role net. ``role_name`` may be a system role (honoring a
    per-org override) or a custom, org-scoped role — both resolve through
    ``resolve_assignable_role`` — so an org's own ``auto_invite_role`` reaches
    the user instead of being dropped.

    ``allow_custom=False`` resolves built-in roles only. Invite acceptance uses
    it: an invite's custom roles live in its pending role assignments, which an
    admin may have edited since; the name in ``Membership.role`` is the one it
    was created with, and granting it would restore a role the admin removed.
    """
    from app.models.role_assignment import RoleAssignment

    if role_name == "member":
        # Provisioning paths ask for `member` by name. A membership that was
        # created as an app user's (a host application's sign-in, see
        # core/workspace_access) gets the role it says, not the workspace.
        from app.core.permissions_registry import APP_USER_ROLE
        from app.models.membership import Membership

        stated = (await db.execute(
            select(Membership.role).where(
                Membership.user_id == user_id, Membership.organization_id == org_id,
                Membership.deleted_at.is_(None)).limit(1)
        )).scalar_one_or_none()
        if stated == APP_USER_ROLE:
            role_name = APP_USER_ROLE
    resolve = resolve_assignable_role if allow_custom else resolve_assignable_system_role
    role = await resolve(db, org_id, role_name)
    if not role:
        return
    existing = (await db.execute(
        select(RoleAssignment).where(
            RoleAssignment.organization_id == org_id,
            RoleAssignment.role_id == role.id,
            RoleAssignment.principal_type == "user",
            RoleAssignment.principal_id == user_id,
            RoleAssignment.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    if existing:
        return
    db.add(RoleAssignment(
        organization_id=org_id,
        role_id=role.id,
        principal_type="user",
        principal_id=user_id,
    ))


async def lift_app_user(db: AsyncSession, org_id: str, user_id: str, role_name: str,
                        *, allow_custom: bool = True) -> bool:
    """Replace an app user's ``app_user`` role with the workspace system role
    ``role_name`` (their other roles and groups are untouched). A no-op,
    returning False, for anyone who is not an app user. Does NOT commit.
    """
    from app.core.permissions_registry import APP_USER_ROLE
    from app.models.membership import Membership
    from app.models.role_assignment import RoleAssignment

    membership = (await db.execute(
        select(Membership).where(
            Membership.user_id == user_id,
            Membership.organization_id == org_id,
            Membership.deleted_at.is_(None),
        ).limit(1)
    )).scalars().first()
    if membership is None or (membership.role or "").lower() != APP_USER_ROLE:
        return False
    membership.role = role_name
    await db.flush()  # ensure_system_role_assignment below reads the stated role
    app_role = await resolve_assignable_system_role(db, org_id, APP_USER_ROLE)
    if app_role is not None:
        for row in (await db.execute(
            select(RoleAssignment).where(
                RoleAssignment.organization_id == org_id,
                RoleAssignment.role_id == app_role.id,
                RoleAssignment.principal_type == "user",
                RoleAssignment.principal_id == user_id,
            )
        )).scalars().all():
            await db.delete(row)
    await ensure_system_role_assignment(db, org_id, user_id, role_name, allow_custom=allow_custom)
    invalidate_rbac_memo(db, user_id, org_id)
    return True


async def sync_app_user_label(db: AsyncSession, org_id: str, user_id: str) -> None:
    """Keep the legacy ``Membership.role`` string telling app users and
    workspace members apart after a role assignment changed: the sign-in
    paths read it (OIDC organization mapping, invitations), and an answered
    "request full access" is closed. ``admin`` is left alone. Does NOT commit.
    """
    from app.core.permissions_registry import APP_USER_ROLE
    from app.models.membership import Membership

    membership = (await db.execute(
        select(Membership).where(
            Membership.user_id == user_id,
            Membership.organization_id == org_id,
            Membership.deleted_at.is_(None),
        ).limit(1)
    )).scalars().first()
    if membership is None or membership.role not in (APP_USER_ROLE, "member"):
        return
    invalidate_rbac_memo(db, user_id, org_id)
    workspace = has_workspace_access((await resolve_permissions(db, user_id, org_id)).org_permissions,
                                     programmatic=False)
    if workspace and membership.role == APP_USER_ROLE:
        membership.role = "member"
        from app.services.app_launcher import resolve_requests
        await resolve_requests(db, org_id, user_id)
    elif not workspace and membership.role == "member":
        membership.role = APP_USER_ROLE
    invalidate_rbac_memo(db, user_id, org_id)


async def materialize_pending_rbac(
    db: AsyncSession, membership, user_id: str
) -> None:
    """Rewrite an invite's pending (membership-keyed) RBAC onto the registered user.

    An org admin can pre-assign roles, groups and usage policies to an invite
    before the user registers. Those are stored keyed on the invite's
    ``Membership.id`` (``RoleAssignment``/``UsagePolicyAssignment`` with
    ``principal_type='membership'``, ``GroupMembership`` with ``membership_id``).
    When the invite is claimed we convert them to the user-keyed equivalents,
    de-duplicating against anything the user already has, so the resolver (which
    only knows 'user'/'group') sees the intended permissions immediately.

    Used by both invite-acceptance (``_attach_open_memberships``) and the
    provisioning paths (``claim_pending_invite``). Does NOT commit — the caller
    commits. Never raises: a missing pending-RBAC table (pre-migration) or a
    transient conflict must not block login/provisioning.
    """
    from app.models.role_assignment import RoleAssignment
    from app.models.usage_policy import UsagePolicyAssignment

    org_id = membership.organization_id
    # Flush the CALLER's own pending writes (invite claim, OAuth link, ...) to the
    # OUTER transaction first. With autoflush on, the first query inside the
    # savepoint below would otherwise pull those writes into the savepoint and
    # discard them on a swallowed rollback. Not wrapped in try: a caller-write
    # failure is the caller's to surface, not ours to swallow.
    await db.flush()
    try:
        # SAVEPOINT: on any failure (pending-RBAC tables absent pre-migration, or a
        # concurrent duplicate-RBAC conflict on flush) only the conversions below
        # roll back — the outer transaction stays clean so the caller's immediate
        # commit (SCIM/OIDC claim paths) doesn't hit PendingRollbackError.
        async with db.begin_nested():
            # Role assignments: membership principal → user principal
            ra_result = await db.execute(
                select(RoleAssignment).where(
                    RoleAssignment.organization_id == org_id,
                    RoleAssignment.principal_type == "membership",
                    RoleAssignment.principal_id == membership.id,
                    RoleAssignment.deleted_at.is_(None),
                )
            )
            for assignment in ra_result.scalars().all():
                existing = await db.execute(
                    select(RoleAssignment).where(
                        RoleAssignment.organization_id == org_id,
                        RoleAssignment.role_id == assignment.role_id,
                        RoleAssignment.principal_type == "user",
                        RoleAssignment.principal_id == user_id,
                        RoleAssignment.deleted_at.is_(None),
                    )
                )
                if existing.scalar_one_or_none():
                    await db.delete(assignment)
                else:
                    assignment.principal_type = "user"
                    assignment.principal_id = user_id

            # Group memberships: membership-keyed → user-keyed
            gm_result = await db.execute(
                select(GroupMembership).where(
                    GroupMembership.membership_id == membership.id,
                    GroupMembership.deleted_at.is_(None),
                )
            )
            for gm in gm_result.scalars().all():
                existing = await db.execute(
                    select(GroupMembership).where(
                        GroupMembership.group_id == gm.group_id,
                        GroupMembership.user_id == user_id,
                    )
                )
                if existing.scalar_one_or_none():
                    await db.delete(gm)
                else:
                    gm.user_id = user_id
                    gm.membership_id = None

            # Usage-policy (quota) assignments: membership principal → user principal
            upa_result = await db.execute(
                select(UsagePolicyAssignment).where(
                    UsagePolicyAssignment.organization_id == org_id,
                    UsagePolicyAssignment.principal_type == "membership",
                    UsagePolicyAssignment.principal_id == membership.id,
                    UsagePolicyAssignment.deleted_at.is_(None),
                )
            )
            for upa in upa_result.scalars().all():
                existing = await db.execute(
                    select(UsagePolicyAssignment).where(
                        UsagePolicyAssignment.organization_id == org_id,
                        UsagePolicyAssignment.policy_id == upa.policy_id,
                        UsagePolicyAssignment.principal_type == "user",
                        UsagePolicyAssignment.principal_id == user_id,
                        UsagePolicyAssignment.deleted_at.is_(None),
                    )
                )
                if existing.scalar_one_or_none():
                    await db.delete(upa)
                else:
                    upa.principal_type = "user"
                    upa.principal_id = user_id
            await db.flush()
    except Exception:
        # Never block the caller if pending-RBAC tables aren't present
        # (pre-migration) or a conversion hits a transient conflict.
        pass


async def stage_invite_role(db: AsyncSession, org_id: str, membership, role_name: str) -> None:
    """Give a pending invite (``user_id`` NULL) a pending role assignment for
    ``role_name`` when it is a custom role, as the Add-member path does.

    Invite acceptance grants only built-in roles from ``Membership.role``
    (``ensure_system_role_assignment(..., allow_custom=False)``), so a custom
    role must travel as an RBAC row, which an admin can then edit or remove
    before the invite is accepted. Built-in roles need nothing here. Does NOT
    commit.
    """
    from app.models.role_assignment import RoleAssignment

    if not role_name or await resolve_assignable_system_role(db, org_id, role_name) is not None:
        return
    role = await resolve_assignable_role(db, org_id, role_name)
    if role is None:
        return
    await db.flush([membership])
    db.add(RoleAssignment(
        organization_id=org_id, role_id=role.id,
        principal_type="membership", principal_id=str(membership.id),
    ))


async def insert_membership_if_absent(db: AsyncSession, membership):
    """Insert ``membership`` unless a live row for its (user_id, organization_id)
    already exists. Returns ``(row, created)``.

    Race-safe against the partial unique index ``uq_memberships_one_live_per_user_org``:
    a concurrent insert that loses the race raises IntegrityError, which is caught
    inside a SAVEPOINT (so the outer transaction — e.g. an LDAP batch — is not
    poisoned and a login is not 500'd) and the already-present row is returned.

    This is the single membership-insert primitive; every path that creates a
    ``user_id``-keyed membership routes through it so none hits an unguarded
    IntegrityError. Pending invites (``user_id`` NULL) are not constrained by the
    index, so for them the insert simply succeeds. The returned row is always
    present (never ``None``): if the conflict has no surviving live row to return
    (the winner was deleted in the same window — pathological), the original error
    is re-raised rather than handing the caller a ``None`` to dereference. Does
    NOT commit.
    """
    from app.models.membership import Membership
    from sqlalchemy.exc import IntegrityError

    # Flush the caller's unrelated pending state FIRST, in the outer transaction,
    # before the savepoint. ``begin_nested()`` pre-flushes the whole session when
    # it opens: were ``membership`` already ``add``ed at that point, the
    # conflicting INSERT would run in the OUTER transaction and a lost race would
    # roll the whole thing back (and ``expunge`` below would then fire on a dead
    # session). So ``add`` + flush the membership strictly INSIDE the savepoint,
    # where only it rolls back on conflict.
    await db.flush()
    try:
        async with db.begin_nested():
            db.add(membership)
            await db.flush([membership])
        return membership, True
    except IntegrityError:
        # The savepoint rollback already auto-expunges a pending object that was
        # ``add``ed inside it; only expunge explicitly if it somehow survived
        # (expunging a detached instance would itself raise).
        if membership in db:
            db.expunge(membership)
        if membership.user_id is None:
            raise
        existing = (await db.execute(
            select(Membership).where(
                Membership.user_id == membership.user_id,
                Membership.organization_id == membership.organization_id,
                Membership.deleted_at.is_(None),
            ).limit(1)
        )).scalars().first()
        if existing is None:
            raise
        return existing, False


def live_pending_invite():
    """SQL predicate for an invite that can still be claimed: a membership row
    nobody holds yet, not removed, and not past ``invite_expires_at``.

    Every path that turns an invite into a membership — by email or by link —
    uses this, so an expired invite is never claimed; it stays pending until
    an admin resends it (which opens a new window). Invites written before
    expiry existed have no ``invite_expires_at`` and do not expire.
    """
    from datetime import datetime
    from app.models.membership import Membership

    return and_(
        Membership.user_id.is_(None),
        Membership.deleted_at.is_(None),
        or_(Membership.invite_expires_at.is_(None), Membership.invite_expires_at > datetime.utcnow()),
    )


async def claim_pending_invite(db: AsyncSession, user, org_id: str):
    """Attach an open email invite to ``user`` instead of creating a second row.

    An invite is a ``Membership`` row with ``user_id IS NULL`` and ``email`` set.
    The invite-acceptance path (``_attach_open_memberships``) claims these by
    email on register/login. Provisioning paths (SCIM/OIDC/LDAP) that only looked
    up a ``user_id``-keyed row never saw the leftover invite, so they created a
    SECOND membership and the later acceptance claimed the invite too — two live
    rows for the same (user, org), which is exactly what breaks
    ``principal_belongs_to_org``. Those paths call this first.

    Returns the claimed ``Membership`` (with its role assignment ensured and
    pending RBAC materialized), or ``None`` when there is no open invite to claim.
    An expired invite is not claimed (``live_pending_invite``, the same rule
    as ``_attach_open_memberships``). Does NOT commit.

    An invite is always admin intent, so ``directory_provider`` is deliberately
    left as-is (NULL for a hand-issued invite): stamping it would make an
    admin-granted membership eligible for directory cleanup (``_cleanup_org_memberships``
    deletes by ``directory_provider``). Multiple open invites for one email are
    allowed, so the most-privileged (then oldest) is claimed deterministically —
    the same ordering the dedup migration uses — instead of an arbitrary row.
    """
    from app.models.membership import Membership
    from sqlalchemy import case

    email = (getattr(user, "email", None) or "").strip().lower()
    if not email:
        return None
    role_rank = case((Membership.role == "admin", 0), (Membership.role == "member", 1), else_=2)
    invite = (await db.execute(
        select(Membership).where(
            func.lower(Membership.email) == email,
            Membership.organization_id == str(org_id),
            live_pending_invite(),
        ).order_by(role_rank, Membership.created_at.asc(), Membership.id.asc()).limit(1)
    )).scalars().first()
    if invite is None:
        return None

    # SAVEPOINT around the claim: between the caller's existence check and here, a
    # concurrent path may have created the live (user, org) membership that the
    # partial unique index now bars. Losing that race must not poison the outer
    # transaction (LDAP's batch) or 500 the login (OIDC). On conflict, drop the
    # rolled-back claim and report "nothing claimed" — the caller's create path
    # (itself savepoint-guarded) then treats the user as already a member.
    #
    # Flush the caller's unrelated pending state FIRST, in the outer transaction,
    # then stamp the claim attributes INSIDE the savepoint: ``begin_nested()``
    # pre-flushes the session on open, so a claim written before the savepoint
    # would hit the index in the OUTER transaction and roll the whole thing back.
    from sqlalchemy.exc import IntegrityError
    await db.flush()
    try:
        async with db.begin_nested():
            invite.user_id = user.id
            invite.email = None
            invite.invite_token = None
            await db.flush([invite])
    except IntegrityError:
        # Savepoint rolled back the claim; the invite (a persistent row) stays in
        # the session with its attributes restored. Detach it so the caller's
        # create path re-queries cleanly; guard in case it was already expunged.
        if invite in db:
            db.expunge(invite)
        return None
    await materialize_pending_rbac(db, invite, str(user.id))
    # Built-ins only: the invite's custom roles came across with its pending
    # RBAC above, as the admin last left them (see ensure_system_role_assignment).
    await ensure_system_role_assignment(
        db, str(org_id), str(user.id), invite.role or "member", allow_custom=False,
    )
    return invite


async def resolve_permissions(
    db: AsyncSession, user_id: str, org_id: str
) -> ResolvedPermissions:
    """
    Resolve effective permissions for a user in an organization.

    1. Find user's groups
    2. Find all roles assigned to user or their groups in this org
    3. Union all role permissions → org_permissions
    4. Add BASELINE_PERMISSIONS if the user is a member of the org — the perms
       hidden from the role editor, which no role can grant
    5. Find all resource grants for user or their groups → resource_permissions
    6. Transitional net: if NO role_assignments exist, fall back to the
       permissions implied by the legacy Membership.role (dual-read). This is a
       temporary bridge for un-backfilled/SSO-provisioned users and is removed
       once every membership is guaranteed a role_assignment.
    """
    memo = _rbac_memo(db)
    if memo is not None and (user_id, org_id) in memo:
        return memo[(user_id, org_id)]
    try:
        resolved = await _resolve_permissions_inner(db, user_id, org_id)
        if memo is not None:
            memo[(user_id, org_id)] = resolved
        return resolved
    except Exception:
        logger.error(
            "Permission resolution failed for user=%s org=%s",
            user_id, org_id, exc_info=True,
        )
        # Audit the failure
        try:
            from app.ee.audit.service import audit_service
            await audit_service.log(
                db=db,
                organization_id=org_id,
                action="rbac.resolution_failed",
                user_id=user_id,
                resource_type="permission",
                details={"error": "Permission resolution failed"},
            )
        except Exception:
            logger.debug("Failed to audit permission resolution failure", exc_info=True)
        # Return empty permissions on failure — caller will deny access
        return ResolvedPermissions()


async def _resolve_permissions_inner(
    db: AsyncSession, user_id: str, org_id: str
) -> ResolvedPermissions:
    """Inner implementation of permission resolution."""
    # 1. Get user's group IDs in this org
    group_stmt = (
        select(
            GroupMembership.group_id,
            Group.default_llm_model_id,
            Group.small_default_llm_model_id,
        )
        .join(Group, Group.id == GroupMembership.group_id)
        .where(
            GroupMembership.user_id == user_id,
            GroupMembership.deleted_at.is_(None), Group.deleted_at.is_(None),
            Group.organization_id == org_id,
        )
    )
    group_result = await db.execute(group_stmt)
    group_rows = group_result.all()
    group_ids = [row[0] for row in group_rows]
    group_default_model_ids = _group_default_model_ids(
        (row[1], row[2]) for row in group_rows
    )

    # 2. Build principal matching condition (user directly OR via groups)
    principal_conditions = [
        and_(
            RoleAssignment.principal_type == "user",
            RoleAssignment.principal_id == user_id,
        )
    ]
    if group_ids:
        principal_conditions.append(
            and_(
                RoleAssignment.principal_type == "group",
                RoleAssignment.principal_id.in_(group_ids),
            )
        )

    # 3. Fetch role assignments with joined role data
    role_stmt = (
        select(Role.id, Role.name, Role.permissions)
        .join(RoleAssignment, RoleAssignment.role_id == Role.id)
        .where(
            or_(*principal_conditions),
            # Match org-specific roles OR system roles (org_id IS NULL)
            or_(
                RoleAssignment.organization_id == org_id,
                Role.organization_id.is_(None),
            ),
            RoleAssignment.organization_id == org_id,
            RoleAssignment.deleted_at.is_(None),
            Role.deleted_at.is_(None),
        )
    )
    role_result = await db.execute(role_stmt)
    role_rows = role_result.all()

    # Union all permissions from all assigned roles
    org_permissions = set()
    role_names = []
    role_ids = []
    for role_id, role_name, permissions_list in role_rows:
        role_ids.append(role_id)
        role_names.append(role_name)
        if isinstance(permissions_list, list):
            org_permissions.update(permissions_list)

    # 3b. Membership row for this (user, org). Drives both the baseline grant
    # and the transitional legacy-role net below, in one query.
    from app.models.membership import Membership

    membership_row = (await db.execute(
        select(Membership.id, Membership.role, _has_public_folder(Membership.organization_id)).where(
            Membership.user_id == user_id,
            Membership.organization_id == org_id,
            Membership.deleted_at.is_(None),
        ).limit(1)
    )).first()

    # Transitional backward-compat net: a membership that resolves to NO RBAC
    # role assignment (e.g. a user provisioned via SCIM/LDAP/OIDC before the
    # assignment backfill ran) falls back to the permissions implied by its
    # legacy ``Membership.role`` string. This guarantees such a user is never
    # stranded with zero permissions during the RBAC transition. It only fires
    # when there are NO assignments at all, so it never masks a real RBAC role
    # (e.g. a user explicitly demoted to member keeps exactly the member set).
    # Remove once every membership is guaranteed a role_assignment.
    if not role_rows and membership_row is not None:
        from app.core.permissions_registry import DEFAULT_MEMBER_PERMISSIONS

        legacy_role = membership_row[1]
        if legacy_role == "admin":
            org_permissions.add(FULL_ADMIN)
            role_names.append("admin")
        elif legacy_role == "member":
            # Prefer a per-org member override if the org has customized the
            # member role: an assignment-less member must still see the admin's
            # edits, not the shipped default. Falls back to DEFAULT_MEMBER_
            # PERMISSIONS (which equals the baseline, so this is otherwise a
            # no-op on top of the baseline grant above).
            override = await resolve_assignable_system_role(db, org_id, "member")
            if override is not None and override.organization_id is not None \
                    and isinstance(override.permissions, list):
                org_permissions.update(override.permissions)
            else:
                org_permissions.update(DEFAULT_MEMBER_PERMISSIONS)
            role_names.append("member")

    # Baseline: every *workspace* member of the org holds these regardless of
    # which roles they have, because they are hidden from the role editor and
    # so cannot be granted through it (see permissions_registry.
    # BASELINE_PERMISSIONS). Without this, a user whose only role is a custom
    # one holds neither `view_reports` nor `manage_files` and cannot use the
    # product at all.
    # Gated on the Membership row so it never leaks to a non-member, and so
    # service accounts (bound via ServiceAccount, no Membership) keep exactly
    # the permissions their role grants. Gated on `access_workspace` (run
    # after the role union and the legacy net, which can both grant it) so an
    # app user — a member whose roles withhold the workspace — holds only
    # what their roles carry. Keep in step with resolve_permissions_bulk.
    if membership_row is not None and has_workspace_access(org_permissions):
        from app.core.permissions_registry import BASELINE_PERMISSIONS

        org_permissions.update(BASELINE_PERMISSIONS)

    # 4. Fetch resource grants (user, groups, and roles the user has)
    grant_principal_conditions = [
        and_(
            ResourceGrant.principal_type == "user",
            ResourceGrant.principal_id == user_id,
        )
    ]
    if group_ids:
        grant_principal_conditions.append(
            and_(
                ResourceGrant.principal_type == "group",
                ResourceGrant.principal_id.in_(group_ids),
            )
        )
    if role_ids:
        grant_principal_conditions.append(
            and_(
                ResourceGrant.principal_type == "role",
                ResourceGrant.principal_id.in_(role_ids),
            )
        )

    grant_stmt = (
        select(
            ResourceGrant.resource_type,
            ResourceGrant.resource_id,
            ResourceGrant.permissions,
        )
        .where(
            or_(*grant_principal_conditions),
            ResourceGrant.organization_id == org_id,
            ResourceGrant.deleted_at.is_(None),
        )
    )
    grant_result = await db.execute(grant_stmt)
    grant_rows = grant_result.all()

    resource_permissions = {}
    for resource_type, resource_id, perms in grant_rows:
        key = (resource_type, resource_id)
        if key not in resource_permissions:
            resource_permissions[key] = set()
        if isinstance(perms, list):
            resource_permissions[key].update(perms)

    apply_group_manager_grants(resource_permissions, await managed_group_ids(db, org_id, user_id))

    # Connection `manage_data_sources` grant ⇒ `manage` on every agent fully
    # backed by those connections. Expanded here (rather than at check time) so
    # the per-agent `manage` superset (instructions/entities/evals) and list
    # visibility both work uniformly. Only EXPLICIT per-connection grants
    # cascade — org `manage_connections` is connection-admin, not agent-admin.
    managed_conn_ids = [
        rid for (rtype, rid), perms in resource_permissions.items()
        if rtype == "connection" and "manage_data_sources" in perms
    ]
    for ds_id in await _agents_fully_backed_by_connections(db, managed_conn_ids):
        resource_permissions.setdefault(("data_source", ds_id), set()).add("manage")

    from app.services.folder_service import expand_folder_permissions
    await expand_folder_permissions(
        db, org_id, resource_permissions,
        workspace_member=membership_row is not None and has_workspace_access(org_permissions),
        has_public=bool(membership_row is not None and membership_row[2]),
    )

    # Agent ownership is authoritative: data_sources.owner_user_id holds the
    # `manage` tier on their own agent even when the owner grant row is
    # missing (legacy creation paths, pre-backfill rows, failed writes).
    # Expanded here so route checks, whoami and the frontend permission store
    # all agree with the "creator manages their agent" rule.
    for ds_id in await _owned_data_source_ids(db, user_id, org_id):
        resource_permissions.setdefault(("data_source", ds_id), set()).add("manage")

    # A group's default / small-default model is usable by its members, even
    # when the model is restricted — setting a group default implies access.
    for model_id in group_default_model_ids:
        resource_permissions.setdefault(("llm_model", model_id), set()).add("use")

    return ResolvedPermissions(
        org_permissions=expand_org_permissions(org_permissions),
        resource_permissions=resource_permissions,
        role_names=role_names,
    )


GROUP_MANAGER_PERMISSION = "manage_members"


async def managed_group_ids_by_org(db: AsyncSession, user_id: str, org_ids) -> dict:
    """org id → ids of the groups ``user_id`` currently manages there, in one query.

    The single source of truth for the group-manager role. A grant row alone is
    not enough: the holder must be the *user* named on it, still be a live
    member of the group and of the organization, and the group must be a live,
    hand-managed group (an imported group's membership belongs to the identity
    provider, so it has no managers). Grants on groups held by a group or a
    role never count.
    """
    from app.models.membership import Membership

    org_ids = [str(o) for o in org_ids]
    out: dict[str, set] = {o: set() for o in org_ids}
    if not org_ids:
        return out
    rows = (await db.execute(
        select(ResourceGrant.organization_id, ResourceGrant.resource_id, ResourceGrant.permissions)
        .join(Group, and_(
            Group.id == ResourceGrant.resource_id,
            Group.organization_id == ResourceGrant.organization_id,
        ))
        .join(GroupMembership, and_(
            GroupMembership.group_id == Group.id,
            GroupMembership.user_id == str(user_id),
            GroupMembership.deleted_at.is_(None),
        ))
        .join(Membership, and_(
            Membership.user_id == str(user_id),
            Membership.organization_id == ResourceGrant.organization_id,
            Membership.deleted_at.is_(None),
        ))
        .where(
            ResourceGrant.organization_id.in_(org_ids),
            ResourceGrant.resource_type == "group",
            ResourceGrant.principal_type == "user",
            ResourceGrant.principal_id == str(user_id),
            ResourceGrant.deleted_at.is_(None),
            Group.deleted_at.is_(None),
            Group.external_provider.is_(None),
        )
    )).all()
    for org_id, gid, perms in rows:
        if isinstance(perms, list) and GROUP_MANAGER_PERMISSION in perms:
            out[str(org_id)].add(str(gid))
    return out


async def managed_group_ids(db: AsyncSession, org_id: str, user_id: str) -> set:
    """Ids of the groups ``user_id`` currently manages in ``org_id``."""
    return (await managed_group_ids_by_org(db, user_id, [org_id]))[str(org_id)]


def _has_public_folder(org_id_column):
    """Correlated EXISTS: does the org have a live public folder?

    Rides on the membership query the resolver already runs, so an org with
    no public folder pays no extra statement per resolution.
    """
    from sqlalchemy import exists
    from app.models.folder import Folder

    return (
        exists()
        .where(Folder.organization_id == org_id_column, Folder.is_public.is_(True), Folder.deleted_at.is_(None))
        .label("has_public_folder")
    )


def apply_group_manager_grants(resource_permissions: dict, managed: set) -> None:
    """Replace whatever group grants were loaded with the authoritative set."""
    for key in [k for k in resource_permissions if k[0] == "group"]:
        del resource_permissions[key]
    for gid in managed:
        resource_permissions[("group", gid)] = {GROUP_MANAGER_PERMISSION}


def _group_default_model_ids(pairs) -> set:
    """Model ids set as default/small default on any of the given groups."""
    out = set()
    for default_id, small_id in pairs:
        if default_id:
            out.add(str(default_id))
        if small_id:
            out.add(str(small_id))
    return out


async def _owned_data_source_ids(
    db: AsyncSession, user_id: str, org_id: str,
) -> list[str]:
    """Data source ids the user owns (data_sources.owner_user_id) in the org."""
    from app.models.data_source import DataSource

    rows = await db.execute(
        select(DataSource.id).where(
            DataSource.owner_user_id == str(user_id),
            DataSource.organization_id == str(org_id),
            DataSource.deleted_at.is_(None),
        )
    )
    return [str(r[0]) for r in rows.all()]


async def _agents_fully_backed_by_connections(
    db: AsyncSession, connection_ids: list[str],
) -> set[str]:
    """Return data_source ids whose connections are ALL within ``connection_ids``.

    ALL-connections semantics: an agent that draws on connections the caller
    cannot fully manage is excluded, since it exposes data from every
    connection it uses. Agents with no connections are excluded.
    """
    if not connection_ids:
        return set()
    from app.models.domain_connection import domain_connection

    granted = set(connection_ids)
    # Candidate agents: linked to at least one granted connection.
    cand = await db.execute(
        select(domain_connection.c.data_source_id)
        .where(domain_connection.c.connection_id.in_(connection_ids))
        .distinct()
    )
    candidate_ids = [r[0] for r in cand.all()]
    if not candidate_ids:
        return set()
    # Pull every connection of those candidates; keep only fully-granted ones.
    rows = await db.execute(
        select(domain_connection.c.data_source_id, domain_connection.c.connection_id)
        .where(domain_connection.c.data_source_id.in_(candidate_ids))
    )
    conns_by_ds: dict[str, set] = {}
    for ds_id, conn_id in rows.all():
        conns_by_ds.setdefault(ds_id, set()).add(conn_id)
    return {ds_id for ds_id, conns in conns_by_ds.items() if conns and conns <= granted}


async def resolve_permissions_bulk(
    db: AsyncSession, user_id: str, org_ids: list[str]
) -> dict[str, ResolvedPermissions]:
    """Resolve permissions for a user across MANY orgs in a constant number of
    queries (instead of ``resolve_permissions`` once per org).

    whoami loops every org the user belongs to; calling ``resolve_permissions``
    per org is ~3 queries × N orgs (serialized round-trips). This collapses the
    group / role / grant lookups into three org-spanning queries and reconstructs
    each org's ``ResolvedPermissions`` in Python, mirroring
    ``_resolve_permissions_inner`` exactly. Returns a dict keyed by org id (every
    requested org is present, empty perms if nothing matched).
    """
    result: dict[str, ResolvedPermissions] = {oid: ResolvedPermissions() for oid in org_ids}
    if not org_ids:
        return result
    try:
        # 1. Group memberships across all requested orgs (1 query).
        group_rows = (await db.execute(
            select(Group.organization_id, GroupMembership.group_id,
                   Group.default_llm_model_id, Group.small_default_llm_model_id)
            .join(Group, Group.id == GroupMembership.group_id)
            .where(GroupMembership.user_id == user_id, GroupMembership.deleted_at.is_(None),
                   Group.deleted_at.is_(None), Group.organization_id.in_(org_ids))
        )).all()
        groups_by_org: dict[str, list] = {}
        group_defaults_by_org: dict[str, list] = {}
        all_group_ids: list = []
        for org_id, group_id, default_id, small_id in group_rows:
            groups_by_org.setdefault(org_id, []).append(group_id)
            group_defaults_by_org.setdefault(org_id, []).append((default_id, small_id))
            all_group_ids.append(group_id)

        # 2. Role assignments + role data (1 query). Mirrors the per-org filter:
        #    RoleAssignment.organization_id == org AND principal is the user or one
        #    of the user's groups. Bucketed by org in Python.
        role_principal = [and_(RoleAssignment.principal_type == "user",
                               RoleAssignment.principal_id == user_id)]
        if all_group_ids:
            role_principal.append(and_(RoleAssignment.principal_type == "group",
                                       RoleAssignment.principal_id.in_(all_group_ids)))
        role_rows = (await db.execute(
            select(RoleAssignment.organization_id, RoleAssignment.principal_type,
                   RoleAssignment.principal_id, Role.id, Role.name, Role.permissions)
            .join(RoleAssignment, RoleAssignment.role_id == Role.id)
            .where(or_(*role_principal),
                   RoleAssignment.organization_id.in_(org_ids),
                   RoleAssignment.deleted_at.is_(None),
                   Role.deleted_at.is_(None))
        )).all()
        org_perms: dict[str, set] = {oid: set() for oid in org_ids}
        role_names_by_org: dict[str, list] = {oid: [] for oid in org_ids}
        role_ids_by_org: dict[str, list] = {oid: [] for oid in org_ids}
        for org_id, p_type, p_id, role_id, role_name, perms in role_rows:
            if org_id not in org_perms:
                continue
            # Per-org principal check (a group id belongs to exactly one org).
            if p_type == "group" and p_id not in groups_by_org.get(org_id, ()):
                continue
            role_ids_by_org[org_id].append(role_id)
            role_names_by_org[org_id].append(role_name)
            if isinstance(perms, list):
                org_perms[org_id].update(perms)
        all_role_ids = [rid for ids in role_ids_by_org.values() for rid in ids]

        # 2b. Baseline grant per org the user is actually a member of (1 query).
        #     Mirrors the same step in ``_resolve_permissions_inner`` — without
        #     it, whoami would report a narrower permission set than the routes
        #     enforce and the UI would hide controls the user can in fact use.
        from app.models.membership import Membership
        from app.core.permissions_registry import BASELINE_PERMISSIONS

        member_rows = (await db.execute(
            select(
                Membership.organization_id, Membership.role, _has_public_folder(Membership.organization_id)
            ).where(
                Membership.user_id == user_id,
                Membership.organization_id.in_(org_ids),
                Membership.deleted_at.is_(None),
            )
        )).all()
        workspace_orgs = set()
        public_orgs = {org_id for org_id, _, has_public in member_rows if has_public}
        for org_id, legacy_role, _ in member_rows:
            if org_id not in org_perms:
                continue
            # The legacy-role net of _resolve_permissions_inner: a membership
            # with no role assignment at all falls back to its role string, so
            # whoami never reports such a member as an app user while the
            # routes still let them in.
            if not role_ids_by_org[org_id]:
                if legacy_role == "admin":
                    org_perms[org_id].add(FULL_ADMIN)
                    role_names_by_org[org_id].append("admin")
                elif legacy_role == "member":
                    from app.core.permissions_registry import DEFAULT_MEMBER_PERMISSIONS

                    override = await resolve_assignable_system_role(db, org_id, "member")
                    if override is not None and override.organization_id is not None \
                            and isinstance(override.permissions, list):
                        org_perms[org_id].update(override.permissions)
                    else:
                        org_perms[org_id].update(DEFAULT_MEMBER_PERMISSIONS)
                    role_names_by_org[org_id].append("member")
            # Only alongside workspace access, as in _resolve_permissions_inner.
            if has_workspace_access(org_perms[org_id]):
                org_perms[org_id].update(BASELINE_PERMISSIONS)
                workspace_orgs.add(org_id)

        # 3. Resource grants (1 query) for user / groups / roles across all orgs.
        grant_principal = [and_(ResourceGrant.principal_type == "user",
                                ResourceGrant.principal_id == user_id)]
        if all_group_ids:
            grant_principal.append(and_(ResourceGrant.principal_type == "group",
                                        ResourceGrant.principal_id.in_(all_group_ids)))
        if all_role_ids:
            grant_principal.append(and_(ResourceGrant.principal_type == "role",
                                        ResourceGrant.principal_id.in_(all_role_ids)))
        grant_rows = (await db.execute(
            select(ResourceGrant.organization_id, ResourceGrant.principal_type,
                   ResourceGrant.principal_id, ResourceGrant.resource_type,
                   ResourceGrant.resource_id, ResourceGrant.permissions)
            .where(or_(*grant_principal),
                   ResourceGrant.organization_id.in_(org_ids),
                   ResourceGrant.deleted_at.is_(None))
        )).all()
        res_perms_by_org: dict[str, dict] = {oid: {} for oid in org_ids}
        for org_id, p_type, p_id, r_type, r_id, perms in grant_rows:
            if org_id not in res_perms_by_org:
                continue
            if p_type == "group" and p_id not in groups_by_org.get(org_id, ()):
                continue
            if p_type == "role" and p_id not in role_ids_by_org.get(org_id, ()):
                continue
            key = (r_type, r_id)
            bucket = res_perms_by_org[org_id]
            if key not in bucket:
                bucket[key] = set()
            if isinstance(perms, list):
                bucket[key].update(perms)

        # 4. Expand connection manage_data_sources → per-agent manage. Rare (only
        #    when the user holds explicit per-connection grants); ~free otherwise
        #    (early return on empty). Kept per-org for exact parity.
        #    Also expand agent ownership → manage (single org-spanning query),
        #    mirroring _resolve_permissions_inner.
        from app.models.data_source import DataSource
        owned_rows = (await db.execute(
            select(DataSource.organization_id, DataSource.id).where(
                DataSource.owner_user_id == str(user_id),
                DataSource.organization_id.in_(org_ids),
                DataSource.deleted_at.is_(None),
            )
        )).all()
        owned_by_org: dict[str, list] = {}
        for o_id, ds_id in owned_rows:
            owned_by_org.setdefault(o_id, []).append(str(ds_id))
        # Group managers: one query across every org, not one per org.
        managed_by_org = await managed_group_ids_by_org(db, str(user_id), org_ids)
        for org_id in org_ids:
            res_perms = res_perms_by_org[org_id]
            managed_conn_ids = [rid for (rtype, rid), perms in res_perms.items()
                                if rtype == "connection" and "manage_data_sources" in perms]
            for ds_id in await _agents_fully_backed_by_connections(db, managed_conn_ids):
                res_perms.setdefault(("data_source", ds_id), set()).add("manage")
            for ds_id in owned_by_org.get(org_id, []):
                res_perms.setdefault(("data_source", ds_id), set()).add("manage")
            for model_id in _group_default_model_ids(group_defaults_by_org.get(org_id, [])):
                res_perms.setdefault(("llm_model", model_id), set()).add("use")
            apply_group_manager_grants(res_perms, managed_by_org.get(org_id, set()))
            from app.services.folder_service import expand_folder_permissions
            await expand_folder_permissions(
                db, org_id, res_perms, workspace_member=org_id in workspace_orgs, has_public=org_id in public_orgs
            )
            result[org_id] = ResolvedPermissions(
                org_permissions=expand_org_permissions(org_perms[org_id]),
                resource_permissions=res_perms,
                role_names=role_names_by_org[org_id],
            )
        # Warm the per-request memo so later single-org lookups are free.
        memo = _rbac_memo(db)
        if memo is not None:
            for org_id, resolved in result.items():
                memo[(user_id, org_id)] = resolved
        return result
    except Exception:
        logger.error("Bulk permission resolution failed for user=%s", user_id, exc_info=True)
        # Fall back to per-org resolution so a batch bug never denies access.
        for org_id in org_ids:
            result[org_id] = await resolve_permissions(db, user_id, org_id)
        return result


def invalidate_rbac_memo(db: AsyncSession, user_id: str, org_id: str) -> None:
    """Drop the memoized resolution for (user, org) after granting/revoking
    permissions mid-session (e.g. the AI create_agent tool grants the creator
    `manage` on the new data source and later tool calls in the same run must
    see it)."""
    memo = _rbac_memo(db)
    if isinstance(memo, dict):
        memo.pop((str(user_id), str(org_id)), None)


def _rbac_memo(db: AsyncSession):
    """Per-request (per-session) memo dict for resolved permissions, or None.

    Stored on the session's ``.info`` mapping, which lives for exactly one
    request (the session is created per request via ``get_async_db``). This makes
    repeated ``resolve_permissions`` calls for the same (user, org) within one
    request free — several list endpoints resolve permissions 2-4× per request.
    """
    try:
        return db.info.setdefault("_rbac_memo", {})
    except Exception:
        return None


async def get_accessible_data_source_ids(
    db: AsyncSession, user_id: str, org_id: str,
) -> tuple:
    """
    Returns (is_admin, accessible_ds_ids).

    - is_admin=True means the user has full_admin_access; callers should not filter.
    - accessible_ds_ids is a list of data_source ids the user can see via:
      legacy DataSourceMembership (user) OR ResourceGrant (user/group/role).
      Public data sources are NOT included here — callers must OR them in.

    Use this for capability checks ("can this user access DS X if they
    navigate to it?"). For default list views, prefer
    ``get_member_data_source_ids`` so admins only see DSs they are
    explicitly members of.
    """
    resolved = await resolve_permissions(db, str(user_id), str(org_id))
    is_admin = FULL_ADMIN in resolved.org_permissions
    if is_admin:
        return True, []
    return False, await _resolved_member_ds_ids(db, user_id, resolved)


async def get_member_data_source_ids(
    db: AsyncSession, user_id: str, org_id: str,
) -> list[str]:
    """Return data_source IDs where the user holds an explicit grant or
    legacy membership (direct, via group, or via role).

    Unlike ``get_accessible_data_source_ids``, this does NOT short-circuit
    on ``full_admin_access``. Admins get the same explicit-only view as any
    other user — they only see DSs they actually joined or created. They
    can still navigate directly to any DS via their admin bypass at the
    capability layer (``get_accessible_data_source_ids``,
    ``user_can_access_data_source``).

    Public data sources are NOT included; callers must OR them in.
    """
    resolved = await resolve_permissions(db, str(user_id), str(org_id))
    return await _resolved_member_ds_ids(db, user_id, resolved)


async def can_view_all_data_sources(
    db: AsyncSession, user_id: str, org_id: str,
) -> bool:
    """Org-wide data-source governance capability.

    True for full admins (``full_admin_access``) and connection admins
    (``manage_connections``) — the principals responsible for data sources
    across the whole org. This gates the admin "show all" view on the data
    sources list.

    Deliberately does NOT consider per-data-source ``manage`` grants: that
    permission is scoped to a single data source and confers no authority to
    discover or browse other users' private data sources. A per-DS admin
    already sees the data sources they manage in their normal list via their
    explicit grant.
    """
    resolved = await resolve_permissions(db, str(user_id), str(org_id))
    return (
        FULL_ADMIN in resolved.org_permissions
        or resolved.has_org_permission("manage_connections")
    )


async def _resolved_member_ds_ids(
    db: AsyncSession, user_id: str, resolved: ResolvedPermissions,
) -> list[str]:
    from app.models.data_source_membership import DataSourceMembership, PRINCIPAL_TYPE_USER
    ds_ids = {
        rid for (rtype, rid) in resolved.resource_permissions.keys()
        if rtype == "data_source"
    }
    mem_result = await db.execute(
        select(DataSourceMembership.data_source_id).where(
            DataSourceMembership.principal_type == PRINCIPAL_TYPE_USER,
            DataSourceMembership.principal_id == str(user_id),
        )
    )
    for (ds_id,) in mem_result.all():
        ds_ids.add(ds_id)
    return list(ds_ids)


def llm_access_control_active() -> bool:
    """Whether per-model LLM access control is enforced.

    This is an enterprise feature. When the license does not include it, the
    enforcement path fails OPEN — every model behaves as unrestricted, exactly
    like the community build. This keeps a billing lapse from locking an org
    out of its own models.
    """
    try:
        from app.ee.license import has_feature
        return has_feature("llm_access_control")
    except Exception:
        return False


async def group_granted_model_ids(db: AsyncSession, org_id: str, group_id: str) -> tuple[bool, set]:
    """(all_models, model ids) a group's members may use *because of the group*,
    not counting the group's own default / small default.

    Used to bound what a group manager may pick as their group's default: a
    group default grants ``use`` to the group's members, so letting a manager
    pick any model would let them hand their group access an admin never gave
    it. The answer is the explicit ``use`` grants on the group itself and on the
    roles assigned to the group. ``all_models`` is True when a role assigned to
    the group carries full admin access (every model is then usable). Open
    (unrestricted) models are not listed; callers add them.
    """
    from app.models.role import Role
    from app.models.role_assignment import RoleAssignment

    ra_stmt = select(RoleAssignment.role_id).where(
        RoleAssignment.organization_id == str(org_id),
        RoleAssignment.principal_type == "group",
        RoleAssignment.principal_id == str(group_id),
    )
    if hasattr(RoleAssignment, "deleted_at"):
        ra_stmt = ra_stmt.where(RoleAssignment.deleted_at.is_(None))
    role_ids = [str(r) for r in (await db.execute(ra_stmt)).scalars().all()]
    if role_ids:
        perms_rows = (await db.execute(select(Role.permissions).where(Role.id.in_(role_ids)))).scalars().all()
        if any(isinstance(p, list) and FULL_ADMIN in p for p in perms_rows):
            return True, set()

    conds = [and_(ResourceGrant.principal_type == "group", ResourceGrant.principal_id == str(group_id))]
    if role_ids:
        conds.append(and_(ResourceGrant.principal_type == "role", ResourceGrant.principal_id.in_(role_ids)))
    rows = (await db.execute(
        select(ResourceGrant.resource_id, ResourceGrant.permissions).where(
            or_(*conds),
            ResourceGrant.organization_id == str(org_id),
            ResourceGrant.resource_type == "llm_model",
            ResourceGrant.deleted_at.is_(None),
        )
    )).all()
    return False, {str(rid) for rid, perms in rows if isinstance(perms, list) and "use" in perms}


async def get_accessible_model_ids(
    db: AsyncSession, user_id: str, org_id: str,
) -> tuple[bool, list[str]]:
    """Returns (is_admin, model_ids_the_user_holds_a `use` grant for).

    - is_admin=True means the user has full_admin_access; callers should not
      filter (every model is accessible).
    - model_ids are LLMModel ids granted directly, via group, or via role,
      plus the defaults of the user's groups (a group default implies `use`).
      Unrestricted models are NOT included here — callers handle those via
      ``user_can_use_model`` / the restriction flag.
    """
    resolved = await resolve_permissions(db, str(user_id), str(org_id))
    if FULL_ADMIN in resolved.org_permissions:
        return True, []
    return False, [
        rid for (rtype, rid), perms in resolved.resource_permissions.items()
        if rtype == "llm_model" and "use" in perms
    ]


async def user_can_use_model(
    db: AsyncSession, user_id: str, org_id: str, model,
) -> bool:
    """Capability check for a single LLM model.

    Order: feature off (fail open) → unrestricted → full admin → `use`
    grant (direct, group, role, or one of the user's group defaults).
    A restricted org default is restricted like any other model.
    """
    from app.services.model_training.scope import can_use_sources
    if not await can_use_sources(db, org_id, user_id, model):
        return False
    if not llm_access_control_active():
        return True
    if model_open_to_all(model):
        return True
    is_admin, granted = await get_accessible_model_ids(db, user_id, org_id)
    return is_admin or str(model.id) in set(granted)


def model_open_to_all(model) -> bool:
    """Usable by every member: the model is not restricted.

    Org defaults used to be always open (design D3). That was lifted so a
    restricted org default can be kept from some groups, who then fall back
    to their own group default (see LLMService.get_default_model).
    """
    return not getattr(model, "is_restricted", False)


async def filter_models_user_can_use(db: AsyncSession, user_id: str, org_id: str, models) -> list:
    """`user_can_use_model` over many models, resolving permissions once."""
    from app.services.model_training.scope import can_use_sources
    cache = {}
    models = [model for model in models if await can_use_sources(db, org_id, user_id, model, cache=cache)]
    if not llm_access_control_active() or all(model_open_to_all(m) for m in models):
        return models
    is_admin, granted = await get_accessible_model_ids(db, user_id, org_id)
    granted_set = set(granted)
    return [m for m in models if is_admin or model_open_to_all(m) or str(m.id) in granted_set]


async def get_ds_ids_with_permission(
    db: AsyncSession, user_id: str, org_id: str, permission: str
) -> tuple[bool, list[str]]:
    """Returns (is_full_admin, ds_ids_where_user_holds_the_given_permission).

    is_full_admin=True means the caller should skip all DS-level filtering.
    """
    from app.services.connected_application_service import agent_ceiling
    ceiling = await agent_ceiling(db, org_id)
    resolved = await resolve_permissions(db, str(user_id), str(org_id))
    if resolved.has_org_permission(permission):
        return (True, []) if ceiling is None else (False, list(ceiling))
    # Resolve through has_resource_permission rather than testing membership of
    # the raw grant set: an agent's owner/manager holds `manage`, which IMPLIES
    # manage_instructions / manage_evals / create_entities on that agent
    # (RESOURCE_PERM_IMPLIES). A literal `permission in perms` misses them, so
    # the agent's own creator resolved to zero agents — which stripped
    # create/edit_instruction from the AI tool catalog and left them unable to
    # author instructions on the very agent they built.
    matching = [
        rid for (rtype, rid) in resolved.resource_permissions
        if rtype == "data_source"
        and resolved.has_resource_permission("data_source", rid, permission)
    ]
    return False, matching if ceiling is None else [i for i in matching if i in ceiling]


async def get_user_ids_with_permission(
    db: AsyncSession, org_id: str, permission: str, data_source_id: str | None = None,
) -> list[str]:
    """Inverse of ``get_ds_ids_with_permission``: the user ids in an org who hold
    ``permission`` — full admins always, plus (when ``data_source_id`` is given)
    anyone with that permission on that specific agent/data source.

    ``data_source_id=None`` => full admins only (a "global" item's audience).

    Implemented by enumerating org members and reusing the forward resolver, so
    it stays consistent with per-request permission checks. O(members) — fine for
    the notification fan-out fired on discrete events; revisit with a set-based
    query if it ever runs on a hot path.
    """
    from app.models.membership import Membership

    rows = (await db.execute(
        select(Membership.user_id).where(and_(
            Membership.organization_id == str(org_id),
            Membership.user_id.isnot(None),
            Membership.deleted_at.is_(None),
        ))
    )).all()
    out: list[str] = []
    seen: set[str] = set()
    target = str(data_source_id) if data_source_id is not None else None
    for (uid,) in rows:
        uid = str(uid)
        if uid in seen:
            continue
        is_admin, ds_ids = await get_ds_ids_with_permission(db, uid, str(org_id), permission)
        if is_admin or (target is not None and target in set(ds_ids)):
            out.append(uid)
            seen.add(uid)
    return out


async def _user_id_belongs_to_org(db: AsyncSession, user_id: str, org_id: str) -> bool:
    """``principal_belongs_to_org`` for callers that hold only a user id.

    Covers both bindings (Membership for humans, a live ServiceAccount row for
    service accounts) and is memoized on the session like the RBAC memo, so the
    public-data-source check costs one small query per (user, org) per request.
    """
    try:
        memo = db.info.setdefault("_org_binding_memo", {})
    except Exception:
        memo = None
    if not isinstance(memo, dict):
        memo = None
    key = (user_id, org_id)
    if memo is not None and key in memo:
        return memo[key]

    from app.models.membership import Membership
    from app.models.service_account import ServiceAccount

    bound = (await db.execute(
        select(Membership.id).where(
            Membership.user_id == user_id,
            Membership.organization_id == org_id,
            Membership.deleted_at.is_(None),
        ).limit(1)
    )).first() is not None
    if not bound:
        bound = (await db.execute(
            select(ServiceAccount.id).where(
                ServiceAccount.user_id == user_id,
                ServiceAccount.organization_id == org_id,
                ServiceAccount.disabled_at.is_(None),
                ServiceAccount.deleted_at.is_(None),
            ).limit(1)
        )).first() is not None
    # Only a positive answer is cached: a binding created later in the same
    # session (org bootstrap) must be seen.
    if memo is not None and bound:
        memo[key] = bound
    return bound


async def user_can_access_data_source(
    db: AsyncSession, user_id: str, org_id: str, ds, ds_id: str = None,
) -> bool:
    """Check if a user can access a single data source (public bypass + grants/memberships)."""
    from app.services.connected_application_service import agent_ceiling
    ceiling = await agent_ceiling(db, org_id)
    target = str(ds_id) if ds_id is not None else (str(ds.id) if ds is not None else None)
    if ceiling is not None and target not in ceiling:
        return False
    # A data source is only ever accessible inside its own organization:
    # neither the public shortcut nor an admin role in `org_id` extends to a
    # data source that belongs to a different one.
    ds_org_id = getattr(ds, 'organization_id', None) if ds is not None else None
    if isinstance(ds_org_id, str) and ds_org_id != str(org_id):
        return False
    # "Public" means open to every member of the owning organization.
    if ds is not None and getattr(ds, 'is_public', False):
        return await _user_id_belongs_to_org(db, str(user_id), str(org_id))
    is_admin, accessible = await get_accessible_data_source_ids(db, user_id, org_id)
    if is_admin:
        return True
    target = ds_id if ds_id is not None else (str(ds.id) if ds is not None else None)
    return target in set(accessible)


async def get_resolved_permissions(request, db: AsyncSession, user, organization) -> ResolvedPermissions:
    """
    Request-scoped cached resolver. Call this from decorators/routes
    to avoid re-querying permissions multiple times per request.
    """
    cache_key = f"rbac_{user.id}_{organization.id}"
    if hasattr(request, 'state') and hasattr(request.state, cache_key):
        return getattr(request.state, cache_key)

    resolved = await resolve_permissions(db, str(user.id), str(organization.id))

    if hasattr(request, 'state'):
        setattr(request.state, cache_key, resolved)

    return resolved


async def assert_full_admin_exists(
    db: AsyncSession,
    org_id: str,
    exclude_user_id: str = None,
    exclude_role_id: str = None,
) -> None:
    """
    Ensure at least one direct user (not group) holds full_admin_access
    after the proposed change.

    Groups are excluded because their membership can be emptied externally
    (IdP sync, SCIM). Only direct user assignments count for lockout prevention.

    Args:
        db: Database session
        org_id: Organization ID
        exclude_user_id: User being removed (count without them)
        exclude_role_id: Role being edited/deleted (count without it)
    """
    # Find all roles that contain "full_admin_access" in their permissions
    all_roles_stmt = (
        select(Role.id, Role.permissions)
        .where(
            Role.deleted_at.is_(None),
            or_(
                Role.organization_id == org_id,
                Role.organization_id.is_(None),
            ),
        )
    )
    all_roles_result = await db.execute(all_roles_stmt)
    admin_role_ids = []
    for role_id, perms in all_roles_result.all():
        if role_id == exclude_role_id:
            continue
        if isinstance(perms, list) and FULL_ADMIN in perms:
            admin_role_ids.append(role_id)

    if not admin_role_ids:
        raise HTTPException(
            status_code=409,
            detail="At least one user must have full admin access",
        )

    # Count distinct direct users assigned to any of these roles
    from sqlalchemy import func

    count_stmt = (
        select(func.count(func.distinct(RoleAssignment.principal_id)))
        .where(
            RoleAssignment.organization_id == org_id,
            RoleAssignment.principal_type == "user",
            RoleAssignment.role_id.in_(admin_role_ids),
            RoleAssignment.deleted_at.is_(None),
        )
    )
    if exclude_user_id:
        count_stmt = count_stmt.where(
            RoleAssignment.principal_id != exclude_user_id
        )

    result = await db.execute(count_stmt)
    count = result.scalar()

    if count == 0:
        raise HTTPException(
            status_code=409,
            detail="At least one user must have full admin access",
        )
