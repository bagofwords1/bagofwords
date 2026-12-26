"""Dashboard folders (dashfold01): the tree, who holds which role on each
folder, and the changes people make to it.

One rule, asked by everything else (dashboard_access, the dashboards list,
the routes): `roles_for(db, user, organization_id)` -- every live folder of
the organization the person holds a role on, with that role:

1. the folder's owner manages it;
2. a share names the person or one of their groups (view < edit < manage);
3. a folder that inherits access (`inherits_access`) also gets its parent's
   role, all the way up; a folder with limited access starts the chain over;
4. the highest of these wins;
5. only while the person is a member of the organization, and an app user (a
   member without `access_workspace`) never gets more than view -- editing is
   the workspace (as dashboard_access.can_edit).

The whole organization's tree is read once per request (a session) and the
roles are computed in Python, as the knowledge tree's are
(folder_service.expand_folder_permissions). Every write here clears that
cache.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, delete, func, select, update
from sqlalchemy.exc import IntegrityError

from app.errors import AppError, ErrorCode
from app.models.artifact import Artifact
from app.models.dashboard_folder import ROLES, DashboardFolder, DashboardFolderShare

logger = logging.getLogger(__name__)

RANK = {None: 0, "view": 1, "edit": 2, "manage": 3}
EDITOR_ROLES = ("edit", "manage")
MAX_DEPTH = 10          # folders from a root down to the deepest, inclusive
MAX_FOLDERS_PER_OWNER = 500
ACCESS_REQUEST_COOLDOWN = timedelta(days=7)

_TREE = "dashfold.tree"
_ROLES = "dashfold.roles"


@dataclass(frozen=True)
class Node:
    id: str
    parent_id: str | None
    owner_id: str
    name: str
    description: str | None
    inherits_access: bool
    org_access: str
    created_at: datetime | None
    updated_at: datetime | None


def _higher(a: str | None, b: str | None) -> str | None:
    return a if RANK[a] >= RANK[b] else b


def invalidate(db) -> None:
    """Forget this session's tree and roles: after any folder write."""
    db.info.pop(_TREE, None)
    db.info.pop(_ROLES, None)


async def tree(db, organization_id: str) -> dict[str, Node]:
    """Every live folder of the organization, by id (once per session)."""
    cache = db.info.setdefault(_TREE, {})
    org = str(organization_id)
    if org not in cache:
        rows = (await db.execute(
            select(DashboardFolder.id, DashboardFolder.parent_id, DashboardFolder.owner_id, DashboardFolder.name,
                   DashboardFolder.description, DashboardFolder.inherits_access, DashboardFolder.org_access,
                   DashboardFolder.created_at, DashboardFolder.updated_at)
            .where(DashboardFolder.organization_id == org, DashboardFolder.deleted_at.is_(None))
        )).all()
        cache[org] = {str(r.id): Node(str(r.id), str(r.parent_id) if r.parent_id else None, str(r.owner_id), r.name,
                                      r.description, bool(r.inherits_access), r.org_access or "none",
                                      r.created_at, r.updated_at)
                      for r in rows}
    return cache[org]


async def _group_ids(db, user_id: str, organization_id: str) -> list[str]:
    from app.services.report_service import ReportService

    return [str(g) for g in (await db.execute(ReportService._user_group_ids_subquery(user_id, organization_id)))
            .scalars().all()]


async def _workspace_member(db, user, organization_id: str) -> bool | None:
    """None: not a member at all; False: an app user; True: the workspace."""
    from app.core.permission_resolver import has_workspace_access, principal_belongs_to_org, resolve_permissions

    if user is None or getattr(user, "is_service_account", False):
        return None
    if not await principal_belongs_to_org(db, user, organization_id):
        return None
    resolved = await resolve_permissions(db, str(user.id), organization_id)
    return has_workspace_access(resolved.org_permissions)


def effective_roles(nodes: dict[str, Node], direct: dict[str, str]) -> dict[str, str]:
    """Each folder's role from the direct ones (ownership and shares), down
    the inheriting chains. Pure: the rule in one place, for any tree."""
    memo: dict[str, str | None] = {}

    def role(folder_id: str) -> str | None:
        if folder_id in memo:
            return memo[folder_id]
        path, node_id, seen = [], folder_id, set()
        # Climb while the role still depends on the parent's.
        while node_id is not None and node_id not in memo:
            if node_id in seen:  # a cycle (never written; refused by move_folder): stop there
                break
            seen.add(node_id)
            path.append(node_id)
            node = nodes[node_id]
            node_id = node.parent_id if (node.inherits_access and node.parent_id in nodes) else None
        above = memo.get(node_id) if node_id is not None else None
        for nid in reversed(path):
            above = _higher(direct.get(nid), above)
            memo[nid] = above
        return memo[folder_id]

    out = {}
    for fid in nodes:
        r = role(fid)
        if r is not None:
            out[fid] = r
    return out


async def roles_for(db, user, organization_id) -> dict[str, str]:
    """Every live folder `user` holds a role on, with the role (see module)."""
    if user is None:
        return {}
    org = str(organization_id)
    cache = db.info.setdefault(_ROLES, {})
    key = (str(user.id), org)
    if key in cache:
        return cache[key]
    roles: dict[str, str] = {}
    nodes = await tree(db, org)
    if nodes:
        workspace = await _workspace_member(db, user, org)
        if workspace is not None:
            direct: dict[str, str] = {}
            uid = str(user.id)
            for node in nodes.values():
                if node.owner_id == uid:
                    direct[node.id] = "manage"
                elif node.org_access == "view":
                    # General access: every member of the organization views it.
                    direct[node.id] = "view"
            groups = await _group_ids(db, uid, org)
            principal = DashboardFolderShare.user_id == uid
            if groups:
                principal = principal | DashboardFolderShare.group_id.in_(groups)
            shares = (await db.execute(
                select(DashboardFolderShare.folder_id, DashboardFolderShare.role)
                .where(DashboardFolderShare.deleted_at.is_(None), principal,
                       DashboardFolderShare.folder_id.in_(list(nodes)))
            )).all()
            for folder_id, role in shares:
                if role in ROLES:
                    direct[str(folder_id)] = _higher(direct.get(str(folder_id)), role)
            roles = effective_roles(nodes, direct)
            if not workspace:
                roles = dict.fromkeys(roles, "view")
    cache[key] = roles
    return roles


async def role_of(db, folder_id: str | None, user, organization_id) -> str | None:
    if not folder_id:
        return None
    return (await roles_for(db, user, organization_id)).get(str(folder_id))


async def artifact_role(db, artifact, user) -> str | None:
    """The role `user` has on the folder `artifact` is in, if any."""
    folder_id = getattr(artifact, "folder_id", None)
    if not folder_id or user is None:
        return None
    return await role_of(db, folder_id, user, artifact.organization_id)


async def is_org_admin(db, user, organization_id) -> bool:
    from app.core.permission_resolver import FULL_ADMIN, principal_belongs_to_org, resolve_permissions

    if user is None or not await principal_belongs_to_org(db, user, str(organization_id)):
        return False
    return FULL_ADMIN in (await resolve_permissions(db, str(user.id), str(organization_id))).org_permissions


# ── reading ─────────────────────────────────────────────────────────────

def ancestors(nodes: dict[str, Node], folder_id: str) -> list[Node]:
    """From the root down to the folder's parent."""
    out, seen = [], set()
    node = nodes.get(folder_id)
    while node is not None and node.parent_id and node.parent_id not in seen:
        seen.add(node.parent_id)
        parent = nodes.get(node.parent_id)
        if parent is None:
            break
        out.append(parent)
        node = parent
    return list(reversed(out))


def depth(nodes: dict[str, Node], folder_id: str) -> int:
    """1 for a root folder."""
    return len(ancestors(nodes, folder_id)) + 1


def subtree(nodes: dict[str, Node], folder_id: str) -> list[str]:
    """The folder and every folder below it."""
    children: dict[str | None, list[str]] = {}
    for node in nodes.values():
        children.setdefault(node.parent_id, []).append(node.id)
    out, stack = [], [folder_id]
    while stack:
        fid = stack.pop()
        if fid in out:
            continue
        out.append(fid)
        stack.extend(children.get(fid, []))
    return out


def height(nodes: dict[str, Node], folder_id: str) -> int:
    """Levels in the folder's subtree, the folder included."""
    children: dict[str | None, list[str]] = {}
    for node in nodes.values():
        children.setdefault(node.parent_id, []).append(node.id)

    def h(fid, seen):
        if fid in seen:
            return 0
        seen = seen | {fid}
        return 1 + max((h(c, seen) for c in children.get(fid, [])), default=0)
    return h(folder_id, frozenset())


def visible_path(nodes, roles, folder_id: str) -> list[Node]:
    """The breadcrumbs: the folder's ancestors the person can see, from the
    nearest one they cannot see (exclusive) down."""
    path = []
    for node in reversed(ancestors(nodes, folder_id)):
        if node.id not in roles:
            break
        path.append(node)
    return list(reversed(path))


def is_top(nodes, roles, folder_id: str) -> bool:
    """A folder the person sees whose parent they do not: where it shows at
    the top of their tree."""
    node = nodes[folder_id]
    return not node.parent_id or node.parent_id not in roles


def capabilities(role: str | None, *, is_owner: bool, is_admin: bool) -> list[str]:
    caps = []
    if role is not None or is_admin:
        caps.append("view")
    if RANK[role] >= RANK["edit"]:
        caps += ["add", "create_folder"]
    if RANK[role] >= RANK["manage"]:
        caps += ["rename", "share", "move", "delete", "limit_access"]
    if is_owner or is_admin:
        caps.append("transfer")
    return caps


async def item_counts(db, user, organization_id, folder_ids: list[str], roles: dict[str, str], *,
                      published_only: bool = False) -> dict[str, dict]:
    """Per folder: its child folders the person sees, and its dashboards the
    person may open -- a viewer counts published ones only (and their own).
    `published_only`: the folder page's count, which lists published ones."""
    from app.services.dashboard_list import not_an_older_legacy_version, not_only_failed

    if not folder_ids:
        return {}
    nodes = await tree(db, organization_id)
    out = {fid: {"folders": 0, "dashboards": 0} for fid in folder_ids}
    for node in nodes.values():
        if node.parent_id in out and node.id in roles:
            out[node.parent_id]["folders"] += 1
    uid = str(user.id)
    # Plain columns in the GROUP BY: an expression with a bound value is
    # written twice with two parameters, which Postgres refuses to match.
    published = case((Artifact.published_release_id.isnot(None), 1), else_=0)
    rows = (await db.execute(
        select(Artifact.folder_id, published.label("published"), Artifact.owner_id, func.count())
        .where(Artifact.folder_id.in_(folder_ids), Artifact.deleted_at.is_(None),
               Artifact.owner_id.isnot(None), Artifact.organization_id == str(organization_id),
               not_an_older_legacy_version(), not_only_failed())
        .group_by(Artifact.folder_id, published, Artifact.owner_id)
    )).all()
    for folder_id, is_published, owner_id, count in rows:
        fid = str(folder_id)
        if published_only:
            if is_published:
                out[fid]["dashboards"] += count
        elif is_published or str(owner_id) == uid or RANK[roles.get(fid)] >= RANK["edit"]:
            out[fid]["dashboards"] += count
    return out


async def _folders_with_shares(db, organization_id) -> set[str]:
    nodes = await tree(db, organization_id)
    if not nodes:
        return set()
    return {str(f) for f in (await db.execute(
        select(DashboardFolderShare.folder_id).where(DashboardFolderShare.deleted_at.is_(None),
                                                     DashboardFolderShare.folder_id.in_(list(nodes))).distinct()
    )).scalars().all()}


def _reaches_others(nodes, with_shares: set[str], folder_id: str) -> bool:
    node = nodes.get(folder_id)
    seen = set()
    while node is not None and node.id not in seen:
        seen.add(node.id)
        if node.id in with_shares or node.org_access == "view":
            return True
        if not node.inherits_access or not node.parent_id:
            return False
        parent = nodes.get(node.parent_id)
        if parent is not None and parent.owner_id != nodes[folder_id].owner_id:
            return True  # inside someone else's folder: its owner reaches it
        node = parent
    return False


async def reach_by_folder(db, organization_id) -> dict[str, str]:
    """The folders that reach someone besides their owner: 'organization'
    (general access) or 'people'."""
    nodes = await tree(db, organization_id)
    with_shares = await _folders_with_shares(db, organization_id)
    return {f: "organization" if org_open(nodes, f) else "people"
            for f in nodes if _reaches_others(nodes, with_shares, f)}


async def describe(db, user, organization_id, folder_ids: list[str], *, roles=None, admin=False,
                   published_only: bool = False) -> list[dict]:
    """The folder cards: name, role, capabilities, counts, shared or not."""
    from app.models.user import User

    nodes = await tree(db, organization_id)
    roles = roles if roles is not None else await roles_for(db, user, organization_id)
    counts = await item_counts(db, user, organization_id, folder_ids, roles, published_only=published_only)
    with_shares = await _folders_with_shares(db, organization_id)
    owners = {str(u.id): u for u in (await db.execute(
        select(User).where(User.id.in_({nodes[f].owner_id for f in folder_ids if f in nodes})))).scalars().all()} \
        if folder_ids else {}
    out = []
    for fid in folder_ids:
        node = nodes.get(fid)
        if node is None:
            continue
        role = roles.get(fid)
        owner = owners.get(node.owner_id)
        out.append({
            "id": node.id, "name": node.name, "description": node.description,
            "parent_id": node.parent_id if node.parent_id in roles else None,
            # Inside another folder, seen or not: limited access means something.
            "nested": bool(node.parent_id and node.parent_id in nodes),
            "role": role,
            "is_owner": node.owner_id == str(user.id),
            "owner": {"id": node.owner_id, "name": (owner.name or owner.email) if owner else None},
            "limited_access": not node.inherits_access,
            "shared": _reaches_others(nodes, with_shares, fid),
            "capabilities": capabilities(role, is_owner=node.owner_id == str(user.id), is_admin=admin),
            "counts": counts.get(fid, {"folders": 0, "dashboards": 0}),
            "created_at": node.created_at, "updated_at": node.updated_at,
        })
    return out


def _sorted(nodes, ids):
    return sorted(ids, key=lambda f: ((nodes[f].name or "").lower(), f))


async def list_folders(db, user, organization, *, parent_id: str | None, scope: str,
                       published_only: bool = False) -> dict:
    """A folder's subfolders the person sees; or, without a parent, the top
    of their tree: `my` -- folders they own whose parent they cannot see;
    `shared` -- others' folders they see whose parent they cannot see."""
    org = str(organization.id)
    nodes = await tree(db, org)
    roles = await roles_for(db, user, org)
    uid = str(user.id)
    if parent_id:
        if parent_id not in roles:
            raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
        ids = [f for f, n in nodes.items() if n.parent_id == parent_id and f in roles]
    else:
        tops = [f for f in roles if is_top(nodes, roles, f)]
        ids = [f for f in tops if (nodes[f].owner_id == uid) == (scope == "my")]
    return {"folders": await describe(db, user, org, _sorted(nodes, ids), roles=roles,
                                      published_only=published_only)}


async def folder_tree(db, user, organization) -> dict:
    """Every folder the person may put things in (edit or manage), with its
    path, for the move picker."""
    org = str(organization.id)
    nodes = await tree(db, org)
    roles = await roles_for(db, user, org)
    out = []
    for fid, role in roles.items():
        if RANK[role] < RANK["edit"]:
            continue
        path = visible_path(nodes, roles, fid)
        out.append({"id": fid, "name": nodes[fid].name, "role": role,
                    "parent_id": nodes[fid].parent_id if nodes[fid].parent_id in roles else None,
                    "path": [{"id": n.id, "name": n.name} for n in path],
                    "is_owner": nodes[fid].owner_id == str(user.id),
                    "depth": depth(nodes, fid)})
    out.sort(key=lambda f: ([p["name"].lower() for p in f["path"]] + [f["name"].lower()], f["id"]))
    return {"folders": out}


async def get_folder(db, user, organization, folder_id: str) -> dict:
    """One folder with its breadcrumbs, for anyone with a role on it (or the
    organization's admin)."""
    org = str(organization.id)
    nodes = await tree(db, org)
    roles = await roles_for(db, user, org)
    admin = folder_id not in roles and await is_org_admin(db, user, org)
    if folder_id not in nodes or (folder_id not in roles and not admin):
        raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
    card = (await describe(db, user, org, [folder_id], roles=roles, admin=admin))[0]
    path = visible_path(nodes, roles, folder_id)
    card["breadcrumbs"] = [{"id": n.id, "name": n.name, "can_add": RANK[roles.get(n.id)] >= RANK["edit"]}
                           for n in path]
    # Where its top lives for this person: their own tree, or Shared.
    top = path[0] if path else nodes[folder_id]
    card["root"] = "my" if top.owner_id == str(user.id) else "shared"
    return card


# ── who it reaches ──────────────────────────────────────────────────────

def chain(nodes: dict[str, Node], folder_id: str) -> list[Node]:
    """The folder and the folders above it that it inherits from, nearest first."""
    out, node, seen = [], nodes.get(folder_id), set()
    while node is not None and node.id not in seen:
        seen.add(node.id)
        out.append(node)
        if not node.inherits_access or not node.parent_id:
            break
        node = nodes.get(node.parent_id)
    return out


def org_open(nodes: dict[str, Node], folder_id: str | None) -> bool:
    """Every member of the organization reaches this folder (general access,
    here or above it through inheritance)."""
    return bool(folder_id) and folder_id in nodes and any(n.org_access == "view" for n in chain(nodes, folder_id))


async def chain_shares(db, organization_id, folder_id: str) -> tuple[list, list]:
    """The folder's own shares, and those it inherits (with the folder each
    comes from), as (DashboardFolderShare, from Node) pairs."""
    nodes = await tree(db, organization_id)
    chain_nodes = chain(nodes, folder_id)
    if not chain_nodes:
        return [], []
    rows = (await db.execute(
        select(DashboardFolderShare).where(DashboardFolderShare.deleted_at.is_(None),
                                           DashboardFolderShare.folder_id.in_([n.id for n in chain_nodes]))
    )).scalars().all()
    by_id = {n.id: n for n in chain_nodes}
    direct = [(s, by_id[str(s.folder_id)]) for s in rows if str(s.folder_id) == folder_id]
    inherited = [(s, by_id[str(s.folder_id)]) for s in rows if str(s.folder_id) != folder_id]
    # Owners of the folders above that this one inherits from manage it too.
    owners_above = [n for n in chain_nodes[1:] if n.owner_id != nodes[folder_id].owner_id]
    return direct, inherited + [(None, n) for n in owners_above]


async def audience_user_ids(db, organization_id, folder_id: str | None) -> set[str]:
    """Everyone (live members) a folder reaches: its owner, the owners above
    it that it inherits from, and every person and group member its shares
    name, down the chain."""
    from app.models.group_membership import GroupMembership
    from app.models.membership import Membership

    if not folder_id:
        return set()
    nodes = await tree(db, organization_id)
    if folder_id not in nodes:
        return set()
    if any(n.org_access == "view" for n in chain(nodes, folder_id)):
        # General access, here or above: every live member.
        return {str(u) for u in (await db.execute(
            select(Membership.user_id).where(Membership.organization_id == str(organization_id),
                                             Membership.deleted_at.is_(None)))).scalars().all()}
    direct, inherited = await chain_shares(db, organization_id, folder_id)
    users = {nodes[folder_id].owner_id}
    groups = set()
    for share, node in direct + inherited:
        if share is None:
            users.add(node.owner_id)
        elif share.user_id:
            users.add(str(share.user_id))
        elif share.group_id:
            groups.add(str(share.group_id))
    if groups:
        users |= {str(u) for u in (await db.execute(
            select(GroupMembership.user_id).where(GroupMembership.group_id.in_(groups),
                                                  GroupMembership.deleted_at.is_(None)))).scalars().all()}
    if not users:
        return set()
    live = {str(u) for u in (await db.execute(
        select(Membership.user_id).where(Membership.organization_id == str(organization_id),
                                         Membership.deleted_at.is_(None), Membership.user_id.in_(users)))
    ).scalars().all()}
    return live


async def sharing(db, user, organization, folder_id: str) -> dict:
    """Who has the folder: the owner, its own shares, and what it inherits."""
    from app.models.group import Group
    from app.models.user import User

    org = str(organization.id)
    nodes = await tree(db, org)
    roles = await roles_for(db, user, org)
    admin = folder_id not in roles and await is_org_admin(db, user, org)
    if folder_id not in nodes or (folder_id not in roles and not admin):
        raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
    # Who else has it is for the people who put things in it (edit: read
    # only) and its managers -- as a dashboard's sharing is its editors'. A
    # viewer only learns that it is shared.
    if not admin and RANK[roles[folder_id]] < RANK["edit"]:
        raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "You need edit access on this folder", need="edit")
    direct, inherited = await chain_shares(db, org, folder_id)
    user_ids = {str(s.user_id) for s, _ in direct + inherited if s is not None and s.user_id}
    user_ids |= {n.owner_id for s, n in inherited if s is None} | {nodes[folder_id].owner_id}
    group_ids = {str(s.group_id) for s, _ in direct + inherited if s is not None and s.group_id}
    people = {str(u.id): u for u in (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()}
    groups = {str(g.id): g for g in (await db.execute(select(Group).where(Group.id.in_(group_ids)))).scalars().all()} \
        if group_ids else {}

    def principal(share):
        if share.user_id:
            u = people.get(str(share.user_id))
            return {"type": "user", "id": str(share.user_id), "name": (u.name or u.email) if u else None,
                    "email": u.email if u else None}
        g = groups.get(str(share.group_id))
        return {"type": "group", "id": str(share.group_id), "name": g.name if g else None, "email": None}

    owner = people.get(nodes[folder_id].owner_id)
    audience = await audience_user_ids(db, org, folder_id)
    return {
        "folder_id": folder_id,
        "owner": {"id": nodes[folder_id].owner_id, "name": (owner.name or owner.email) if owner else None,
                  "email": owner.email if owner else None},
        "limited_access": not nodes[folder_id].inherits_access,
        "shares": [{**principal(s), "role": s.role} for s, _ in direct],
        "inherited": [
            ({**principal(s), "role": s.role} if s is not None else
             {"type": "user", "id": n.owner_id, "name": (people[n.owner_id].name or people[n.owner_id].email)
              if n.owner_id in people else None, "email": people[n.owner_id].email if n.owner_id in people else None,
              "role": "manage"})
            | {"from_folder": {"id": n.id, "name": n.name if n.id in roles else None}}
            for s, n in inherited
        ],
        "people_count": len(audience),
        "can_manage": RANK[roles.get(folder_id)] >= RANK["manage"],
        # General access: this folder's own, and the folder above it gets it from.
        "org_access": nodes[folder_id].org_access,
        "org_access_from": next(({"id": n.id, "name": n.name if n.id in roles else None}
                                 for n in chain(nodes, folder_id)[1:] if n.org_access == "view"), None),
    }


# ── changes ─────────────────────────────────────────────────────────────

def _name(raw: str | None) -> str:
    name = (raw or "").strip()
    if not name or len(name) > 160:
        raise AppError.bad_request(ErrorCode.VALIDATION, "A folder name is 1 to 160 characters")
    return name


async def _assert_name_free(db, organization_id, *, parent_id, owner_id, name, exclude=None) -> None:
    """Names are unique per place, ignoring case (uq_dashboard_folder_sibling)."""
    nodes = await tree(db, organization_id)
    place = parent_id or owner_id
    for node in nodes.values():
        if node.id != exclude and (node.parent_id or node.owner_id) == place and node.name.lower() == name.lower():
            raise AppError.conflict(ErrorCode.FOLDER_NAME_TAKEN, "A folder with this name is already there",
                                    name=name)


async def _commit_unique(db, name: str) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        invalidate(db)
        if "uq_dashboard_folder_sibling" in str(exc.orig):
            raise AppError.conflict(ErrorCode.FOLDER_NAME_TAKEN, "A folder with this name is already there",
                                    name=name) from None
        raise
    invalidate(db)


async def _require(db, user, organization_id, folder_id, need: str) -> tuple[dict[str, Node], dict[str, str]]:
    nodes = await tree(db, organization_id)
    roles = await roles_for(db, user, organization_id)
    if folder_id not in nodes or folder_id not in roles:
        raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
    if RANK[roles[folder_id]] < RANK[need]:
        raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, f"You need {need} access on this folder", need=need)
    return nodes, roles


async def _audit(db, organization_id, action, user, folder_id, details=None) -> None:
    from app.ee.audit.service import audit_service

    # No autoflush: the audit's own reads must not flush the change being
    # audited (a constraint failure there would be swallowed below and
    # surface later as an unmapped error). The change is flushed by
    # _flush_unique / _commit_unique, which map it.
    try:
        with db.no_autoflush:
            await audit_service.log(db, str(organization_id), action, str(user.id), "dashboard_folder", folder_id,
                                    details=details or {}, commit=False)
    except Exception:  # an audit failure never blocks the change
        logger.warning("dashboard folder audit failed", exc_info=True)


async def _flush_unique(db, name: str) -> None:
    """Flush, telling a lost race on a unique pair for what it is: a folder
    name taken meanwhile, or a share made meanwhile."""
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        invalidate(db)
        message = str(exc.orig)
        if "uq_dashboard_folder_sibling" in message:
            raise AppError.conflict(ErrorCode.FOLDER_NAME_TAKEN, "A folder with this name is already there",
                                    name=name) from None
        if "uq_dashboard_folder_share" in message or "dashboard_folder_shares" in message:
            raise AppError.conflict(ErrorCode.RESOURCE_CONFLICT, "The sharing changed meanwhile; try again") from None
        raise


async def _require_workspace(db, user, organization_id) -> None:
    if await _workspace_member(db, user, str(organization_id)) is not True:
        raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "Folders are made in the workspace")


async def _creator_reach(db, organization_id, folder_ids) -> dict[str, tuple[str, str, set[str]]]:
    """For each published dashboard in these folders that runs with its
    creator's credentials: (its folder, its owner, the people its folder
    reaches besides the owner) -- as the tree stands in this session now."""
    if not folder_ids:
        return {}
    rows = (await db.execute(select(Artifact.id, Artifact.folder_id, Artifact.owner_id).where(
        Artifact.folder_id.in_(list(folder_ids)), Artifact.deleted_at.is_(None),
        Artifact.shared_run_identity == "creator", Artifact.published_release_id.isnot(None)))).all()
    by_folder: dict[str, set[str]] = {}
    out = {}
    for aid, fid, owner in rows:
        fid = str(fid)
        if fid not in by_folder:
            by_folder[fid] = await audience_user_ids(db, organization_id, fid)
        out[str(aid)] = (fid, str(owner), by_folder[fid] - {str(owner)})
    return out


async def _confirm_creator_reach(db, organization_id, before: dict, confirm: bool) -> None:
    """After a change is flushed, before it commits: whoever it lets see a
    creator-run dashboard who could not before is confirmed first. Without
    the confirmation nothing is kept (rolled back) and the caller is told
    how many people it would reach (FOLDER_AUDIENCE_CONFIRM)."""
    if not before or confirm:
        return
    invalidate(db)
    newcomers: set[str] = set()
    folders = {fid for fid, _, _ in before.values()}
    after_by_folder = {fid: await audience_user_ids(db, organization_id, fid) for fid in folders}
    for _aid, (fid, owner, reached) in before.items():
        newcomers |= after_by_folder[fid] - reached - {owner}
    if newcomers:
        await db.rollback()
        invalidate(db)
        raise AppError.conflict(ErrorCode.FOLDER_AUDIENCE_CONFIRM,
                                "More people will see data as its creator does", count=len(newcomers))


async def _lock_tree(db, organization_id: str) -> None:
    """Serialize changes to the organization's tree shape (Postgres; SQLite
    serializes writers already)."""
    if db.bind.dialect.name == "postgresql":
        from sqlalchemy import text

        key = int(str(organization_id).replace("-", "")[:15], 16)
        await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})


def _free_name(nodes: dict[str, Node], *, place: str, name: str, exclude: str, also_taken: set[str] = frozenset()) -> str:
    """`name`, or "name (2)", "name (3)"... -- the first not taken in `place`
    (nor in `also_taken`, names given in the same change)."""
    taken = {n.name.lower() for n in nodes.values() if n.id != exclude and (n.parent_id or n.owner_id) == place}
    taken |= {t.lower() for t in also_taken}
    candidate, i = name, 2
    while candidate.lower() in taken:
        suffix = f" ({i})"
        candidate, i = name[:160 - len(suffix)] + suffix, i + 1
    return candidate


async def create_folder(db, user, organization, *, name: str, parent_id: str | None,
                        description: str | None = None) -> dict:
    org = str(organization.id)
    name = _name(name)
    await _require_workspace(db, user, org)
    # Tree-shape changes run one at a time per organization (_lock_tree):
    # the parent read below is still there when this commits.
    await _lock_tree(db, org)
    invalidate(db)
    nodes = await tree(db, org)
    if parent_id:
        await _require(db, user, org, parent_id, "edit")
        if depth(nodes, parent_id) + 1 > MAX_DEPTH:
            raise AppError.bad_request(ErrorCode.FOLDER_TOO_DEEP, f"Folders go {MAX_DEPTH} levels deep at most",
                                       max=MAX_DEPTH)
    owned = sum(1 for n in nodes.values() if n.owner_id == str(user.id))
    if owned >= MAX_FOLDERS_PER_OWNER:
        raise AppError.bad_request(ErrorCode.FOLDER_LIMIT, f"At most {MAX_FOLDERS_PER_OWNER} folders each",
                                   max=MAX_FOLDERS_PER_OWNER)
    await _assert_name_free(db, org, parent_id=parent_id, owner_id=str(user.id), name=name)
    folder = DashboardFolder(organization_id=org, parent_id=parent_id, owner_id=str(user.id), name=name,
                             description=(description or "").strip() or None, inherits_access=True)
    db.add(folder)
    await _flush_unique(db, name)
    await _audit(db, org, "dashboard_folder.created", user, folder.id, {"name": name, "parent_id": parent_id})
    await _commit_unique(db, name)
    return await get_folder(db, user, organization, str(folder.id))


async def update_folder(db, user, organization, folder_id: str, *, name: str | None = None,
                        description: str | None = None, description_set: bool = False) -> dict:
    org = str(organization.id)
    nodes, _ = await _require(db, user, org, folder_id, "manage")
    folder = await db.get(DashboardFolder, folder_id)
    changes = {}
    if name is not None:
        name = _name(name)
        if name != folder.name:
            await _assert_name_free(db, org, parent_id=folder.parent_id, owner_id=str(folder.owner_id), name=name,
                                    exclude=folder_id)
            changes["name"] = {"from": folder.name, "to": name}
            folder.name = name
    if description_set:
        folder.description = (description or "").strip()[:2000] or None
        changes["description"] = True
    if changes:
        await _flush_unique(db, folder.name)
        await _audit(db, org, "dashboard_folder.updated", user, folder_id, changes)
        await _commit_unique(db, folder.name)
    return await get_folder(db, user, organization, folder_id)


async def move_folder(db, user, organization, folder_id: str, parent_id: str | None, *,
                      confirm_audience: bool = False) -> dict:
    """Into another folder (edit there), or to the top of its owner's tree
    (its owner only)."""
    org = str(organization.id)
    # One move at a time per organization (Postgres): two crossing moves (A
    # into B, B into A) each check the tree before the other commits, and
    # together close a loop. The lock lasts until this transaction ends; the
    # tree is read after it.
    await _lock_tree(db, org)
    invalidate(db)
    nodes, roles = await _require(db, user, org, folder_id, "manage")
    folder = await db.get(DashboardFolder, folder_id)
    if (folder.parent_id or None) == (parent_id or None):
        return await get_folder(db, user, organization, folder_id)
    if parent_id:
        if parent_id not in nodes or parent_id not in roles:
            raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
        if RANK[roles[parent_id]] < RANK["edit"]:
            raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "You need edit access on the folder you move to",
                                     need="edit")
        if parent_id in subtree(nodes, folder_id):
            raise AppError.bad_request(ErrorCode.FOLDER_CYCLE, "A folder cannot go inside itself")
        if depth(nodes, parent_id) + height(nodes, folder_id) > MAX_DEPTH:
            raise AppError.bad_request(ErrorCode.FOLDER_TOO_DEEP, f"Folders go {MAX_DEPTH} levels deep at most",
                                       max=MAX_DEPTH)
    elif str(folder.owner_id) != str(user.id):
        raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "Only its owner can move a folder to the top",
                                 need="owner")
    await _assert_name_free(db, org, parent_id=parent_id, owner_id=str(folder.owner_id), name=folder.name,
                            exclude=folder_id)
    # Under a folder open to the organization, this one (inheriting) opens too.
    if (parent_id and folder.inherits_access and org_open(nodes, parent_id)
            and not org_open(nodes, folder_id)):
        from app.services.org_sharing_policy import assert_may_open_to_org
        await assert_may_open_to_org(db, user, org)
    before = await _creator_reach(db, org, subtree(nodes, folder_id))
    await _audit(db, org, "dashboard_folder.moved", user, folder_id, {"from": folder.parent_id, "to": parent_id})
    folder.parent_id = parent_id
    await _flush_unique(db, folder.name)
    if parent_id:
        # Re-read the tree as this transaction sees it: a move committed
        # meanwhile (B into A while this moves A into B) must not close a loop.
        invalidate(db)
        if folder_id in [n.id for n in ancestors(await tree(db, org), folder_id)]:
            await db.rollback()
            invalidate(db)
            raise AppError.bad_request(ErrorCode.FOLDER_CYCLE, "A folder cannot go inside itself")
    await _confirm_creator_reach(db, org, before, confirm_audience)
    await _commit_unique(db, folder.name)
    return await get_folder(db, user, organization, folder_id)


async def delete_folder(db, user, organization, folder_id: str) -> dict:
    """The folder and every folder below it; their dashboards go back to
    their owners' root (never deleted)."""
    org = str(organization.id)
    await _lock_tree(db, org)
    invalidate(db)
    nodes, roles = await _require(db, user, org, folder_id, "manage")
    every = subtree(nodes, folder_id)
    # A folder inside it the deleter does not manage -- someone's limited
    # folder they only view, or cannot see at all -- is not theirs to
    # delete: it moves to the top of its owner's tree, with everything in it
    # (and nothing about a folder they cannot see is told to them).
    spared_tops = []
    kept: set[str] = set()
    for f in every[1:]:  # subtree order: a folder comes after the one it is in
        if f in kept or RANK[roles.get(f)] >= RANK["manage"]:
            continue
        spared_tops.append(f)
        kept |= set(subtree(nodes, f))
    given: dict[str, set[str]] = {}  # owner -> names given at their root in this delete
    for top in spared_tops:
        node = nodes[top]
        name = _free_name(nodes, place=node.owner_id, name=node.name, exclude=top,
                          also_taken=given.setdefault(node.owner_id, set()))
        given[node.owner_id].add(name)
        await db.execute(update(DashboardFolder).where(DashboardFolder.id == top)
                         .values(parent_id=None, name=name).execution_options(synchronize_session=False))
    ids = [f for f in every if f not in kept]
    now = datetime.utcnow()
    moved = (await db.execute(
        update(Artifact).where(Artifact.folder_id.in_(ids))
        .values(folder_id=None, folder_added_at=None).execution_options(synchronize_session=False)
    )).rowcount or 0
    # Shares are rows of their own, removed outright (their unique pairs are
    # not partial: a soft-deleted one would block sharing with that person again).
    await db.execute(delete(DashboardFolderShare).where(DashboardFolderShare.folder_id.in_(ids))
                     .execution_options(synchronize_session=False))
    await db.execute(update(DashboardFolder).where(DashboardFolder.id.in_(ids))
                     .values(deleted_at=now).execution_options(synchronize_session=False))
    await _audit(db, org, "dashboard_folder.deleted", user, folder_id,
                 {"folders": len(ids), "dashboards_returned": moved, "name": nodes[folder_id].name})
    await db.commit()
    invalidate(db)
    return {"deleted_folders": len(ids), "returned_dashboards": moved}


async def _valid_principals(db, organization_id, shares) -> None:
    from app.models.group import Group
    from app.models.membership import Membership

    user_ids = {s["user_id"] for s in shares if s.get("user_id")}
    group_ids = {s["group_id"] for s in shares if s.get("group_id")}
    if user_ids:
        members = {str(u) for u in (await db.execute(
            select(Membership.user_id).where(Membership.organization_id == organization_id,
                                             Membership.deleted_at.is_(None), Membership.user_id.in_(user_ids))
        )).scalars().all()}
        if members != user_ids:
            raise AppError.bad_request(ErrorCode.FOLDER_SHARE_INVALID, "Someone is not in this organization")
    if group_ids:
        found = {str(g) for g in (await db.execute(
            select(Group.id).where(Group.organization_id == organization_id, Group.deleted_at.is_(None),
                                   Group.id.in_(group_ids)))).scalars().all()}
        if found != group_ids:
            raise AppError.bad_request(ErrorCode.FOLDER_SHARE_INVALID, "A group is not in this organization")


async def set_shares(db, user, organization, folder_id: str, shares: list[dict], *,
                     confirm_audience: bool = False) -> dict:
    """Replace the folder's own shares (its managers). Each is a person or a
    group with a role; the owner needs none."""
    org = str(organization.id)
    nodes, _ = await _require(db, user, org, folder_id, "manage")
    seen, wanted = set(), {}
    for s in shares:
        uid, gid, role = s.get("user_id"), s.get("group_id"), s.get("role")
        if bool(uid) == bool(gid) or role not in ROLES:
            raise AppError.bad_request(ErrorCode.FOLDER_SHARE_INVALID, "Each share is a person or a group, with a role")
        key = ("user", str(uid)) if uid else ("group", str(gid))
        if key in seen:
            raise AppError.bad_request(ErrorCode.FOLDER_SHARE_INVALID, "Someone is listed twice")
        if key == ("user", nodes[folder_id].owner_id):
            continue  # the owner manages it already
        seen.add(key)
        wanted[key] = role
    await _valid_principals(db, org, [{"user_id": k[1]} if k[0] == "user" else {"group_id": k[1]} for k in wanted])
    before = await _creator_reach(db, org, subtree(nodes, folder_id))
    rows = (await db.execute(select(DashboardFolderShare).where(DashboardFolderShare.folder_id == folder_id,
                                                                DashboardFolderShare.deleted_at.is_(None))
                             )).scalars().all()
    current = {(("user", str(r.user_id)) if r.user_id else ("group", str(r.group_id))): r for r in rows}
    added, removed, changed = [], [], []
    for key, row in current.items():
        if key not in wanted:
            await db.delete(row)
            removed.append(key)
        elif row.role != wanted[key]:
            changed.append({"principal": key, "from": row.role, "to": wanted[key]})
            row.role = wanted[key]
    await db.flush()
    for key, role in wanted.items():
        if key not in current:
            db.add(DashboardFolderShare(folder_id=folder_id, role=role,
                                        user_id=key[1] if key[0] == "user" else None,
                                        group_id=key[1] if key[0] == "group" else None))
            added.append({"principal": key, "role": role})
    if added or removed or changed:
        await _audit(db, org, "dashboard_folder.shared", user, folder_id,
                     {"added": [{"type": a["principal"][0], "id": a["principal"][1], "role": a["role"]}
                                for a in added],
                      "removed": [{"type": k[0], "id": k[1]} for k in removed],
                      "changed": [{"type": c["principal"][0], "id": c["principal"][1], "from": c["from"],
                                   "to": c["to"]} for c in changed]})
    await _flush_unique(db, "")
    await _confirm_creator_reach(db, org, before, confirm_audience)
    await db.commit()
    invalidate(db)
    new_people = [a["principal"][1] for a in added if a["principal"][0] == "user"]
    if new_people:
        await _notify_shared(db, user, org, nodes[folder_id], new_people)
    return await sharing(db, user, organization, folder_id)


async def set_inheritance(db, user, organization, folder_id: str, *, limited: bool,
                          confirm_audience: bool = False) -> dict:
    """Limited access (off: inherits its parent's people again). A root
    folder has nothing to inherit; the flag is kept for when it moves."""
    org = str(organization.id)
    nodes, _ = await _require(db, user, org, folder_id, "manage")
    folder = await db.get(DashboardFolder, folder_id)
    if folder.inherits_access == (not limited):
        return await sharing(db, user, organization, folder_id)
    if limited and folder.parent_id:
        # Whoever limits it keeps managing it: their role may come from above.
        own = (await db.execute(select(DashboardFolderShare).where(
            DashboardFolderShare.folder_id == folder_id, DashboardFolderShare.user_id == str(user.id),
            DashboardFolderShare.deleted_at.is_(None)))).scalar_one_or_none()
        if str(folder.owner_id) != str(user.id):
            if own is None:
                db.add(DashboardFolderShare(folder_id=folder_id, user_id=str(user.id), role="manage"))
            else:
                own.role = "manage"
    if (not limited and folder.parent_id and org_open(nodes, str(folder.parent_id))
            and not org_open(nodes, folder_id)):
        # Inheriting again from a folder open to the organization opens this one.
        from app.services.org_sharing_policy import assert_may_open_to_org
        await assert_may_open_to_org(db, user, org)
    before = {} if limited else await _creator_reach(db, org, subtree(nodes, folder_id))
    folder.inherits_access = not limited
    await _audit(db, org, "dashboard_folder.access_limited" if limited else "dashboard_folder.access_inherited",
                 user, folder_id)
    await db.flush()
    await _confirm_creator_reach(db, org, before, confirm_audience)
    await db.commit()
    invalidate(db)
    return await sharing(db, user, organization, folder_id)


async def set_org_access(db, user, organization, folder_id: str, org_access: str, *,
                         confirm_audience: bool = False) -> dict:
    """General access: 'view' opens the folder (and the folders below it that
    inherit) to every member of the organization; 'none' to the people listed
    only. Its managers. Opening it to everyone asks first when a creator-run
    dashboard inside would reach new people."""
    if org_access not in ("none", "view"):
        raise AppError.bad_request(ErrorCode.FOLDER_SHARE_INVALID, "General access is none or view")
    org = str(organization.id)
    nodes, _ = await _require(db, user, org, folder_id, "manage")
    folder = await db.get(DashboardFolder, folder_id)
    if (folder.org_access or "none") == org_access:
        return await sharing(db, user, organization, folder_id)
    if org_access == "view" and not org_open(nodes, folder_id):
        from app.services.org_sharing_policy import assert_may_open_to_org
        await assert_may_open_to_org(db, user, org)
    before = await _creator_reach(db, org, subtree(nodes, folder_id)) if org_access == "view" else {}
    folder.org_access = org_access
    await _audit(db, org, "dashboard_folder.org_access", user, folder_id, {"org_access": org_access})
    await _flush_unique(db, folder.name)
    await _confirm_creator_reach(db, org, before, confirm_audience)
    await db.commit()
    invalidate(db)
    return await sharing(db, user, organization, folder_id)


async def transfer_folder(db, user, organization, folder_id: str, new_owner_id: str, *,
                          confirm_audience: bool = False) -> dict:
    """Hand the folder to another member with the workspace: its owner, or
    the organization's admin (say, when its owner left). The folder's
    dashboards keep their own owners. An owner who hands it on keeps
    managing it."""
    from app.models.user import User

    org = str(organization.id)
    await _lock_tree(db, org)
    invalidate(db)
    nodes = await tree(db, org)
    if folder_id not in nodes:
        raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
    roles = await roles_for(db, user, org)
    is_owner = nodes[folder_id].owner_id == str(user.id)
    if not is_owner and not await is_org_admin(db, user, org):
        if folder_id not in roles:
            raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
        raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "Only its owner can hand a folder on", need="owner")
    if str(new_owner_id) == nodes[folder_id].owner_id:
        return await get_folder(db, user, organization, folder_id)
    target = await db.get(User, str(new_owner_id))
    if target is None or await _workspace_member(db, target, org) is not True:
        raise AppError.bad_request(ErrorCode.FOLDER_OWNER_INVALID, "The new owner must be a workspace member")
    # The same cap as making one: a transfer never takes someone past it.
    if sum(1 for n in nodes.values() if n.owner_id == str(new_owner_id)) >= MAX_FOLDERS_PER_OWNER:
        raise AppError.bad_request(ErrorCode.FOLDER_LIMIT, f"At most {MAX_FOLDERS_PER_OWNER} folders each",
                                   max=MAX_FOLDERS_PER_OWNER)
    folder = await db.get(DashboardFolder, folder_id)
    if not folder.parent_id:
        await _assert_name_free(db, org, parent_id=None, owner_id=str(new_owner_id), name=folder.name,
                                exclude=folder_id)
    previous = str(folder.owner_id)
    before = await _creator_reach(db, org, subtree(nodes, folder_id))
    folder.owner_id = str(new_owner_id)
    # The new owner needs no share; the old one keeps managing it when it
    # was theirs to give.
    await db.execute(delete(DashboardFolderShare).where(
        DashboardFolderShare.folder_id == folder_id,
        DashboardFolderShare.user_id.in_([str(new_owner_id), previous]))
        .execution_options(synchronize_session=False))
    if is_owner:
        db.add(DashboardFolderShare(folder_id=folder_id, user_id=previous, role="manage"))
    await _flush_unique(db, folder.name)
    await _confirm_creator_reach(db, org, before, confirm_audience)
    await _audit(db, org, "dashboard_folder.transferred", user, folder_id, {"from": previous, "to": str(new_owner_id)})
    await _commit_unique(db, folder.name)
    return await get_folder(db, user, organization, folder_id)


# ── putting dashboards in folders ───────────────────────────────────────

async def move_dashboard(db, user, organization, artifact_id: str, folder_id: str | None, *,
                         confirm_audience: bool = False) -> dict:
    """Put a dashboard in a folder, or take it out (back to its owner's root).

    Taking it out of a folder: its owner, or anyone who may edit in that
    folder. Putting it in: whoever may share the dashboard, with edit access
    on the folder -- a shared folder is a way of sharing. A dashboard that
    runs with its creator's credentials shows the creator's data to whoever
    opens it: putting it where more people will is confirmed first."""
    from app.services import dashboard_access

    org = str(organization.id)
    artifact = (await db.execute(select(Artifact).where(
        Artifact.id == str(artifact_id), Artifact.organization_id == org, Artifact.deleted_at.is_(None),
        Artifact.owner_id.isnot(None)))).scalar_one_or_none()
    if artifact is None:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND)
    caps = await dashboard_access.capabilities(db, artifact, user)
    if not caps:
        raise AppError.not_found(ErrorCode.ARTIFACT_NOT_FOUND)
    current = str(artifact.folder_id) if artifact.folder_id else None
    target = str(folder_id) if folder_id else None
    if current == target:
        return {"id": str(artifact.id), "folder_id": current}
    roles = await roles_for(db, user, org)
    nodes = await tree(db, org)
    is_owner = dashboard_access.is_owner(artifact, user)
    if current and current in nodes and not is_owner and RANK[roles.get(current)] < RANK["edit"]:
        raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "You need edit access on the folder it is in",
                                 need="edit")
    if target:
        if target not in nodes or target not in roles:
            raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
        if RANK[roles[target]] < RANK["edit"]:
            raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "You need edit access on that folder", need="edit")
        if dashboard_access.CAP_SHARE not in caps:
            raise AppError.forbidden(ErrorCode.FOLDER_FORBIDDEN, "You cannot share this dashboard", need="share")
        # As every sharing route: whoever may no longer read what it is
        # built on (monitoring access) may not widen who sees it either.
        from app.services.dashboard_settings_service import dashboard_for

        await dashboard_for(db, str(artifact.id), user, organization, dashboard_access.CAP_SHARE)
        # Into a folder open to the organization: shared with everyone, unless
        # it already was (its own visibility or the folder it leaves).
        from app.services.org_sharing_policy import ORG_WIDE, assert_may_open_to_org
        if (org_open(nodes, target) and not org_open(nodes, current)
                and (artifact.visibility or "none") not in ORG_WIDE):
            await assert_may_open_to_org(db, user, org)
        if (artifact.shared_run_identity or "viewer") == "creator" and not confirm_audience:
            before = await audience_user_ids(db, org, current)
            after = await audience_user_ids(db, org, target)
            newcomers = after - before - {str(artifact.owner_id), str(user.id)}
            if newcomers:
                raise AppError.conflict(ErrorCode.FOLDER_AUDIENCE_CONFIRM,
                                        "People in that folder will see the data as its creator does",
                                        count=len(newcomers))
    artifact.folder_id = target
    artifact.folder_added_at = datetime.utcnow() if target else None
    await _audit(db, org, "dashboard_folder.dashboard_moved", user, target or current or "",
                 {"artifact_id": str(artifact.id), "from": current, "to": target})
    await db.commit()
    return {"id": str(artifact.id), "folder_id": target}


async def audience(db, user, organization, folder_id: str, artifact_id: str | None = None, *,
                   from_folder_id: str | None = None) -> dict:
    """How many people a dashboard (or, `from_folder_id`, a folder) put in
    this folder would newly reach -- not those who have it from where it is
    now -- for the confirmation."""
    org = str(organization.id)
    await _require(db, user, org, folder_id, "edit")
    after = await audience_user_ids(db, org, folder_id)
    before: set[str] = set()
    creator_data = False
    if artifact_id:
        from app.services import dashboard_access

        artifact = await db.get(Artifact, str(artifact_id))
        # Only a dashboard the caller may share: anything else is not theirs
        # to ask about (and says nothing of whether it exists).
        if artifact is not None and (str(artifact.organization_id) != org or artifact.deleted_at is not None
                                     or dashboard_access.CAP_SHARE not in
                                     await dashboard_access.capabilities(db, artifact, user)):
            artifact = None
        if artifact is not None:
            before = await audience_user_ids(db, org, str(artifact.folder_id) if artifact.folder_id else None)
            before.add(str(artifact.owner_id))
            creator_data = (artifact.shared_run_identity or "viewer") == "creator"
    if from_folder_id and from_folder_id in await roles_for(db, user, org):
        before |= await audience_user_ids(db, org, from_folder_id)
    before.add(str(user.id))
    direct, inherited = await chain_shares(db, org, folder_id)
    group_ids = {str(s.group_id) for s, _ in direct + inherited if s is not None and s.group_id}
    groups = []
    if group_ids:
        from app.models.group import Group

        groups = sorted(g for g in (await db.execute(select(Group.name).where(Group.id.in_(group_ids))))
                        .scalars().all() if g)
    return {"people_count": len(after), "new_people_count": len(after - before), "groups": groups,
            "creator_data": creator_data}


# ── the folder's page and asking for it ─────────────────────────────────

async def folder_items(db, user, organization, folder_id: str, *, page: int = 1, limit: int = 60) -> dict:
    """The folder's page (/f/{id}): its subfolders and the published
    dashboards in it the person may open -- the reader's view, for app users
    too."""
    from app.services.dashboard_list import ListQuery, list_dashboards

    folder = await get_folder(db, user, organization, folder_id)
    if not folder["role"]:
        # The organization's admin, holding no role on it: the folder itself
        # (to hand it on), not its content.
        return {"folder": folder, "folders": [], "dashboards": [],
                "meta": {"total": 0, "page": page, "limit": limit, "total_pages": 0, "has_next": False,
                         "has_prev": False}}
    sub = await list_folders(db, user, organization, parent_id=folder_id, scope="my", published_only=True)
    listed = await list_dashboards(db, user, organization,
                                   ListQuery(filter="shared", folder=folder_id, sort="title", page=page, limit=limit,
                                             published_only=True))
    cards = [{k: c.get(k) for k in ("id", "slug", "title", "description", "mode", "thumbnail_url", "published_at",
                                    "owner", "is_starred", "agents")}
             for c in listed["dashboards"] if c.get("published")]
    return {"folder": folder, "folders": sub["folders"], "dashboards": cards, "meta": listed["meta"]}


async def request_access(db, user, organization, folder_id: str, note: str | None) -> dict:
    """A member who opened a folder's link without access asks its managers
    for it: an inbox note to each, at most once a week per person and folder.
    Says nothing of the folder (not even its name) to the asker."""
    from app.models.notification import Notification

    org = str(organization.id)
    if await _workspace_member(db, user, org) is None:
        raise AppError.forbidden()
    nodes = await tree(db, org)
    if folder_id not in nodes:
        raise AppError.not_found(ErrorCode.FOLDER_NOT_FOUND)
    if folder_id in await roles_for(db, user, org):
        raise AppError.bad_request(ErrorCode.ACCESS_REQUEST_ALREADY_HAS_ACCESS, "You already have access")
    from app.services.access_requests_policy import assert_access_requests_allowed

    await assert_access_requests_allowed(db, org)
    # One key per request (as dashboard access requests): a manager who
    # dismissed an earlier one still gets the next. The cooldown reads them all.
    prefix = f"dashboard_folder_access:{folder_id}:{user.id}:"
    group_key = prefix + uuid.uuid4().hex
    recent = (await db.execute(select(Notification.id).where(
        Notification.group_key.like(prefix + "%"),
        func.coalesce(Notification.updated_at, Notification.created_at) > datetime.utcnow() - ACCESS_REQUEST_COOLDOWN,
    ).limit(1))).scalar_one_or_none()
    if recent is not None:
        raise AppError.conflict(ErrorCode.FOLDER_ACCESS_REQUEST_PENDING, "You asked recently")
    managers = await _manager_ids(db, org, folder_id)
    managers.discard(str(user.id))
    if not managers:
        raise AppError.forbidden(ErrorCode.ACCESS_REQUEST_NO_APPROVERS, "No one can give access to this folder")
    asker = user.name or user.email
    name = nodes[folder_id].name
    clean = (note or "").strip()[:500]
    from app.services.inbox_service import inbox_service

    await inbox_service.notify_users(
        db, organization_id=org, user_ids=sorted(managers), source="share", type="folder_access_request",
        title=f"{asker} asked for access to the folder {name}",
        body=f'{asker} asked for access to the folder "{name}".' + (f' "{clean}"' if clean else ""),
        actor_user_id=str(user.id),
        link=f"/dashboards?folder={folder_id}&share_folder={folder_id}&invite={user.id}",
        subject={"kind": "folder_access_request", "folder_id": folder_id, "requester_id": str(user.id),
                 "i18n": {"actor": asker, "folder": name, "note": clean,
                          **({"variant": "with_note"} if clean else {})}},
        group_key=group_key,
    )
    return {"requested": True}


async def _manager_ids(db, organization_id, folder_id: str) -> set[str]:
    """Live members who manage the folder."""
    from app.models.group_membership import GroupMembership
    from app.models.membership import Membership

    nodes = await tree(db, organization_id)
    direct, inherited = await chain_shares(db, organization_id, folder_id)
    users = {nodes[folder_id].owner_id}
    groups = set()
    for share, node in direct + inherited:
        if share is None:
            users.add(node.owner_id)
        elif share.role == "manage":
            if share.user_id:
                users.add(str(share.user_id))
            else:
                groups.add(str(share.group_id))
    if groups:
        users |= {str(u) for u in (await db.execute(select(GroupMembership.user_id).where(
            GroupMembership.group_id.in_(groups), GroupMembership.deleted_at.is_(None)))).scalars().all()}
    return {str(u) for u in (await db.execute(select(Membership.user_id).where(
        Membership.organization_id == organization_id, Membership.deleted_at.is_(None),
        Membership.user_id.in_(users)))).scalars().all()}


async def _notify_shared(db, actor, organization_id, node: Node, user_ids: list[str]) -> None:
    """An inbox note to each person a folder was just shared with."""
    recipients = [u for u in user_ids if u != str(actor.id)]
    if not recipients:
        return
    who = actor.name or actor.email
    try:
        from app.services.inbox_service import inbox_service

        await inbox_service.notify_users(
            db, organization_id=organization_id, user_ids=recipients, source="share", type="folder_shared",
            title=f"{who} shared the folder {node.name} with you",
            body=f'{who} shared the folder "{node.name}" with you.',
            actor_user_id=str(actor.id), link=f"/f/{node.id}",
            subject={"kind": "folder_shared", "folder_id": node.id, "i18n": {"actor": who, "folder": node.name}},
            # Per share: unshared and shared again is news again.
            group_key=f"folder_shared:{node.id}:{uuid.uuid4().hex}",
        )
    except Exception:
        logger.warning("folder share notification failed", exc_info=True)
