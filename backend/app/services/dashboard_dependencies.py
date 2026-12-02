"""Which published dashboards a schema change breaks, and who hears about it.

A Publish records the tables and columns each of a dashboard's steps read
(``dashboard_usage``: ``table_usage_events`` rows on the release's own steps,
``report_id`` NULL). When an agent's catalog changes (``notify_schema_change``
after a connection's schema refresh, scheduled or by hand), the tables and
columns the diff removed are matched against the rows of the live releases.

* Agent managers already get the ``schema_changed`` notification. Each one's
  row gets the affected dashboards *they* may see: name, what broke and a Fix
  button for those they may edit, a count for the rest (a dashboard's name can
  itself be confidential). The shared ``ReviewItem`` never carries names.
* Each dashboard's owner and last publisher who is not already such a manager
  gets ``dashboard_schema_broken`` about that dashboard alone.

A table the diff lists as removed may also have been turned off for the agent:
queries on it are refused all the same ("not enabled for this agent"), so it
breaks the dashboard and counts. Best-effort: nothing here can fail a sync.
"""
from __future__ import annotations

import logging
from collections import defaultdict

from sqlalchemy import and_, func, select

from app.models.artifact import Artifact
from app.models.artifact_release import ArtifactRelease
from app.models.notification import SOURCE_DASHBOARD, SOURCE_REVIEW, Notification
from app.models.query import Query
from app.models.step import Step
from app.models.table_usage_event import TableUsageEvent
from app.models.user import User

logger = logging.getLogger(__name__)

TABLE_REMOVED = "table_removed"
COLUMN_REMOVED = "column_removed"

ACCESS_EDIT = "edit"
ACCESS_VIEW = "view"


def removals(diff: dict | None) -> tuple[set[str], dict[str, set[str]], dict[str, list[str]]]:
    """(removed tables, {table: removed columns}, {table: added columns}) of a
    schema diff, table names lower-cased (usage rows store them so)."""
    diff = diff or {}
    tables = {str(t).lower() for t in diff.get("removed_tables") or [] if t}
    columns: dict[str, set[str]] = {}
    added: dict[str, list[str]] = {}
    for change in diff.get("changed") or []:
        name = str(change.get("table") or "").lower()
        if not name:
            continue
        gone = {str(c).lower() for c in change.get("removed_cols") or [] if c}
        if gone:
            columns[name] = gone
        new = [str(c.get("name")) for c in change.get("added_cols") or [] if isinstance(c, dict) and c.get("name")]
        if new:
            added[name] = new
    return tables, columns, added


async def affected_dashboards(db, organization_id: str, data_source_id: str, diff: dict | None) -> list[dict]:
    """The live published dashboards whose recorded dependencies the diff
    removed, each with what broke in which query:

    ``{"id", "title", "owner_id", "published_by", "link",
       "problems": [{"query", "table", "column", "kind"}], "added": {table: [col]}}``
    """
    tables, columns, added = removals(diff)
    names = tables | set(columns)
    if not names:
        return []
    rows = (await db.execute(
        select(Artifact.id, Artifact.title, Artifact.owner_id, ArtifactRelease.published_by,
               Query.title, TableUsageEvent.table_fqn, TableUsageEvent.columns)
        .select_from(TableUsageEvent)
        .join(Step, Step.id == TableUsageEvent.step_id)
        .join(Query, Query.id == Step.query_id)
        .join(ArtifactRelease, ArtifactRelease.id == Query.artifact_release_id)
        .join(Artifact, and_(Artifact.published_release_id == ArtifactRelease.id,
                             Artifact.id == ArtifactRelease.artifact_id))
        .where(
            TableUsageEvent.org_id == str(organization_id),
            TableUsageEvent.data_source_id == str(data_source_id),
            TableUsageEvent.report_id.is_(None),
            func.lower(TableUsageEvent.table_fqn).in_(sorted(names)),
            ArtifactRelease.status == "ready",
            ArtifactRelease.deleted_at.is_(None),
            Artifact.deleted_at.is_(None),
        )
    )).all()

    found: dict[str, dict] = {}
    for aid, title, owner_id, published_by, query_title, table_fqn, used in rows:
        table = (table_fqn or "").lower()
        problems = []
        if table in tables:
            problems.append({"query": query_title, "table": table_fqn, "column": None, "kind": TABLE_REMOVED})
        else:
            used_cols = {str(c) for c in (used or [])}
            for col in sorted(c for c in used_cols if c.lower() in columns.get(table, set())):
                problems.append({"query": query_title, "table": table_fqn, "column": col, "kind": COLUMN_REMOVED})
        if not problems:
            continue
        dash = found.setdefault(str(aid), {
            "id": str(aid), "title": title, "owner_id": str(owner_id) if owner_id else None,
            "published_by": str(published_by) if published_by else None, "link": f"/d/{aid}",
            "problems": [], "added": {},
        })
        for p in problems:
            if p not in dash["problems"]:
                dash["problems"].append(p)
            if added.get(table):
                dash["added"][table_fqn] = added[table]
    return sorted(found.values(), key=lambda d: (d["title"] or "").lower())


async def access_level(db, artifact: Artifact, user: User) -> str | None:
    """``edit`` when the user may open the dashboard's edit conversation (the
    Fix button: the edit route needs ``publish_reports`` too), ``view`` when
    they may only read it, else None."""
    from app.core.permission_resolver import resolve_permissions
    from app.services import dashboard_access

    if await dashboard_access.can_edit(db, artifact, user):
        resolved = await resolve_permissions(db, str(user.id), str(artifact.organization_id))
        if resolved.has_org_permission("publish_reports"):
            return ACCESS_EDIT
    try:
        caps = await dashboard_access.capabilities(db, artifact, user)
    except Exception:
        caps = set()
    return ACCESS_VIEW if dashboard_access.CAP_VIEW in caps else None


def _entry(dash: dict, level: str) -> dict:
    """What one reader's notification carries about a dashboard."""
    return {"id": dash["id"], "title": dash["title"], "link": dash["link"], "can_fix": level == ACCESS_EDIT,
            "problems": dash["problems"], "added": dash["added"]}


async def visible_to(db, dashboards: list[dict], artifacts: dict, user: User) -> tuple[list[dict], int]:
    """The dashboards ``user`` may see (with ``can_fix``), and how many others."""
    shown, hidden = [], 0
    for dash in dashboards:
        level = await access_level(db, artifacts[dash["id"]], user)
        if level is None:
            hidden += 1
        else:
            shown.append(_entry(dash, level))
    return shown, hidden


async def notify_affected_dashboards(db, organization_id: str, data_source_id: str, diff: dict | None, *,
                                     agent_name: str | None = None, connection_name: str | None = None,
                                     connection_id: str | None = None) -> list[dict]:
    """Tell the agent's managers and the dashboards' owners which published
    dashboards the diff breaks. Runs after ``emit_schema_changed`` (whose rows
    it completes). Returns the affected dashboards."""
    dashboards = await affected_dashboards(db, organization_id, data_source_id, diff)
    if not dashboards:
        return []
    artifacts = {str(a.id): a for a in (await db.execute(
        select(Artifact).where(Artifact.id.in_([d["id"] for d in dashboards]))
    )).scalars().all()}
    users: dict[str, User | None] = {}

    async def user(uid: str) -> User | None:
        if uid not in users:
            users[uid] = await db.get(User, uid)
        return users[uid]

    # 1. The managers' schema_changed rows, just written or refreshed.
    manager_rows = (await db.execute(
        select(Notification).where(
            Notification.organization_id == str(organization_id),
            Notification.source == SOURCE_REVIEW,
            Notification.type == "schema_changed",
            Notification.group_key == f"schema_changed:{data_source_id}",
            Notification.deleted_at.is_(None),
            Notification.dismissed_at.is_(None),
        )
    )).scalars().all()
    managers: set[str] = set()
    for row in manager_rows:
        person = await user(str(row.user_id))
        managers.add(str(row.user_id))
        if person is None:
            continue
        shown, hidden = await visible_to(db, dashboards, artifacts, person)
        row.subject_json = {**(row.subject_json or {}), "dashboards": shown, "dashboards_hidden": hidden}
    await db.commit()

    # 2. Each dashboard's owner and last publisher, about that dashboard.
    from app.services.inbox_service import inbox_service

    for dash in dashboards:
        recipients = [uid for uid in dict.fromkeys([dash["owner_id"], dash["published_by"]])
                      if uid and uid not in managers]
        for uid in recipients:
            person = await user(uid)
            if person is None:
                continue
            level = await access_level(db, artifacts[dash["id"]], person)
            if level is None:
                continue
            title = dash["title"] or "Dashboard"
            await inbox_service.notify_users(
                db, organization_id=str(organization_id), user_ids=[uid], source=SOURCE_DASHBOARD,
                type="dashboard_schema_broken",
                title=f'"{title}" uses something that was removed',
                body=(f"A schema change in {agent_name or 'its agent'} removed a table or column this "
                      "dashboard reads. Its next refresh will fail."),
                severity="warning", link=dash["link"],
                subject={
                    "kind": "dashboard_schema", "data_source_id": str(data_source_id),
                    "agent_name": agent_name, "connection": {"id": connection_id, "name": connection_name},
                    "dashboards": [_entry(dash, level)], "dashboards_hidden": 0,
                    "i18n": {"dashboard": title, "agent": agent_name or ""},
                },
                group_key=f"dashboard_schema:{dash['id']}",
            )
    return dashboards
