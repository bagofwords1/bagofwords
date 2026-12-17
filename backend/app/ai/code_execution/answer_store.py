"""Answers of `llm.*` in generated code: an in-process LRU in front of a table.

One entry = one validated answer for (organization, model record, model
fingerprint, question, value). Questions are cached one by one, not per call,
so ``llm.decide(df, {a, b})`` followed by ``llm.classify`` with ``a``'s labels
is a hit, and adding a third question sends only that question.

Writes happen **as answers arrive**: ``put`` buffers, and the buffer is
flushed every ``FLUSH_EVERY`` answers or ``FLUSH_INTERVAL_S``, whichever comes
first, plus once when a call ends or is cancelled. A run cut off by a timeout,
Stop, a crash or a deploy keeps everything flushed so far, and the next run
pays only for the rest. Inserts are ON CONFLICT DO NOTHING (two workers may
answer the same value at once).

Only answers are cached: valid ones and explicit refusals (DECLINED). A
failed request never is, so a re-run asks again.

Privacy: rows hold hashes of the value and question, never the value itself;
the answer is encrypted at rest (EncryptedJSON). Every read filters by
organization: answers are never shared across organizations. A user only gets
a cached answer for a value their own code read through their own access (the
key is the value), so the cache cannot reveal data across users either.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

FLUSH_EVERY = 1000
FLUSH_INTERVAL_S = 2.0
READ_CHUNK = 500
# Bound parameters per read (values x questions); SQLite allows 32,766.
READ_PARAMS = 4000
DEFAULT_CACHE_DAYS = 90
MAX_CACHE_DAYS = 3650

Key = Tuple[str, str]  # (spec_hash, value_hash)


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def model_fingerprint(model_row: Any) -> str:
    """What decides a model's answers: the wire model id plus, for decision
    models, the format and path. A pinned version change (jev-1.14.0 ->
    jev-1.15.0) is a different fingerprint, so old answers are not reused."""
    kind = getattr(model_row, "model_kind", "chat") or "chat"
    parts: Dict[str, Any] = {"kind": kind, "model_id": getattr(model_row, "model_id", None)}
    if kind == "decision":
        from app.ai.llm.decisions import decision_settings
        s = decision_settings(model_row)
        parts.update(api_model_id=s["api_model_id"], fmt=s["decision_format"], path=s["decision_path"])
    else:
        cfg = dict(getattr(model_row, "config", None) or {})
        if cfg.get("api_model_id"):
            parts["api_model_id"] = cfg["api_model_id"]
    return sha(canonical(parts))


class AnswerLRU:
    """Process-wide LRU in front of the table (fast path; also the whole cache
    when an org keeps answers in memory only)."""

    def __init__(self, max_entries: int = 500_000):
        self._max = max_entries
        self._d: "OrderedDict[tuple, dict]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple) -> Optional[dict]:
        with self._lock:
            hit = self._d.get(key)
            if hit is not None:
                self._d.move_to_end(key)
            return hit

    def put(self, key: tuple, value: dict) -> None:
        with self._lock:
            self._d[key] = value
            self._d.move_to_end(key)
            while len(self._d) > self._max:
                self._d.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._d.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._d)


ANSWER_LRU = AnswerLRU()


def _insert(dialect: str, table):
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(table)


class AnswerStore:
    """The cache of one SandboxLLM (one run), for one organization. Not
    thread-safe: used from the event loop only."""

    def __init__(self, organization_id: str, *, cache_days: int = DEFAULT_CACHE_DAYS,
                 lru: Optional[AnswerLRU] = None, session_maker=None):
        self.organization_id = str(organization_id)
        self.cache_days = max(0, min(MAX_CACHE_DAYS, int(cache_days)))
        self.lru = lru if lru is not None else ANSWER_LRU
        self._session_maker = session_maker
        self._buffer: List[dict] = []
        self._last_flush = time.monotonic()
        self._flushes: set = set()
        self.db_hits = 0
        self.lru_hits = 0
        self.flushed = 0
        self.write_errors = 0

    @property
    def persistent(self) -> bool:
        return self.cache_days > 0

    def _sm(self):
        if self._session_maker is None:
            from app.dependencies import async_session_maker
            self._session_maker = async_session_maker
        return self._session_maker

    def _lru_key(self, model_record_id: str, fp: str, key: Key) -> tuple:
        return (self.organization_id, model_record_id, fp, key[0], key[1])

    # ── reads ────────────────────────────────────────────────────────────
    async def get_many(self, model_record_id: str, fp: str, keys: Iterable[Key]) -> Dict[Key, dict]:
        """Answers for the keys that have one (LRU first, then the table)."""
        out: Dict[Key, dict] = {}
        misses: Dict[str, List[str]] = {}
        for k in keys:
            hit = self.lru.get(self._lru_key(model_record_id, fp, k))
            if hit is not None:
                out[k] = hit
                self.lru_hits += 1
            else:
                misses.setdefault(k[0], []).append(k[1])
        if not misses or not self.persistent:
            return out
        from sqlalchemy import select
        from app.models.llm_answer_cache import LLMAnswerCache as T

        cutoff = datetime.utcnow() - timedelta(days=self.cache_days)
        # One query per chunk of values, for every question at once. The
        # filter is the unique key's columns only (exact lookups on its
        # index); age is checked here, because a created_at condition lets
        # the planner pick the (org, created_at) index and scan every answer
        # the org has.
        specs = sorted(misses)
        wanted = {(sh, vh) for sh, vhs in misses.items() for vh in vhs}
        values = sorted({vh for vhs in misses.values() for vh in vhs})
        per = max(1, READ_PARAMS // max(1, len(specs)))
        try:
            async with self._sm()() as db:
                for i in range(0, len(values), per):
                    chunk = values[i:i + per]
                    rows = (await db.execute(
                        select(T.spec_hash, T.value_hash, T.answer, T.created_at)
                        .where(T.organization_id == self.organization_id)
                        .where(T.model_record_id == model_record_id)
                        .where(T.model_fingerprint == fp)
                        .where(T.spec_hash.in_(specs))
                        .where(T.value_hash.in_(chunk))
                    )).all()
                    for sh, vh, answer, created_at in rows:
                        k = (sh, vh)
                        if k not in wanted or created_at is None or created_at < cutoff:
                            continue
                        if not isinstance(answer, dict):
                            continue  # unreadable (lost encryption key): ask again
                        out[k] = answer
                        self.lru.put(self._lru_key(model_record_id, fp, k), answer)
                        self.db_hits += 1
        except Exception as e:  # noqa: BLE001 - a cache read never fails the call
            logger.warning("llm answer cache: read failed: %s", e)
        return out

    # ── writes ───────────────────────────────────────────────────────────
    def put(self, model_record_id: str, fp: str, key: Key, answer: dict) -> None:
        self.lru.put(self._lru_key(model_record_id, fp, key), answer)
        if not self.persistent:
            return
        self._buffer.append({
            "id": str(uuid.uuid4()), "organization_id": self.organization_id,
            "model_record_id": model_record_id, "model_fingerprint": fp,
            "spec_hash": key[0], "value_hash": key[1], "answer": answer,
            "created_at": datetime.utcnow(),
        })
        if len(self._buffer) >= FLUSH_EVERY or time.monotonic() - self._last_flush >= FLUSH_INTERVAL_S:
            self._schedule_flush()

    def _schedule_flush(self) -> None:
        rows, self._buffer = self._buffer, []
        self._last_flush = time.monotonic()
        if not rows:
            return
        task = asyncio.get_running_loop().create_task(self._write(rows))
        self._flushes.add(task)
        task.add_done_callback(self._flushes.discard)

    async def _write(self, rows: List[dict]) -> None:
        from app.models.llm_answer_cache import LLMAnswerCache as T
        try:
            async with self._sm()() as db:
                dialect = db.get_bind().dialect.name
                for i in range(0, len(rows), 500):
                    stmt = _insert(dialect, T.__table__).values(rows[i:i + 500]).on_conflict_do_nothing(
                        index_elements=["organization_id", "model_record_id", "model_fingerprint",
                                        "spec_hash", "value_hash"])
                    await db.execute(stmt)
                await db.commit()
            self.flushed += len(rows)
        except Exception as e:  # noqa: BLE001 - answers stay in the LRU; a re-run asks again
            self.write_errors += len(rows)
            logger.warning("llm answer cache: write of %d answers failed: %s", len(rows), e)

    async def flush(self) -> None:
        """Write what is buffered and wait for every write in flight."""
        self._schedule_flush()
        while self._flushes:
            await asyncio.gather(*list(self._flushes), return_exceptions=True)


# ── retention ───────────────────────────────────────────────────────────────

def cache_days_from_config(config: Optional[dict]) -> int:
    raw = None
    if isinstance(config, dict):
        entry = config.get("sandbox_llm_cache_days")
        raw = entry.get("value") if isinstance(entry, dict) else entry
    try:
        days = int(raw) if raw is not None else DEFAULT_CACHE_DAYS
    except (TypeError, ValueError):
        days = DEFAULT_CACHE_DAYS
    return max(0, min(MAX_CACHE_DAYS, days))


async def purge_expired(now: Optional[datetime] = None) -> int:
    """Nightly: delete answers older than each org's window (the shorter of
    ``sandbox_llm_cache_days`` and its report retention, when that is set; 0
    days keeps none), and the answers of deleted models and organizations.
    Runs whatever the license: it bounds a cache, it is not retention."""
    from sqlalchemy import delete, select
    from app.dependencies import async_session_maker
    from app.models.llm_answer_cache import LLMAnswerCache as T
    from app.models.llm_model import LLMModel
    from app.models.organization import Organization
    from app.models.organization_settings import OrganizationSettings

    now = now or datetime.utcnow()
    deleted = 0
    async with async_session_maker() as db:
        orgs = (await db.execute(
            select(Organization.id, Organization.deleted_at, OrganizationSettings.config)
            .outerjoin(OrganizationSettings, Organization.id == OrganizationSettings.organization_id)
            .execution_options(org_scope="system")
        )).all()
        cached_orgs = {r[0] for r in (await db.execute(
            select(T.organization_id).distinct().execution_options(org_scope="system"))).all()}
        live = {}
        for org_id, deleted_at, config in orgs:
            if deleted_at is None:
                live[str(org_id)] = config
        for org_id in cached_orgs:
            if org_id not in live:
                res = await db.execute(delete(T).where(T.organization_id == org_id)
                                       .execution_options(org_scope="system"))
                deleted += int(getattr(res, "rowcount", 0) or 0)
                continue
            config = live[org_id]
            days = cache_days_from_config(config)
            try:
                from app.services.retention.settings import REPORT_RETENTION_KEY, days_from_config
                report_days = days_from_config(config, REPORT_RETENTION_KEY)
                if report_days:
                    days = min(days, int(report_days))
            except Exception:  # noqa: BLE001
                pass
            cutoff = now - timedelta(days=days)
            res = await db.execute(delete(T).where(T.organization_id == org_id).where(T.created_at < cutoff)
                                   .execution_options(org_scope="system"))
            deleted += int(getattr(res, "rowcount", 0) or 0)
        # Answers of models that no longer exist or were deleted.
        live_models = select(LLMModel.id).where(LLMModel.deleted_at.is_(None))
        res = await db.execute(delete(T).where(T.model_record_id.not_in(live_models))
                               .execution_options(org_scope="system"))
        deleted += int(getattr(res, "rowcount", 0) or 0)
        await db.commit()
    if deleted:
        logger.info("llm answer cache: purged %d answers", deleted)
    return deleted


PURGE_JOB_ID = "purge_llm_answer_cache_daily"


async def purge_expired_job() -> int:
    """The nightly job. It fires in every worker (shared job store), so it
    claims the run first: only one worker deletes."""
    from app.core.scheduler import claim_scheduled_run

    if not await asyncio.to_thread(claim_scheduled_run, PURGE_JOB_ID):
        return 0
    return await purge_expired()
