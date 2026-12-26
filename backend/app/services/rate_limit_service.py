"""Sliding-window rate limits: per-user prompts and per-organization webhooks.

Community feature (no license gate). Configured in AI settings:

  * ``prompt_rate_limit_per_minute`` / ``_per_hour`` / ``_per_day`` — how many
    prompts ONE user may send in the window. Every user has their own budget;
    the numbers apply to each user of the organization separately.
  * ``webhook_rate_limit_per_min`` / ``webhook_rate_limit_per_hour`` — how many
    inbound webhook deliveries the ORGANIZATION accepts in the window.

0 (shown as an empty field) means no limit for that window.

Design (cost first — this runs on every prompt):

  * Off costs nothing. The limits come from the organization's settings, which
    are already joined into every ``Organization`` load; when no window is set
    the check returns before touching the database.
  * On PostgreSQL it is two round trips on the caller's session and
    transaction (no extra connection): a transaction-scoped advisory lock on
    this one subject, then one statement that counts every window and inserts
    the request only if it fits in all of them. The count is a range scan of
    one composite index ``(scope, organization_id, subject_id, occurred_at)``
    over the widest window. Only *accepted* requests are recorded, so that
    range holds at most ``limit`` rows: the work is bounded by the limit, not
    by the size of this table or of ``completions`` (never read).
  * Sliding windows (now − 60 s / 3600 s / 86400 s), so no burst at a window
    boundary.
  * Exact under concurrency: concurrent requests of the same subject are
    serialized (PostgreSQL: the advisory lock; SQLite: its single writer lock,
    taken by inserting first inside a SAVEPOINT that is rolled back over a
    limit). A refused request consumes nothing. The lock is released when the
    caller commits — right after the prompt row is written — and other users
    are never serialized with each other.
  * The recorded event commits or rolls back with the prompt itself: a prompt
    that fails to be created does not count.
  * Rows older than one day are useless; ``prune_rate_limit_events`` (daily
    maintenance job) deletes them.

Where it is enforced: see ``check_prompt_rate_limit`` callers —
``CompletionService`` (web UI, API keys, Slack/Teams/WhatsApp/email, dashboard
and artifact chat, saved-prompt runs, queued prompts, steers that become new
prompts) and the MCP ``tools/call`` route for tools that run the agent. Not
counted: scheduled runs, webhook-triggered runs, sub-agents, machine wakes
(check-ins, waits, eval wakes), test/eval runs and an admin running a prompt
for other people.
"""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

from sqlalchemy import and_, case, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.rate_limit_event import RateLimitEvent

logger = logging.getLogger(__name__)

SCOPE_PROMPT = "prompt"
SCOPE_WEBHOOK = "webhook"

# (window name, seconds), narrowest first.
WINDOWS: Tuple[Tuple[str, int], ...] = (("minute", 60), ("hour", 3600), ("day", 86400))
_WINDOW_SECONDS = dict(WINDOWS)

PROMPT_LIMIT_KEYS = {
    "minute": "prompt_rate_limit_per_minute",
    "hour": "prompt_rate_limit_per_hour",
    "day": "prompt_rate_limit_per_day",
}
WEBHOOK_LIMIT_KEYS = {
    "minute": "webhook_rate_limit_per_min",
    "hour": "webhook_rate_limit_per_hour",
}
# Every settings key that is a rate limit: a whole number >= 0, 0 = no limit.
RATE_LIMIT_SETTING_KEYS = frozenset(PROMPT_LIMIT_KEYS.values()) | frozenset(WEBHOOK_LIMIT_KEYS.values())
MAX_RATE_LIMIT = 1_000_000

# Events are kept a little past the widest window, then pruned.
RETENTION = timedelta(days=2)


class RateLimitExceeded(AppError):
    """A request over one of its windows. HTTP 429 with ``Retry-After``."""

    def __init__(self, *, scope: str, window: str, limit: int, retry_after: int):
        self.scope = scope
        self.window = window
        self.limit = limit
        self.retry_after = retry_after
        if scope == SCOPE_PROMPT:
            message = (
                f"You have sent {limit} prompt{'s' if limit != 1 else ''} in the last {window}, "
                f"the limit set by your organization. Try again in {_human_wait(retry_after)}."
            )
        else:
            message = "Rate limit exceeded"
        super().__init__(
            ErrorCode.PROMPT_RATE_LIMITED if scope == SCOPE_PROMPT else "webhook.rate_limited",
            message,
            status_code=429,
            params={"window": window, "limit": limit, "retry_after": retry_after,
                    "retry_after_minutes": max(1, math.ceil(retry_after / 60))},
            headers={"Retry-After": str(retry_after)},
        )


def _human_wait(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = math.ceil(seconds / 60)
    if minutes < 90:
        return f"{minutes} minutes"
    return f"{math.ceil(minutes / 60)} hours"


def normalize_rate_limit(value) -> int:
    """Settings-save validation: empty/None → 0 (no limit), else a whole
    number in 0..MAX_RATE_LIMIT. Raises ValueError otherwise (refused, not
    coerced)."""
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise ValueError("A rate limit must be a whole number (0 or empty for no limit).")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped.isdigit():
            raise ValueError("A rate limit must be a whole number (0 or empty for no limit).")
        value = int(stripped)
    if not isinstance(value, int):
        raise ValueError("A rate limit must be a whole number (0 or empty for no limit).")
    if value < 0 or value > MAX_RATE_LIMIT:
        raise ValueError(f"A rate limit must be between 0 and {MAX_RATE_LIMIT:,}.")
    return value


def _config_value(org_settings, key: str):
    if org_settings is None:
        return None
    raw = org_settings.get_config(key)
    return getattr(raw, "value", raw)


def _limits_from(org_settings, keys: Dict[str, str], defaults: Optional[Dict[str, int]] = None) -> Dict[str, int]:
    """{window: limit} for the windows that have a positive limit."""
    out: Dict[str, int] = {}
    for window, key in keys.items():
        value = _config_value(org_settings, key)
        if value is None and defaults:
            value = defaults.get(window)
        try:
            n = int(value) if value is not None and not isinstance(value, bool) else 0
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            out[window] = n
    return out


async def _org_settings(db: AsyncSession, organization):
    """The organization's settings without an extra query when, as usual, they
    were joined into the Organization load. Never creates settings."""
    loaded = organization.__dict__.get("settings") if organization is not None else None
    if loaded is not None:
        return loaded
    from app.models.organization_settings import OrganizationSettings
    return (await db.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == str(organization.id))
    )).scalar_one_or_none()


async def prompt_limits(db: AsyncSession, organization) -> Dict[str, int]:
    return _limits_from(await _org_settings(db, organization), PROMPT_LIMIT_KEYS)


async def webhook_limits(db: AsyncSession, organization_id: str) -> Dict[str, int]:
    from app.models.organization_settings import OrganizationSettings
    org_settings = (await db.execute(
        select(OrganizationSettings).where(OrganizationSettings.organization_id == str(organization_id))
    )).scalar_one_or_none()
    # The per-minute default (60) predates this module and stays the default.
    return _limits_from(org_settings, WEBHOOK_LIMIT_KEYS, defaults={"minute": 60})


async def consume(
    db: AsyncSession,
    *,
    scope: str,
    organization_id: str,
    subject_id: str,
    limits: Dict[str, int],
    now: Optional[datetime] = None,
    dry_run: bool = False,
) -> None:
    """Count one request against ``limits`` ({window: max}) or raise
    ``RateLimitExceeded``. Writes on ``db`` (inside a SAVEPOINT); the caller's
    commit makes it durable. No-op when ``limits`` is empty.

    ``dry_run``: only refuse a subject that is already at a limit, writing
    nothing (an early answer before a caller does work it would throw away).
    """
    if not limits:
        return
    now = now or datetime.utcnow()
    organization_id = str(organization_id)
    subject_id = str(subject_id)
    widest = max(_WINDOW_SECONDS[w] for w in limits)
    key = and_(
        RateLimitEvent.scope == scope,
        RateLimitEvent.organization_id == organization_id,
        RateLimitEvent.subject_id == subject_id,
    )
    starts = {w: now - timedelta(seconds=_WINDOW_SECONDS[w]) for w in limits}

    async def _counts() -> Dict[str, int]:
        row = (await db.execute(
            select(*[
                func.coalesce(func.sum(case((RateLimitEvent.occurred_at > starts[w], 1), else_=0)), 0)
                for w in limits
            ]).where(key, RateLimitEvent.occurred_at > now - timedelta(seconds=widest))
        )).one()
        return dict(zip(limits.keys(), (int(c or 0) for c in row)))

    if dry_run:
        prior = await _counts()
    elif db.get_bind().dialect.name == "postgresql":
        # Two round trips. 1) Serialize concurrent requests of the same
        # subject (only); released at the caller's commit/rollback. It must be
        # its own statement: a statement's snapshot is taken when it starts,
        # so the count below then sees every request that went before.
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"bow-rate:{scope}:{organization_id}:{subject_id}"},
        )
        # 2) Count every window and insert this request only if it fits in
        # all of them — no savepoint, nothing to undo on a refusal.
        windows = list(limits)
        sums = ", ".join(
            f"coalesce(sum(CASE WHEN occurred_at > :start_{w} THEN 1 ELSE 0 END), 0) AS n_{w}" for w in windows
        )
        fits = " AND ".join(f"c.n_{w} < :limit_{w}" for w in windows)
        params = {"scope": scope, "org": organization_id, "subject": subject_id, "now": now,
                  "widest_start": now - timedelta(seconds=widest)}
        for w in windows:
            params[f"start_{w}"] = starts[w]
            params[f"limit_{w}"] = limits[w]
        inserted = (await db.execute(text(
            f"WITH c AS (SELECT {sums} FROM rate_limit_events "
            "WHERE scope = :scope AND organization_id = :org AND subject_id = :subject "
            "AND occurred_at > :widest_start) "
            "INSERT INTO rate_limit_events (scope, organization_id, subject_id, occurred_at) "
            f"SELECT :scope, :org, :subject, :now FROM c WHERE {fits} RETURNING id"
        ), params)).first()
        if inserted is not None:
            return
        prior = await _counts()
    else:
        # SQLite (development): insert first, inside a SAVEPOINT. The insert
        # takes SQLite's single writer lock, so a concurrent request waits
        # there and then counts this row; over a limit, roll the row back.
        savepoint = await db.begin_nested()
        try:
            db.add(RateLimitEvent(scope=scope, organization_id=organization_id,
                                  subject_id=subject_id, occurred_at=now))
            await db.flush()
            with_this = await _counts()
            if all(with_this[w] <= limit for w, limit in limits.items()):
                await savepoint.commit()
                return
            await savepoint.rollback()
        except Exception:
            if savepoint.is_active:
                await savepoint.rollback()
            raise
        prior = {w: c - 1 for w, c in with_this.items()}

    # Events already in each window, this request excluded.
    over = [w for w, limit in limits.items() if prior[w] >= limit]
    if not over:
        return

    # Refused (rare path): when does a slot open in every exceeded window?
    # Window w has room again once its (prior - limit + 1)-th oldest event
    # ages out of it.
    waits: Dict[str, int] = {}
    for w in over:
        oldest = (await db.execute(
            select(RateLimitEvent.occurred_at)
            .where(key, RateLimitEvent.occurred_at > starts[w])
            .order_by(RateLimitEvent.occurred_at.asc())
            .offset(prior[w] - limits[w])
            .limit(1)
        )).scalar_one_or_none()
        wait = 1
        if oldest is not None:
            wait = max(1, math.ceil((oldest + timedelta(seconds=_WINDOW_SECONDS[w]) - now).total_seconds()))
        waits[w] = wait
    window = max(over, key=lambda w: waits[w])
    retry_after = waits[window]
    logger.info("rate limit: %s %s/%s refused (%s >= %s per %s), retry in %ss",
                scope, organization_id, subject_id, prior[window], limits[window], window, retry_after)
    raise RateLimitExceeded(scope=scope, window=window, limit=limits[window], retry_after=retry_after)


def _with_overrides(limits: Dict[str, int], overrides: Optional[Dict[str, int]]) -> Dict[str, int]:
    """``limits`` with a harness's values applied: a window it sets replaces
    the organization's, and 0 lifts that window's limit."""
    if not overrides:
        return limits
    out = dict(limits)
    for window, value in overrides.items():
        if window not in _WINDOW_SECONDS:
            continue
        if value and value > 0:
            out[window] = min(int(value), MAX_RATE_LIMIT)
        else:
            out.pop(window, None)
    return out


async def check_prompt_rate_limit(db: AsyncSession, organization, user,
                                  overrides: Optional[Dict[str, int]] = None) -> None:
    """Enforce the organization's per-user prompt limits for ``user``.

    ``overrides`` are the limits of the harness this prompt runs with
    (app.ai.harness.rate_limit_overrides): ``{window: limit}``, 0 = no limit
    for that window. The count stays per person, whatever harness they use, so
    switching harness does not reset it.

    Call it before the caller writes anything in ``db``'s transaction and
    commit soon after (the PostgreSQL lock on this user is held until then)."""
    if organization is None or user is None or getattr(user, "id", None) is None:
        return
    limits = _with_overrides(await prompt_limits(db, organization), overrides)
    if not limits:
        return
    await consume(db, scope=SCOPE_PROMPT, organization_id=str(organization.id),
                  subject_id=str(user.id), limits=limits)


async def precheck_prompt_rate_limit(db: AsyncSession, organization, user) -> None:
    """Read-only early refusal for callers that do work before creating the
    prompt (a chat platform creating a report). Records nothing: the prompt is
    counted by ``check_prompt_rate_limit`` when it is created."""
    if organization is None or user is None or getattr(user, "id", None) is None:
        return
    limits = await prompt_limits(db, organization)
    if not limits:
        return
    await consume(db, scope=SCOPE_PROMPT, organization_id=str(organization.id),
                  subject_id=str(user.id), limits=limits, dry_run=True)


async def check_webhook_rate_limit(db: AsyncSession, organization_id: str) -> None:
    """Enforce the organization's webhook delivery limits. Commits on success."""
    limits = await webhook_limits(db, organization_id)
    if not limits:
        return
    await consume(db, scope=SCOPE_WEBHOOK, organization_id=str(organization_id),
                  subject_id=str(organization_id), limits=limits)
    await db.commit()


async def prune_rate_limit_events(now: Optional[datetime] = None) -> int:
    """Daily maintenance: delete events older than every window."""
    from app.dependencies import async_session_maker
    cutoff = (now or datetime.utcnow()) - RETENTION
    async with async_session_maker() as db:
        result = await db.execute(
            delete(RateLimitEvent)
            .where(RateLimitEvent.occurred_at < cutoff)
            .execution_options(org_scope="system")
        )
        await db.commit()
        deleted = int(getattr(result, "rowcount", 0) or 0)
    if deleted:
        logger.info("Pruned %s rate-limit events older than %s", deleted, cutoff.isoformat())
    return deleted
