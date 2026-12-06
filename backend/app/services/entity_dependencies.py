"""Which published dashboards read a saved query.

A dashboard's live release holds its own copies of steps; their code reaches a
saved query with `load_entity("<id, slug or title>")`. When a saved query is
about to change (edited, unpublished, sent for approval, rejected or deleted),
this finds the dashboards whose live release reads it, so the people who
change it are warned and the dashboards' owners told.

Found at change time from the code itself, nothing recorded in advance: every
`load_entity` ref of the live releases' steps is resolved exactly as a run
resolves it (entity_former_names.resolve_entity_ref: id, slug, title, a former
name, then a partial match), so a ref by an old name or a partial one counts
when the run would read this saved query through it.

A saved query whose code loads another one reads it too: a change to the inner
one reaches every dashboard that reads the outer one (followed a few levels).
"""
from __future__ import annotations

import logging

from sqlalchemy import and_, select

from app.models.artifact import Artifact
from app.models.artifact_release import ArtifactRelease
from app.models.entity import Entity
from app.models.query import Query
from app.models.step import Step

logger = logging.getLogger(__name__)

# A saved query that loads one that loads this one... is followed this deep.
MAX_DEPTH = 4


async def _readers(db, organization_id: str, target_ids: set[str]) -> set[str]:
    """The published saved queries whose code loads one of ``target_ids``,
    followed transitively (up to MAX_DEPTH): every saved query a change to
    the targets reaches. The targets themselves included."""
    from app.ai.code_execution.loadables import extract_loadable_refs
    from app.services.entity_former_names import resolve_entity_ref

    reached = set(target_ids)
    rows = (await db.execute(
        select(Entity.id, Entity.code).where(
            Entity.organization_id == str(organization_id),
            Entity.status == "published",
            Entity.deleted_at.is_(None),
        )
    )).all()
    loaders = []
    for eid, code in rows:
        if code and "load_entity" in code:
            loaders.append((str(eid), extract_loadable_refs(code)[1]))
    resolved: dict[str, str | None] = {}
    for _ in range(MAX_DEPTH):
        grown = False
        for eid, refs in loaders:
            if eid in reached:
                continue
            for ref in refs:
                if ref not in resolved:
                    hit = await resolve_entity_ref(db, organization_id, ref)
                    resolved[ref] = str(hit.id) if hit is not None else None
                if resolved[ref] in reached:
                    reached.add(eid)
                    grown = True
                    break
        if not grown:
            break
    return reached


async def dashboards_reading(db, organization_id: str, entity_id: str) -> list[dict]:
    """The live published dashboards that read saved query ``entity_id``
    (directly, or through a saved query that loads it), each with the queries
    whose code does::

        {"id", "title", "owner_id", "published_by", "link",
         "queries": [{"step_id", "query", "ref", "via"}]}

    ``ref`` is the name the code spells; ``via`` is the saved query it reads
    when that is not ``entity_id`` itself. Sorted by title. Best-effort: an
    error is logged and reads as no dashboards (a warning must never block
    the change)."""
    try:
        return await _dashboards_reading(db, str(organization_id), str(entity_id))
    except Exception:
        logger.warning("entity dependencies: dashboards reading %s not found", entity_id, exc_info=True)
        return []


async def _dashboards_reading(db, organization_id: str, entity_id: str) -> list[dict]:
    from app.ai.code_execution.loadables import extract_loadable_refs
    from app.services.entity_former_names import resolve_entity_ref

    reached = await _readers(db, organization_id, {entity_id})
    rows = (await db.execute(
        select(Artifact.id, Artifact.title, Artifact.owner_id, ArtifactRelease.published_by,
               Step.id, Query.title, Step.code)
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
            Step.code.ilike("%load_entity%"),
        )
    )).all()

    resolved: dict[str, str | None] = {}
    found: dict[str, dict] = {}
    for aid, title, owner_id, published_by, step_id, query_title, code in rows:
        for ref in extract_loadable_refs(code or "")[1]:
            if ref not in resolved:
                hit = await resolve_entity_ref(db, organization_id, ref)
                resolved[ref] = str(hit.id) if hit is not None else None
            target = resolved[ref]
            if target not in reached:
                continue
            dash = found.setdefault(str(aid), {
                "id": str(aid), "title": title, "link": f"/d/{aid}",
                "owner_id": str(owner_id) if owner_id else None,
                "published_by": str(published_by) if published_by else None,
                "queries": [],
            })
            entry = {"step_id": str(step_id), "query": query_title, "ref": ref,
                     "via": target if target != entity_id else None}
            if entry not in dash["queries"]:
                dash["queries"].append(entry)
    return sorted(found.values(), key=lambda d: (d["title"] or "").lower())


async def visible_to(db, dashboards: list[dict], user) -> dict:
    """The dashboards ``user`` may open (names, with whether they may edit
    it), and how many others: a dashboard's name can itself be confidential.
    ``{"dashboards": [{"id", "title", "link", "can_edit", "queries"}],
    "hidden": int, "total": int}``."""
    from app.services.dashboard_dependencies import ACCESS_EDIT, access_level

    if not dashboards:
        return {"dashboards": [], "hidden": 0, "total": 0}
    artifacts = {str(a.id): a for a in (await db.execute(
        select(Artifact).where(Artifact.id.in_([d["id"] for d in dashboards]))
    )).scalars().all()}
    shown, hidden = [], 0
    for dash in dashboards:
        artifact = artifacts.get(dash["id"])
        level = await access_level(db, artifact, user) if artifact is not None else None
        if level is None:
            hidden += 1
            continue
        shown.append({"id": dash["id"], "title": dash["title"], "link": dash["link"],
                      "can_edit": level == ACCESS_EDIT,
                      "queries": [q["query"] for q in dash["queries"] if q.get("query")]})
    return {"dashboards": shown, "hidden": hidden, "total": len(dashboards)}


async def agent_scoped_entity_ids(db, organization_id: str, data_source_id: str) -> list[str]:
    """The saved queries attached to this agent and to no other: deleting the
    agent deletes them (DataSourceService._delete_agent_scoped_entities)."""
    from app.models.entity import entity_data_source_association as assoc

    attached_elsewhere = select(assoc.c.entity_id).where(assoc.c.data_source_id != str(data_source_id))
    rows = (await db.execute(
        select(Entity.id)
        .join(assoc, assoc.c.entity_id == Entity.id)
        .where(
            assoc.c.data_source_id == str(data_source_id),
            Entity.organization_id == str(organization_id),
            Entity.deleted_at.is_(None),
            ~Entity.id.in_(attached_elsewhere),
        )
    )).all()
    return [str(r[0]) for r in rows]


async def dashboards_reading_any(db, organization_id: str, entity_ids: list[str]) -> list[dict]:
    """``dashboards_reading`` for several saved queries at once, one entry per
    dashboard (its queries merged)."""
    merged: dict[str, dict] = {}
    for eid in entity_ids:
        for dash in await dashboards_reading(db, organization_id, eid):
            cur = merged.setdefault(dash["id"], {**dash, "queries": []})
            for q in dash["queries"]:
                if q not in cur["queries"]:
                    cur["queries"].append(q)
    return sorted(merged.values(), key=lambda d: (d["title"] or "").lower())
