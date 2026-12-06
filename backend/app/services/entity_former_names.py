"""Find the published saved query a `load_entity` ref names.

`load_entity("<title or slug>")` resolves a current id, slug or title first.
When none matches, a saved query that was renamed away from that name is the
one the code meant (app/models/former_names.py keeps its old titles and
slugs). Every resolver of `load_entity` refs uses this, so the run and the
analyses about the run (identity taint, which dashboards read a saved query)
agree on which saved query a ref names.
"""
from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.models.entity import Entity
from app.models.former_names import entity_former_names


async def find_by_former_name(db, organization_id: str, ref: str, *, with_data_sources: bool = False):
    """The published saved query that used to be called `ref`, the most
    recently changed one if several did; None if none did."""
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
    if with_data_sources:
        stmt = stmt.options(selectinload(Entity.data_sources))
    for row in (await db.execute(stmt)).scalars().all():
        if wanted in {n.lower() for n in entity_former_names(row)}:
            return row
    return None


async def resolve_entity_ref(db, organization_id: str, ref: str, *, with_data_sources: bool = False):
    """The published saved query `load_entity(ref)` reads, as the run resolves
    it: by id, slug, title, a name it used to have, then a partial match on
    title, slug or description. No access check (the run adds its own)."""
    key = str(ref or "")
    if not key:
        return None

    async def first(*where):
        stmt = (
            select(Entity)
            .where(
                Entity.organization_id == str(organization_id),
                Entity.status == "published",
                Entity.deleted_at.is_(None),
                *where,
            )
            .limit(1)
        )
        if with_data_sources:
            stmt = stmt.options(selectinload(Entity.data_sources))
        return (await db.execute(stmt)).scalar_one_or_none()

    return (
        await first(Entity.id == key)
        or await first(Entity.slug.ilike(key))
        or await first(Entity.title.ilike(key))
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
