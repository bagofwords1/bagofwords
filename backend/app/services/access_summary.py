"""Who can use each folder and agent, condensed to one label per card.

``GET /folders/access`` feeds the agents org chart: one answer for every folder
and agent the caller can see, so the chart never asks per card. It follows the
permission resolver (``folder_service.expand_folder_permissions``): grants and
the public flag run down inheriting folders, and into agents that inherit.

People and groups are named only to someone who manages the item, and an
inherited grant only to a manager of the folder it comes from, the same rule as
the folder's own audience. Everyone else learns "everyone" or "shared". Org-wide
admin authority is not a grant and is not listed.
"""
from sqlalchemy import select

from app.core.permission_resolver import get_member_data_source_ids, resolve_permissions
from app.models.connection import Connection
from app.models.data_source import DataSource
from app.models.data_source_membership import DataSourceMembership
from app.models.domain_connection import domain_connection
from app.models.folder import Folder
from app.models.resource_grant import ResourceGrant
from app.services.agent_inherited_access import _principal_names

# Names sent per item; the label needs one, its tooltip a few.
NAMED = 5
_ORDER = {"group": 0, "role": 1, "user": 2}


async def access_summary(db, organization, user):
    org_id, user_id = str(organization.id), str(user.id)
    rights = await resolve_permissions(db, user_id, org_id)
    folders = {
        row.id: row
        for row in await db.execute(
            select(Folder.id, Folder.parent_id, Folder.inherits_access, Folder.is_public).where(
                Folder.organization_id == org_id, Folder.deleted_at.is_(None)
            )
        )
    }
    agents = (
        await db.execute(
            select(
                DataSource.id, DataSource.folder_id, DataSource.inherits_folder_access, DataSource.is_public,
                DataSource.owner_user_id, DataSource.publish_status,
            ).where(DataSource.organization_id == org_id, DataSource.deleted_at.is_(None))
        )
    ).all()
    grants = {"folder": {}, "data_source": {}, "connection": {}}
    for kind, resource_id, principal_type, principal_id, permissions in await db.execute(
        select(
            ResourceGrant.resource_type, ResourceGrant.resource_id, ResourceGrant.principal_type,
            ResourceGrant.principal_id, ResourceGrant.permissions,
        ).where(
            ResourceGrant.organization_id == org_id,
            ResourceGrant.resource_type.in_(list(grants)),
            ResourceGrant.deleted_at.is_(None),
        )
    ):
        permissions = set(permissions or [])
        # On a folder, only these reach the agents inside; on a connection, only
        # this one carries over to its agents. Any agent grant is membership.
        if kind == "folder" and not permissions & {"view", "manage"}:
            continue
        if kind == "connection" and "manage_data_sources" not in permissions:
            continue
        grants[kind].setdefault(resource_id, set()).add((principal_type, principal_id))

    # Membership rows from before grants existed still open the agent.
    for agent_id, principal_type, principal_id in await db.execute(
        select(
            DataSourceMembership.data_source_id, DataSourceMembership.principal_type, DataSourceMembership.principal_id
        ).join(DataSource, DataSource.id == DataSourceMembership.data_source_id)
        .where(DataSource.organization_id == org_id, DataSourceMembership.deleted_at.is_(None))
    ):
        grants["data_source"].setdefault(agent_id, set()).add((principal_type, principal_id))

    backing = {}
    for agent_id, connection_id in await db.execute(
        select(domain_connection.c.data_source_id, domain_connection.c.connection_id)
        .join(Connection, Connection.id == domain_connection.c.connection_id)
        .where(Connection.organization_id == org_id)
    ):
        backing.setdefault(agent_id, set()).add(connection_id)

    def manages(kind, resource_id):
        return rights.has_resource_permission(kind, resource_id, "manage")

    reach = {}

    def folder_reach(folder_id):
        """(public, principals the caller may name, whether some are withheld)."""
        path, node = [], folder_id
        while node in folders and node not in reach and node not in path:
            path.append(node)
            node = folders[node].parent_id if folders[node].inherits_access else None
        public, named, withheld = reach.get(node, (False, frozenset(), False))
        for fid in reversed(path):
            own = grants["folder"].get(fid, set())
            public = public or bool(folders[fid].is_public)
            if manages("folder", fid):
                named = named | own
            elif own:
                withheld = True
            reach[fid] = (public, named, withheld)
        return reach[folder_id]

    raw = {"folders": {}, "agents": {}}
    for fid in folders:
        if rights.has_resource_permission("folder", fid, "browse"):
            public, named, withheld = folder_reach(fid)
            raw["folders"][fid] = (public, set(named), withheld, manages("folder", fid), True)

    members = {str(m) for m in await get_member_data_source_ids(db, user_id, org_id)}
    for agent in agents:
        manager = manages("data_source", agent.id)
        if not manager and (agent.id not in members and not agent.is_public or agent.publish_status not in (None, "published")):
            continue
        public, principals, withheld = bool(agent.is_public), set(grants["data_source"].get(agent.id, ())), False
        if agent.owner_user_id:
            principals.add(("user", agent.owner_user_id))
        if backing.get(agent.id):
            principals |= set.intersection(*(grants["connection"].get(c, set()) for c in backing[agent.id]))
        differs = True
        if agent.folder_id in folders and agent.inherits_folder_access:
            folder_public, named, withheld = folder_reach(agent.folder_id)
            if rights.has_resource_permission("folder", agent.folder_id, "view"):
                extra = principals - named - {("user", agent.owner_user_id)}
                differs = not folder_public and (public or bool(extra) and not withheld)
            public, principals = public or folder_public, principals | named
        raw["agents"][agent.id] = (public, principals, withheld, manager, differs)

    wanted = {p for items in raw.values() for _, principals, _, manager, _ in items.values() if manager for p in principals}
    names = await _principal_names(db, org_id, wanted)

    def label(public, principals, withheld, manager, differs):
        item = {"scope": "everyone" if public else "shared", "differs": differs, "principals": [], "others": 0, "you": False, "hidden": True}
        if manager:
            me = ("user", user_id)
            others = sorted(
                (p for p in principals if p in names and p != me),
                key=lambda p: (_ORDER.get(p[0], 3), (names[p][0] or "").lower()),
            )
            item["principals"] = [{"type": p[0], "name": names[p][0]} for p in others[:NAMED]]
            item["others"], item["you"], item["hidden"] = len(others), me in principals, withheld
            if not (public or withheld or others):
                item["scope"] = "private"
        return item

    return {kind: {key: label(*value) for key, value in items.items()} for kind, items in raw.items()}
