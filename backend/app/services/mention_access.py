"""Which mentioned objects a person may use.

A mention's id comes from the client, so an id is not proof of access. The
same rules as opening the object decide, both when a mention is saved and each
time it is rendered into a prompt (access can change in between):

* agent: the person can access it (public, granted or admin);
* table: the person can access its agent;
* saved query: as opening it by id (access to all its agents, and its draft rules);
* instruction or skill: as opening it by id (any one of its agents or folders).

Files have their own rules (``file_access_service``). An object that is gone,
deleted or belongs to another organization is not usable either.
"""
from __future__ import annotations

from typing import Iterable, Optional, Set, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.models.data_source import DataSource
from app.models.datasource_table import DataSourceTable
from app.models.mention import MentionType
from app.models.user import User

# Type names, not enum members: the stored row and the request use two enums.
AGENT, TABLE, ENTITY, INSTRUCTION = (
    t.value for t in (MentionType.DATA_SOURCE, MentionType.TABLE, MentionType.ENTITY, MentionType.INSTRUCTION))
CHECKED_TYPES = frozenset({AGENT, TABLE, ENTITY, INSTRUCTION})


def mention_key(mention) -> Tuple[str, str]:
    """A stored mention as ``(type name, object id)``."""
    return mention.type.value, str(mention.object_id)


async def mention_reader(db: AsyncSession, completion, report, user=None) -> Optional[User]:
    """Who a completion runs as: ``user`` when known, else its author, else the
    report's owner (a message from an external platform may carry no author)."""
    if user is not None:
        return user
    user_id = getattr(completion, "user_id", None) or getattr(report, "user_id", None)
    return await db.get(User, str(user_id)) if user_id else None


async def usable_mention_ids(
    db: AsyncSession, organization, user, mentions: Iterable[Tuple[str, object]],
) -> Set[Tuple[str, str]]:
    """The ``(type name, id)`` pairs among ``mentions`` that ``user`` may use."""
    wanted = {(kind, str(oid)) for kind, oid in mentions if oid and kind in CHECKED_TYPES}
    if not wanted or user is None or organization is None:
        return set()
    usable: Set[Tuple[str, str]] = set()
    for kind, oid in wanted:
        if kind == AGENT:
            ok = await _agent(db, organization, user, oid)
        elif kind == TABLE:
            agent_id = await db.scalar(select(DataSourceTable.datasource_id).where(DataSourceTable.id == oid))
            ok = bool(agent_id) and await _agent(db, organization, user, str(agent_id))
        elif kind == ENTITY:
            ok = await _entity(db, organization, user, oid)
        else:
            ok = await _instruction(db, organization, user, oid)
        if ok:
            usable.add((kind, oid))
    return usable


async def _agent(db: AsyncSession, organization, user, agent_id: str) -> bool:
    from app.core.permission_resolver import user_can_access_data_source

    agent = (await db.execute(
        select(DataSource).options(lazyload("*")).where(
            DataSource.id == agent_id,
            DataSource.organization_id == str(organization.id),
            DataSource.deleted_at.is_(None),
        )
    )).scalar_one_or_none()
    return agent is not None and await user_can_access_data_source(
        db, str(user.id), str(organization.id), agent)


async def _entity(db: AsyncSession, organization, user, entity_id: str) -> bool:
    from app.services.entity_service import EntityService

    entity = await EntityService().get_entity(db, entity_id, organization, user)
    return entity is not None and entity.deleted_at is None


async def _instruction(db: AsyncSession, organization, user, instruction_id: str) -> bool:
    from app.services.instruction_service import InstructionService

    service = InstructionService()
    instruction = await service.get_instruction_access_view(db, instruction_id, organization)
    return instruction is not None and await service.user_can_view_instruction(
        db, instruction, user, organization)
