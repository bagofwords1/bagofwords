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

    `db` is committed by the run's creation. Callers that hold uncommitted
    work they do not own (the agent's schema build) must pass a session of
    their own.
    """
    try:
        if not await has_catalog(db, connection):
            return False
        from app.services.connection_indexing_service import ConnectionIndexingService

        await ConnectionIndexingService().start(
            db=db, connection=connection, user_id=str(user.id),
            trigger=trigger, triggered_by=str(user.id),
        )
        return True
    except Exception:
        logger.warning(
            "Per-user catalog sync could not start for connection %s user %s",
            getattr(connection, "id", None), getattr(user, "id", None), exc_info=True,
        )
        try:
            await db.rollback()
        except Exception:
            pass
        return False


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
