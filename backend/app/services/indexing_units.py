"""Durable progress for connection indexing runs.

A source client reads its catalog in units (a table, a semantic model, a file)
and hands each finished unit to an `IndexingUnitSink`. The sink commits them to
`connection_indexing_units` in small batches, in their own short transactions,
so whatever a run finished survives a failure, timeout, worker restart or stop.

The live catalog is NOT written here. The run's publish step still reconciles
the complete catalog in one commit; units are staging. A later run of the same
crawl takes the units over (`adopt_units`) and its client skips re-reading
them. Units never cross scopes: they belong to one run, and a run is either the
org-shared catalog run or one user's run.

Client contract (all called from the worker thread running discovery):

    payload = unit_sink.staged(unit_key, version)   # earlier attempt's dict, or None
    unit_sink.put(unit_key, payload, version)       # JSON-serializable dict

`version` is whatever cheaply tells the client a unit changed upstream (a
table's DDL hash, a model's modified time). A staged unit is reused only when
the client passes the same version it was staged with; a client that has no
such marker passes None, and its units are then bounded only by the resume
window (`RESUME_TTL_SECONDS`).

`put` is cheap (queued); a batch is committed every `BATCH_UNITS` units.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection_indexing import ConnectionIndexing, ConnectionIndexingUnit

logger = logging.getLogger(__name__)


def _env_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


#: How long an interrupted run's units stay resumable. Past this the source may
#: have drifted far enough that a fresh crawl is the honest answer.
RESUME_TTL_SECONDS = _env_seconds("BOW_INDEXING_RESUME_TTL_S", 24 * 3600)


def crawl_fingerprint(connection, user_id: Optional[str]) -> str:
    """Identify a crawl: what is read (type, config), as whom (scope, auth
    policy, stored credentials). A run may only continue one with the same
    fingerprint — changing the connection, its credentials or the scope starts
    over. Stored credentials are hashed as stored (encrypted); a re-save starts
    over too, which is the safe direction."""
    material = json.dumps(
        {
            "type": getattr(connection, "type", None),
            "config": getattr(connection, "config", None) or {},
            "auth_policy": getattr(connection, "auth_policy", None),
            "credentials": hashlib.sha256(
                str(getattr(connection, "credentials", None) or "").encode()
            ).hexdigest(),
            "scope": str(user_id) if user_id else None,
        },
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(material.encode()).hexdigest()


def _scope_filter(user_id: Optional[str]):
    if user_id:
        return ConnectionIndexing.user_id == str(user_id)
    return ConnectionIndexing.user_id.is_(None)


async def count_units(db: AsyncSession, indexing_id: str) -> int:
    return int(
        (await db.execute(
            select(func.count(ConnectionIndexingUnit.id)).where(
                ConnectionIndexingUnit.indexing_id == str(indexing_id)
            )
        )).scalar()
        or 0
    )


async def find_resumable(
    db: AsyncSession, connection_id: str, user_id: Optional[str], fingerprint: str
) -> Optional[ConnectionIndexing]:
    """The run a new run of this crawl may continue, if any.

    Only the MOST RECENT run in the scope qualifies: a completed run after an
    interrupted one means the catalog is newer than its units. It must have
    ended interrupted (failed / cancelled), within `RESUME_TTL_SECONDS`, with
    the same fingerprint, and hold units.
    """
    prev = (await db.execute(
        select(ConnectionIndexing)
        .where(
            ConnectionIndexing.connection_id == str(connection_id),
            _scope_filter(user_id),
        )
        .order_by(ConnectionIndexing.created_at.desc())
        .limit(1)
    )).scalars().first()
    if prev is None or prev.status not in ("failed", "cancelled"):
        return None
    if not prev.fingerprint or prev.fingerprint != fingerprint:
        return None
    ended = prev.finished_at or prev.updated_at or prev.created_at
    if ended is None or datetime.utcnow() - ended > timedelta(seconds=RESUME_TTL_SECONDS):
        return None
    if await count_units(db, prev.id) == 0:
        return None
    return prev


async def adopt_units(db: AsyncSession, from_indexing_id: str, to_indexing_id: str) -> int:
    """Move an interrupted run's units to the run continuing it (no copy)."""
    result = await db.execute(
        update(ConnectionIndexingUnit)
        .where(ConnectionIndexingUnit.indexing_id == str(from_indexing_id))
        .values(indexing_id=str(to_indexing_id))
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)


async def load_units(db: AsyncSession, indexing_id: str) -> Dict[str, tuple]:
    """{unit_key: (unit_version, payload)} for the units a run holds."""
    rows = (await db.execute(
        select(
            ConnectionIndexingUnit.unit_key,
            ConnectionIndexingUnit.unit_version,
            ConnectionIndexingUnit.payload,
        ).where(ConnectionIndexingUnit.indexing_id == str(indexing_id))
    )).all()
    return {key: (version, payload) for key, version, payload in rows if payload is not None}


async def delete_units(db: AsyncSession, indexing_id: str) -> int:
    result = await db.execute(
        delete(ConnectionIndexingUnit).where(
            ConnectionIndexingUnit.indexing_id == str(indexing_id)
        )
    )
    return int(result.rowcount or 0)


async def purge_stale_units(db: AsyncSession, connection_id: Optional[str] = None) -> int:
    """Delete units no run can resume any more: their run completed, or ended
    longer than the resume window ago, or a newer run in the scope exists and is
    not continuing them (it would have adopted them). Cheap enough to run on
    every `start()`; also safe to run from a sweeper."""
    cutoff = datetime.utcnow() - timedelta(seconds=RESUME_TTL_SECONDS)
    owner_q = select(
        ConnectionIndexing.id, ConnectionIndexing.status, ConnectionIndexing.finished_at,
        ConnectionIndexing.updated_at,
    ).where(
        ConnectionIndexing.id.in_(select(ConnectionIndexingUnit.indexing_id).distinct())
    )
    if connection_id:
        owner_q = owner_q.where(ConnectionIndexing.connection_id == str(connection_id))
    owners = (await db.execute(owner_q)).all()
    doomed = [
        run_id for run_id, status, finished_at, updated_at in owners
        if status == "completed"
        or (status in ("failed", "cancelled") and (finished_at or updated_at or cutoff) < cutoff)
    ]
    if not doomed:
        return 0
    result = await db.execute(
        delete(ConnectionIndexingUnit).where(ConnectionIndexingUnit.indexing_id.in_(doomed))
    )
    return int(result.rowcount or 0)


class IndexingUnitSink:
    """Bridges a discovery worker thread to the event loop that owns the DB.

    `staged` answers from the units preloaded for this run (those it adopted
    from the run it continues). `put` queues; batches are committed on the loop
    in their own short transaction, never the refresh's long-lived session.
    """

    #: Units per commit: an interrupted 100k-table crawl loses at most this
    #: many tables of work, and a full crawl is not 100k transactions.
    BATCH_UNITS = 200

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        session_factory,
        *,
        indexing_id: str,
        connection_id: str,
        user_id: Optional[str],
        staged: Optional[Dict[str, tuple]] = None,
    ):
        self._loop = loop
        self._session_factory = session_factory
        self.indexing_id = str(indexing_id)
        self.connection_id = str(connection_id)
        self.user_id = str(user_id) if user_id else None
        # {key: (version, payload)} adopted from the run this one continues.
        # A payload is handed out once and then dropped, so the run never
        # holds a unit twice (here and in the client's result).
        self._staged: Dict[str, tuple] = dict(staged or {})
        self.resumable_units = len(self._staged)
        # Keys this run already holds in the table (adopted or written):
        # dedup needs the key only, never the payload.
        self._held: set = set(self._staged)
        self._pending: list[tuple] = []
        self._lock = threading.Lock()
        self.reused = 0
        self.written = 0
        self.dropped = 0
        self._replace: set = set()

    # Called from the worker thread ------------------------------------------

    def staged(self, unit_key: str, version: Optional[str] = None) -> Optional[dict]:
        with self._lock:
            entry = self._staged.pop(unit_key, None)
            if entry is None:
                return None
            staged_version, payload = entry
            if version is not None and staged_version != version:
                # Changed upstream since it was staged: read it again. The
                # stale row is replaced by the fresh one (`put`).
                self._held.discard(unit_key)
                self._replace.add(unit_key)
                return None
            self.reused += 1
            return payload

    def put(self, unit_key: str, payload: dict, version: Optional[str] = None) -> None:
        with self._lock:
            if unit_key in self._held:
                return  # already held from an earlier attempt
            self._held.add(unit_key)
            self._pending.append((unit_key, version, payload))
            full = len(self._pending) >= self.BATCH_UNITS
        if full:
            self.flush()

    def invalidate(self, unit_key: str) -> None:
        """The client could not use a staged unit: read it again and replace
        the stored one with what `put` writes next."""
        with self._lock:
            self._held.discard(unit_key)
            self._replace.add(unit_key)

    def discard(self) -> None:
        """Forget queued units without writing them (the run published)."""
        with self._lock:
            self._pending = []

    def flush(self) -> None:
        """Commit queued units. From the worker thread: blocks until done."""
        with self._lock:
            batch, self._pending = self._pending, []
        if not batch:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._commit(batch), self._loop).result()
        except Exception:
            # Staging must never fail discovery: a lost batch only means
            # those units are read again by the next attempt.
            logger.warning("indexing.units.flush_failed", exc_info=True)

    # Runs on the event loop ---------------------------------------------------

    async def _commit(self, batch) -> None:
        now = datetime.utcnow()
        async with self._session_factory() as db:
            # A run that a newer run already continued no longer owns its
            # units: they were moved to that run. Rows written now (a worker
            # still finishing after a stop on another worker) would sit under
            # this run, never be adopted, and be read again — drop them.
            taken_over = (await db.execute(
                select(ConnectionIndexing.id)
                .where(ConnectionIndexing.resumed_from_id == self.indexing_id)
                .limit(1)
            )).first()
            if taken_over is not None:
                self.dropped += len(batch)
                return
            replace = [key for key, _v, _p in batch if key in self._replace]
            if replace:
                await db.execute(
                    delete(ConnectionIndexingUnit).where(
                        ConnectionIndexingUnit.indexing_id == self.indexing_id,
                        ConnectionIndexingUnit.unit_key.in_(replace),
                    )
                )
            await db.execute(insert(ConnectionIndexingUnit), [
                {
                    "id": str(uuid.uuid4()),
                    "indexing_id": self.indexing_id,
                    "connection_id": self.connection_id,
                    "user_id": self.user_id,
                    "unit_key": key[:1024],
                    "unit_version": (str(version)[:255] if version is not None else None),
                    "payload": payload,
                    "created_at": now,
                    "updated_at": now,
                }
                for key, version, payload in batch
            ])
            await db.commit()
        self.written += len(batch)

    async def aflush(self) -> None:
        """Commit whatever the worker thread left queued (it has stopped)."""
        with self._lock:
            batch, self._pending = self._pending, []
        if batch:
            try:
                await self._commit(batch)
            except Exception:
                logger.warning("indexing.units.flush_failed", exc_info=True)
