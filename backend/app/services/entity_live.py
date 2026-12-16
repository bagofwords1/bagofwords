"""Live saved queries: rows that are run when they are read.

A saved query (Entity) with ``auto_refresh_enabled`` is *live*: every read
of its rows — the agent's describe_entity, load_entity in generated code, a
dashboard, the query's own page — runs its saved code instead of serving the
stored snapshot. ``auto_refresh_interval`` + ``auto_refresh_interval_unit``
optionally set a *max age*: a result produced within it is reused, so one
agent turn or one page load does not run the same query several times.
With no max age every read runs.

There is no timer: a live query that nobody reads costs nothing.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

# Units the max age may be given in, and their length in seconds.
UNIT_SECONDS = {"minutes": 60, "hours": 3600, "days": 86400}


def is_live(entity) -> bool:
    """True when the entity's rows are run on every read."""
    return bool(getattr(entity, "auto_refresh_enabled", False))


def max_age(entity) -> Optional[timedelta]:
    """How old a result of a live entity may be and still be served.

    ``timedelta(0)`` means every read runs. None for an entity that is not
    live (its stored rows are served however old they are)."""
    if not is_live(entity):
        return None
    interval = getattr(entity, "auto_refresh_interval", None)
    unit = getattr(entity, "auto_refresh_interval_unit", None)
    if not interval or unit not in UNIT_SECONDS:
        return timedelta(0)
    return timedelta(seconds=int(interval) * UNIT_SECONDS[unit])


def is_fresh(entity, ran_at: Optional[datetime], now: Optional[datetime] = None) -> bool:
    """Whether a result produced at ``ran_at`` may be served for ``entity``.

    Always True for an entity that is not live. For a live one, only a
    result younger than its max age (never one with an unknown time)."""
    limit = max_age(entity)
    if limit is None:
        return True
    if ran_at is None or limit <= timedelta(0):
        return False
    if ran_at.tzinfo is not None:  # stored times are naive UTC
        ran_at = ran_at.astimezone(timezone.utc).replace(tzinfo=None)
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - ran_at) <= limit
