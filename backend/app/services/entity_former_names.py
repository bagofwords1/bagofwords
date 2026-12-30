"""Find the published saved query a `load_entity` ref names.

`load_entity("<title or slug>")` resolves a current id, slug or title first.
When none matches, a saved query that was renamed away from that name is the
one the code meant (app/models/former_names.py keeps its old titles and
slugs).

A title is not unique: two agents can each have a "Revenue". Code that runs
with agents (`agents_in_play`) reads a name only from their saved queries, or
from one on no agent. When theirs is deleted the name reads nothing: the run
fails rather than show another agent's rows. An id reads that saved query
wherever it is. Between several that fit equally the oldest wins, so a new
one never takes over a name.

Every resolver of `load_entity` refs uses this, with the same agents, so the
run and the analyses about the run (identity taint, which dashboards read a
saved query) agree on which saved query a ref names.
"""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import case, or_, select
from sqlalchemy.orm import selectinload

from app.models.entity import INCLUDE_DELETED_ENTITIES, Entity, entity_data_source_association
from app.models.former_names import entity_former_names, inherited_names


async def agents_in_play(db, *, report_id: Optional[str] = None, release_id: Optional[str] = None) -> set[str]:
    """The agents saved code runs with: its published dashboard's, else its
    conversation's. Empty when neither has any (an Auto conversation)."""
    if release_id:
        from app.services.dashboard_data import release_data_source_ids
        return set(await release_data_source_ids(db, release_id))
    if not report_id:
        return set()
    from app.models.report_data_source_association import report_data_source_association as assoc
    return {str(i) for i in (await db.execute(
        select(assoc.c.data_source_id).where(assoc.c.report_id == str(report_id))
    )).scalars().all()}


def on_agents(agent_ids: Iterable[str]):
    """SQL condition: the saved query is attached to one of these agents."""
    assoc = entity_data_source_association
    return Entity.id.in_(select(assoc.c.entity_id).where(assoc.c.data_source_id.in_(sorted(agent_ids))))


def _on_no_agent():
    assoc = entity_data_source_association
    return Entity.id.notin_(select(assoc.c.entity_id))


async def usable_by(db, organization_id: str, user_id: Optional[str], entities) -> list:
    """Those of `entities` (data_sources loaded) whose agents are all open to
    the user; all of them without one. For telling namesakes apart: one the
    user may not use is neither a choice nor something to name to them."""
    from app.core.permission_resolver import user_can_access_data_source

    if user_id is None:
        return list(entities)
    allowed: dict[str, bool] = {}
    usable = []
    for entity in entities:
        for ds in entity.data_sources or []:
            if str(ds.id) not in allowed:
                allowed[str(ds.id)] = await user_can_access_data_source(db, str(user_id), str(organization_id), ds)
        if all(allowed[str(ds.id)] for ds in entity.data_sources or []):
            usable.append(entity)
    return usable


def _is(column, name: str):
    """`column` equals `name`, ignoring case. `%` and `_` in the name are
    plain characters: `q1_sales` is not a way to spell `q1-sales`."""
    literal = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(literal, escape="\\")


def named(name: str):
    """SQL condition: the saved query's slug or title is `name`."""
    return or_(_is(Entity.slug, name), _is(Entity.title, name))


async def find_by_former_name(db, organization_id: str, ref: str, *, with_data_sources: bool = False,
                              where=()):
    """The published saved query that used to be called `ref`, the most
    recently changed one if several did; None if none did. One that itself
    had the name comes before a cloned agent's copy of it. `where`: more SQL
    conditions on it (on_agents)."""
    wanted = (ref or "").strip().lower()
    if not wanted:
        return None
    stmt = (
        select(Entity)
        .where(
            Entity.organization_id == str(organization_id),
            Entity.status == "published",
            Entity.deleted_at.is_(None),
            Entity.previous_names.isnot(None),
            *where,
        )
        .order_by(Entity.updated_at.desc())
    )
    if with_data_sources:
        stmt = stmt.options(selectinload(Entity.data_sources))
    copy = None
    for row in (await db.execute(stmt)).scalars().all():
        if wanted in {n.lower() for n in entity_former_names(row)}:
            if wanted not in {n.lower() for n in inherited_names(row)}:
                return row
            copy = copy or row
    return copy


async def resolve_entity_ref(db, organization_id: str, ref: str, *, with_data_sources: bool = False,
                             agent_ids: Iterable[str] = ()):
    """The published saved query `load_entity(ref)` reads, as the run resolves
    it: by id; else by slug or title, then by a name it used to have, then by
    a partial match on title, slug or description. With `agent_ids` (see
    agents_in_play) a name is looked up among their saved queries and those
    on no agent; without, in the whole organization. The exact name of one
    that is deleted or unpublished finds nothing by partial match. No access
    check (the run adds its own)."""
    key = str(ref or "")
    if not key:
        return None
    agents = {str(i) for i in agent_ids or ()}

    async def first(*where, prefer=()):
        stmt = (
            select(Entity)
            .where(
                Entity.organization_id == str(organization_id),
                Entity.status == "published",
                Entity.deleted_at.is_(None),
                *where,
            )
            .order_by(*prefer, Entity.created_at.asc(), Entity.id)
            .limit(1)
        )
        if with_data_sources:
            stmt = stmt.options(selectinload(Entity.data_sources))
        return (await db.execute(stmt)).scalar_one_or_none()

    slug_first = (case((_is(Entity.slug, key), 0), else_=1),)

    found = await first(Entity.id == key)
    if found is not None:
        return found
    scopes = [()]
    if agents:
        scopes = [(on_agents(agents),), (or_(on_agents(agents), _on_no_agent()),)]
    for scope in scopes:
        # A name it used to have, before any other scope or a partial match: a
        # rename does not strand code, nor hand it a query that merely
        # contains the old name.
        found = (
            await first(named(key), *scope, prefer=slug_first)
            or await find_by_former_name(db, organization_id, key, with_data_sources=with_data_sources, where=scope)
        )
        if found is not None:
            return found
    # The name of one that was deleted or unpublished: the code meant that one,
    # not a "Revenue by region" that merely contains its name.
    gone = (await db.execute(
        select(Entity.id).where(
            Entity.organization_id == str(organization_id), named(key), *scopes[-1],
            or_(Entity.deleted_at.isnot(None), Entity.published_at.isnot(None)),
        ).limit(1).execution_options(**{INCLUDE_DELETED_ENTITIES: True})
    )).first()
    if gone is not None:
        return None
    return await first(or_(
        Entity.title.ilike(f"%{key}%"),
        Entity.slug.ilike(f"%{key}%"),
        Entity.description.ilike(f"%{key}%"),
    ), *scopes[-1])
