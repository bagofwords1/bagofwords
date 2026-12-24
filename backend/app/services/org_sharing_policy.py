"""Org permission `share_to_organization`: may this person share a dashboard
beyond the people they name?

The org-wide audiences are 'internal' (everyone in the organization) and
'public' (anyone with the link). Moving a dashboard to one of them needs the
permission; sharing with chosen people and groups ('shared'), making it
private ('none') and publishing do not. A dashboard already at an org-wide
visibility may be re-sent unchanged (the share window does that when it saves
other settings) or narrowed by anyone who may share it: taking the
permission away does not pull back what was shared before.

The same goes for the other ways a dashboard reaches the whole organization
without its own visibility changing: a dashboard folder open to every member
(dashboard_folders: general access, a move into or under such a folder,
inheriting from one again) and a project open to the organization
(project_service: access 'org', a conversation moved into one -- its
dashboards follow it). Those call assert_may_open_to_org.

On by default (permissions_registry.DEFAULT_ON_PERMISSIONS, backfilled by
migration shareorg01); an admin takes it off a role to stop the people who
hold only that role from sharing org-wide. It sits next to the org setting
`allow_public_sharing` (public_sharing_policy), which turns public links off
for everyone, admins included.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode

PERMISSION = "share_to_organization"
ORG_WIDE = frozenset({"internal", "public"})


def widens_to_org(previous: str | None, visibility: str | None) -> bool:
    """True when `visibility` is an org-wide audience the item does not have yet."""
    return visibility in ORG_WIDE and visibility != (previous or "none")


async def may_share_to_organization(db: AsyncSession, user, organization_id) -> bool:
    if user is None:
        return False
    from app.core.permission_resolver import resolve_permissions

    resolved = await resolve_permissions(db, str(user.id), str(organization_id))
    return resolved.has_org_permission(PERMISSION)


async def assert_may_widen(db: AsyncSession, user, organization_id, *,
                           previous: str | None, visibility: str | None) -> None:
    """Refuse moving an item from `previous` to an org-wide `visibility`
    for someone without the permission."""
    if widens_to_org(previous, visibility):
        await assert_may_open_to_org(db, user, organization_id)


async def assert_may_open_to_org(db: AsyncSession, user, organization_id) -> None:
    """Refuse opening a container (folder, project) to the whole
    organization, or putting a dashboard into one, for someone without the
    permission. The caller decides it widens."""
    if not await may_share_to_organization(db, user, organization_id):
        raise AppError.forbidden(
            ErrorCode.SHARING_ORG_WIDE_NOT_ALLOWED,
            "You can share this only with specific people and groups. "
            "Sharing with the whole organization or by public link is turned off for your role.",
        )
