"""In-process result cache for Trino / Starburst queries.

Starburst's own results cache is configured on the cluster (Galaxy: the
cluster's "Cache query results" setting; Enterprise: ``results-cache.*`` in the
coordinator config) and holds at most 1 MB per result. This cache sits in BOW
in front of the cluster, so a repeated query (a dashboard refresh, the agent
re-reading a step) is answered without a round trip, whatever the cluster's
setup.

Safety rules:

* **One identity, one entry.** The key covers everything that decides what a
  query may see: coordinator, catalog, role, timezone and the signed-in
  identity (user, a hash of the password or token, the Kerberos principal or
  the delegated user). Two people never share an entry, as on Starburst.
* **Read statements only**, and none whose answer moves with the clock or
  with chance (``now()``, ``current_date``, ``random()``, ``uuid()`` …).
* **Bounded.** Entries expire after the connection's TTL; results above a
  row cap are not stored; the oldest entries go first past an entry cap.
* Callers get a copy, so a caller mutating its DataFrame cannot change what
  the next caller reads.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Optional, Tuple

import pandas as pd

MAX_ENTRIES_ENV = "BOW_TRINO_RESULT_CACHE_MAX_ENTRIES"
MAX_ROWS_ENV = "BOW_TRINO_RESULT_CACHE_MAX_ROWS"
DEFAULT_MAX_ENTRIES = 256
DEFAULT_MAX_ROWS = 100_000

# Statements whose result may be reused: a plain read.
_READ_START = re.compile(r"^\s*(?:\(\s*)*(select|with|values|table|show|describe)\b", re.IGNORECASE)
# Functions whose value changes between two identical runs.
_VOLATILE = re.compile(
    r"\b(now|current_date|current_time|current_timestamp|localtime|localtimestamp|"
    r"random|rand|uuid|shuffle|current_user|current_role|current_catalog|current_schema)\b",
    re.IGNORECASE,
)
_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, default)))
    except (TypeError, ValueError):
        return default


def _strip_comments(sql: str) -> str:
    return _BLOCK_COMMENT.sub(" ", _LINE_COMMENT.sub(" ", sql or ""))


def normalize_sql(sql: str) -> str:
    """Whitespace- and trailing-semicolon-insensitive form of `sql`.

    Comments are kept: a comment can sit inside a string literal, and telling
    the two apart needs a tokenizer. Case is kept: identifiers and literals
    may be case-sensitive."""
    return " ".join((sql or "").split()).rstrip("; ").strip()


def is_cacheable(sql: str) -> bool:
    body = _strip_comments(sql)
    if not _READ_START.match(body):
        return False
    return _VOLATILE.search(body) is None


def _digest(*parts: Optional[str]) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(b"\x00" if part is None else b"\x01" + str(part).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


class ResultCache:
    def __init__(self, max_entries: Optional[int] = None, max_rows: Optional[int] = None):
        self._max_entries = max_entries
        self._max_rows = max_rows
        self._entries: "OrderedDict[str, Tuple[float, pd.DataFrame]]" = OrderedDict()
        self._lock = threading.Lock()

    @property
    def max_entries(self) -> int:
        return self._max_entries or _env_int(MAX_ENTRIES_ENV, DEFAULT_MAX_ENTRIES)

    @property
    def max_rows(self) -> int:
        return self._max_rows or _env_int(MAX_ROWS_ENV, DEFAULT_MAX_ROWS)

    @staticmethod
    def key(scope: str, sql: str) -> str:
        return _digest(scope, normalize_sql(sql))

    def get(self, key: str) -> Optional[pd.DataFrame]:
        now = time.monotonic()
        with self._lock:
            hit = self._entries.get(key)
            if hit is None:
                return None
            expires_at, frame = hit
            if expires_at <= now:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
        return frame.copy(deep=True)

    def put(self, key: str, frame: pd.DataFrame, ttl_seconds: float) -> bool:
        if ttl_seconds <= 0 or len(frame) > self.max_rows:
            return False
        stored = frame.copy(deep=True)
        now = time.monotonic()
        with self._lock:
            self._entries[key] = (now + ttl_seconds, stored)
            self._entries.move_to_end(key)
            for k in [k for k, (exp, _) in self._entries.items() if exp <= now]:
                del self._entries[k]
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)
        return True

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


# One per worker process, shared by every Trino / Starburst connection.
RESULT_CACHE = ResultCache()


def identity_scope(client) -> str:
    """What decides which rows `client` may see, hashed. Secrets are hashed
    with the rest and never kept in clear."""
    return _digest(
        type(client).__name__,
        client.protocol, client.host, str(client.port),
        client.catalog, ",".join(client.additional_catalogs),
        client.role, client.timezone,
        client.user, client.password, client.access_token,
        "kerberos" if client.use_kerberos else None,
        client.kerberos_principal, client.kerberos_password, client.kerberos_impersonate,
        "skip-server-cache" if getattr(client, "skip_server_results_cache", False) else None,
    )
