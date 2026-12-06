"""Find a published saved query by a name it used to have.

`load_entity("<title or slug>")` resolves a current id, slug or title first.
When none matches, a saved query that was renamed away from that name is the
one the code meant (app/models/former_names.py keeps its old titles and
slugs). Every resolver of `load_entity` refs uses this, so the run and the
analyses about the run (identity taint, which dashboards read a saved query)
agree on which saved query a ref names.
"""
from __future__ import annotations

from sqlalchemy import select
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
