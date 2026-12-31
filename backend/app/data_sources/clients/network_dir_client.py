"""Network-directory file-source client.

Backs the `network_dir` data source type: a local folder or an already-mounted
network share (SMB/NFS) exposed to the agent as a file catalog. It gives the
agent the filesystem primitives it would otherwise reach for on a shell —
`ls`/`find` (list_files), `grep -ril` (search_files, filename + content),
`grep -n` (grep_files, matching lines + context), `cat` (read_file) — plus,
when the connection is writable, `cp`/`put` (write_file).

Everything is confined to the configured `root_path`: every id resolves back to
a path *inside* root, and traversal outside it (`..`, absolute escapes,
symlinks that point out) is rejected. File ids are the POSIX-relative path under
root — stable and human-readable, so the LLM can round-trip them naturally.

Declares LIST_FILES + READ_FILE + SEARCH_FILES + GREP_FILES always; WRITE_FILE
only when the connection is configured writable (dropped from the *instance*
capabilities otherwise so runtime resolution rejects a write against a
read-only dir).
"""
from __future__ import annotations
from app.data_sources.clients.progress import discovery_progress

import hashlib
from contextlib import contextmanager
import io
import json
import mimetypes
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from app.ai.prompt_formatters import Table
from app.data_sources.clients._document_text import (
    DOC_EXTS,
    RENDERED_GREP_EXTS,
    doc_text_is_usable,
    doc_text_looks_garbled,
    extract_document_text,
    extract_pdf_pages_text,
)
from app.data_sources.clients._bi_file_text import MAX_QVF_BYTES as MAX_BI_SOURCE_BYTES, is_bi_ext
from app.data_sources.clients._cad_file import is_cad_ext
from app.data_sources.clients._file_source_common import (
    EXCEL_EXTS,
    read_excel_sheet,
    CONTENT_INDEX_MODES,
    INDEX_FULLTEXT,
    INDEX_NONE,
    FileTooLargeError,
    GlobScopeError,
    NamedBytes,
    ScopeEscapeError,
    UTF8_SLACK,
    byte_limit,
    byte_window,
    globs_from_str,
    legacy_fs_candidates,
    normalize_index_mode,
    path_matches_globs,
    recover_filename,
)
from app.data_sources.clients._fulltext import FileSections, name_section
from app.data_sources.clients._fulltext_extract import file_sections_from_path
from app.data_sources.clients._keywords import extract_file_keywords
from app.data_sources.clients.progress import IndexingCancelled
from app.data_sources.clients.base import Capability, DataSourceClient
from app.data_sources.clients._object_store_common import _ext


# Extensions we parse into DataFrames / structured objects; everything else is
# returned as text (if decodable) or raw bytes.
TABULAR_EXTS = {"csv", "tsv", "xlsx", "xls"}
TEXT_EXTS = {"txt", "md", "json", "html", "htm", "log", "yaml", "yml", "xml", "py", "sql", "ndjson", "jsonl"}
# Rich document formats (pdf/docx/pptx) we extract plain text from so their
# contents are readable and searchable — see _document_text.DOC_EXTS.
# Extensions we're willing to scan for content matches in search_files: text,
# tabular, AND documents (extracted). Binary/unknown types are name-matched only.
GREPPABLE_EXTS = TABULAR_EXTS | TEXT_EXTS | DOC_EXTS

DEFAULT_WINDOW_BYTES = 1024 * 1024  # 1 MiB default page for windowed reads


# Roots refused when ``security.network_dir_allowed_roots`` is unset. A root
# is refused when it IS one of these, sits BELOW one, or CONTAINS one (so `/`
# and `/home/user` holding the app checkout are refused too). Unset is a
# denylist rather than "block everything" so existing installs pointing at a
# share (/mnt, /srv, /data, /home/<user>/share, …) keep working.
_SYSTEM_DIRS = (
    "/", "/etc", "/proc", "/sys", "/root", "/var/lib", "/var/run", "/run",
    "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot", "/dev",
)


def _app_dirs() -> List[str]:
    """The app's own directories: backend checkout (code, db/, uploads/,
    configs/), the working dir uploads/ resolve against, and the
    bow-config file's directory."""
    dirs = [str(Path(__file__).resolve().parents[3]), os.getcwd()]
    cfg = os.environ.get("BOW_CONFIG_PATH")
    if cfg:
        dirs.append(str(Path(cfg).resolve().parent))
    return dirs


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def check_network_dir_root(
    root_path: str, organization_id: Optional[str] = None, organization_rules: bool = True
) -> Path:
    """Resolve ``root_path`` (all symlinks followed) and refuse roots outside
    policy. Raises ValueError. With ``security.network_dir_allowed_roots`` set
    the realpath must be inside one listed prefix; unset, system and app
    directories are refused (see ``_SYSTEM_DIRS``). An organization the
    operator gave its own roots (``security.organization_file_roots``) must
    also stay inside those, and no root may hold another organization's;
    ``organization_id`` defaults to the organization of the current request."""
    root = Path(root_path).expanduser().resolve()
    if organization_rules:
        from app.data_sources.clients._duckdb_lockdown import check_organization_roots

        check_organization_roots(root, organization_id, contains=True)
    allowed = None
    try:
        from app.settings.config import settings
        allowed = settings.bow_config.security.network_dir_allowed_roots
    except Exception:
        allowed = None
    if allowed:
        if not any(_is_within(root, Path(a).expanduser().resolve()) for a in allowed if a):
            raise ValueError("Directory path is outside the allowed network directory roots")
        return root
    for d in (*_SYSTEM_DIRS, *_app_dirs()):
        base = Path(d).resolve()
        if root == base or _is_within(base, root) or (str(base) != "/" and _is_within(root, base)):
            raise ValueError("Directory path points at a protected system or application directory")
    return root


class NetworkDirClient(DataSourceClient):
    """Filesystem-backed file source (local path or mounted network share)."""

    # Class-level advertisement: the type *can* write, so the write_file tool is
    # offered in the catalog whenever a network_dir is attached. A read-only
    # instance narrows `self.capabilities` in __init__ so the runtime capability
    # check (resolve_file_client) still rejects writes.
    sql_literal_style = "standard"
    capabilities = {
        Capability.LIST_FILES,
        Capability.READ_FILE,
        Capability.SEARCH_FILES,
        Capability.GREP_FILES,
        Capability.WRITE_FILE,
    }

    # Local FS walk is cheap → list files live, per-connection (see base).
    cheap_live_listing = True

    # offset/length reads of a text file answer in raw bytes (byte_window), so
    # read_file continues a cut whole-file read at a byte position.
    native_byte_windows = True

    #: How many files the connection test looks at before it stops walking.
    TEST_CONNECTION_FILE_PROBE = 200

    # Root-policy exemption for app-owned directories (see
    # ``for_app_owned_dir``). Deliberately NOT an ``__init__`` parameter:
    # connection configs are splatted into the constructor
    # (``Connection.get_client`` → ``ClientClass(**config)``), so any keyword
    # here would be reachable from a user-saved network_dir connection.
    _root_policy_exempt = False

    @classmethod
    def capabilities_for_config(cls, config):
        if isinstance(config, str):
            config = json.loads(config)
        config = config or {}
        mode = normalize_index_mode(config.get("index_mode"), index_content_legacy=config.get("index_content"))
        if not cls._root_policy_exempt and mode in CONTENT_INDEX_MODES:
            return cls.capabilities | {Capability.QUERY}
        return cls.capabilities

    @classmethod
    def for_app_owned_dir(cls, root_path: str, **kwargs) -> NetworkDirClient:
        """Internal constructor for a client over one of the app's OWN
        directories (``uploads/files`` under the backend checkout), skipping
        ``check_network_dir_root``.

        That check exists so a user-configured network_dir connection cannot
        point at the app's code, db or uploads. The session-file shim
        (``SessionFileClient``) is not user input: it serves the single upload
        row the report owns from the directory the app wrote it to — which is
        exactly the directory the policy refuses on a default install. Root
        confinement in ``_resolve`` still applies. Never call this with a path
        taken from a connection config.
        """
        self = cls.__new__(cls)
        self._root_policy_exempt = True
        self.__init__(root_path=root_path, **kwargs)
        return self

    def __init__(
        self,
        root_path: Optional[str] = None,
        allowed_extensions: Optional[str] = None,
        include_globs: Optional[str] = None,
        recursive: bool = True,
        writable: bool = False,
        max_file_mb: int = 100,
        index_content: bool = True,
        index_mode: Optional[str] = None,
        max_catalog_objects: int = 10000,
        max_keywords: int = 50,
        **_ignored,
    ):
        super().__init__()
        self.root_path = (root_path or "").strip()
        if self.root_path:
            # The owning organization is bound after construction; its
            # directory assignment is checked on first use (`_checked_root`).
            self._checked_root(organization_rules=False)
        self.allowed_extensions = self._parse_exts(allowed_extensions)
        # Include-globs scope the connection to matching files AND act as an
        # access boundary enforced in `_resolve` (a read of a real-but-off-glob
        # file is rejected). Empty = whole directory (still root-confined).
        self.include_globs = globs_from_str(include_globs)
        self.recursive = bool(recursive)
        self.writable = bool(writable)
        self.max_file_bytes = int(max_file_mb) * 1024 * 1024 if max_file_mb else None
        # Effective index tier: none/metadata/content. Falls back to the legacy
        # index_content boolean when index_mode isn't set.
        self.index_mode = normalize_index_mode(index_mode, index_content_legacy=index_content)
        self.index_content = self.index_mode in CONTENT_INDEX_MODES
        # Hard cap on how many files we ever enumerate — guards indexing AND
        # live listing from a directory with millions of files (OOM / DB blowup).
        self.max_catalog_objects = int(max_catalog_objects) if max_catalog_objects else 10000
        self.max_keywords = int(max_keywords) if max_keywords else 50

        # Per-instance capability gating: a read-only connection must not expose
        # WRITE_FILE, so the resolve_file_client check blocks write_file calls.
        self.capabilities = {
            Capability.LIST_FILES,
            Capability.READ_FILE,
            Capability.SEARCH_FILES,
            Capability.GREP_FILES,
        }
        self.index_file_tables = self.index_content and not self._root_policy_exempt
        if self.index_file_tables:
            self.capabilities.add(Capability.QUERY)
        if self.writable:
            self.capabilities = self.capabilities | {Capability.WRITE_FILE}

    # ---------------------------------------------------------------- utils

    @staticmethod
    def _parse_exts(value: Optional[str]) -> Optional[set]:
        if not value:
            return None
        items = {e.strip().lower().lstrip(".") for e in value.split(",") if e.strip()}
        return items or None

    def _allowed(self, name: str) -> bool:
        if not self.allowed_extensions:
            return True
        return _ext(name) in self.allowed_extensions

    # The last root-policy verdict: (real path of root_path, allowlist it was
    # checked under) → the resolved root. Every id → path resolution goes
    # through `_root()`, twice per file on a walk, and running the full
    # policy check each time (a dozen containment tests on Path objects) was
    # half the cost of listing or indexing a large share. The verdict depends
    # only on where `root_path` really points and on the allowlist, so it is
    # reused while both are unchanged — `os.path.realpath` is re-read on EVERY
    # call, so a root re-pointed after save (symlink swap) is re-checked, and
    # refused, on the very next operation.
    _root_checked: Optional[Tuple[str, tuple, Path]] = None

    @staticmethod
    def _allowed_roots_key() -> tuple:
        try:
            from app.settings.config import settings
            return tuple(settings.bow_config.security.network_dir_allowed_roots or ())
        except Exception:
            return ()

    def _checked_root(self, organization_rules: bool = True) -> Path:
        """Resolve ``root_path`` through the connection-root policy, or only
        through the filesystem for an app-owned root (``for_app_owned_dir``)."""
        if self._root_policy_exempt:
            return Path(self.root_path).expanduser().resolve()
        real = os.path.realpath(os.path.expanduser(self.root_path))
        if not organization_rules:
            return check_network_dir_root(self.root_path, organization_rules=False)
        from app.data_sources.clients import _duckdb_lockdown as lockdown

        organization_id = getattr(self, "_bow_organization_id", None)
        assignments = lockdown._security_setting("organization_file_roots") or {}
        allowed = (
            self._allowed_roots_key(),
            tuple(sorted((k, tuple(v)) for k, v in assignments.items())),
            lockdown._organization_id(organization_id),
        )
        cached = self._root_checked
        if cached and cached[0] == real and cached[1] == allowed:
            return cached[2]
        root = check_network_dir_root(self.root_path, organization_id)
        self._root_checked = (real, allowed, root)
        return root

    def _root(self) -> Path:
        if not self.root_path:
            raise ValueError("root_path is required for a network directory connection")
        root = self._checked_root()
        if not root.exists():
            raise ValueError(f"Directory does not exist: {self.root_path}")
        if not root.is_dir():
            raise ValueError(f"Path is not a directory: {self.root_path}")
        return root

    def file_version(self, file_id: str) -> Optional[str]:
        """mtime+size as the cache key. `_resolve` enforces the glob scope, so an
        off-scope id raises here too — a cache hit stays access-checked."""
        try:
            path = self._resolve(file_id, enforce_scope=True)
            st = path.stat()
            return f"{int(st.st_mtime)}:{st.st_size}"
        except (GlobScopeError, ValueError):
            raise
        except Exception:
            return None

    @staticmethod
    def _inside_root(path: Path, root: Path) -> bool:
        """True when `path`'s realpath (all symlinks followed) is `root` or
        below it. `root` must already be resolved (see `_root`)."""
        try:
            path.resolve().relative_to(root)
            return True
        except (ValueError, OSError, RuntimeError):
            return False

    def _resolve(
        self, rel_or_id: str, *, must_exist: bool = True, enforce_scope: bool = True
    ) -> Path:
        """Resolve a file id / relative path to an absolute path INSIDE root.

        Rejects any path that escapes root (via `..`, an absolute path, or a
        symlink that points outside). This is the single security chokepoint
        for every read and write.
        """
        root = self._root()
        raw = (rel_or_id or "").strip()
        if not raw:
            raise ValueError("Empty file path")
        # Accept an absolute path only if it's already under root; otherwise
        # treat it as relative to root.
        candidate = Path(raw)
        if candidate.is_absolute():
            target = candidate
        else:
            target = root / raw
            # Recovered legacy ids (listing showed 'דוח.pdf', disk stores the
            # cp1255 bytes) won't exist verbatim — re-derive the on-disk byte
            # form from the recovered name and use it when it exists. Still
            # inside root; all later checks run on the real path.
            if not target.exists():
                for cand in legacy_fs_candidates(raw):
                    alt = root / cand
                    if alt.exists():
                        target = alt
                        break
            # Encoding-agnostic last resort: walk the path segment by segment
            # and match directory entries by DISPLAY-form equality. The
            # listing produced this id with recover_filename, so comparing
            # recover_filename(entry) == segment round-trips for ANY encoding
            # — including ones absent from the charset list. Stays under root
            # by construction; every later check runs on the real path.
            if not target.exists():
                scanned = self._scan_resolve(root, raw)
                if scanned is not None:
                    target = scanned
        # Resolve symlinks/.. for existing paths; for a not-yet-created write
        # target, resolve the parent and re-append the leaf.
        if target.exists():
            resolved = target.resolve()
        else:
            resolved = target.parent.resolve() / target.name
        try:
            rel = resolved.relative_to(root)
        except ValueError:
            raise ScopeEscapeError(f"Path escapes the connection root: {rel_or_id}")
        # Access boundary: if include-globs are configured, the resolved path
        # (relative to root) must match one — otherwise a read/attach of a
        # real-but-out-of-scope file (e.g. a `.env` next to the decks) is
        # rejected here, at the single chokepoint, not just hidden from listing.
        # Globs are human-written — match them against the RECOVERED form.
        rel_display = recover_filename(rel.as_posix())
        if enforce_scope and self.include_globs and not path_matches_globs(
            rel_display, self.include_globs
        ):
            raise GlobScopeError(
                f"'{rel_display}' is outside this connection's allowed patterns "
                f"({', '.join(self.include_globs)}). Access denied."
            )
        if must_exist and not resolved.exists():
            raise ValueError(f"File not found: {rel_or_id}")
        return resolved

    @staticmethod
    def _scan_resolve(root: Path, rel: str) -> Optional[Path]:
        """Resolve a recovered display path to the real (possibly
        legacy-byte-named) file by per-segment directory scan. Returns None
        when any segment has no display-form match. Two distinct byte names
        recovering to the same display form collide — first match wins, and
        we log it (rare enough to accept, loud enough to diagnose)."""
        cur = root
        for part in Path(rel).parts:
            direct = cur / part
            if direct.exists():
                cur = direct
                continue
            matches = []
            try:
                for entry in cur.iterdir():
                    if recover_filename(entry.name) == part:
                        matches.append(entry)
            except OSError:
                return None
            if not matches:
                return None
            if len(matches) > 1:
                import logging
                logging.getLogger(__name__).warning(
                    "network_dir: %d directory entries recover to %r — using the first",
                    len(matches), part,
                )
            cur = matches[0]
        return cur

    def _rel_id(self, path: Path) -> str:
        """Stable, human-readable file id: POSIX-relative path under root.

        Legacy-encoded directory entries (cp1255/cp1252 bytes surrogateescaped
        by the OS layer) are recovered to their human form — `_resolve` knows
        how to map the recovered id back to the on-disk bytes."""
        return recover_filename(path.relative_to(self._root()).as_posix())

    def _entries(self, paths) -> List[Dict[str, Any]]:
        """`_entry` over a listing, skipping files that vanished between the
        walk and the stat (temp files, a concurrent delete): the listing is a
        snapshot, and one missing entry must not fail the whole call."""
        out: List[Dict[str, Any]] = []
        for p in paths:
            try:
                out.append(self._entry(p))
            except FileNotFoundError:
                continue
        return out

    def _entry(self, path: Path) -> Dict[str, Any]:
        stat = path.stat()
        rel = self._rel_id(path)
        mime, _ = mimetypes.guess_type(recover_filename(path.name))
        return {
            "id": rel,
            "name": recover_filename(path.name),
            "path": rel,
            "mime_type": mime,
            "size": stat.st_size,
            "modified_at": datetime.fromtimestamp(
                stat.st_mtime, tz=timezone.utc
            ).isoformat(),
            "is_folder": False,
            "web_url": path.as_uri(),
        }

    @staticmethod
    def _is_junk(name: str) -> bool:
        """OS/Office cruft that shouldn't appear as real files: Word/Excel lock
        stubs (`~$…`), macOS `.DS_Store`, Windows `Thumbs.db`, and hidden
        dotfiles. These otherwise pollute the catalog and make the doc
        extractors choke ("File is not a zip file")."""
        if not name:
            return True
        if name.startswith("~$") or name.startswith("."):
            return True
        return name.lower() in {".ds_store", "thumbs.db", "desktop.ini"}

    #: set True by the most recent _iter_files call when it hit the cap.
    _last_walk_truncated: bool = False

    def _iter_files(self, base: Path, recursive: bool, limit: Optional[int] = None) -> List[Path]:
        walker = base.rglob("*") if recursive else base.glob("*")
        root = self._root()
        cap = limit if limit is not None else self.max_catalog_objects
        out: List[Path] = []
        self._last_walk_truncated = False
        for p in walker:
            if not p.is_file():
                continue
            # A symlink whose real target leaves root is never surfaced: it
            # would leak the target's name/size/mtime in the listing and feed
            # an outside file to the content indexer. `_resolve` rejects reads
            # of it too; in-root symlinks stay visible.
            if not self._inside_root(p, root):
                continue
            if self._is_junk(p.name):
                continue
            if not self._allowed(p.name):
                continue
            # Scope filter: only files matching the include-globs are visible.
            # Globs are human-written — match against the recovered name form.
            if self.include_globs:
                try:
                    rel = recover_filename(p.relative_to(root).as_posix())
                except ValueError:
                    continue
                if not path_matches_globs(rel, self.include_globs):
                    continue
            out.append(p)
            # Stop early rather than materialize millions of paths — the walk
            # itself is bounded, so a huge directory can't OOM us.
            if cap and len(out) >= cap:
                self._last_walk_truncated = True
                break
        return out

    # ---------------------------------------------------- public capabilities

    def list_files(
        self, folder_id: Optional[str] = None, recursive: Optional[bool] = None,
        *, limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Files under `folder_id` (or the root). `limit` stops the walk after
        that many files — for callers that only need proof the directory is
        readable (the connection test), where walking a share of tens of
        thousands of files takes longer than a request may."""
        root = self._root()
        # A folder is a container, not a glob-matched file — don't scope-enforce
        # the folder path itself; the files inside are filtered by _iter_files.
        base = self._resolve(folder_id, enforce_scope=False) if folder_id else root
        if not base.is_dir():
            raise ValueError(f"Not a folder: {folder_id}")
        rec = self.recursive if recursive is None else bool(recursive)
        files = self._iter_files(base, rec, limit=limit)
        files.sort(key=lambda p: p.as_posix().lower())
        return self._entries(files)

    def read_file(
        self,
        file_id: str,
        sheet: Optional[str] = None,
        offset: Optional[int] = None,
        length: Optional[int] = None,
        max_bytes: Optional[int] = None,
        page_range: Optional[Tuple[int, int]] = None,
        **_,
    ) -> Any:
        path = self._resolve(file_id, must_exist=True)
        if not path.is_file():
            raise ValueError(f"Not a file: {file_id}")

        # Page-range read for documents: extract just the requested PDF pages.
        # Returns the sentinel dict shape the read_file tool renders as paged
        # text (mirrors how windowed reads return a cursor dict, not a str).
        if page_range is not None:
            if _ext(path.name) != "pdf":
                raise ValueError("page_range is supported for PDF files only.")
            if self.max_file_bytes and path.stat().st_size > self.max_file_bytes:
                raise ValueError(
                    f"File {file_id} exceeds the "
                    f"{self.max_file_bytes / 1024 / 1024:.0f} MB limit."
                )
            text, pages_total = extract_pdf_pages_text(
                str(path), page_range[0], page_range[1]
            )
            return {
                "__doc_pages__": True,
                "text": text,
                "pages_total": pages_total,
                "first": max(1, page_range[0]),
                "last": min(page_range[1], pages_total),
            }

        # Windowed (ranged) read — same contract as S3's _read_window: a raw
        # byte window plus a cursor (next_cursor/total_size/eof) to page through
        # arbitrarily large files. No parsing, no attachment. The requested
        # range, adjusted by at most 3 bytes at an edge so a multi-byte
        # character is never split (see byte_window).
        if offset is not None:
            return self._read_window(path, int(offset), length)

        # Rich documents (pdf/docx/pptx): return extracted plain text so the
        # agent can actually read them instead of receiving opaque bytes.
        if _ext(path.name) in DOC_EXTS:
            if self.max_file_bytes and path.stat().st_size > self.max_file_bytes:
                raise ValueError(
                    f"File {file_id} is {path.stat().st_size / 1024 / 1024:.1f} MB, "
                    f"exceeds the {self.max_file_bytes / 1024 / 1024:.0f} MB limit."
                )
            text = extract_document_text(str(path), path.name, page_marks=True)  # [page N]: citable pages
            # Fall back to raw bytes when extraction yielded nothing OR only a
            # stray glyph (scanned / image-based / CID-font PDF) so the caller
            # can render it to images for a vision model instead of a junk read.
            if doc_text_is_usable(text, _ext(path.name)):
                return text
            # `path.name` is the raw directory-entry form — surrogateescape'd
            # bytes for a legacy-encoded share. It becomes the attached file's
            # display name downstream, so it has to leave the client recovered
            # like every id/name in `_entry`, not raw.
            return NamedBytes(path.read_bytes(), name=recover_filename(path.name))

        cap = max_bytes or self.max_file_bytes
        size = path.stat().st_size
        if cap and size > cap and _ext(path.name) not in TABULAR_EXTS:
            # For non-tabular files honour the byte cap by slicing; tabular
            # files are parsed whole (pandas needs a complete file) but still
            # guarded by max_file_bytes below.
            with open(path, "rb") as fh:
                content = fh.read(cap)
        else:
            if self.max_file_bytes and size > self.max_file_bytes:
                raise ValueError(
                    f"File {file_id} is {size / 1024 / 1024:.1f} MB, exceeds the "
                    f"{self.max_file_bytes / 1024 / 1024:.0f} MB limit."
                )
            content = path.read_bytes()

        ext = _ext(path.name)
        if ext == "csv":
            return pd.read_csv(io.BytesIO(content))
        if ext == "tsv":
            return pd.read_csv(io.BytesIO(content), sep="\t")
        if ext in EXCEL_EXTS:
            return read_excel_sheet(content, sheet, trim=False)
        if ext == "json":
            try:
                return json.loads(content.decode("utf-8", errors="replace"))
            except Exception:
                return content.decode("utf-8", errors="replace")
        if ext in TEXT_EXTS:
            return content.decode("utf-8", errors="replace")
        # Unknown type: return text if it decodes cleanly, else raw bytes.
        try:
            return content.decode("utf-8")
        except UnicodeDecodeError:
            return content

    def _read_window(self, path: Path, offset: int, length: Optional[int]) -> Dict[str, Any]:
        """Ranged byte read of a local file → a window plus a cursor to page
        forward. Mirrors S3Client._read_window so the agent sees ONE contract
        across file sources (byte_window): the requested byte range, widened by
        at most 3 bytes at the end / narrowed by at most 3 at the start so a
        multi-byte character is never split, with `next_cursor` at the first
        byte not returned; binary windows are base64.
        """
        if offset < 0:
            raise ValueError("offset must be >= 0")
        window = int(length) if length else DEFAULT_WINDOW_BYTES
        total = path.stat().st_size
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(window + UTF8_SLACK)
        return byte_window(data, offset, total, window)

    def _file_text(self, path: Path, max_chars: int = 200_000) -> str:
        """Extract plain text from a greppable file (doc/csv/tsv/text) for
        indexing and live search. Returns "" for binary/oversized/unreadable —
        never raises. Excel is flattened to its cell values as text."""
        ext = _ext(path.name)
        if ext not in GREPPABLE_EXTS:
            return ""
        try:
            if ext in TEXT_EXTS | {"csv", "tsv"}:
                with path.open("rb") as stream:
                    return stream.read(max_chars).decode("utf-8", errors="ignore")
            if self.max_file_bytes and path.stat().st_size > self.max_file_bytes:
                return ""
            if ext in DOC_EXTS:
                text = extract_document_text(str(path), path.name, max_chars=max_chars)
                # A glyph-soup extraction (broken ToUnicode map) would poison
                # the keyword index and is ungreppable — index/search this
                # file by name only instead of by garbage content.
                return "" if doc_text_looks_garbled(text) else text
            if ext in ("xlsx", "xls"):
                frames = pd.read_excel(path, sheet_name=None, header=None)
                # Include sheet names — they're often meaningful labels
                # ("headcount", "budget") that don't appear in any cell.
                parts = [f"{name}\n{df.to_csv(index=False, header=False)}"
                         for name, df in frames.items()]
                return "\n".join(parts)[:max_chars]
            # csv / tsv / plain text
            return path.read_text(encoding="utf-8", errors="ignore")[:max_chars]
        except IndexingCancelled:
            raise
        except Exception:
            return ""

    def _file_sections(self, path: Path, name: str) -> Tuple[FileSections, str]:
        """Full-text sections of a file plus the text sample its catalog
        keywords are built from — see `_fulltext_extract.file_sections_from_path`."""
        return file_sections_from_path(path, name, max_file_bytes=self.max_file_bytes)

    def read_raw_bytes(
        self, file_id: str, *, max_bytes: Optional[int] = None
    ) -> Tuple[bytes, str, Optional[str]]:
        """Return the file's raw bytes + name + mime, unparsed. Used by the
        attach_file tool to persist the ORIGINAL file (a real .pdf/.xlsx) rather
        than a serialized/reparsed copy. `max_bytes` tightens the connection's
        own cap for this read (the file browser's preview budget)."""
        path = self._resolve(file_id, must_exist=True)
        if not path.is_file():
            raise ValueError(f"Not a file: {file_id}")
        limit = byte_limit(self.max_file_bytes, max_bytes)
        if limit and path.stat().st_size > limit:
            raise FileTooLargeError(
                f"File {file_id} exceeds the "
                f"{limit / 1024 / 1024:.0f} MB limit."
            )
        display = recover_filename(path.name)
        mime, _ = mimetypes.guess_type(display)
        return path.read_bytes(), display, mime

    def search_files(
        self, query: str, max_results: int = 200, content: bool = True,
        deadline=None, cancel_check=None, max_total_bytes=100_000_000, **_,
    ) -> List[Dict[str, Any]]:
        """Bounded live search. Partial coverage raises SearchStopped with hits.

        Text uses the streaming scanner; documents retain bounded extraction.
        For resumable deep text search use grep_files and its byte cursor.
        """
        import time
        from app.data_sources.clients.base import SearchStopped
        from app.data_sources.clients._streaming_grep import run_streaming_grep
        q = (query or "").strip()
        if not q:
            return []
        deadline = deadline if deadline is not None else time.monotonic() + 60
        results, incomplete = [], None
        remaining_bytes = max(0, int(max_total_bytes))
        files = self._iter_files(self._root(), recursive=True)
        if self._last_walk_truncated:
            incomplete = "catalog_limit"
        for path in files:
            if (cancel_check and cancel_check()) or time.monotonic() >= deadline:
                raise SearchStopped("deadline", results)
            try:
                entry = self._entry(path)
            except FileNotFoundError:
                continue
            matched = q.casefold() in self._rel_id(path).casefold()
            if not matched and content:
                if remaining_bytes <= 0:
                    incomplete = incomplete or "byte_budget"
                    continue  # Filename matches remain available without content I/O.
                if _ext(path.name) in DOC_EXTS | {"xlsx", "xls"}:
                    if entry["size"] > remaining_bytes:
                        incomplete = incomplete or "byte_budget"
                        continue
                    text = self._file_text(path)
                    remaining_bytes -= entry["size"]
                    matched = q.casefold() in text.casefold()
                    if not matched and (len(text) >= 200_000 or (self.max_file_bytes and entry["size"] > self.max_file_bytes)):
                        incomplete = incomplete or "extraction_limit"
                elif _ext(path.name) in GREPPABLE_EXTS:
                    sweep = run_streaming_grep(
                        candidates=[entry], open_stream=self._open_grep_stream,
                        pattern=q, is_regex=False, ignore_case=True,
                        first_match_per_file=True, cancel_check=cancel_check,
                        max_total_bytes=remaining_bytes,
                        time_budget_seconds=max(0.001, deadline-time.monotonic()))
                    remaining_bytes -= sweep["bytes_read"]
                    matched = bool(sweep["matches"])
                    if not sweep["coverage_complete"]:
                        incomplete = incomplete or (sweep["stop_reason"] if sweep["next_cursor"] else "skipped_files")
            if matched:
                results.append(entry)
                if len(results) >= max_results:
                    return results
        if incomplete:
            raise SearchStopped(incomplete, results)
        return results

    @contextmanager
    def _open_grep_stream(self, entry, offset, expected_version, check=lambda: None):
        from app.data_sources.clients._streaming_grep import FileChanged
        from app.data_sources.clients._local_grep_stream import LocalGrepStream
        path = self._resolve(entry["id"], must_exist=True)
        with path.open("rb") as stream:
            if _ext(path.name) not in RENDERED_GREP_EXTS:
                tracked = LocalGrepStream(stream, path, offset, expected_version, check)
                yield tracked, tracked, tracked.size
                tracked.validate()
                return
            # Emails and BI app files are grepped as their rendered text.
            # Those offsets do not correspond to source bytes, so keep strict
            # source identity and bounded extraction.
            def identity():
                stat = os.fstat(stream.fileno())
                return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
            version = identity()
            if expected_version and expected_version != version:
                raise FileChanged()
            from app.data_sources.clients._streaming_grep import ScanStopped
            cap = min(self.max_file_bytes or 20_000_000, 20_000_000)
            # A BI app or CAD file's size is mostly data / geometry; the outline is small
            # and its extraction bounded on its own, so only the
            # connection's file cap applies to the source.
            source_cap = (self.max_file_bytes or MAX_BI_SOURCE_BYTES) if (
                is_bi_ext(_ext(path.name)) or is_cad_ext(_ext(path.name))) else cap
            if os.fstat(stream.fileno()).st_size > source_cap:
                raise ScanStopped("too_large")
            data = self._file_text(path, max_chars=cap).encode("utf-8")
            with io.BytesIO(data) as rendered:
                rendered.seek(offset)
                yield rendered, version, len(data)
            if identity() != version:
                raise FileChanged()

    def grep_files(
        self,
        pattern: str,
        *,
        is_regex: bool = True,
        ignore_case: bool = False,
        file_ids: Optional[List[str]] = None,
        folder_id: Optional[str] = None,
        name_pattern: Optional[str] = None,
        recursive: bool = True,
        before: int = 0,
        after: int = 0,
        max_matches: int = 100,
        max_matches_per_file: int = 50,
        max_files: int = 500,
        max_bytes_per_file: Optional[int] = None,
        cursor: Optional[str] = None,
        time_budget_seconds: float = 60.0,
        cancel_check=None,
        **_,
    ) -> Dict[str, Any]:
        """Line-level grep under root: matching lines + context + sweep
        accounting (see `_streaming_grep.run_streaming_grep` for the contract).

        Candidates go through the SAME scoping as every other read: explicit
        file_ids resolve via `_resolve` (an off-glob id is reported as an
        access_denied skip, not silently dropped); sweep mode enumerates via
        `_iter_files`, which already applies junk/extension/glob filters.
        Text-vs-binary is decided by content sniff in the engine, NOT by
        extension — .log/.ndjson/extensionless text all grep fine.
        """
        from app.data_sources.clients._grep_common import (
            DEFAULT_MAX_BYTES_PER_FILE,
            SKIP_ACCESS_DENIED,
            SKIP_NOT_FOUND,
        )

        root = self._root()
        byte_cap = int(max_bytes_per_file) if max_bytes_per_file else DEFAULT_MAX_BYTES_PER_FILE

        candidates: List[Dict[str, Any]] = []
        if file_ids:
            for fid in file_ids:
                try:
                    path = self._resolve(fid, must_exist=True)
                    if not path.is_file():
                        raise ValueError(f"Not a file: {fid}")
                    rel = self._rel_id(path)
                    candidates.append({"id": rel, "path": rel, "size": path.stat().st_size})
                except GlobScopeError:
                    candidates.append({"id": str(fid), "skip_reason": SKIP_ACCESS_DENIED})
                except Exception:
                    candidates.append({"id": str(fid), "skip_reason": SKIP_NOT_FOUND})
        else:
            base = self._resolve(folder_id, enforce_scope=False) if folder_id else root
            if not base.is_dir():
                raise ValueError(f"Not a folder: {folder_id}")
            import fnmatch
            pat = (name_pattern or "").strip().lower()
            for p in self._iter_files(base, recursive=bool(recursive)):
                rel = self._rel_id(p)
                if pat and not (
                    fnmatch.fnmatch(p.name.lower(), pat) or fnmatch.fnmatch(rel.lower(), pat)
                ):
                    continue
                try:
                    size = p.stat().st_size
                except FileNotFoundError:
                    continue  # vanished between the walk and the stat
                candidates.append({"id": rel, "path": rel, "size": size})

        scope_key = "|".join([
            "network_dir", self.root_path, str(folder_id or ""), str(name_pattern or ""),
            str(bool(recursive)), ",".join(sorted(str(f) for f in (file_ids or []))),
            pattern, str(bool(is_regex)), str(bool(ignore_case)),
        ])
        from app.data_sources.clients._streaming_grep import run_streaming_grep
        result = run_streaming_grep(
            candidates=candidates,
            open_stream=self._open_grep_stream,
            pattern=pattern,
            is_regex=is_regex,
            ignore_case=ignore_case,
            before=before,
            after=after,
            max_matches=max_matches,
            max_matches_per_file=max_matches_per_file,
            max_files=max_files,
            max_bytes_per_file=byte_cap,
            scope_key=scope_key,
            cursor=cursor,
            time_budget_seconds=time_budget_seconds,
            cancel_check=cancel_check,
        )
        if not file_ids and getattr(self, "_last_walk_truncated", False):
            result["coverage_complete"] = False
            if not result["next_cursor"]:
                result["stop_reason"] = "catalog_limit"
                result["truncated"] = True
        return result

    def write_file(
        self,
        filename: str,
        content: Any,
        folder_id: Optional[str] = None,
        overwrite: bool = False,
        **_,
    ) -> Dict[str, Any]:
        if not self.writable:
            raise ValueError(
                "This network directory connection is read-only. Enable 'Allow "
                "Writes' on the connection to permit write_file."
            )
        if not filename or not filename.strip():
            raise ValueError("filename is required")

        # Compose the destination relative path (folder_id is a folder under root).
        rel = filename.strip().lstrip("/")
        if folder_id:
            rel = f"{folder_id.strip().strip('/')}/{rel}"
        target = self._resolve(rel, must_exist=False)
        if not self._allowed(target.name):
            raise ValueError(
                f"Extension not allowed by this connection: {target.name}"
            )
        if target.exists() and not overwrite:
            raise ValueError(
                f"File already exists: {self._rel_id(target)} (pass overwrite=true to replace)"
            )
        if target.is_dir():
            raise ValueError(f"Target is a directory: {filename}")

        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            data = content.encode("utf-8")
        elif isinstance(content, (bytes, bytearray)):
            data = bytes(content)
        else:
            # Fall back to a JSON/text serialization for structured payloads.
            data = json.dumps(content, default=str, ensure_ascii=False).encode("utf-8")
        if self.max_file_bytes and len(data) > self.max_file_bytes:
            raise ValueError(
                f"Refusing to write {len(data) / 1024 / 1024:.1f} MB — exceeds the "
                f"{self.max_file_bytes / 1024 / 1024:.0f} MB limit."
            )
        target.write_bytes(data)
        return self._entry(target)

    def copy_file(self, file_id: str, dest: str, overwrite: bool = False) -> Dict[str, Any]:
        """Convenience `cp` within the connection root: read a file's bytes and
        write them to a new relative path. Kept thin — write_file does the
        safety/overwrite checks."""
        src = self._resolve(file_id, must_exist=True)
        return self.write_file(dest, src.read_bytes(), overwrite=overwrite)

    # ---------------------------------------- DataSourceClient compatibility

    @property
    def description(self) -> str:
        scope = self.root_path or "(unconfigured)"
        mode = "read/write" if self.writable else "read-only"
        sql = (
            " Use execute_query with DuckDB SELECT or DESCRIBE for indexed captures, QVDs, Windows event logs and CAD files. "
            "Query indexed_files for file_id, table_name, status and reason. "
            "Report pending, failed, or truncated coverage when reporting totals. Discover fields with duckdb_columns() filtered by table_name and column_name. "
            "packets contains frames from ready captures; quote dotted protocol fields and UNNEST repeated values. "
            "events contains the records of ready .evtx logs (time_created in UTC; event_data is JSON). "
            "cad_files has one row per SOLIDWORKS / STEP file: part number, revision, material, properties (JSON) and components."
        ) if self.index_file_tables else ""
        return f"Network directory {scope} ({mode}).{sql}"

    @property
    def is_document_based(self) -> bool:
        return True

    def connect(self):
        # Nothing to open — filesystem access is on-demand. Validation happens
        # in test_connection() / on first access, so a not-yet-mounted share
        # surfaces a clean error there rather than crashing construction.
        return None

    def test_connection(self) -> Dict[str, Any]:
        try:
            root = self._root()
            if not os.access(root, os.R_OK):
                return {"success": False, "message": f"Directory not readable: {self.root_path}"}
            if self.writable and not os.access(root, os.W_OK):
                return {
                    "success": False,
                    "message": f"'Allow Writes' is on but the directory is not writable: {self.root_path}",
                }
            # Bounded on purpose: this proves the directory is readable, it
            # does not count it. A full walk of a large share takes longer
            # than the request that asked for the test can wait (and on
            # Postgres the idle transaction is dropped after 60s, failing the
            # save). The index run counts the files.
            n = len(self.list_files(recursive=self.recursive, limit=self.TEST_CONNECTION_FILE_PROBE))
            count = f"{n}+" if self._last_walk_truncated else str(n)
            return {"success": True, "message": f"Connected — {count} file(s) visible in {self.root_path}"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @staticmethod
    def _prior_meta(prior_catalog: dict[str, Any] | None, name: str) -> dict:
        """The previous run's `network_dir` metadata for a catalog row, or {}."""
        entry = (prior_catalog or {}).get(name)
        if isinstance(entry, dict):
            meta = entry.get("network_dir")
            if isinstance(meta, dict):
                return meta
        return {}

    @discovery_progress
    def get_schemas(self, progress_callback=None, prior_catalog=None, section_sink=None) -> List[Table]:
        """Index the directory into catalog rows per the connection's index tier:

        - `none`     → no catalog at all (listing/search go live at the tool
                       layer). Returns [].
        - `metadata` → one row per file with name/size/mtime, NO content read.
        - `content`  → metadata + extracted keywords/hash so search_files can
                       match by topic without re-parsing every file.
        - `fulltext` → content + every section of every file handed to
                       `section_sink` (the full-text index), which commits as
                       the walk goes. A file the sink already holds at the
                       same size+mtime is skipped, so an interrupted run
                       resumes where it stopped.

        `prior_catalog` ({table_name: metadata_json} from the previous index
        run) makes content indexing INCREMENTAL: a file whose size+mtime match
        its prior row reuses the stored keywords/hash instead of re-extracting
        — so a scheduled reindex of an unchanged PDF archive is a stat-only
        walk, not hours of pypdf. `progress_callback` gets a per-file tick,
        which doubles as the cancellation checkpoint (the indexing runner's
        callback raises IndexingCancelled once a cancel is requested).
        """
        from app.data_sources.clients.progress import make_reporter

        from app.data_sources.clients import _network_dir_tables as derived

        cache_owner = getattr(self, "_bow_connection_id", None) or self.root_path
        if self.index_mode == INDEX_NONE:
            derived.forget_versions(cache_owner, prior_catalog, set())
            # Live mode: nothing is cached; the tool layer lists/reads directly.
            return []
        files = self.list_files(recursive=self.recursive)
        schemas_by_table = {}
        cad_artifacts = []
        current_versions = set()
        self.pending_file_conversions = False
        reporter = make_reporter(progress_callback)
        reporter.phase("indexing files", total=len(files))
        tables: List[Table] = []
        for f in files:
            name = f["path"] or f["name"]
            meta = {
                "file_id": f["id"],
                "mime_type": f.get("mime_type"),
                "size": f.get("size"),
                "modified_at": f.get("modified_at"),
                "web_url": f.get("web_url"),
            }
            description = (
                f"File '{f['name']}' (type: {f.get('mime_type') or _ext(f['name']) or 'unknown'})."
            )
            fulltext = self.index_mode == INDEX_FULLTEXT and section_sink is not None
            has_table = self.index_file_tables and _ext(name) in derived.EXTENSIONS
            # A CAD file is both: a row of cad_files, and text to search.
            table_only = has_table and not is_cad_ext(_ext(name))
            if has_table:
                try:
                    source = derived.Source.resolve(self, name)
                    if not getattr(self, "defer_file_conversion", False):
                        source.prepare(self, lambda: reporter.item(name, done=len(tables)))
                    source = derived.Source.resolve(self, name)
                    status, reason = source.status()
                    if status != "ready" and not source.too_large:
                        self.pending_file_conversions = True
                    meta.update(sql_table=source.table_name, status=status, reason=reason,
                                cache_version=source.artifact.stem)
                    current_versions.add(source.artifact.stem)
                    schemas = schemas_by_table.setdefault(source.table_name, [])
                    if fulltext and table_only:
                        version = f"{f.get('size')}:{f.get('modified_at')}"
                        if not section_sink.is_current(name, version):
                            section_sink.write(name, name, version,
                                               FileSections([name_section(name)], status="no_text"))
                    description += f" SQL table {source.table_name}: {status}."
                    if status == "ready":
                        schema = source.schema()
                        schemas.append(schema)
                        if source.table_name == "cad_files":
                            cad_artifacts.append(source.artifact)
                except IndexingCancelled:
                    raise
                except (OSError, ValueError) as exc:
                    meta.update(status="failed", reason=str(exc))
            if table_only:
                pass
            elif fulltext:
                meta["index_version"] = 2
                version = f"{f.get('size')}:{f.get('modified_at')}"
                if section_sink.is_current(f["id"], version):
                    stored = section_sink.prior_meta(f["id"])
                    meta["keywords"] = stored.get("keywords") or []
                    meta["content_hash"] = stored.get("content_hash")
                    status = section_sink.prior_status(f["id"]) or "indexed"
                else:
                    try:
                        path = self._resolve(f["id"], must_exist=True)
                        doc, sample = self._file_sections(path, name)
                    except IndexingCancelled:
                        raise
                    except Exception:
                        doc, sample = FileSections(sections=[name_section(name)], status="error"), ""
                    meta["keywords"] = extract_file_keywords(sample, name, self.max_keywords)
                    meta["content_hash"] = hashlib.sha1(
                        sample.encode("utf-8", "ignore")
                    ).hexdigest() if sample else None
                    status = doc.status
                    section_sink.write(f["id"], name, version, doc, meta={
                        "keywords": meta["keywords"], "content_hash": meta["content_hash"],
                    })
                meta["indexed"] = status != "error"
                meta["fulltext"] = status
                meta["content_coverage"] = {
                    "indexed": "full", "partial": "partial",
                }.get(status, "unavailable")
                description += " Full text is indexed." if status == "indexed" else (
                    " Full text is indexed up to a size limit." if status == "partial"
                    else " No extractable text; findable by name only."
                )
                if meta.get("keywords"):
                    description += " Keywords: " + ", ".join(meta["keywords"][:15]) + "."
            elif self.index_content:
                meta["index_version"] = 2
                meta["content_coverage"] = "prefix_sample"
                meta["sample_max_bytes"] = 200_000 if _ext(f["name"]) in TEXT_EXTS | {"csv", "tsv"} else None
                prior = self._prior_meta(prior_catalog, name)
                if (
                    prior.get("indexed")
                    and prior.get("index_version") == 2
                    and prior.get("size") == f.get("size")
                    and prior.get("modified_at") == f.get("modified_at")
                ):
                    # Unchanged since the last run — reuse the stored keywords
                    # and hash instead of re-reading/re-parsing the file.
                    meta["keywords"] = prior.get("keywords") or []
                    meta["content_hash"] = prior.get("content_hash")
                    meta["indexed"] = True
                    meta["content_coverage"] = prior.get("content_coverage", "prefix_sample")
                else:
                    try:
                        # Through the chokepoint, never `root / id`: the
                        # confinement + scope checks apply to indexing too.
                        path = self._resolve(f["id"], must_exist=True)
                        text = self._file_text(path)
                        # Index the RELATIVE PATH, not just the basename: a case
                        # folder (`6044534/…`) is how people find these files.
                        meta["keywords"] = extract_file_keywords(text, name, self.max_keywords)
                        meta["content_hash"] = hashlib.sha1(
                            (text or "").encode("utf-8", "ignore")
                        ).hexdigest() if text else None
                        meta["indexed"] = True
                        if not text:
                            meta["content_coverage"] = "unavailable"
                    except IndexingCancelled:
                        raise
                    except Exception:
                        meta["indexed"] = False
                description += " Content keywords use a bounded sample."
                if meta.get("keywords"):
                    description += " Keywords: " + ", ".join(meta["keywords"][:15]) + "."
            tables.append(Table(
                name=name,
                description=description,
                columns=[],
                pks=[],
                fks=[],
                metadata_json={"network_dir": meta},
            ))
            # Per-file progress tick — also the cancel checkpoint: the runner's
            # callback raises IndexingCancelled here once a cancel is requested.
            reporter.tick(f["id"])
        if not self._last_walk_truncated:
            derived.forget_versions(cache_owner, prior_catalog, current_versions)
        if cad_artifacts:
            derived._cad_parquet.store_joined(cad_artifacts)
        if schemas_by_table:
            by_name = {t.name: t for t in tables}
            for relation in derived.catalog_relations(schemas_by_table):
                if relation.name == "indexed_files":
                    relation.metadata_json["catalog_capped"] = self._last_walk_truncated
                # An extensionless real file may also be named "packets".
                # Retain both the file metadata and the SQL schema on that row.
                if relation.name in by_name:
                    relation.metadata_json.update(by_name[relation.name].metadata_json)
                    tables[tables.index(by_name[relation.name])] = relation
                else:
                    tables.append(relation)
        reporter.done()
        if section_sink is not None and self.index_mode == INDEX_FULLTEXT:
            section_sink.walk_truncated = bool(self._last_walk_truncated)
            section_sink.flush()
        if self._last_walk_truncated:
            import logging
            logging.getLogger(__name__).warning(
                "network_dir: catalog capped at %d files (max_catalog_objects); "
                "narrow the include-patterns to index more of %s.",
                self.max_catalog_objects, self.root_path,
            )
        return tables

    def get_schema(self, table_name: str) -> Optional[Table]:
        for t in self.get_schemas():
            if t.name == table_name:
                return t
        return None

    def prompt_schema(self) -> str:
        tables = self.get_schemas()
        if not tables:
            return "No files available in the configured directory."
        lines = [f"Directory catalog ({len(tables)} entries):"]
        for t in tables:
            if (t.metadata_json or {}).get("network_dir_relation"):
                lines.append(f"- {t.name} (SQL table). {t.description}")
                continue
            meta = (t.metadata_json or {}).get("network_dir", {})
            lines.append(f"- {t.name} ({meta.get('mime_type') or 'file'})")
        return "\n".join(lines)

    def execute_query(
        self, query: Optional[str] = None, table_name: Optional[str] = None, **kwargs
    ):
        """Read a file by id or run a read-only query against indexed tables."""
        if isinstance(query, str) and query.strip().startswith("{"):
            try:
                spec = json.loads(query)
                fid = spec.get("file_id")
                if fid:
                    return self.read_file(fid, sheet=spec.get("sheet"), max_bytes=spec.get("max_bytes"))
            except json.JSONDecodeError:
                pass
        if table_name:
            return self.read_file(table_name, sheet=kwargs.get("sheet"))
        if query:
            if self.index_file_tables:
                # Preserve the historical file-id form, including SQL-looking names.
                # read_file enforces the directory scope even for a matching real path.
                try:
                    is_file = (self._root() / query).is_file()
                except (OSError, ValueError):
                    is_file = False
                if is_file:
                    return self.read_file(query, sheet=kwargs.get("sheet"))
                from app.data_sources.clients._network_dir_tables import query_tables, reads_as_statements
                if not reads_as_statements(query):
                    return self.read_file(query, sheet=kwargs.get("sheet"))
                return query_tables(self, query)
            return self.read_file(query, sheet=kwargs.get("sheet"))
        raise ValueError("Provide table_name or query (file id) to read a file")
