"""Encrypted DuckDB artifacts for BOW custom tables.

A custom table is materialized into a **DuckDB database file encrypted at rest**
rather than a bare Parquet file. That is a security boundary, not just at-rest
compliance:

    The agent's generated Python runs with `pd` injected into its namespace
    (`code_execution.py`), `pandas` is not in FORBIDDEN_MODULES, and while
    `open` is blocked, pandas' own IO does not use it. A plain artifact could
    therefore be read with `pd.read_parquet('<path>')`, bypassing the view
    catalog entirely. pandas cannot open an encrypted DuckDB file, and the key
    never enters the sandbox namespace.

Each artifact gets its own random key, stored Fernet-encrypted on the
ConnectionTable row using the same `settings.bow_config.encryption_key` that
already backs SMTP and external-platform secrets.
"""

import asyncio
import base64
import logging
import os
import secrets
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Optional

import duckdb
from cryptography.fernet import Fernet
from filelock import FileLock, Timeout

from app.errors import AppError
from app.settings.config import settings

logger = logging.getLogger(__name__)

# Artifacts live beside the other on-disk caches (qvd_cache, filecache).
_ARTIFACT_ROOT = Path(__file__).resolve().parent.parent.parent.parent / "uploads" / "fast"


def _fernet() -> Fernet:
    return Fernet(settings.bow_config.encryption_key)


def new_artifact_key() -> str:
    """A fresh per-artifact DuckDB encryption key."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()


def encrypt_key(raw_key: str) -> str:
    return _fernet().encrypt(raw_key.encode()).decode()


def decrypt_key(enc_key: str) -> str:
    return _fernet().decrypt(enc_key.encode()).decode()


def artifact_dir(connection_id: str) -> Path:
    d = _ARTIFACT_ROOT / str(connection_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_artifact_path(connection_id: str) -> Path:
    """Opaque uuid filename.

    Deliberately NOT a content hash or anything derived from the query/table
    name: a path that can be derived from inside the sandbox is a path that can
    be attempted. Encryption is the real boundary, this is depth.
    """
    return artifact_dir(connection_id) / f"{uuid.uuid4().hex}.db"


# Directory holding pre-installed DuckDB extensions (the Docker image ships
# postgres and httpfs there), shared with postgresql_multi_engine.
EXTENSION_DIR_ENV = "BOW_DUCKDB_EXTENSION_DIR"


class CryptoExtensionUnavailable(duckdb.IOException):
    """DuckDB's httpfs extension, which writing an encrypted artifact needs,
    could not be loaded. Its message names the fix (air-gapped installs)."""


def _load_write_crypto(con: duckdb.DuckDBPyConnection) -> None:
    """Load httpfs, whose OpenSSL backs DuckDB's encrypted writes.

    DuckDB's built-in crypto module can only decrypt: without httpfs, writing
    an encrypted file fails with "read-only crypto module loaded". DuckDB
    would download httpfs on first use, which an air-gapped install cannot.
    Load it from BOW_DUCKDB_EXTENSION_DIR when set (the Docker image ships it
    there), else whatever is installed for this user, and only then try to
    download it.
    """
    extension_dir = os.environ.get(EXTENSION_DIR_ENV)
    try:
        if extension_dir:
            literal = extension_dir.replace("'", "''")
            con.execute(f"SET extension_directory = '{literal}'")
            con.execute("SET autoinstall_known_extensions = false")
            con.execute("LOAD httpfs")
            return
        try:
            con.execute("LOAD httpfs")
        except duckdb.Error:
            con.execute("INSTALL httpfs")
            con.execute("LOAD httpfs")
    except duckdb.Error as exc:
        logger.warning("fast.artifact.httpfs_unavailable", extra={"error": str(exc)})
        raise CryptoExtensionUnavailable(
            "The DuckDB httpfs extension is not available on this server, so cached tables cannot be "
            "written (DuckDB needs it to write encrypted files). Use an image that bundles it, or point "
            f"{EXTENSION_DIR_ENV} at a directory where it is installed."
        ) from None


def connect_encrypted(path: str | Path, key: str, read_only: bool = False):
    """Open an encrypted DuckDB database.

    The key is attached to an in-memory root connection and the artifact is
    ATTACHed, because DuckDB takes ENCRYPTION_KEY as an ATTACH option. A
    writable connection first loads httpfs (see _load_write_crypto); reading
    works with DuckDB's built-in crypto.
    """
    con = duckdb.connect(database=":memory:")
    try:
        if not read_only:
            _load_write_crypto(con)
        ro = ", READ_ONLY" if read_only else ""
        con.execute(
            f"ATTACH '{str(path)}' AS artifact (ENCRYPTION_KEY '{key}'{ro})"
        )
        con.execute("USE artifact")
        return con
    except Exception:
        con.close()
        raise


def delete_artifact(path: Optional[str]) -> None:
    """Best-effort removal of an artifact file."""
    if not path:
        return
    from app.services import storage
    storage.discard(path)
    for candidate in (path, str(path) + ".wal"):
        try:
            os.unlink(candidate)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.warning("fast.artifact.delete_failed", extra={"path": candidate, "error": str(e)})


def artifact_size(path: Optional[str]) -> int:
    if not path:
        return 0
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


@contextmanager
def _try_lock(path: Path):
    """A non-blocking kernel lock on `path`; yields whether it was acquired.

    Keep the inode across releases; process exit releases the kernel lock. Use
    the pinned filelock implementation with no soft-lock fallback: a soft lock
    cannot provide the crash-release guarantee required by artifact maintenance.
    """
    lock = FileLock(
        path,
        preserve_lock_file=True,
        fallback_to_soft=False,
        thread_local=False,
    )
    try:
        lock.acquire(blocking=False)
    except Timeout:
        yield False
        return
    try:
        yield True
    finally:
        lock.release()


def try_refresh_lock(connection_id: str):
    """Coordinate writers/GC across processes sharing the artifact volume."""
    return _try_lock(artifact_dir(connection_id) / ".refresh.lock")


# A refresh waiting for the volume says so with a marker file, touched while
# it waits. A long load that gives the volume up between its windows looks for
# them, so a sibling table's refresh gets in rather than losing every race to
# a holder that re-acquires at once.
_WAITING_PREFIX = ".waiting-"
_WAITING_FRESH_SECONDS = 5.0


def has_waiters(connection_id: str) -> bool:
    """Whether another refresh is currently queued for this connection's volume."""
    now = time.time()
    try:
        for path in artifact_dir(connection_id).iterdir():
            if not path.name.startswith(_WAITING_PREFIX):
                continue
            try:
                if now - path.stat().st_mtime <= _WAITING_FRESH_SECONDS:
                    return True
                path.unlink()       # left behind by a process that died waiting
            except OSError:
                continue
    except OSError:
        return False
    return False


@asynccontextmanager
async def table_lock(connection_id: str, table_id: str):
    """One refresh of a given custom table at a time, across workers.

    Held for the whole run, including the gaps in which a chunked load gives
    the connection's volume lock up — without it a scheduled tick for the same
    table could start a second load beside the first. Queued callers wait.
    """
    path = artifact_dir(connection_id) / f".table-{table_id}.lock"
    delay = 0.05
    while True:
        with _try_lock(path) as acquired:
            if acquired:
                yield
                return
        await asyncio.sleep(delay)
        delay = min(delay * 2, 1.0)


def forget_table_lock(connection_id: str, table_id: str) -> None:
    """Remove a deleted table's lock file, unless a run still holds it."""
    path = artifact_dir(connection_id) / f".table-{table_id}.lock"
    if not path.exists():
        return
    with _try_lock(path) as free:
        if free:
            _unlink_quietly(path)


@asynccontextmanager
async def refresh_lock(connection_id: str, timeout: float | None = None):
    """Serialize refreshes of one connection across workers sharing the volume.

    A refresh is a full scan against the source, so queued callers wait their
    turn (as the in-process lock this replaced did) rather than failing: a
    scheduled tick for a sibling table must run after the current one, not be
    dropped for a whole interval. Waiting backs off exponentially and never
    blocks the event loop. Pass ``timeout`` to bound the wait; expiry raises the
    localized 409 conflict response.
    """
    deadline = None if timeout is None else time.monotonic() + timeout
    delay = 0.05
    marker = None
    try:
        while True:
            with try_refresh_lock(connection_id) as acquired:
                if acquired:
                    if marker is not None:
                        _unlink_quietly(marker)
                        marker = None
                    yield
                    return
            if marker is None:
                marker = artifact_dir(connection_id) / f"{_WAITING_PREFIX}{uuid.uuid4().hex}"
            try:
                marker.touch()
            except OSError:
                pass
            if deadline is None:
                await asyncio.sleep(delay)
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    # Existing localized conflict response; no hard-coded UI message.
                    raise AppError.conflict()
                await asyncio.sleep(min(delay, remaining))
            delay = min(delay * 2, 1.0)
    finally:
        if marker is not None:
            _unlink_quietly(marker)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def protected_paths(references: list[str]) -> set[tuple[str, str]]:
    """Identify referenced artifacts by (connection directory, file name).

    Artifact names are per-connection UUIDs, so this identity is exact without
    depending on the absolute prefix a row was written under. Comparing fully
    resolved paths would treat every served artifact as unreferenced the moment
    the volume is reached from a different mount point or install directory
    (a relocated release, a bind mount), and the sweep would delete them all.
    Each referenced WAL sidecar is protected with its artifact.
    """
    protected: set[tuple[str, str]] = set()
    for ref in references:
        if not ref:
            continue
        path = Path(ref)
        protected.add((path.parent.name, path.name))
        protected.add((path.parent.name, path.name + ".wal"))
    return protected


def prune_unreferenced(connection_id: str, protected: set[tuple[str, str]], before: float) -> dict:
    """Delete only old artifact files; caller must hold the refresh lock.

    Preserve references from *all* rows (including soft-deleted ones), their WAL
    sidecars, recent files, symlinks, and unknown file types. No recursive walk:
    artifact directories are flat and GC must never traverse outside its volume.
    """
    directory = artifact_dir(connection_id)
    deleted = reclaimed = 0
    for path in directory.iterdir():
        try:
            if path.is_symlink() or not path.is_file():
                continue
            if path.suffix not in {".db", ".tmp", ".wal"}:
                continue
            if (directory.name, path.name) in protected:
                continue
            info = path.stat()
            if info.st_mtime >= before:
                continue
            path.unlink()
        except FileNotFoundError:
            continue
        except OSError:
            logger.warning("fast.artifact.prune_failed", extra={"path": str(path)}, exc_info=True)
            continue
        deleted += 1
        reclaimed += info.st_size
    return {"deleted": deleted, "reclaimed_bytes": reclaimed}
