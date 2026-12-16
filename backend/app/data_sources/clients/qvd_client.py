from __future__ import annotations
from app.data_sources.clients.progress import discovery_progress

import asyncio
import errno
import fcntl
import glob
import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from defusedxml import ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
import select as _select_mod
from typing import Callable, Generator, Iterator, List, Optional

import duckdb
import pandas as pd

from app.ai.code_execution.duckdb_guard import check_duckdb_file_query
from app.ai.prompt_formatters import Table, TableColumn, TableFormatter
from app.data_sources.clients.base import Capability, DataSourceClient
from app.data_sources.clients._protected_duckdb import ProtectedDuckDB
from app.data_sources.clients import _duckdb_lockdown as lockdown
from app.data_sources.clients.progress import (
    CancelCheck,
    IndexingCancelled,
    ProgressCallback,
    make_reporter,
)
from app.settings.logging_config import get_logger


logger = get_logger(__name__)

_CACHE_DIR = Path(__file__).resolve().parent.parent.parent.parent / "uploads" / "qvd_cache"


def _cached(path: Path) -> bool:
    """Local Parquet present, fetching it from object storage when another pod
    converted it (keys are content-addressed: hash + mtime + schema version)."""
    from app.services import storage
    return storage.ensure_local(path, fresh=False)


def _publish(path: Path) -> None:
    """Share a fresh conversion with every pod; a failed upload only costs a
    re-conversion elsewhere, so it is logged, not raised."""
    from app.services import storage
    try:
        storage.persist(path)
    except storage.StorageError as e:
        logger.warning("qvd: parquet cache not uploaded to object storage: %s", e)
# Bumped whenever the qvd2parquet converter changes the Parquet schema, so old
# caches are treated as missing and reconverted instead of served stale.
#   v2: temporal columns ($date/$timestamp/$time) emitted as DATE/TIMESTAMP/TIME
#       instead of raw Excel-style serial numbers.
_PARQUET_SCHEMA_VERSION = 2
_HEADER_END_TAG = b"</QvdTableHeader>"
_HEADER_SCAN_LIMIT = 4 * 1024 * 1024

# Resolved once at import. Override with QVD2PARQUET_BIN for dev/test.
# Validate strictly: an env-supplied override must be an absolute path to an
# existing regular file so the binary location can't be swapped to an arbitrary
# program (Snyk python/CommandInjection — env input flowing into subprocess.run).
def _resolve_qvd2parquet_bin() -> str:
    override = os.environ.get("QVD2PARQUET_BIN")
    if override:
        if not re.fullmatch(r"[A-Za-z0-9_./\-]+", override) or not os.path.isabs(override):
            raise RuntimeError(
                f"QVD2PARQUET_BIN must be an absolute path with no shell metacharacters: {override!r}"
            )
        resolved = os.path.realpath(override)
        if not os.path.isfile(resolved):
            raise RuntimeError(f"QVD2PARQUET_BIN points to a non-existent file: {override!r}")
        return resolved
    return shutil.which("qvd2parquet") or "/usr/local/bin/qvd2parquet"


_QVD2PARQUET_BIN = _resolve_qvd2parquet_bin()

# Per-cache-path lock so concurrent threads (connect() calls) don't race writing
# the same .parquet.tmp file. Keyed by the final cache_path (Path).
_PARSE_LOCKS: dict[Path, threading.Lock] = {}
_PARSE_LOCKS_MUTEX = threading.Lock()

# The thread lock above and _INFLIGHT below only cover one process. Every
# worker on a host shares _CACHE_DIR, so a kernel lock on one host-wide lock
# file lets a single QVD converter run per host: without it, a scheduled warmup
# in one worker launched a second converter on a QVD a manual reindex in another
# worker was still converting, and the two exhausted the host's memory.
_CONVERT_LOCK_NAME = "convert.lock"
_CONVERT_LOCK_POLL_S = 0.25
# How often a worker waiting for the lock reports that it is waiting, so the
# run shows activity instead of looking stuck.
_CONVERT_WAIT_REPORT_S = 5.0


def _part_bytes() -> int:
    """Target Parquet size of one resumable part (see qvd2parquet --parts-dir).
    A crash loses at most about this much converted output."""
    raw = os.environ.get("BOW_QVD_PART_BYTES", "")
    try:
        value = int(raw) if raw else 256 * 1024 * 1024
    except ValueError:
        value = 256 * 1024 * 1024
    return value if value > 0 else 256 * 1024 * 1024


def _parse_max_rows(value) -> Optional[int]:
    """The connection's ``max_rows`` setting: None (load every row) when unset
    or blank, else a whole number of at least 1. Anything else is a config
    error, raised rather than ignored: an ignored cap would load the whole file,
    which is what the setting exists to avoid."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("max_rows must be a whole number of at least 1")
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace("_", "")
        if not text:
            return None
        if not text.isdigit():
            raise ValueError("max_rows must be a whole number of at least 1")
        value = int(text)
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError("max_rows must be a whole number of at least 1")
        value = int(value)
    elif not isinstance(value, int):
        raise ValueError("max_rows must be a whole number of at least 1")
    if value < 1:
        raise ValueError("max_rows must be a whole number of at least 1")
    return value


# Header row counts by (path, mtime, size): the cache key of a capped
# connection depends on whether a file has more rows than the cap, and the
# query path builds that key for every file on every query.
_RECORD_COUNTS: dict[tuple[str, int, int], int] = {}
_RECORD_COUNTS_MAX = 4096


def _read_record_count(abs_path: str) -> Optional[int]:
    """The row count the QVD header states (<NoOfRecords>), or None when the
    header does not give one: no such tag, a header longer than the scan
    limit, or XML that does not parse. A file that cannot be read raises
    OSError: "could not read" is not "has no count", and must not be taken
    for a small file."""
    with open(abs_path, "rb") as f:
        buf = f.read(_HEADER_SCAN_LIMIT)
    idx = buf.find(_HEADER_END_TAG)
    if idx == -1:
        return None
    try:
        root = ET.fromstring(buf[: idx + len(_HEADER_END_TAG)].decode("utf-8", errors="replace"))
    except Exception:
        return None
    text = root.findtext("NoOfRecords")
    return int(text) if text and text.strip().isdigit() else None


def _record_count(abs_path: str) -> Optional[int]:
    """`_read_record_count`, remembered per (path, mtime, size). A failed read
    raises and is not remembered, so the next call reads the file again."""
    st = os.stat(abs_path)
    key = (abs_path, st.st_mtime_ns, st.st_size)
    if key not in _RECORD_COUNTS:
        count = _read_record_count(abs_path)
        if len(_RECORD_COUNTS) >= _RECORD_COUNTS_MAX:
            _RECORD_COUNTS.clear()
        _RECORD_COUNTS[key] = count
    return _RECORD_COUNTS[key]


def _applied_cap(abs_path: str, max_rows: Optional[int]) -> Optional[int]:
    """The cap this file converts under: ``max_rows`` when the file has more
    rows than that, else None (the file loads whole, under the same cache as
    with no cap, so small files are never converted twice).

    A file whose header gives no row count converts under the cap too: the
    converter reads the real count and keeps at most ``max_rows`` rows.
    Loading it whole because its size is unknown is what the cap is there to
    prevent."""
    if max_rows is None:
        return None
    count = _record_count(abs_path)
    if count is None:
        return max_rows
    return max_rows if count > max_rows else None


_CACHE_NAME_RE = re.compile(r"^[0-9a-f]{16}_(\d+)_v(\d+)(?:_first(\d+))?\.parquet$")


def _cache_rows(name: str) -> str:
    """Which rows a cache file holds, from its name: the `<N>` of
    `_first<N>`, or "" for the whole file."""
    m = _CACHE_NAME_RE.match(name)
    return (m.group(3) or "") if m else ""


def _cache_source_mtime(name: str) -> Optional[str]:
    """The source file's mtime a cache file was converted from, from its name."""
    m = _CACHE_NAME_RE.match(name)
    return m.group(1) if m else None


# A cache holding other rows of the same file (the whole file next to a
# `_first<N>`, or another N) may belong to a second connection on that file
# with a different cap, so a conversion does not delete it. Each warm marks the
# cache it uses (`aensure_warm`); one no warm has used for this long belongs to
# nobody (the cap was changed) and is removed. The scheduled warmup runs hourly.
_OTHER_ROWS_GRACE_S = 24 * 3600


def _drop_superseded(file_hash: str, keep: Path) -> None:
    """Remove this file's caches that `keep` replaces: every other cache
    holding the same rows (an older source version, an older schema), and
    caches holding other rows once unused for `_OTHER_ROWS_GRACE_S`."""
    from app.services import storage
    keep_rows = _cache_rows(keep.name)
    now = time.time()
    for old in _CACHE_DIR.glob(f"{file_hash}_*.parquet"):
        if old == keep:
            continue
        if _cache_rows(old.name) != keep_rows:
            try:
                if now - old.stat().st_mtime <= _OTHER_ROWS_GRACE_S:
                    continue
            except OSError:
                continue
        try:
            old.unlink()
        except OSError:
            pass
        storage.discard(old)


# Abandoned parts directories (a QVD that changed or a connection that was
# removed before its conversion finished) are pruned after this long.
_PARTS_MAX_AGE_S = 7 * 24 * 3600


@contextmanager
def _convert_lock(
    *,
    cancel_check: Optional[CancelCheck] = None,
    on_wait: Optional[Callable[[], None]] = None,
) -> Iterator[int]:
    """Hold the host-wide QVD conversion lock; yields its file descriptor.

    Waits while another process converts, polling `cancel_check` and calling
    `on_wait` every few seconds (so a waiting run reports activity). Pass the
    descriptor to the converter (`pass_fds`): the lock then lasts while either
    this process or the converter is alive, so a worker that dies mid-convert
    cannot let another worker start a second converter next to the orphan.
    Released by closing, never by LOCK_UN, which would drop it for the child too.
    """
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(_CACHE_DIR / _CONVERT_LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        waited = False
        last_report = float("-inf")
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                    raise
            if not waited:
                waited = True
                logger.info("qvd.convert.wait_other_converter")
            if on_wait is not None and time.monotonic() - last_report >= _CONVERT_WAIT_REPORT_S:
                last_report = time.monotonic()
                on_wait()
            if cancel_check is not None and cancel_check():
                raise IndexingCancelled("QVD conversion cancelled while waiting for another converter")
            time.sleep(_CONVERT_LOCK_POLL_S)
        yield fd
    finally:
        os.close(fd)


def _prune_abandoned_parts(file_hash: str, *, keep: Path) -> None:
    """Remove parts directories nobody will resume: this file's parts for an
    older source version or another row cap, and any parts untouched for
    `_PARTS_MAX_AGE_S`. Call while holding the conversion lock (nothing else
    is writing parts).

    Parts for another cap go at once, unlike finished caches
    (`_drop_superseded`): they are what a whole-file conversion that filled
    the disk leaves behind, and the capped conversion an admin starts next
    needs that space. A second connection on the same file with another cap
    only loses the progress of an interrupted conversion."""
    now = time.time()
    for parts in _CACHE_DIR.glob("*.parts"):
        if parts == keep or not parts.is_dir():
            continue
        try:
            stale = parts.name.startswith(f"{file_hash}_") or now - parts.stat().st_mtime > _PARTS_MAX_AGE_S
        except OSError:
            continue
        if stale:
            shutil.rmtree(parts, ignore_errors=True)


# Cross-instance coordination for warmup. Same (abspath, mtime) → one parse.
# Lazily initialized on first use so we bind to the running event loop.
_INFLIGHT: dict[Path, "asyncio.Task[Path]"] = {}
_INFLIGHT_LOCK: asyncio.Lock | None = None
_WARMUP_SEMAPHORE: asyncio.Semaphore | None = None


def _get_inflight_lock() -> asyncio.Lock:
    global _INFLIGHT_LOCK
    if _INFLIGHT_LOCK is None:
        _INFLIGHT_LOCK = asyncio.Lock()
    return _INFLIGHT_LOCK


def _get_warmup_semaphore() -> asyncio.Semaphore:
    # qvd2parquet streams; RAM bounded by symbol tables + chunk buffer.
    # We still cap concurrency at 1 per pod since parse is disk+CPU bound
    # and parallel warmups would just thrash each other.
    global _WARMUP_SEMAPHORE
    if _WARMUP_SEMAPHORE is None:
        _WARMUP_SEMAPHORE = asyncio.Semaphore(1)
    return _WARMUP_SEMAPHORE


_APP_EXT = ".qvf"


def _patterns_may_match_apps(patterns: List[str]) -> bool:
    """Whether a file-path setting can match Qlik app (.qvf) files: a pattern
    naming .qvf, or one not pinned to the .qvd extension (``/data/qlik/**``)."""
    for p in patterns:
        low = p.strip().lower()
        if not low:
            continue
        if low.endswith(_APP_EXT) or not low.endswith(".qvd"):
            return True
    return False


def _split_patterns(raw) -> List[str]:
    return [p.strip() for p in str(raw or "").splitlines() if p.strip()]


class QVDClient(ProtectedDuckDB, DataSourceClient):
    """Read QVD (QlikView Data) files and query them via SQL using DuckDB.

    The same paths may also match Qlik Sense app files (.qvf). Those are the
    apps' definitions — load script, data model, master measures and
    dimensions, sheets — not data, so they are served as readable files
    (list_files / read_file / grep_files / search_files, rendered by
    ``_bi_file_text``) next to the QVD tables. The agent reads how a measure
    is defined in the app, then queries the QVD tables for the numbers.
    """

    # DuckDB SQL underneath: '' is the only quote escape (sqlglot duckdb
    # tokenizer).
    sql_literal_style = "standard"

    # Listing the apps is a local glob: always live, never the cached catalog
    # (whose rows are this connection's QVD tables, not its apps).
    cheap_live_listing = True

    # Class level: everything a QVD connection can serve. An instance whose
    # paths cannot match a .qvf narrows to QUERY (see __init__ and
    # capabilities_for_config), so a plain QVD folder offers no file tools.
    capabilities = {
        Capability.QUERY,
        Capability.LIST_FILES,
        Capability.READ_FILE,
        Capability.SEARCH_FILES,
        Capability.GREP_FILES,
    }

    @classmethod
    def capabilities_for_config(cls, config) -> set:
        if isinstance(config, str):
            try:
                import json as _json
                config = _json.loads(config)
            except ValueError:
                config = {}
        patterns = _split_patterns((config or {}).get("file_paths"))
        return set(cls.capabilities) if _patterns_may_match_apps(patterns) else {Capability.QUERY}

    def __init__(self, file_paths: str, max_rows=None):
        """
        Args:
            file_paths: Newline-separated list of file paths or glob patterns.
                        e.g., "/data/*.qvd" or "/data/Sales.qvd\n/data/Products.qvd"
            max_rows: Optional cap: a QVD with more rows than this loads only
                      its first ``max_rows`` rows (in file order). Files at or
                      under the cap load whole.
        """
        self.max_rows: Optional[int] = _parse_max_rows(max_rows)
        self.file_paths_raw = file_paths or ""
        self.patterns: List[str] = [
            p.strip() for p in self.file_paths_raw.splitlines() if p.strip()
        ]
        self._table_map: dict[str, str] = {}
        if not _patterns_may_match_apps(self.patterns):
            self.capabilities = {Capability.QUERY}

    def _resolve_files(self) -> List[str]:
        """Expand glob patterns to actual file paths."""
        return self._resolve_by_ext(".qvd")

    def _resolve_app_files(self) -> List[str]:
        """Qlik Sense app files (.qvf) the patterns match — readable as
        outlines, never queried."""
        return self._resolve_by_ext(_APP_EXT)

    def _resolve_by_ext(self, ext: str) -> List[str]:
        files = []
        for pattern in self.patterns:
            matched = glob.glob(pattern, recursive=True)
            files.extend([f for f in matched if f.lower().endswith(ext) and os.path.isfile(f)])
        return lockdown.filter_files(sorted(set(files)), "qvd", lockdown.organization_of(self))

    # ------------------------------------------------------------------
    # Qlik app files (.qvf) as readable files
    # ------------------------------------------------------------------

    def _app_entry(self, path: str) -> dict:
        import mimetypes as _mt
        from datetime import datetime, timezone

        st = os.stat(path)
        return {
            "id": path,
            "name": os.path.basename(path),
            "path": path,
            "mime_type": _mt.guess_type(path)[0] or "application/octet-stream",
            "size": st.st_size,
            "modified_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
            "is_folder": False,
            "web_url": Path(path).as_uri(),
        }

    def _resolve_app(self, file_id: str) -> str:
        """The configured .qvf a file id names. An id is the file's absolute
        path as list_files gave it; a bare file name is accepted when it names
        exactly one app. Anything else — a path outside the patterns, a .qvd,
        a file the lockdown policy refuses — is refused."""
        from app.data_sources.clients._file_source_common import GlobScopeError

        apps = self._resolve_app_files()
        fid = str(file_id or "").strip()
        if not fid:
            raise GlobScopeError("No file id given.")
        real = os.path.realpath(fid) if os.path.isabs(fid) else None
        for a in apps:
            if fid == a or (real and os.path.realpath(a) == real):
                return a
        by_name = [a for a in apps if os.path.basename(a) == os.path.basename(fid)]
        if len(by_name) == 1 and "/" not in fid and "\\" not in fid:
            return by_name[0]
        raise GlobScopeError(
            f"'{file_id}' is not one of this connection's Qlik app (.qvf) files. "
            "Use list_files to see them; .qvd files are tables — query them with SQL."
        )

    def list_files(self, folder_id: Optional[str] = None, recursive: Optional[bool] = None, **_) -> List[dict]:
        """The Qlik app (.qvf) files the connection's paths match. Flat: the
        paths are globs, not one folder tree, so folder_id is ignored."""
        out = []
        for path in self._resolve_app_files():
            try:
                out.append(self._app_entry(path))
            except OSError:
                continue
        return out

    def read_file(self, file_id: str, **_) -> str:
        """Outline of one Qlik app: load script, data model, master items,
        variables, sheets (see ``_bi_file_text``)."""
        from app.data_sources.clients._document_text import extract_document_text

        path = self._resolve_app(file_id)
        text = extract_document_text(path, os.path.basename(path))
        if not text:
            raise ValueError(
                f"Could not read the Qlik app definitions in {os.path.basename(path)} "
                "(the file may be damaged or not a Qlik Sense app)."
            )
        return text

    def read_raw_bytes(self, file_id: str, *, max_bytes: Optional[int] = None):
        from app.data_sources.clients._file_source_common import FileTooLargeError

        path = self._resolve_app(file_id)
        size = os.path.getsize(path)
        if max_bytes and size > max_bytes:
            raise FileTooLargeError(
                f"{os.path.basename(path)} is {size / 1024 / 1024:.1f} MB, over the "
                f"{max_bytes / 1024 / 1024:.0f} MB limit."
            )
        with open(path, "rb") as fh:
            return fh.read(), os.path.basename(path), "application/octet-stream"

    def _app_text(self, path: str) -> str:
        from app.data_sources.clients._document_text import extract_document_text
        return extract_document_text(path, os.path.basename(path))

    def search_files(self, query: str, max_results: int = 200, content: bool = True, **_) -> List[dict]:
        """Qlik apps whose name — or, with ``content``, outline — contains
        ``query`` (case-insensitive)."""
        q = (query or "").strip().casefold()
        if not q:
            return []
        hits = []
        for path in self._resolve_app_files():
            matched = q in os.path.basename(path).casefold()
            if not matched and content:
                matched = q in self._app_text(path).casefold()
            if matched:
                hits.append(self._app_entry(path))
                if len(hits) >= max_results:
                    break
        return hits

    def grep_files(
        self,
        pattern: str,
        *,
        is_regex: bool = True,
        ignore_case: bool = False,
        file_ids: Optional[List[str]] = None,
        name_pattern: Optional[str] = None,
        before: int = 0,
        after: int = 0,
        max_matches: int = 100,
        max_matches_per_file: int = 50,
        max_files: int = 500,
        max_bytes_per_file: Optional[int] = None,
        cursor: Optional[str] = None,
        time_budget_seconds: float = 60.0,
        **_,
    ) -> dict:
        """Line grep over the Qlik apps' outlines (the text read_file
        returns), so a hit's line is a whole definition:
        ``measure "Sales $" = Sum(SalesAmount)``."""
        import fnmatch

        from app.data_sources.clients._file_source_common import GlobScopeError
        from app.data_sources.clients._grep_common import (
            DEFAULT_MAX_BYTES_PER_FILE,
            SKIP_ACCESS_DENIED,
            run_grep_sweep,
        )

        candidates: List[dict] = []
        if file_ids:
            for fid in file_ids:
                try:
                    path = self._resolve_app(fid)
                    candidates.append({"id": path, "path": path})
                except GlobScopeError:
                    candidates.append({"id": str(fid), "skip_reason": SKIP_ACCESS_DENIED})
        else:
            pat = (name_pattern or "").strip().lower()
            for path in self._resolve_app_files():
                if pat and not (fnmatch.fnmatch(os.path.basename(path).lower(), pat)
                                or fnmatch.fnmatch(path.lower(), pat)):
                    continue
                candidates.append({"id": path, "path": path})

        scope_key = "|".join([
            "qvd-apps", "\n".join(self.patterns), str(name_pattern or ""),
            ",".join(sorted(str(f) for f in (file_ids or []))),
            pattern, str(bool(is_regex)), str(bool(ignore_case)),
        ])
        return run_grep_sweep(
            candidates=candidates,
            read_bytes=lambda e: self._app_text(e["id"]).encode("utf-8"),
            pattern=pattern,
            is_regex=is_regex,
            ignore_case=ignore_case,
            before=before,
            after=after,
            max_matches=max_matches,
            max_matches_per_file=max_matches_per_file,
            max_files=max_files,
            max_bytes_per_file=int(max_bytes_per_file) if max_bytes_per_file else DEFAULT_MAX_BYTES_PER_FILE,
            scope_key=scope_key,
            cursor=cursor,
            time_budget_seconds=time_budget_seconds,
        )

    def _safe_table_name(self, filepath: str, used: set[str]) -> str:
        """Generate a safe table name from filepath."""
        basename = os.path.splitext(os.path.basename(filepath))[0]
        name = re.sub(r"[^a-zA-Z0-9_]+", "_", basename).strip("_").lower() or "table"
        original = name
        i = 1
        while name in used:
            i += 1
            name = f"{original}_{i}"
        used.add(name)
        return name

    @staticmethod
    def _infer_duckdb_type(tags: List[str]) -> str:
        """Map QVD <Tags> to the DuckDB type the Parquet cache will expose."""
        s = set(tags)
        if "$timestamp" in s:
            return "TIMESTAMP"
        if "$date" in s:
            return "DATE"
        if "$integer" in s:
            return "BIGINT"
        if "$numeric" in s:
            return "DOUBLE"
        return "VARCHAR"

    @classmethod
    def _read_qvd_header(cls, filepath: str) -> List[tuple[str, str]]:
        """Parse QVD XML header without loading data. Returns [(field_name, duckdb_type), ...]."""
        with open(filepath, "rb") as f:
            buf = f.read(_HEADER_SCAN_LIMIT)
        idx = buf.find(_HEADER_END_TAG)
        if idx == -1:
            raise RuntimeError(f"Not a valid QVD file (header not found): {filepath}")
        xml_str = buf[: idx + len(_HEADER_END_TAG)].decode("utf-8", errors="replace")
        root = ET.fromstring(xml_str)
        fields: List[tuple[str, str]] = []
        for fd in root.findall("./Fields/QvdFieldHeader"):
            name = (fd.findtext("FieldName") or "").strip()
            tags = [t.text for t in fd.findall("./Tags/String") if t.text]
            if name:
                fields.append((name, cls._infer_duckdb_type(tags)))
        return fields

    @classmethod
    def _read_qvd_record_count(cls, filepath: str) -> int:
        """Parse the row count from the QVD XML header (<NoOfRecords>) without
        loading data. Returns 0 when the tag is absent or unparseable — callers
        treat 0 as "unknown total" and fall back to an indeterminate bar.
        """
        try:
            return _read_record_count(filepath) or 0
        except Exception:
            return 0

    @classmethod
    def _describe_parquet(cls, parquet_path: Path) -> List[tuple[str, str]]:
        """Ground-truth schema from DuckDB over the cached Parquet."""
        con = duckdb.connect(database=":memory:")
        try:
            path_sql = str(parquet_path).replace("'", "''")
            rows = con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{path_sql}')"
            ).fetchall()
            return [(r[0], cls._normalize_duckdb_type(str(r[1]))) for r in rows]
        finally:
            con.close()

    @staticmethod
    def _normalize_duckdb_type(dtype: str) -> str:
        """Strip precision suffix so TIMESTAMP_NS/_MS/_S display as TIMESTAMP."""
        if dtype.startswith("TIMESTAMP_"):
            return "TIMESTAMP"
        return dtype

    @staticmethod
    def _cache_key(filepath: str, max_rows: Optional[int] = None) -> tuple[str, Path]:
        """Return (file_hash, cache_path) for the given QVD file + its current mtime.

        A file the cap cuts (more rows than `max_rows`) gets its own cache,
        `<hash>_<mtime>_v<schema>_first<N>.parquet`, so the first-N rows and
        the whole file are never served for each other. A file the cap does
        not cut keeps the plain name.
        """
        abs_path = os.path.realpath(filepath)
        file_hash = hashlib.sha256(abs_path.encode("utf-8")).hexdigest()[:16]
        mtime_ns = os.stat(abs_path).st_mtime_ns
        cap = _applied_cap(abs_path, max_rows)
        suffix = f"_first{cap}" if cap is not None else ""
        return file_hash, _CACHE_DIR / f"{file_hash}_{mtime_ns}_v{_PARQUET_SCHEMA_VERSION}{suffix}.parquet"

    def _key(self, filepath: str) -> tuple[str, Path]:
        """`_cache_key` under this connection's row cap."""
        return self._cache_key(filepath, self.max_rows)

    def _applied_cap(self, filepath: str) -> Optional[int]:
        """The row cap that cuts this file, or None when it loads whole."""
        return _applied_cap(os.path.realpath(filepath), self.max_rows)

    @staticmethod
    def _find_any_parquet(file_hash: str, cache_path: Optional[Path] = None) -> Path | None:
        """Return the newest complete parquet for this file hash, any mtime.
        Scoped to the current schema version so a stale (source changed) cache is
        still served, but a parquet written by an older converter schema is not.

        With `cache_path` (the cache the connection wants now), a cache holding
        the same rows (the same `_first<N>` cap, or none) comes first. Failing
        that, a cache of an *older source version* holding other rows is
        served: the file grew past the cap or shrank under it, and the table
        stays readable from what it was until the new conversion finishes.
        Of several such caches (other connections on the file, with other
        caps) the one holding the most rows is taken, the whole file first:
        the nearest to what this connection had. A cache of the *current*
        source version holding other rows is never served: that is the whole
        file standing in for its first N rows (or the reverse) after a cap
        change.
        """
        def newest(paths) -> Path | None:
            dated = []
            for p in paths:
                try:
                    dated.append((p.stat().st_mtime, p))
                except OSError:
                    pass
            return max(dated, key=lambda d: d[0])[1] if dated else None

        candidates = list(_CACHE_DIR.glob(f"{file_hash}_*_v{_PARQUET_SCHEMA_VERSION}*.parquet"))
        if cache_path is None:
            return newest(candidates)
        rows, source = _cache_rows(cache_path.name), _cache_source_mtime(cache_path.name)
        same = newest(p for p in candidates if _cache_rows(p.name) == rows)
        if same is not None:
            return same
        older = [
            p for p in candidates
            if _cache_rows(p.name) != rows and _cache_source_mtime(p.name) != source
        ]
        if not older:
            return None
        most = max(float("inf") if not _cache_rows(p.name) else int(_cache_rows(p.name)) for p in older)
        return newest(
            p for p in older
            if (float("inf") if not _cache_rows(p.name) else int(_cache_rows(p.name))) == most
        )

    @staticmethod
    def _parts_dir(cache_path: Path) -> Path:
        """Where the resumable parts for this cache file are kept until merged:
        `<hash>_<mtime>_v<schema>[_first<N>].parts/`, so a changed source or
        cap gets new parts."""
        return cache_path.with_suffix(".parts")

    # Machine-parseable progress line the Rust converter writes to stderr:
    #   "qvd2parquet: progress <done_rows> <total_rows>"
    _PROGRESS_RE = re.compile(r"progress\s+(\d+)\s+(\d+)")
    # Resumable runs (--parts-dir) also write, once a part is durable:
    #   "qvd2parquet: part <index> <start_row> <end_row> <bytes>"
    # and when they start, what an earlier attempt left:
    #   "qvd2parquet: resume <start_row> <parts_kept> <total_rows>"
    _PART_RE = re.compile(r"qvd2parquet: part\s+\d+\s+\d+\s+(\d+)\s+\d+")
    _RESUME_RE = re.compile(r"qvd2parquet: resume\s+(\d+)\s+\d+\s+(\d+)")

    def _saved_rows(self, line: str) -> Optional[tuple[int, Optional[int]]]:
        """(saved_rows, total_rows or None) from a part/resume line."""
        m = self._RESUME_RE.search(line)
        if m:
            return int(m.group(1)), int(m.group(2))
        m = self._PART_RE.search(line)
        if m:
            return int(m.group(1)), None
        return None

    def convert_to_parquet(
        self,
        filepath: str,
        tmp_path: Path,
        *,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[CancelCheck] = None,
        timeout: float = 3600.0,
        lock_fd: Optional[int] = None,
        parts_dir: Optional[Path] = None,
        saved_cb: Optional[Callable[[int, int], None]] = None,
        max_rows: Optional[int] = None,
    ) -> str:
        """Run qvd2parquet as a child process, streaming its stderr so we can
        (a) forward row-level progress to `progress_cb(done_rows, total_rows)`
        and (b) kill it promptly when `cancel_check()` flips to True.

        `lock_fd` (from `_convert_lock`) is inherited by the converter so the
        host-wide conversion lock outlives this process while the child runs.

        With `parts_dir`, the converter writes resumable parts there (kept on
        cancel, timeout or failure, so the next attempt continues from them)
        and `saved_cb(saved_rows, total_rows)` hears how many rows are durably
        saved: once when the run starts (what an earlier attempt left) and
        after each part.

        With `max_rows`, only the first `max_rows` rows are converted, and
        progress totals count those rows.

        Returns the collected stderr text. Raises RuntimeError on non-zero exit
        or timeout, and IndexingCancelled when cancelled mid-convert.
        """
        cmd = [_QVD2PARQUET_BIN, filepath, str(tmp_path)]
        if max_rows is not None:
            cmd += ["--max-rows", str(int(max_rows))]
        if parts_dir is not None:
            cmd += ["--parts-dir", str(parts_dir), "--part-bytes", str(_part_bytes())]
        try:
            proc = subprocess.Popen(
                cmd,
                pass_fds=(lock_fd,) if lock_fd is not None else (),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except FileNotFoundError as exc:
            raise RuntimeError(
                f"qvd2parquet binary not found at {_QVD2PARQUET_BIN}. "
                "Set QVD2PARQUET_BIN or install the binary at /usr/local/bin/qvd2parquet."
            ) from exc

        stderr_lines: list[str] = []
        deadline = time.perf_counter() + timeout
        cancelled = False
        try:
            # Poll stderr with a short timeout so we still notice a cancel
            # request even while the converter is churning a slow chunk.
            while True:
                if cancel_check is not None and cancel_check():
                    cancelled = True
                    break
                if time.perf_counter() > deadline:
                    proc.kill()
                    proc.wait(timeout=10)
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise RuntimeError(
                        f"qvd2parquet timed out after {timeout}s on {filepath}"
                    )
                ready, _, _ = _select_mod.select([proc.stderr], [], [], 0.25)
                if ready:
                    line = proc.stderr.readline()
                    if line == "":
                        break  # EOF — process is finishing
                    stderr_lines.append(line)
                    if progress_cb is not None:
                        m = self._PROGRESS_RE.search(line)
                        if m:
                            try:
                                progress_cb(int(m.group(1)), int(m.group(2)))
                            except Exception:
                                pass
                    if saved_cb is not None:
                        saved = self._saved_rows(line)
                        if saved is not None:
                            try:
                                saved_cb(*saved)
                            except Exception:
                                pass
                elif proc.poll() is not None:
                    # No pending output and the process has exited — drain and stop.
                    rest = proc.stderr.read()
                    if rest:
                        stderr_lines.append(rest)
                    break
        finally:
            if proc.stderr is not None:
                try:
                    proc.stderr.close()
                except Exception:
                    pass

        if cancelled:
            proc.kill()
            try:
                proc.wait(timeout=10)
            except Exception:
                pass
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise IndexingCancelled(f"QVD conversion cancelled: {filepath}")

        returncode = proc.wait()
        stderr = "".join(stderr_lines)
        if returncode != 0:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise RuntimeError(
                f"qvd2parquet failed on {filepath}: exit={returncode} "
                f"stderr={stderr.strip()!r}"
            )
        return stderr

    def _ensure_parquet(
        self,
        filepath: str,
        *,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[CancelCheck] = None,
        wait_cb: Optional[Callable[[], None]] = None,
        saved_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Path:
        """Return cached Parquet path, parsing QVD if cache is stale/missing.
        Only called from the scheduled/indexing warmup path — never from the hot
        query path.

        `progress_cb(done_rows, total_rows)` receives streamed conversion
        progress; `cancel_check` is polled so a long convert can be stopped.
        `wait_cb()` is called every few seconds while another worker holds the
        host's conversion lock; `saved_cb(saved_rows, total_rows)` hears how
        many rows are durably saved in resumable parts.

        The conversion writes resumable parts into `<cache>.parts/` and splices
        them into the cache file at the end. An interrupted attempt (crash,
        cancel, timeout) leaves its parts, and the next attempt for the same
        source version continues from the first missing one.

        A connection with a row cap converts only the first `max_rows` rows of
        a file that has more, into that cap's own cache file.
        """
        file_hash, cache_path = self._key(filepath)
        cap = self._applied_cap(filepath)
        if _cached(cache_path):
            return cache_path

        with _PARSE_LOCKS_MUTEX:
            lock = _PARSE_LOCKS.setdefault(cache_path, threading.Lock())

        with lock, _convert_lock(cancel_check=cancel_check, on_wait=wait_cb) as lock_fd:
            # Re-check after acquiring: another thread or worker on this host
            # (or another pod, via object storage) may have finished the parse.
            if _cached(cache_path):
                return cache_path

            # Only the lock holder converts, so any temporary file left here
            # belongs to an attempt that died: reclaim its disk space.
            for stale in _CACHE_DIR.glob("*.tmp"):
                try:
                    stale.unlink()
                except OSError:
                    pass
            _prune_abandoned_parts(file_hash, keep=self._parts_dir(cache_path))
            # A unique name per attempt: no two attempts ever share an output.
            tmp_path = cache_path.with_name(
                f"{cache_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            parts_dir = self._parts_dir(cache_path)
            t_conv = time.perf_counter()
            logger.info(
                "qvd.convert.start",
                extra={
                    "qvd_file": filepath,
                    "qvd_tmp": str(tmp_path),
                    "qvd_parts": str(parts_dir),
                    "qvd_max_rows": cap,
                    "qvd_bin": _QVD2PARQUET_BIN,
                },
            )
            # Streaming QVD → Parquet via standalone Rust binary. Bounded RAM
            # (symbol tables + ~64K-row chunk buffer) vs the in-process qvdrs
            # wheel which materialized the full table (~13× file size, OOM on 4GB+).
            stderr = self.convert_to_parquet(
                filepath, tmp_path, progress_cb=progress_cb, cancel_check=cancel_check,
                lock_fd=lock_fd, parts_dir=parts_dir, saved_cb=saved_cb,
                max_rows=cap,
            )

            try:
                parquet_bytes = tmp_path.stat().st_size
            except OSError:
                parquet_bytes = -1
            logger.info(
                "qvd.convert.done",
                extra={
                    "qvd_file": filepath,
                    "qvd_parquet_bytes": parquet_bytes,
                    "qvd_stderr": stderr.strip() or None,
                    "qvd_elapsed_s": round(time.perf_counter() - t_conv, 2),
                },
            )
            os.replace(tmp_path, cache_path)
            _publish(cache_path)
            # The parts are spliced into the cache file; they are only needed
            # until it is in place.
            shutil.rmtree(parts_dir, ignore_errors=True)

        _drop_superseded(file_hash, cache_path)
        return cache_path

    async def _warm_one(
        self,
        filepath: str,
        *,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[CancelCheck] = None,
        wait_cb: Optional[Callable[[], None]] = None,
        saved_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Path:
        """Parse one QVD to Parquet under the pod-wide warmup semaphore."""
        sem = _get_warmup_semaphore()
        async with sem:
            _, cache_path = self._key(filepath)
            if await asyncio.to_thread(_cached, cache_path):
                logger.debug(
                    "qvd.warm.already_fresh",
                    extra={"qvd_file": filepath, "qvd_cache": str(cache_path)},
                )
                return cache_path
            try:
                size = os.path.getsize(filepath)
            except OSError:
                size = -1
            t0 = time.perf_counter()
            logger.info(
                "qvd.warm.start",
                extra={"qvd_file": filepath, "qvd_bytes": size},
            )
            try:
                result = await asyncio.to_thread(
                    self._ensure_parquet, filepath,
                    progress_cb=progress_cb, cancel_check=cancel_check,
                    wait_cb=wait_cb, saved_cb=saved_cb,
                )
            except IndexingCancelled:
                logger.info("qvd.warm.cancelled", extra={"qvd_file": filepath})
                raise
            except Exception as exc:
                logger.exception(
                    "qvd.warm.failed",
                    extra={
                        "qvd_file": filepath,
                        "qvd_elapsed_s": round(time.perf_counter() - t0, 2),
                        "qvd_error": str(exc),
                    },
                )
                raise
            logger.info(
                "qvd.warm.done",
                extra={
                    "qvd_file": filepath,
                    "qvd_cache": str(result),
                    "qvd_elapsed_s": round(time.perf_counter() - t0, 2),
                },
            )
            return result

    async def aensure_warm(
        self,
        filepath: str,
        *,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[CancelCheck] = None,
        wait_cb: Optional[Callable[[], None]] = None,
        saved_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Path:
        """
        Ensure the Parquet cache for `filepath` is populated.
        Deduplicates in-flight parses by (abspath, mtime) so concurrent callers
        share one parse task.
        """
        file_hash, cache_path = self._key(filepath)
        if await asyncio.to_thread(_cached, cache_path):
            # Mark the cache as in use, then drop what nobody uses any more
            # (see _OTHER_ROWS_GRACE_S).
            try:
                os.utime(cache_path)
            except OSError:
                pass
            await asyncio.to_thread(_drop_superseded, file_hash, cache_path)
            return cache_path

        lock = _get_inflight_lock()
        async with lock:
            task = _INFLIGHT.get(cache_path)
            if task is None or task.done():
                task = asyncio.create_task(
                    self._warm_one(
                        filepath, progress_cb=progress_cb, cancel_check=cancel_check,
                        wait_cb=wait_cb, saved_cb=saved_cb,
                    )
                )
                _INFLIGHT[cache_path] = task

                def _cleanup(t: "asyncio.Task[Path]", key: Path = cache_path) -> None:
                    # Only drop the entry if it's still ours (mtime may have moved on).
                    if _INFLIGHT.get(key) is t:
                        _INFLIGHT.pop(key, None)

                task.add_done_callback(_cleanup)
            else:
                logger.debug(
                    "qvd.warm.dedup",
                    extra={"qvd_file": filepath, "qvd_cache": str(cache_path)},
                )
        return await task

    async def awarm_all(
        self,
        progress_callback: Optional[ProgressCallback] = None,
        cancel_check: Optional[CancelCheck] = None,
    ) -> List[Path]:
        """Warm every resolved QVD file. Errors on individual files are logged, not raised.

        When `progress_callback` is set, reports a "converting" phase whose
        done/total are *rows* across all files, so a single multi-GB file still
        moves the bar (the Rust converter streams per-chunk row counts). Honors
        `cancel_check` between files and mid-convert — a set cancel raises
        `IndexingCancelled` out of this call.

        While another worker on the host holds the conversion lock the phase
        reads "waiting_for_converter". If the callback carries a
        `report_saved(saved_rows, total_rows)` attribute, it hears how many
        rows are durably saved, across all files, as resumable parts finish.
        """
        files = self._resolve_files()
        t0 = time.perf_counter()
        logger.info("qvd.warm_all.start", extra={"qvd_files": len(files), "qvd_patterns": self.patterns})

        # Pre-scan headers for a global row total so the bar reflects true work:
        # the rows each file will actually convert (its first `max_rows` when capped).
        per_file_rows = [self._rows_to_load(f) for f in files]
        total_rows = sum(per_file_rows)
        reporter = make_reporter(progress_callback)
        # Fall back to file-count granularity when no header carried a row count.
        use_rows = total_rows > 0
        reporter.phase("converting", total=(total_rows if use_rows else len(files)))
        report_saved = getattr(progress_callback, "report_saved", None)

        paths: List[Path] = []
        failed = 0
        base_done = 0  # rows (or files) completed before the current file
        for filepath, nrows in zip(files, per_file_rows):
            if cancel_check is not None and cancel_check():
                raise IndexingCancelled("QVD warm cancelled")
            basename = os.path.basename(filepath)

            def _file_progress(done_rows: int, file_total: int, _bn=basename) -> None:
                reporter.switch_phase("converting")
                if use_rows:
                    reporter.item(_bn, done=min(total_rows, base_done + done_rows))

            def _file_wait(_bn=basename, _base=base_done) -> None:
                reporter.switch_phase("waiting_for_converter")
                reporter.item(_bn, done=_base)  # rows, or files, finished before this one

            def _file_saved(saved_rows: int, _file_total: Optional[int], _base=base_done) -> None:
                if report_saved is not None and use_rows:
                    try:
                        report_saved(min(total_rows, _base + saved_rows), total_rows)
                    except Exception:
                        pass

            try:
                paths.append(await self.aensure_warm(
                    filepath, progress_cb=_file_progress, cancel_check=cancel_check,
                    wait_cb=_file_wait, saved_cb=_file_saved,
                ))
            except IndexingCancelled:
                raise
            except Exception:
                # _warm_one already logged qvd.warm.failed
                failed += 1
            base_done += nrows if use_rows else 1
            reporter.item(basename, done=base_done)
        reporter.done()
        logger.info(
            "qvd.warm_all.done",
            extra={
                "qvd_files": len(files),
                "qvd_warmed": len(paths),
                "qvd_failed": failed,
                "qvd_rows": total_rows,
                "qvd_elapsed_s": round(time.perf_counter() - t0, 2),
            },
        )
        return paths

    def index_stats(self) -> dict:
        """Source-size stats folded into the indexing row after warming. Sums
        the on-disk size and header row counts of the resolved QVD files."""
        files = self._resolve_files()
        total_bytes = 0
        for f in files:
            try:
                total_bytes += os.path.getsize(f)
            except OSError:
                pass
        stats = {
            "source_bytes": total_bytes,
            "file_count": len(files),
            "row_count": sum(self._read_qvd_record_count(f) for f in files),
        }
        if self.max_rows is not None:
            # Rows actually loaded: the first `max_rows` of each larger file.
            stats["loaded_row_count"] = sum(self._rows_to_load(f) for f in files)
            stats["sampled_file_count"] = sum(1 for f in files if self._sample_metadata(f) is not None)
        return stats

    def _rows_to_load(self, filepath: str) -> int:
        """Rows a conversion of this file keeps: its header row count, or the
        cap when the cap cuts it. 0 for a file that cannot be read (it is gone,
        or the share failed): the conversion of that one file reports it."""
        try:
            count = _record_count(os.path.realpath(filepath))
            cap = self._applied_cap(filepath)
        except OSError:
            return 0
        if cap is None:
            return count or 0
        return cap if count is None else min(count, cap)

    @contextmanager
    def connect(self) -> Generator[duckdb.DuckDBPyConnection, None, None]:
        if self.company_filtered:
            raise ValueError("Raw connections are unavailable to protected readers")
        with self._open() as (con, _views, _not_ready):
            yield con

    @contextmanager
    def _duckdb_policy_session(self):
        """The session a read opens, and the relations a policy may protect
        on it: the tables whose Parquet cache is built. A QVD file not warmed
        yet has no view, so a rule on it withholds rows until it is."""
        with self._open() as (con, views, _not_ready):
            yield con, list(views)

    @contextmanager
    def _open(self) -> Generator[tuple[duckdb.DuckDBPyConnection, list[str], list[str]], None, None]:
        """A locked connection, the views it registered (the tables agent SQL
        may read on it), and the tables discovery lists that it could not
        register because their Parquet cache is not built yet."""
        t0 = time.perf_counter()
        files = self._resolve_files()
        logger.info(
            "qvd.connect.start",
            extra={"qvd_patterns": self.patterns, "qvd_files_found": len(files)},
        )
        con: duckdb.DuckDBPyConnection | None = None
        try:
            con = duckdb.connect(database=":memory:")
            used: set[str] = set()
            table_map: dict[str, str] = {}
            parquet_paths: list[str] = []
            not_ready: list[str] = []
            skipped = 0
            for filepath in files:
                file_hash, fresh_path = self._key(filepath)
                if _cached(fresh_path):
                    parquet = fresh_path
                    logger.debug(
                        "qvd.connect.file.fresh",
                        extra={"qvd_file": filepath, "qvd_cache": str(parquet)},
                    )
                else:
                    parquet = self._find_any_parquet(file_hash, fresh_path)
                    if parquet is None:
                        logger.warning(
                            "qvd.connect.file.miss",
                            extra={
                                "qvd_file": filepath,
                                "qvd_hint": "no parquet cache found; run warmup job first",
                            },
                        )
                        skipped += 1
                        # The name get_tables gives it, taken in the same
                        # order so the names after it match too.
                        not_ready.append(self._safe_table_name(filepath, used))
                        continue
                    logger.warning(
                        "qvd.connect.file.stale",
                        extra={
                            "qvd_file": filepath,
                            "qvd_cache": str(parquet),
                            "qvd_hint": "source file changed; serving stale cache until warmup completes",
                        },
                    )

                table_name = self._safe_table_name(filepath, used)
                parquet_sql = str(parquet).replace("'", "''")
                con.execute(
                    f"CREATE VIEW \"{table_name}\" AS SELECT * FROM read_parquet('{parquet_sql}')"
                )
                table_map[table_name] = filepath
                parquet_paths.append(str(parquet))
            # The views read their Parquet caches lazily: from here on the
            # connection may read those files and nothing else.
            lockdown.lock_connection(con, paths=parquet_paths)
            self._table_map = table_map
            logger.info(
                "qvd.connect.done",
                extra={
                    "qvd_tables": list(table_map.keys()),
                    "qvd_skipped": skipped,
                    "qvd_elapsed_s": round(time.perf_counter() - t0, 3),
                },
            )
        except Exception as e:
            if con is not None:
                con.close()
            logger.error(
                "qvd.connect.error",
                extra={"qvd_error": str(e), "qvd_elapsed_s": round(time.perf_counter() - t0, 3)},
            )
            raise RuntimeError(f"Error connecting to QVD files: {e}")
        # The yield is outside the try above: an error raised by the caller's
        # `with` body (a refused query) keeps its type.
        try:
            yield con, list(table_map), not_ready
        finally:
            con.close()

    def execute_query(self, sql: str) -> pd.DataFrame:
        self.refuse_catalog_reader()
        if self.company_filtered:
            return self.execute_company_query(sql, *self._company_reader)
        t0 = time.perf_counter()
        logger.info("qvd.query.start", extra={"qvd_sql": sql})
        try:
            with self._open() as (con, views, not_ready):
                check_duckdb_file_query(sql, views, not_ready=not_ready)
                lockdown.check_session_sql(con, sql)
                df = con.execute(sql).df()
            logger.info(
                "qvd.query.done",
                extra={
                    "qvd_sql": sql,
                    "qvd_rows": len(df),
                    "qvd_cols": len(df.columns),
                    "qvd_elapsed_s": round(time.perf_counter() - t0, 3),
                },
            )
            return df
        except Exception as exc:
            logger.error(
                "qvd.query.error",
                extra={
                    "qvd_sql": sql,
                    "qvd_error": str(exc),
                    "qvd_elapsed_s": round(time.perf_counter() - t0, 3),
                },
            )
            raise

    def get_tables(self, progress_callback: Optional[ProgressCallback] = None) -> List[Table]:
        """
        Schema lookup. Uses DuckDB DESCRIBE on the cached Parquet when available
        (ground truth for queries); otherwise falls back to the QVD XML header.
        Both paths return DuckDB-compatible type names.
        """
        tables: List[Table] = []
        used: set[str] = set()
        files = self._resolve_files()
        logger.debug("qvd.schema.start", extra={"qvd_files": len(files)})
        reporter = make_reporter(progress_callback)
        reporter.phase("qvd_files", total=len(files))
        for filepath in files:
            reporter.item(os.path.basename(filepath))
            table_name = self._safe_table_name(filepath, used)
            cols: List[TableColumn] = []
            try:
                file_hash, cache_path = self._key(filepath)
                if _cached(cache_path):
                    fields = self._describe_parquet(cache_path)
                    logger.debug(
                        "qvd.schema.file.parquet",
                        extra={"qvd_file": filepath, "qvd_fields": len(fields)},
                    )
                else:
                    stale = self._find_any_parquet(file_hash, cache_path)
                    if stale:
                        fields = self._describe_parquet(stale)
                        logger.debug(
                            "qvd.schema.file.stale_parquet",
                            extra={"qvd_file": filepath, "qvd_cache": str(stale), "qvd_fields": len(fields)},
                        )
                    else:
                        fields = self._read_qvd_header(filepath)
                        logger.debug(
                            "qvd.schema.file.header",
                            extra={"qvd_file": filepath, "qvd_fields": len(fields)},
                        )
                for fname, ftype in fields:
                    cols.append(TableColumn(name=fname, dtype=ftype))
            except IndexingCancelled:
                raise
            except Exception as exc:
                self.mark_discovery_incomplete("qvd catalog", exc)
                logger.warning(
                    "qvd.schema.file.error",
                    extra={"qvd_file": filepath, "qvd_error": str(exc)},
                )
            metadata: dict = {"qvd": {"source_file": filepath}}
            sample = self._sample_metadata(filepath)
            if sample is not None:
                # The table holds only the first rows of the file: the schema
                # context tells the agent so (tables_schema_section, `qvd_sample`).
                metadata["qvd_sample"] = sample
            tables.append(Table(
                name=table_name,
                columns=cols,
                pks=[],
                fks=[],
                metadata_json=metadata,
            ))
        reporter.done()
        logger.debug("qvd.schema.done", extra={"qvd_tables": len(tables)})
        return tables

    def _sample_metadata(self, filepath: str) -> Optional[dict]:
        """`{"kept_rows", "total_rows"}` when the row cap cuts this file, else None.

        A file whose header gives no row count converts under the cap without
        anyone knowing whether that cut it. Its converted cache tells: fewer
        rows than the cap means the whole file is there. Until it is
        converted, and when it holds exactly the cap, the table is reported as
        a sample with no `total_rows`: a caveat too many, never one missing.
        """
        try:
            cap = self._applied_cap(filepath)
            if cap is None:
                return None
            total = _record_count(os.path.realpath(filepath))
            if total is not None:
                return {"kept_rows": cap, "total_rows": total}
            _, cache_path = self._key(filepath)
        except OSError:
            return None
        if cache_path.exists():
            try:
                con = duckdb.connect(database=":memory:")
                try:
                    path_sql = str(cache_path).replace("'", "''")
                    kept = con.execute(f"SELECT COUNT(*) FROM read_parquet('{path_sql}')").fetchone()[0]
                finally:
                    con.close()
                if kept < cap:
                    return None
            except Exception:
                pass
        return {"kept_rows": cap}

    def sample_state(self) -> dict[str, Optional[dict]]:
        """Every table's `qvd_sample` metadata as `get_tables` would write it
        now (None for a table that holds its whole file)."""
        used: set[str] = set()
        return {self._safe_table_name(f, used): self._sample_metadata(f) for f in self._resolve_files()}

    @discovery_progress
    def get_schemas(self, progress_callback: Optional[ProgressCallback] = None) -> List[Table]:
        return self.get_tables(progress_callback=progress_callback)

    def get_schema(self, table_name: str) -> Table:
        for t in self.get_tables():
            if t.name == table_name:
                return t
        return Table(name=table_name, columns=[], pks=[], fks=[], metadata_json={})

    def prompt_schema(self) -> str:
        return TableFormatter(self.get_schemas()).table_str

    def test_connection(self) -> dict:
        """Lightweight check: verifies files exist and headers are valid. No data load."""
        try:
            files = self._resolve_files()
            apps = self._resolve_app_files() if Capability.READ_FILE in self.capabilities else []
            if not files and not apps:
                return {
                    "success": False,
                    "message": "No QVD or QVF files found matching the patterns",
                    "details": {"files_found": 0, "apps_found": 0, "patterns": self.patterns},
                }
            total_bytes = 0
            cached_parquets = 0
            for f in files:
                try:
                    total_bytes += os.path.getsize(f)
                except OSError:
                    pass
                _, cache_path = self._key(f)
                if cache_path.exists():
                    cached_parquets += 1
                self._read_qvd_header(f)
            # A .qvf is only listed here: reading one scans the whole file,
            # which a connection test should not pay for.
            message = f"Successfully verified {len(files)} QVD file(s)"
            if apps:
                message += f" and found {len(apps)} Qlik app (.qvf) file(s), readable as app definitions"
            sampled = [f for f in files if self._sample_metadata(f) is not None]
            result = {
                "success": True,
                "message": message,
                "details": {
                    "files_found": len(files),
                    "apps_found": len(apps),
                    "total_bytes": total_bytes,
                    "cached_parquets": cached_parquets,
                    "sample_files": [os.path.basename(f) for f in files[:5]],
                    "sample_apps": [os.path.basename(f) for f in apps[:5]],
                    "max_rows": self.max_rows,
                    "sampled_files": len(sampled),
                },
            }
            notes = []
            if apps:
                # The connection test replaces this message with a table count;
                # notes carry the apps over (connection_service).
                notes.append(
                    f"Also found {len(apps)} Qlik app (.qvf) file(s), readable as app "
                    "definitions with read_file and grep_files."
                )
            if sampled:
                sample_note = (
                    f"{len(sampled)} QVD file(s) have more than {self.max_rows:,} rows: "
                    f"only their first {self.max_rows:,} rows will be loaded."
                )
                notes.append(sample_note)
                # Testing a saved connection shows this message as is (notes
                # only reach the new-connection test, which replaces it).
                result["message"] = f"{message}. {sample_note}"
            if notes:
                result["notes"] = notes
            return result
        except Exception as e:
            return {"success": False, "message": str(e), "details": {}}

    @property
    def description(self) -> str:
        files = self._resolve_files()
        sample = ", ".join([os.path.basename(f) for f in files[:3]])
        if len(files) > 3:
            sample += ", ..."

        apps_note = ""
        if Capability.READ_FILE in self.capabilities:
            apps = self._resolve_app_files()
            if apps:
                names = ", ".join(os.path.basename(a) for a in apps[:5]) + (", ..." if len(apps) > 5 else "")
                apps_note = f"""
Qlik Sense app files (.qvf): {names}
These are the apps' definitions, not data: load script (which QVDs each table
is loaded from, renames, joins), data model, master measures/dimensions,
variables and sheets. Read one with read_file, or grep_files for a measure or
field name, to learn how a business metric is defined — then compute it with
SQL over the QVD tables (Qlik expressions such as Sum({{<Year={{2024}}>}} Sales)
must be rewritten as SQL). A .qvf cannot be queried.
"""

        sample_note = ""
        if self.max_rows is not None:
            used: set[str] = set()
            cut = []
            for f in files:
                name = self._safe_table_name(f, used)
                meta = self._sample_metadata(f)
                if meta is None:
                    continue
                if meta.get("total_rows") is not None:
                    cut.append(f"{name} (first {meta['kept_rows']:,} of {meta['total_rows']:,} rows)")
                else:
                    cut.append(f"{name} (at most the first {meta['kept_rows']:,} rows)")
            if cut:
                sample_note = f"""
Sampled tables: {", ".join(cut)}.
These hold only the first rows of their QVD file (file order), not all of
its data: counts, sums and other totals over them cover the sample only.
"""

        return f"""QVD files: {sample}

You can query these files using SQL (DuckDB syntax).
{sample_note}{apps_note}
Examples:
```python
df = client.execute_query("SELECT * FROM sales LIMIT 10")
```
```python
df = client.execute_query("SELECT product, SUM(amount) AS total FROM sales GROUP BY product")
```
"""


QvdClient = QVDClient


async def _reindex_if_samples_changed(conn, client: "QVDClient") -> bool:
    """Start a reindex of `conn` when the catalog no longer says which of its
    tables are samples.

    The catalog's `qvd_sample` entries are written when the connection is
    indexed. The warmup that just ran converts whatever the files are now: a
    file that grew past the cap is cut from here on, and without this its
    table would still be described to the agent as complete (and one that
    shrank under the cap as a sample, or with an old `total_rows`).
    """
    if client.max_rows is None:
        # No cap: only a catalog still carrying sample entries is out of date.
        current: dict = {}
    else:
        current = await asyncio.to_thread(client.sample_state)

    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.models.connection_table import ConnectionTable

    async with async_session_maker() as db:
        rows = (
            await db.execute(
                select(ConnectionTable.name, ConnectionTable.metadata_json).where(
                    ConnectionTable.connection_id == str(conn.id)
                )
            )
        ).all()
        changed = [
            name for name, metadata in rows
            if (name in current or client.max_rows is None)
            and ((metadata or {}).get("qvd_sample") if isinstance(metadata, dict) else None) != current.get(name)
        ]
        if not changed:
            return False
        logger.info(
            "qvd.warmup.samples_changed",
            extra={"connection_id": str(conn.id), "qvd_tables": changed[:20]},
        )
        from app.services.connection_indexing_service import ConnectionIndexingService
        connection = await db.get(Connection, conn.id)
        if connection is None:
            return False
        await ConnectionIndexingService().start(db=db, connection=connection, trigger="schedule")
        return True


async def warm_all_qvd_caches() -> None:
    """
    Scheduled maintenance: walk every active QVD Connection and ensure its
    Parquet caches are warm. Designed to run on an APScheduler interval.
    A single module-level semaphore caps concurrent pyqvd parses at 1 per pod.
    """
    import asyncio
    from app.core.scheduler import claim_scheduled_run
    # Every worker runs a scheduler against the shared job store, so this can
    # fire in multiple workers at once. Claim the fire so only one warms.
    if not await asyncio.to_thread(claim_scheduled_run, "qvd_warmup"):
        return

    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.connection import Connection

    t0 = time.perf_counter()
    async with async_session_maker() as db:
        rows = (
            await db.execute(
                select(Connection).where(
                    Connection.type == "qvd",
                    Connection.is_active.is_(True),
                    Connection.deleted_at.is_(None),
                )
            )
        ).scalars().all()

    if not rows:
        logger.info("qvd.warmup.sweep", extra={"qvd_connections": 0})
        return

    logger.info("qvd.warmup.sweep.start", extra={"qvd_connections": len(rows)})
    warmed = 0
    failed = 0
    for conn in rows:
        try:
            client = conn.get_client()
        except Exception as exc:
            logger.warning(
                "qvd.warmup.client_init_failed",
                extra={"connection_id": str(conn.id), "qvd_error": str(exc)},
            )
            failed += 1
            continue
        if not isinstance(client, QVDClient):
            continue
        try:
            await client.awarm_all()
            warmed += 1
        except Exception as exc:
            logger.warning(
                "qvd.warmup.connection_failed",
                extra={"connection_id": str(conn.id), "qvd_error": str(exc)},
            )
            failed += 1
            continue
        try:
            await _reindex_if_samples_changed(conn, client)
        except Exception as exc:
            logger.warning(
                "qvd.warmup.sample_check_failed",
                extra={"connection_id": str(conn.id), "qvd_error": str(exc)},
            )

    logger.info(
        "qvd.warmup.sweep.done",
        extra={
            "qvd_connections": len(rows),
            "qvd_warmed": warmed,
            "qvd_failed": failed,
            "qvd_elapsed_s": round(time.perf_counter() - t0, 2),
        },
    )
