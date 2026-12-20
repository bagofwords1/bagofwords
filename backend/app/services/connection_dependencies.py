"""Which published dashboards use an agent's connection.

A dashboard's live release holds its own copies of steps; their code reaches
a connection through its client key, ``ds_clients["<agent>:<connection>"]``
(``…::fast`` for the accelerated copy), or the bare ``ds_clients["<agent>"]``
while the agent has that one connection only
(DataSourceService.construct_clients). When a connection is about to be
removed from an agent, or deleted with every agent it is linked to, this
finds the dashboards whose live release uses it, so the person removing it is
warned and the dashboards' owners told.

Found at change time from the code itself, nothing recorded in advance, as
for saved queries (entity_dependencies). Keys are read with
client_keys.client_reach; a key spelled with a former name of the agent or
of the connection counts, as the run still answers to it.

Code that reaches ds_clients in a way no literal key describes (a key built
in a loop, the dict passed on) cannot say which connection it uses. Such a
dashboard, when its release runs with this agent, is only "maybe" affected:
counted in the warning, never told.
"""
from __future__ import annotations

import logging

from sqlalchemy import and_, select

from app.models.artifact import Artifact
from app.models.artifact_release import ArtifactRelease
from app.models.query import Query
from app.models.step import Step

logger = logging.getLogger(__name__)

# What happened to the connection, as the notification and the Fix request say.
UNLINKED = "connection_unlinked"  # removed from the agent; the connection stays
DELETED = "connection_deleted"    # deleted, and so removed from every agent

NOTIFICATION_TYPE = "dashboard_connection_removed"


def _keys_for(agent_names: list[str], connection_names: list[str], bare: bool) -> set[str]:
    """Every client key that reaches this connection of this agent."""
    from app.services.client_keys import FAST_SUFFIX

    keys: set[str] = set()
    for a in agent_names:
        if not a:
            continue
        for c in connection_names:
            if c:
                keys.add(f"{a}:{c}")
                keys.add(f"{a}:{c}{FAST_SUFFIX}")
        if bare:
            keys.add(a)
    return keys


async def _agent_and_connection(db, organization_id: str, data_source_id: str, connection_id: str):
    from sqlalchemy.orm import selectinload

    from app.models.connection import Connection
    from app.models.data_source import DataSource

    agent = (await db.execute(
        select(DataSource).options(selectinload(DataSource.connections)).where(
            DataSource.id == str(data_source_id), DataSource.organization_id == str(organization_id))
    )).scalar_one_or_none()
    connection = (await db.execute(
        select(Connection).where(Connection.id == str(connection_id),
                                 Connection.organization_id == str(organization_id))
    )).scalar_one_or_none()
    return agent, connection


async def dashboards_using_connection(db, organization_id: str, data_source_id: str,
                                      connection_id: str) -> dict:
    """The live published dashboards that use ``connection_id`` through the
    agent ``data_source_id``::

        {"sure":  [{"id", "title", "owner_id", "published_by", "link",
                    "queries": [{"step_id", "query", "ref"}]}],
         "maybe": [<same, "queries" those whose code cannot be read>]}

    ``ref`` is the client key the code spells. Sorted by title. Best-effort:
    an error is logged and reads as no dashboards (a warning must never block
    the change)."""
    try:
        return await _dashboards_using_connection(db, str(organization_id), str(data_source_id),
                                                  str(connection_id))
    except Exception:
        logger.warning("connection dependencies: dashboards using %s through %s not found",
                       connection_id, data_source_id, exc_info=True)
        return {"sure": [], "maybe": []}


async def _dashboards_using_connection(db, organization_id: str, data_source_id: str,
                                       connection_id: str) -> dict:
    from app.models.former_names import former_names
    from app.services.client_keys import client_reach
    from app.services.dashboard_data import release_run_data_source_ids

    agent, connection = await _agent_and_connection(db, organization_id, data_source_id, connection_id)
    if agent is None or connection is None:
        return {"sure": [], "maybe": []}
    agent_names = [agent.name, *former_names(agent)]
    connection_names = [connection.name, *former_names(connection)]
    # The bare key reaches the agent's only connection.
    bare = [str(c.id) for c in agent.connections or []] == [str(connection.id)]
    keys = _keys_for(agent_names, connection_names, bare)

    rows = (await db.execute(
        select(Artifact.id, Artifact.title, Artifact.owner_id, ArtifactRelease.published_by,
               ArtifactRelease.id, Step.id, Query.title, Step.code)
        .select_from(Step)
        .join(Query, and_(Query.default_step_id == Step.id))
        .join(ArtifactRelease, ArtifactRelease.id == Query.artifact_release_id)
        .join(Artifact, and_(Artifact.published_release_id == ArtifactRelease.id,
                             Artifact.id == ArtifactRelease.artifact_id))
        .where(
            Artifact.organization_id == organization_id,
            Artifact.deleted_at.is_(None),
            ArtifactRelease.status == "ready",
            ArtifactRelease.deleted_at.is_(None),
            Query.deleted_at.is_(None),
        )
    )).all()

    sure: dict[str, dict] = {}
    unreadable: dict[str, dict] = {}
    releases: dict[str, str] = {}
    for aid, title, owner_id, published_by, release_id, step_id, query_title, code in rows:
        reach = client_reach(code)
        if not reach.mentioned:
            continue
        hits = [k for k in dict.fromkeys(reach.keys) if k in keys]
        target = sure if hits else unreadable if reach.other else None
        if target is None:
            continue
        dash = target.setdefault(str(aid), {
            "id": str(aid), "title": title, "link": f"/d/{aid}",
            "owner_id": str(owner_id) if owner_id else None,
            "published_by": str(published_by) if published_by else None,
            "queries": [],
        })
        releases[str(aid)] = str(release_id)
        for ref in hits or [None]:
            entry = {"step_id": str(step_id), "query": query_title, "ref": ref}
            if entry not in dash["queries"]:
                dash["queries"].append(entry)

    # Unreadable code is "maybe" only on a dashboard that runs with this
    # agent, and never one that surely uses the connection anyway.
    maybe: dict[str, dict] = {}
    for aid, dash in unreadable.items():
        if aid in sure:
            continue
        release = await db.get(ArtifactRelease, releases[aid])
        if release is not None and data_source_id in set(await release_run_data_source_ids(db, release)):
            maybe[aid] = dash

    def _sorted(d: dict) -> list[dict]:
        return sorted(d.values(), key=lambda x: (x["title"] or "").lower())

    return {"sure": _sorted(sure), "maybe": _sorted(maybe)}


async def dashboards_using_connection_anywhere(db, organization_id: str, connection_id: str) -> dict:
    """``dashboards_using_connection`` through every agent the connection is
    linked to (deleting it removes it from all of them), merged per
    dashboard. Each dashboard entry also carries ``agent_id`` and ``agent``
    (the agent of its first use); a dashboard sure through one agent is not
    "maybe" through another."""
    from app.models.connection import Connection
    from app.models.domain_connection import domain_connection

    try:
        agent_ids = [str(r[0]) for r in (await db.execute(
            select(domain_connection.c.data_source_id).where(
                domain_connection.c.connection_id == str(connection_id))
        )).all()]
        sure: dict[str, dict] = {}
        maybe: dict[str, dict] = {}
        for ds_id in agent_ids:
            found = await dashboards_using_connection(db, organization_id, ds_id, connection_id)
            for bucket, into in (("sure", sure), ("maybe", maybe)):
                for dash in found[bucket]:
                    cur = into.setdefault(dash["id"], {**dash, "queries": [], "agent_id": ds_id})
                    for q in dash["queries"]:
                        if q not in cur["queries"]:
                            cur["queries"].append(q)
        for aid in list(maybe):
            if aid in sure:
                maybe.pop(aid)
        key = lambda x: (x["title"] or "").lower()  # noqa: E731
        return {"sure": sorted(sure.values(), key=key), "maybe": sorted(maybe.values(), key=key)}
    except Exception:
        logger.warning("connection dependencies: dashboards using %s not found", connection_id, exc_info=True)
        return {"sure": [], "maybe": []}


async def visible_to(db, found: dict, user) -> dict:
    """For the warning: the sure dashboards ``user`` may open (names), how
    many others, and how many more may be affected (a count only).
    ``{"dashboards": [...], "hidden": int, "total": int, "maybe": int}``."""
    from app.services.entity_dependencies import visible_to as _visible

    shown = await _visible(db, found.get("sure") or [], user)
    return {**shown, "maybe": len(found.get("maybe") or [])}


async def tell_owners(db, organization_id: str, dashboards: list[dict], *, kind: str, agent_name: str,
                      connection_name: str, remaining: list[str], actor_id: str | None = None) -> int:
    """Notify each surely affected dashboard's owner and last publisher (who
    may open it) that a connection it uses was removed from its agent, or
    deleted: in-app only, with the Fix button. One notice per person per
    dashboard; a later removal adds to an unread one. Returns how many people
    were told. Best-effort: never raises."""
    try:
        return await _tell_owners(db, str(organization_id), dashboards, kind=kind, agent_name=agent_name,
                                  connection_name=connection_name, remaining=remaining, actor_id=actor_id)
    except Exception:
        logger.warning("connection dependencies: owners of dashboards using %s not told",
                       connection_name, exc_info=True)
        return 0


def _problem_key(p: dict) -> tuple:
    return (p.get("agent"), p.get("connection"))


async def _tell_owners(db, organization_id, dashboards, *, kind, agent_name, connection_name, remaining,
                       actor_id) -> int:
    import uuid
    from datetime import datetime, timezone

    from app.models.notification import SOURCE_DASHBOARD, Notification
    from app.models.user import User
    from app.services.dashboard_dependencies import ACCESS_EDIT, _merge, access_level
    from app.services.inbox_service import inbox_service

    if not dashboards:
        return 0
    change = {"change_id": uuid.uuid4().hex, "detected_at": datetime.now(timezone.utc).isoformat()}
    artifacts = {str(a.id): a for a in (await db.execute(
        select(Artifact).where(Artifact.id.in_([d["id"] for d in dashboards])))).scalars().all()}
    told = 0
    for dash in dashboards:
        artifact = artifacts.get(dash["id"])
        if artifact is None:
            continue
        problems = []
        for q in dash["queries"]:
            problem = {"kind": kind, "agent": agent_name, "connection": connection_name,
                       "query": q.get("query"), "ref": q.get("ref"), "remaining": list(remaining)}
            if problem not in problems:
                problems.append(problem)
        for uid in dict.fromkeys([dash.get("owner_id"), dash.get("published_by")]):
            if not uid or uid == actor_id:
                continue
            person = await db.get(User, uid)
            level = await access_level(db, artifact, person) if person is not None else None
            if level is None:
                continue
            group_key = f"dashboard_connection:{dash['id']}"
            latest = (await db.execute(select(Notification.dismissed_at, Notification.subject_json).where(
                Notification.organization_id == organization_id, Notification.user_id == uid,
                Notification.group_key == group_key, Notification.deleted_at.is_(None),
            ).order_by(Notification.created_at.desc()).limit(1))).first()
            previous = {}
            dedup = True
            if latest is not None:
                if latest.dismissed_at is not None:
                    dedup = False  # a later removal is a new notice
                else:
                    previous = latest.subject_json or {}
            # One notice per dashboard: what an unread one said about other
            # connections stays; this connection's problems replace its own.
            mine = {_problem_key(p) for p in problems}
            old = next((d for d in previous.get("dashboards") or []
                        if isinstance(d, dict) and d.get("id") == dash["id"]), None)
            kept = [p for p in (old or {}).get("problems") or []
                    if isinstance(p, dict) and _problem_key(p) not in mine]
            all_problems = kept + problems
            connections = list(dict.fromkeys(f'{p.get("agent")}:{p.get("connection")}' for p in all_problems))
            entry = {"id": dash["id"], "title": dash["title"], "link": dash["link"],
                     "can_fix": level == ACCESS_EDIT, "status": "will_fail", "problems": all_problems,
                     "added": {}, "added_tables": [], "agent": agent_name, **change}
            entries = _merge(previous.get("dashboards"), [entry])
            name = dash["title"] or "Dashboard"
            if len(connections) > 1:
                variant = "several"
            else:
                variant = "deleted" if kind == DELETED else "unlinked"
            await inbox_service.notify_users(
                db, organization_id=organization_id, user_ids=[uid], source=SOURCE_DASHBOARD,
                type=NOTIFICATION_TYPE,
                title=f'"{name}" uses a connection that was removed',
                body=(f'The connection "{connection_name}" was deleted.' if kind == DELETED else
                      f'The connection "{connection_name}" was removed from the agent "{agent_name}".')
                + " The dashboard's next refresh will fail.",
                severity="warning", link=dash["link"], actor_user_id=actor_id,
                subject={"kind": "dashboard_connection", "dashboards": entries, "dashboards_hidden": 0,
                         "i18n": {"dashboard": name, "connection": connection_name, "agent": agent_name,
                                  "connections": ", ".join(c.split(":", 1)[-1] for c in connections),
                                  "title_variant": variant, "variant": variant}},
                group_key=group_key, dedup=dedup,
            )
            told += 1
    return told
