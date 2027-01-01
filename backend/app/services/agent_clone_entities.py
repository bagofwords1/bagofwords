"""Saved queries for an agent clone: copy or leave out, never share.

A saved query attached to two agents is shown only to people who can use both
(entity_service.list_entities), so sharing one with a clone that is "only me"
would take it away from everyone else on the source.

What is copied: the source's catalog, i.e. its published and approved saved
queries. Drafts, suggestions and archived ones are somebody's work in progress.

A copy keeps its title (`load_entity` prefers the saved query of the code's
own agent, app/services/entity_former_names.py), gets its own slug and
answers to the original's slug and former names on the clone. Its
code reaches the clone's clients: the source's name in a client key becomes
the clone's, and code where that can't be told is reported to the cloner. One that also reads other agents stays on them, and is left out
when the cloner may not create saved queries there.

The rows are not copied: they are the original owner's, by their credentials
and access rules. `run_copies` runs each copy as the cloner once the clone is
committed, and pins the verified source where access rules need one.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime
from typing import Dict, List

from sqlalchemy import insert, select
from sqlalchemy.orm import defer, lazyload, selectinload

from app.models.data_source import DataSource
from app.models.entity import INCLUDE_DELETED_ENTITIES, Entity, entity_data_source_association

logger = logging.getLogger(__name__)

# The original owner's rows and where they came from.
_NOT_COPIED = ("data", "applied_params", "source_step_id", "reviewed_by_user_id", "protected_read",
               "bow_source_access", "last_refreshed_at", "original_data_model")

_running: set = set()  # the loop keeps only weak references to its tasks


async def client_key_map(ctx) -> Dict[str, str]:
    """{client key of the source: the clone's}, the keys the source answers
    to by a former name of its own or of a connection included."""
    from app.models.former_names import former_bare_connections, former_names, names_of
    from app.services.client_keys import FAST_SUFFIX, former_client_keys

    source, clone = ctx.source, ctx.clone.name
    connections = [(c.name, former_names(c), True, str(c.id)) for c in source.connections or []]
    current = {source.name: clone}
    for name, *_ in connections:
        for suffix in ("", FAST_SUFFIX):
            current[f"{source.name}:{name}{suffix}"] = f"{clone}:{name}{suffix}"
    others = (await ctx.db.execute(
        select(DataSource.name, DataSource.previous_names).where(
            DataSource.organization_id == str(ctx.organization.id), DataSource.deleted_at.is_(None),
            DataSource.id.notin_([ctx.source_id, ctx.clone_id]),
        )
    )).all()
    old = former_client_keys(source.name, former_names(source), connections,
                             [(name, names_of(formers, name)) for name, formers in others],
                             bare_owners=former_bare_connections(source))
    return {**{key: current[now] for key, now in old.items() if now in current}, **current}


def _free_slug(slug: str, taken: set) -> str:
    n, candidate = 1, slug
    while candidate.lower() in taken:
        n += 1
        candidate = f"{slug}-{n}"
    taken.add(candidate.lower())
    return candidate


async def clone_entities(ctx) -> None:
    from app.core.entity_scope import entity_authority_scope, is_catalog_row
    from app.services.agent_clone_service import copy_columns
    from app.services.bow_source_access import visible_entities_clause
    from app.models.former_names import former_names, names_for_copy
    from app.schemas.agent_clone_schema import CloneSkipped
    from app.services.client_keys import may_miss_clients, rename_client_keys

    part = ctx.part("queries")
    if ctx.opts.queries == "none":
        return
    db, org_id, assoc = ctx.db, str(ctx.organization.id), entity_data_source_association
    rows = [e for e in (await db.execute(
        select(Entity)
        .options(lazyload("*"), *(defer(getattr(Entity, c)) for c in _NOT_COPIED))
        .where(
            Entity.organization_id == org_id, Entity.deleted_at.is_(None),
            Entity.id.in_(select(assoc.c.entity_id).where(assoc.c.data_source_id == ctx.source_id)),
            await visible_entities_clause(db, org_id, ctx.user),
        )
        .order_by(Entity.created_at, Entity.id)
    )).scalars().all() if is_catalog_row(e)]
    if not rows:
        return

    agents: Dict[str, List[str]] = {}
    for eid, ds_id in (await db.execute(
        select(assoc.c.entity_id, assoc.c.data_source_id).where(assoc.c.entity_id.in_([e.id for e in rows]))
    )).all():
        agents.setdefault(str(eid), []).append(str(ds_id))
    unscoped, mine = await entity_authority_scope(db, str(ctx.user.id), org_id)
    keys = await client_key_map(ctx)
    old_names = [ctx.source.name, *former_names(ctx.source)]
    # Deleted ones too: restoring one must not find its slug taken.
    taken = {(s or "").lower() for s in (await db.execute(
        select(Entity.slug).where(Entity.organization_id == org_id)
        .execution_options(**{INCLUDE_DELETED_ENTITIES: True})
    )).scalars().all()}

    links = []
    for e in rows:
        others = [a for a in agents[str(e.id)] if a != ctx.source_id]
        if not unscoped and not set(others) <= mine:
            ctx.skip("queries", e.id, e.title, "other_agent_unmanaged")
            continue
        new_id, code = str(uuid.uuid4()), rename_client_keys(e.code, keys)
        if may_miss_clients(code, old_names):
            part.to_check.append(CloneSkipped(id=new_id, name=e.title, reason="names_source_agent"))
        db.add(Entity(id=new_id, **copy_columns(
            e, skip=_NOT_COPIED, owner_id=str(ctx.user.id), slug=_free_slug(e.slug or "query", taken),
            code=code, previous_names=names_for_copy(e), data={}, published_at=datetime.utcnow(),
            private_status=None, global_status="approved",
        )))
        links += [{"entity_id": new_id, "data_source_id": a} for a in (ctx.clone_id, *others)]
        ctx.entity_map[str(e.id)] = new_id
    if links:
        await db.flush()
        await db.execute(insert(assoc), links)
    part.copied = len(ctx.entity_map)


def schedule_first_runs(organization_id: str, user_id: str, entity_ids: List[str]) -> None:
    if not entity_ids:
        return
    task = asyncio.create_task(run_copies(organization_id, user_id, entity_ids))
    _running.add(task)
    task.add_done_callback(_running.discard)


async def run_copies(organization_id: str, user_id: str, entity_ids: List[str]) -> None:
    """Fill each copy as the cloner, one at a time. A copy that fails to run
    keeps no rows, like one a restart cut off: it is run when it is read
    (entity_live.never_ran), and the reader gets the error."""
    from app.dependencies import async_session_maker

    for entity_id in entity_ids:
        try:
            async with async_session_maker() as db:
                await _first_run(db, organization_id, user_id, entity_id)
        except Exception:
            logger.warning("clone: first run of saved query %s failed", entity_id, exc_info=True)


async def _first_run(db, organization_id: str, user_id: str, entity_id: str) -> None:
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.bow_source_access import code_reads_bow
    from app.services.entity_live import is_live
    from app.services.entity_service import EntityService
    from app.services.protected_entity_read import initialize
    from app.services.viewer_data_policy import entity_has_company_policy

    organization, user = await db.get(Organization, organization_id), await db.get(User, user_id)
    entity = (await db.execute(
        select(Entity).options(selectinload(Entity.data_sources)).where(Entity.id == entity_id)
    )).scalar_one_or_none()
    if organization is None or user is None or entity is None:
        return
    if await entity_has_company_policy(db, entity):
        # Every reader runs it live; what it needs is its verified source.
        await initialize(db, entity, list(entity.data_sources), user)
        await db.commit()
        return
    if is_live(entity) or code_reads_bow(entity.code):
        return  # run when read; no stored rows
    await EntityService().run_entity_with_update(db, entity_id, None, organization, user)
