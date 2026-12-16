"""Index a member's own catalog when they sign in to a per-user connection.

On a `user_required` connection the agent reads only the member's per-user
overlay, never the service catalog. That overlay is built by a per-user
`ConnectionIndexing` run. OAuth sign-in has always started one; a manual token
or login, and credentials saved on an agent, now start the same run, through
this one helper, so every way of signing in behaves the same: the sign-in
returns at once and the catalog fills in the background, with the run's
progress shown in the connection settings.

The rule is the OAuth callback's: every connection type that has a catalog
(tables or files) is indexed; only tool providers, which have none, and
connections that no agent uses are skipped.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# The schema build starts a run for a member whose catalog was never built.
# After a failed run it tries again only once this much time has passed, so a
# source that keeps refusing the member is not re-crawled on every prompt.
BACKSTOP_RETRY_AFTER = timedelta(minutes=10)


async def _linked_agent_count(db: AsyncSession, connection_id: str) -> int:
    from app.models.data_source import DataSource
    from app.models.domain_connection import domain_connection

    return (await db.execute(
        select(func.count()).select_from(domain_connection)
        .join(DataSource, DataSource.id == domain_connection.c.data_source_id)
        .where(
            domain_connection.c.connection_id == str(connection_id),
            DataSource.deleted_at.is_(None),
        )
    )).scalar_one()


async def has_catalog(db: AsyncSession, connection) -> bool:
    """Does this connection have a per-user catalog to index?"""
    from app.schemas.data_source_registry import tool_provider_types

    if connection.type in tool_provider_types():
        return False
    return await _linked_agent_count(db, str(connection.id)) > 0


async def _start(db: AsyncSession, connection, user, trigger: str) -> bool:
    """Queue the run; raises on failure. See `start_member_catalog_sync`."""
    if not await has_catalog(db, connection):
        return False
    from app.services.connection_indexing_service import ConnectionIndexingService

    await ConnectionIndexingService().start(
        db=db, connection=connection, user_id=str(user.id),
        trigger=trigger, triggered_by=str(user.id),
    )
    return True


async def start_member_catalog_sync(
    db: AsyncSession,
    connection,
    user,
    *,
    trigger: str = "sign_in",
) -> bool:
    """Start a background per-user indexing run of `connection` for `user`.

    Returns whether a run is now queued or in progress. Idempotent: an active
    run for this member is reused. Never raises: the sign-in it follows has
    already been saved, and a member can still start the run from the
    connection settings. On failure the session is rolled back, so the caller
    can keep using it.

    `db` is committed by the run's creation, so call this only from a request
    that owns its session and has committed its own work (a sign-in). The
    schema build, which runs inside someone else's transaction, uses
    `request_member_catalog_sync` instead.
    """
    connection_id, user_id = str(connection.id), str(user.id)
    try:
        return await _start(db, connection, user, trigger)
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        logger.warning("Per-user catalog sync could not start for connection %s user %s",
                       connection_id, user_id, exc_info=True)
        return False


# (connection_id, user_id) -> when a detached start was last requested.
_REQUESTED: dict[tuple, float] = {}
_REQUEST_DEDUPE_S = 60.0
_DETACHED_ATTEMPTS = 8


def request_member_catalog_sync(connection_id: str, user_id: str) -> None:
    """Ask for a member's catalog run without waiting for it, or writing here.

    For callers inside a transaction they do not own (the agent's schema
    build). The run is queued from the indexing worker's own loop and
    session, so this caller never commits, never rolls back and never waits:
    on SQLite a second writer waits for the caller's open transaction, which
    stalled the prompt that asked. A busy database is retried in the
    background. Repeated requests within a minute are folded into one.
    """
    import time

    key = (str(connection_id), str(user_id))
    now = time.monotonic()
    if now - _REQUESTED.get(key, -_REQUEST_DEDUPE_S) < _REQUEST_DEDUPE_S:
        return
    if len(_REQUESTED) > 10000:
        _REQUESTED.clear()
    _REQUESTED[key] = now
    import asyncio

    from app.services.connection_indexing_service import _get_background_loop
    asyncio.run_coroutine_threadsafe(_start_detached(*key), _get_background_loop())


async def _start_detached(connection_id: str, user_id: str) -> None:
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker
    from sqlalchemy.orm import selectinload

    from app.models.connection import Connection
    from app.models.user import User
    from app.settings.database import create_async_database_engine_for_indexing

    engine = create_async_database_engine_for_indexing()
    try:
        factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
        for attempt in range(_DETACHED_ATTEMPTS):
            try:
                async with factory() as db:
                    connection = (await db.execute(
                        select(Connection).options(selectinload(Connection.data_sources))
                        .where(Connection.id == connection_id)
                    )).scalar_one_or_none()
                    user = await db.get(User, user_id)
                    if connection is None or user is None:
                        return
                    await _start(db, connection, user, "sign_in")
                    return
            except Exception:
                if attempt == _DETACHED_ATTEMPTS - 1:
                    logger.warning("Per-user catalog sync could not be queued for connection %s user %s",
                                   connection_id, user_id, exc_info=True)
                    return
                await asyncio.sleep(min(2 ** attempt, 30))
    finally:
        await engine.dispose()


def backstop_should_start(latest, now: Optional[datetime] = None) -> bool:
    """Should the schema build start a run, given this member's latest run?

    - never indexed: yes, that is the gap this closes;
    - a run is pending or running: no, it is already on its way;
    - the last run completed: no, an empty catalog is then the member's real
      view of the source (or a Re-index away);
    - the last run was stopped by someone: no;
    - the last run failed: yes, but only after BACKSTOP_RETRY_AFTER.
    """
    if latest is None:
        return True
    status = getattr(latest, "status", None)
    if status != "failed":
        return False
    finished = getattr(latest, "finished_at", None) or getattr(latest, "updated_at", None)
    if finished is None:
        return True
    return ((now or datetime.utcnow()) - finished) >= BACKSTOP_RETRY_AFTER
