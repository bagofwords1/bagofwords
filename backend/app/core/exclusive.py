"""One holder at a time of a named section, across this installation's workers.

The app runs as several Uvicorn processes, and a check followed by a commit
("is there room for one more?") can be raced by another of them.
"""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import logging
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator
from weakref import WeakValueDictionary

from sqlalchemy import text

from app.settings.database import create_async_database_engine

logger = logging.getLogger(__name__)

_LOCAL: "WeakValueDictionary[str, asyncio.Lock]" = WeakValueDictionary()
_FILE_POLL_S = 0.05


@asynccontextmanager
async def exclusive(name: str) -> AsyncIterator[None]:
    """Hold ``name`` for the block. Not reentrant.

    PostgreSQL: an advisory lock on a connection of its own, so the block may
    commit as it likes, and the lock goes with the connection if the process
    dies. SQLite has no such lock, and its processes share one machine: a file
    lock, which also ends with its process.
    """
    # In this process first: at most one connection or file waits per name.
    async with _LOCAL.setdefault(name, asyncio.Lock()):
        engine = create_async_database_engine()
        held = _postgres_lock if engine.dialect.name == "postgresql" else _file_lock
        async with held(engine, name):
            yield


@asynccontextmanager
async def _postgres_lock(engine, name: str) -> AsyncIterator[None]:
    key = int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big", signed=True)
    conn = await engine.connect()
    try:
        # The block runs on other connections, so this one idles in its transaction.
        await conn.execute(text("SET LOCAL idle_in_transaction_session_timeout = '15min'"))
        await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
        yield
    finally:
        try:
            await conn.close()
        except Exception:
            # The block is done; a connection that is gone holds no lock.
            logger.warning("exclusive(%s): could not close the lock's connection", name, exc_info=True)


@asynccontextmanager
async def _file_lock(engine, name: str) -> AsyncIterator[None]:
    database = os.path.abspath(engine.url.database or "")
    digest = hashlib.blake2b(f"{database}|{name}".encode(), digest_size=16).hexdigest()
    fd = os.open(Path(tempfile.gettempdir()) / f"bow-{digest}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(_FILE_POLL_S)
        yield
    finally:
        os.close(fd)  # releases the lock
