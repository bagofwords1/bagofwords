"""Each member's own file list on a connection that signs members in itself.

A connection on a ``member_identity`` auth variant (KMS Lighthouse secret key)
has no shared catalog: when it indexes at all (``index_mode == "metadata"``),
every member gets a file list of their own, built by a per-user indexing run
that logs in as that member. Nobody signs in, so nothing starts that run the
way an OAuth callback does. It starts here:

* on first use: the first file tool call or access check of a member whose
  list is missing or stale (``ensure_member_file_list``);
* in advance: a scheduled sweep that, for connections set to
  ``catalog_build == "nightly"``, builds every member's list during the
  organization's night (``sweep_member_file_lists``, whose work is
  ``build_due_member_file_lists``).

Both go through ``ConnectionIndexingService.start(user_id=...)``, so the run
history, progress and the one-run-per-member rule are the indexing service's.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.member_login_identity import member_email, usable_email

logger = logging.getLogger(__name__)

SWEEP_JOB_ID = "member_file_list_sweep"
# A finished list is good for this long; a failed build is not retried sooner than the second.
FRESH_FOR = timedelta(hours=20)
RETRY_AFTER = timedelta(minutes=15)
# The organization's night: the sweep only starts builds between these hours (local time).
NIGHT_HOURS = range(0, 6)


def _config_of(connection: Any) -> dict:
    config = getattr(connection, "config", None)
    if isinstance(config, str):
        try:
            config = json.loads(config or "{}")
        except ValueError:
            config = {}
    return config if isinstance(config, dict) else {}


def keeps_member_file_lists(connection: Any) -> bool:
    """True when each member of this connection has a file list of their own."""
    return member_email(connection) and _config_of(connection).get("index_mode") == "metadata"


def builds_in_advance(connection: Any) -> bool:
    return keeps_member_file_lists(connection) and _config_of(connection).get("catalog_build") == "nightly"


async def _last_run(db: AsyncSession, connection_id: str, user_id: str):
    from app.models.connection_indexing import ConnectionIndexing

    return (await db.execute(
        select(ConnectionIndexing)
        .where(ConnectionIndexing.connection_id == str(connection_id),
               ConnectionIndexing.user_id == str(user_id))
        .order_by(ConnectionIndexing.created_at.desc())
        .limit(1)
    )).scalar_one_or_none()


def _is_fresh(run: Any, now: datetime) -> bool:
    """The member's last run needs no successor yet: it is active, finished recently, or just failed."""
    from app.models.connection_indexing import ConnectionIndexingStatus

    if run is None:
        return False
    if run.status in (ConnectionIndexingStatus.PENDING.value, ConnectionIndexingStatus.RUNNING.value):
        return True
    ended = run.finished_at or run.updated_at or run.created_at
    if ended is None:
        return False
    limit = FRESH_FOR if run.status == ConnectionIndexingStatus.COMPLETED.value else RETRY_AFTER
    return now - ended < limit


async def ensure_member_file_list(db: AsyncSession, connection: Any, user: Any, *,
                                  trigger: str = "sign_in", triggered_by: Optional[str] = None,
                                  now: Optional[datetime] = None) -> bool:
    """Start building ``user``'s file list on ``connection`` unless one is fresh. True when a run was started.

    Never raises: a file tool call must not fail because its list could not be queued.
    """
    try:
        if not keeps_member_file_lists(connection) or usable_email(user) is None:
            return False
        from app.services.member_login_identity import is_signed_out
        if await is_signed_out(db, connection, user):
            return False     # they signed out: nothing is read as them, in advance or otherwise
        if not [ds for ds in (getattr(connection, "data_sources", None) or [])
                if getattr(ds, "deleted_at", None) is None]:
            return False     # no agent uses the connection: nothing reads a list yet
        if _is_fresh(await _last_run(db, connection.id, user.id), now or datetime.utcnow()):
            return False
        from app.services.connection_indexing_service import ConnectionIndexingService

        await ConnectionIndexingService().start(
            db=db, connection=connection, user_id=str(user.id), trigger=trigger, triggered_by=triggered_by)
        return True
    except Exception as exc:
        logger.warning("member_file_list.start_failed",
                       extra={"connection_id": str(getattr(connection, "id", "")), "error": type(exc).__name__})
        return False


async def _members_of(db: AsyncSession, organization_id: str) -> list:
    from app.models.membership import Membership
    from app.models.user import User

    rows = (await db.execute(
        select(User)
        .join(Membership, Membership.user_id == User.id)
        .where(Membership.organization_id == str(organization_id),
               Membership.deleted_at.is_(None),
               User.is_active.is_(True), User.is_verified.is_(True),
               User.is_service_account.is_(False))
        .order_by(User.id)
    )).scalars().unique().all()
    return list(rows)


async def build_member_file_lists(db: AsyncSession, connection: Any, *, trigger: str = "schedule",
                                  triggered_by: Optional[str] = None, limit: Optional[int] = None,
                                  now: Optional[datetime] = None) -> int:
    """Start a build for every member of the connection's organization whose list is not fresh.

    At most ``limit`` runs are started (the rest wait for the next call), so
    one call never opens more logins on the source than that. Returns how many started.
    """
    started = 0
    for user in await _members_of(db, connection.organization_id):
        if limit is not None and started >= limit:
            break
        if await ensure_member_file_list(db, connection, user, trigger=trigger,
                                         triggered_by=triggered_by, now=now):
            started += 1
    return started


async def sweep_member_file_lists() -> int:
    """Scheduled job: build member file lists in advance, during each organization's night.

    One worker runs each tick (``claim_scheduled_run``); the work is ``build_due_member_file_lists``.
    """
    from app.core.scheduler import claim_scheduled_run

    if not claim_scheduled_run(SWEEP_JOB_ID):
        return 0
    return await build_due_member_file_lists()


async def build_due_member_file_lists(*, now: Optional[datetime] = None, night_hours=NIGHT_HOURS) -> int:
    """Start the builds that are due: connections set to build in advance, whose organization is in its night.

    At most ``BOW_MEMBER_FILE_LIST_BATCH`` builds (default 20) are started
    across all of them, so a large organization is spread over the night
    instead of logging everyone in to the source at once. ``night_hours`` are
    the local hours a build may start in. Returns how many builds were started.
    """
    from datetime import timezone

    from sqlalchemy.orm import selectinload

    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.schemas.data_source_registry import REGISTRY, member_identity_auth
    from app.services.reindex_schedule import get_org_timezone

    types = [ds_type for ds_type in REGISTRY if member_identity_auth(ds_type)]
    if not types:
        return 0
    try:
        batch = max(1, int(os.environ.get("BOW_MEMBER_FILE_LIST_BATCH", "20")))
    except ValueError:
        batch = 20
    utc_now = now or datetime.utcnow()
    started = 0
    async with async_session_maker() as db:
        connections = (await db.execute(
            select(Connection)
            .options(selectinload(Connection.data_sources))
            .where(Connection.type.in_(types), Connection.deleted_at.is_(None),
                   Connection.auth_policy == "user_required")
        )).scalars().all()
        for connection in connections:
            if started >= batch:
                break
            if not builds_in_advance(connection):
                continue
            try:
                tz = await get_org_timezone(db, str(connection.organization_id))
                local_hour = utc_now.replace(tzinfo=timezone.utc).astimezone(tz).hour
            except Exception:
                local_hour = utc_now.hour
            if local_hour not in night_hours:
                continue
            started += await build_member_file_lists(
                db, connection, trigger="schedule", limit=batch - started, now=utc_now)
    if started:
        logger.info("member_file_list.sweep", extra={"started": started})
    return started
