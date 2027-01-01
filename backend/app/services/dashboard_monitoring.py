"""Monitoring > Dashboards: what the organization has built, who it reaches
and whether it is opened. For the organization's full admins only (the route
checks), who may open every published dashboard anyway
(dashboard_access.is_org_admin).

Everything is read from what is already recorded: views are the daily
counters behind each dashboard's own Analytics (`artifact_view_days`, UTC
days, anonymous visits included), so the two always agree.
"""
from datetime import datetime, time, timedelta

from sqlalchemy import and_, case, exists, false, func, or_, select

from app.models.artifact import Artifact
from app.models.artifact_release import ArtifactShare
from app.models.artifact_resource import ArtifactViewDay
from app.models.dashboard_folder import DashboardFolder
from app.models.project import Project
from app.models.resource_grant import ResourceGrant
from app.models.user import User


class _Reach:
    """Who besides the owner can open a published dashboard, in SQL: the same
    rules as dashboard_access.check_visibility and can_edit."""

    def __init__(self, organization_id: str, *, public_links: bool, folders: dict[str, str]):
        by_reach = {kind: [f for f, k in folders.items() if k == kind] for kind in ("organization", "people")}
        public = Artifact.visibility == "public"
        self.public = public if public_links else false()
        # Public links turned off: a public dashboard opens for the organization.
        org_visibility = Artifact.visibility == "internal" if public_links else Artifact.visibility.in_(("internal", "public"))
        self.organization = or_(
            org_visibility,
            Artifact.folder_id.in_(by_reach["organization"]),
            exists(select(Project.id).where(Project.id == Artifact.project_id, Project.deleted_at.is_(None),
                                            Project.access == "org").correlate(Artifact)))
        # A grant to view counts while the dashboard is shared by name; one to edit always.
        self.grant = and_(ArtifactShare.artifact_id == Artifact.id,
                          or_(ArtifactShare.role == "edit", Artifact.visibility == "shared"))
        self.people = exists(select(ArtifactShare.id).where(self.grant).correlate(Artifact))
        self.folder = or_(
            Artifact.folder_id.in_(by_reach["people"]),
            # In someone else's folder: its owner manages it.
            exists(select(DashboardFolder.id).where(
                DashboardFolder.id == Artifact.folder_id, DashboardFolder.deleted_at.is_(None),
                DashboardFolder.owner_id != Artifact.owner_id).correlate(Artifact)))
        self.project = exists(select(Project.id).where(
            Project.id == Artifact.project_id, Project.deleted_at.is_(None),
            or_(Project.user_id != Artifact.owner_id, exists(select(ResourceGrant.id).where(
                ResourceGrant.organization_id == organization_id, ResourceGrant.resource_type == "project",
                ResourceGrant.resource_id == Project.id, ResourceGrant.deleted_at.is_(None)).correlate(Project))),
        ).correlate(Artifact))
        self.shared = or_(self.public, self.organization, self.people, self.folder, self.project)

    @property
    def kind(self):
        return case((self.public, "public"), (self.organization, "organization"), (self.people, "people"),
                    (self.folder, "folder"), (self.project, "project"), else_="none")


def _of_organization(organization_id: str, scope, agent_ids) -> list:
    """Every dashboard the tab counts, drafts included."""
    from app.services.dashboard_list import not_an_older_legacy_version, not_only_failed

    where = [Artifact.organization_id == organization_id, Artifact.deleted_at.is_(None),
             Artifact.owner_id.isnot(None), not_an_older_legacy_version(), not_only_failed()]
    if agent_ids:
        where.append(scope.has_agent(agent_ids))
    return where


async def listed_dashboards(db, user, organization, agent_ids: tuple[str, ...] = ()) -> list:
    """The conditions a dashboard of the list meets, before its own filters."""
    from app.services.dashboard_list import reader_scope

    scope = await reader_scope(db, user, organization)
    return [*_of_organization(str(organization.id), scope, agent_ids), scope.live]


async def dashboards_page(db, user, organization, *, start: datetime | None = None, end: datetime | None = None,
                          agent_ids: tuple[str, ...] = (), reach: str = "all", search: str | None = None,
                          sort: str = "views", limit: int | None = None, offset: int = 0,
                          source: str | None = None, with_sources: bool = False) -> dict:
    """The totals and one page of the published dashboards. The period
    (whole UTC days, both ends included) bounds the views and
    `created_in_period`; the rows are every published dashboard. `source` (a
    key of dashboard_sources) keeps the ones reading it; `with_sources` adds
    each row's agents and what it reads."""
    from app.services import dashboard_folders, dashboard_sources
    from app.services.dashboard_list import BLANKS, _like, reader_scope
    from app.services.public_sharing_policy import public_sharing_allowed

    organization_id = str(organization.id)
    scope = await reader_scope(db, user, organization)
    reaches = _Reach(organization_id, public_links=await public_sharing_allowed(db, organization_id),
                     folders=await dashboard_folders.reach_by_folder(db, organization_id))
    first, last = (value.date().isoformat() if value else None for value in (start, end))

    where = _of_organization(organization_id, scope, agent_ids)

    in_period = and_(*([ArtifactViewDay.day >= first] if first else []), *([ArtifactViewDay.day <= last] if last else []),
                     ArtifactViewDay.views > 0)
    counted = select(
        ArtifactViewDay.artifact_id.label("artifact_id"),
        func.sum(case((in_period, ArtifactViewDay.views), else_=0)).label("views"),
        func.max(ArtifactViewDay.updated_at).label("last_viewed_at"),
    ).join(Artifact, Artifact.id == ArtifactViewDay.artifact_id).where(
        Artifact.organization_id == organization_id).group_by(ArtifactViewDay.artifact_id).subquery()
    views = func.coalesce(counted.c.views, 0)

    created_in_period = and_(
        Artifact.created_at.isnot(None),
        *([Artifact.created_at >= datetime.combine(start.date(), time.min)] if start else []),
        *([Artifact.created_at < datetime.combine(end.date(), time.min) + timedelta(days=1)] if end else []))

    def count(condition):
        return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)

    totals = (await db.execute(select(
        func.count(Artifact.id).label("created"),
        count(created_in_period).label("created_in_period"),
        count(scope.live).label("published"),
        count(and_(scope.live, reaches.shared)).label("shared"),
        count(and_(scope.live, reaches.public)).label("public"),
        func.coalesce(func.sum(case((scope.live, views), else_=0)), 0).label("views"),
    ).select_from(Artifact).outerjoin(counted, counted.c.artifact_id == Artifact.id).where(*where))).one()

    where.append(scope.live)
    if source:
        where.append(Artifact.published_release_id.in_(await dashboard_sources.releases_reading(db, where, source)))
    if reach == "shared":
        where.append(reaches.shared)
    elif reach == "public":
        where.append(reaches.public)
    if search and search.strip():
        like = _like(search.strip())
        where.append(or_(scope.title.ilike(like, escape="\\"), User.name.ilike(like, escape="\\"),
                         User.email.ilike(_like(search.strip(), prefix=True), escape="\\")))
    order = {"views": [views.desc()],
             "last_viewed": [counted.c.last_viewed_at.is_(None), counted.c.last_viewed_at.desc()],
             "created": [Artifact.created_at.desc()],
             "title": [scope.title.is_(None), scope.title]}[sort]

    listed = select(
        Artifact.id, Artifact.title, Artifact.legacy_report_id, Artifact.mode, Artifact.created_at,
        Artifact.folder_id, Artifact.project_id, Artifact.published_release_id, User.name.label("owner_name"), User.email.label("owner_email"),
        reaches.kind.label("reach"), views.label("views"), counted.c.last_viewed_at,
    ).select_from(Artifact).outerjoin(counted, counted.c.artifact_id == Artifact.id).outerjoin(
        User, User.id == Artifact.owner_id).where(*where)
    total_items = await db.scalar(
        select(func.count(Artifact.id)).select_from(Artifact).outerjoin(User, User.id == Artifact.owner_id).where(*where))
    rows = (await db.execute(listed.order_by(*order, Artifact.id).limit(limit).offset(offset))).all()

    audiences = await _audiences(db, organization_id, rows, reaches)
    legacy = await _names(db, "report", [r.legacy_report_id for r in rows if not (r.title or "").strip(BLANKS)])
    agents, sources = {}, {}
    if with_sources:
        releases = [str(r.published_release_id) for r in rows]
        agents = await dashboard_sources.agents(db, releases)
        sources = await dashboard_sources.summaries(db, releases)
    return {
        "totals": {**totals._mapping, "drafts": totals.created - totals.published},
        "items": [{
            "id": str(r.id), "title": (r.title or "").strip(BLANKS) or legacy.get(str(r.legacy_report_id)),
            "mode": r.mode, "owner_name": r.owner_name, "owner_email": r.owner_email, "created_at": r.created_at,
            "shared_with": {"kind": r.reach, **audiences.get(str(r.id), {})},
            "views": r.views, "last_viewed_at": r.last_viewed_at,
            **({"agents": agents[str(r.published_release_id)], "sources": sources[str(r.published_release_id)]}
               if with_sources else {}),
        } for r in rows],
        "total_items": total_items or 0,
    }


async def _names(db, kind: str, ids) -> dict[str, str]:
    from app.models.group import Group
    from app.models.report import Report

    model, column = {"report": (Report, Report.title), "group": (Group, Group.name),
                     "folder": (DashboardFolder, DashboardFolder.name), "project": (Project, Project.name)}[kind]
    ids = {str(i) for i in ids if i}
    if not ids:
        return {}
    return {str(i): name for i, name in (await db.execute(select(model.id, column).where(model.id.in_(ids)))).all()}


async def _audiences(db, organization_id: str, rows, reaches: _Reach) -> dict[str, dict]:
    """What the page's "Shared with" names: how many people and groups (the
    group's name when it is the only one), the folder or the project."""
    out: dict[str, dict] = {}
    by_name = [str(r.id) for r in rows if r.reach == "people"]
    if by_name:
        grants: dict[str, dict[str, list[str]]] = {i: {"users": [], "groups": []} for i in by_name}
        for artifact_id, user_id, group_id in (await db.execute(
                select(ArtifactShare.artifact_id, ArtifactShare.user_id, ArtifactShare.group_id)
                .join(Artifact, reaches.grant).where(Artifact.id.in_(by_name)))).all():
            grants[str(artifact_id)]["groups" if group_id else "users"].append(str(group_id or user_id))
        group_names = await _names(db, "group", [g for entry in grants.values() for g in entry["groups"]])
        for artifact_id, entry in grants.items():
            only = entry["groups"][0] if len(entry["groups"]) == 1 and not entry["users"] else None
            out[artifact_id] = {"users": len(entry["users"]), "groups": len(entry["groups"]),
                                "name": group_names.get(only) if only else None}
    folders = await _names(db, "folder", [r.folder_id for r in rows if r.reach == "folder"])
    projects = await _names(db, "project", [r.project_id for r in rows if r.reach == "project"])
    for r in rows:
        if r.reach == "folder":
            out[str(r.id)] = {"name": folders.get(str(r.folder_id))}
        elif r.reach == "project":
            out[str(r.id)] = {"name": projects.get(str(r.project_id))}
    return out


async def dashboard_viewers(db, artifact_id: str, *, limit: int, offset: int) -> dict:
    """The signed-in people who opened a published dashboard, most visits
    first (`dashboard_visits`: a running total, one visit per ten minutes,
    forgotten after 90 days without one). Not the daily counters, which hold
    no names on purpose."""
    from app.models.dashboard_visit import DashboardVisit

    where = (DashboardVisit.artifact_id == str(artifact_id), DashboardVisit.deleted_at.is_(None))
    total = await db.scalar(select(func.count(DashboardVisit.id)).where(*where))
    rows = (await db.execute(
        select(User.id, User.name, User.email, DashboardVisit.visits, DashboardVisit.last_visited_at)
        .join(User, User.id == DashboardVisit.user_id).where(*where)
        .order_by(DashboardVisit.visits.desc(), DashboardVisit.last_visited_at.desc(), User.id)
        .limit(limit).offset(offset))).all()
    return {"items": [{"id": str(r.id), "name": r.name, "email": r.email, "visits": r.visits,
                       "last_visited_at": r.last_visited_at} for r in rows], "total_items": total or 0}
