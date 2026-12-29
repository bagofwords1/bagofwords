"""Find the published saved query a `load_entity` ref names.

`load_entity("<title or slug>")` resolves a current id, slug or title first.
When none matches, a saved query that was renamed away from that name is the
one the code meant (app/models/former_names.py keeps its old titles and
slugs).

A title is not unique: two agents can each have a "Revenue". The saved
queries of the agents the code runs with (`agents_in_play`) are looked at
first, so a namesake on another agent never takes over a name; between
several that fit equally the oldest wins, so a new one never does either.

Every resolver of `load_entity` refs uses this, with the same agents, so the
run and the analyses about the run (identity taint, which dashboards read a
saved query) agree on which saved query a ref names.
"""
from __future__ import annotations

from typing import Iterable, Optional

from sqlalchemy import case, or_, select
from sqlalchemy.orm import selectinload

from app.models.entity import Entity, entity_data_source_association
from app.models.former_names import entity_former_names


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


def _is(column, name: str):
    """`column` equals `name`, ignoring case. `%` and `_` in the name are
    plain characters: `q1_sales` is not a way to spell `q1-sales`."""
    literal = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(literal, escape="\\")


def named(name: str):
    """SQL condition: the saved query's slug or title is `name`."""
    return or_(_is(Entity.slug, name), _is(Entity.title, name))


async def find_by_former_name(db, organization_id: str, ref: str, *, with_data_sources: bool = False,
                              agent_ids: Iterable[str] = ()):
    """The published saved query that used to be called `ref`, the most
    recently changed one if several did; None if none did. `agent_ids`: only
    among the saved queries of these agents."""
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
        )
        .order_by(Entity.updated_at.desc())
    )
    if agent_ids:
        stmt = stmt.where(on_agents(agent_ids))
    if with_data_sources:
        stmt = stmt.options(selectinload(Entity.data_sources))
    for row in (await db.execute(stmt)).scalars().all():
        if wanted in {n.lower() for n in entity_former_names(row)}:
            return row
    return None


async def resolve_entity_ref(db, organization_id: str, ref: str, *, with_data_sources: bool = False,
                             agent_ids: Iterable[str] = ()):
    """The published saved query `load_entity(ref)` reads, as the run resolves
    it: by id; by slug, title or a name it used to have, among the saved
    queries of `agent_ids` (see agents_in_play) and then of the whole
    organization; then by a partial match on title, slug or description.
    No access check (the run adds its own)."""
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
    if found is None and agents:
        # Before the rest of the organization, a former name included: after
        # a rename here, a namesake on another agent is not what the code meant.
        found = (
            await first(named(key), on_agents(agents), prefer=slug_first)
            or await find_by_former_name(db, organization_id, key, with_data_sources=with_data_sources,
                                         agent_ids=agents)
        )
    return (
        found
        or await first(named(key), prefer=slug_first)
        # A name it used to have, before any partial match: a rename does
        # not strand code, nor hand it a query that merely contains the
        # old name.
        or await find_by_former_name(db, organization_id, key, with_data_sources=with_data_sources)
        or await first(or_(
            Entity.title.ilike(f"%{key}%"),
            Entity.slug.ilike(f"%{key}%"),
            Entity.description.ilike(f"%{key}%"),
        ))
    )
