"""Live saved queries: rows that are run when they are read.

A saved query (Entity) with ``auto_refresh_enabled`` is *live*: every read
of its rows — the agent's describe_entity, load_entity in generated code, a
dashboard, the query's own page — runs its saved code instead of serving the
stored snapshot. ``auto_refresh_interval`` + ``auto_refresh_interval_unit``
optionally set a *max age*: a result produced within it is reused, so one
agent turn or one page load does not run the same query several times.
With no max age every read runs.

A saved query that never ran is run on read too (``never_ran``): the copy a
cloned agent got has no rows until its first run, and "no rows" must not read
as an empty result. A run that fails is then an error for the reader.

So is one whose definition changed after its stored rows were produced
(``rows_outdated``: edited, and the run after the edit failed or never came):
its old rows answer a different query.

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


def never_ran(entity) -> bool:
    """True when the entity has code and no result was ever stored for it."""
    return (bool((getattr(entity, "code", None) or "").strip())
            and not getattr(entity, "data", True)
            and getattr(entity, "last_refreshed_at", None) is None)


def rows_outdated(entity) -> bool:
    """True when the stored rows came from another definition (code,
    parameters, agents) than the one saved now. Rows stored without a record
    of their definition are taken as current."""
    from app.services.entity_dependencies import definition_fingerprint, stored_fingerprint
    produced_by = stored_fingerprint(getattr(entity, "data", None))
    return (produced_by is not None and bool((getattr(entity, "code", None) or "").strip())
            and produced_by != definition_fingerprint(entity))


def runs_on_read(entity) -> bool:
    """True when a reader's rows come from a run, not from stored rows."""
    return is_live(entity) or never_ran(entity) or rows_outdated(entity)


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


# How long a reader's result for values they chose is reused. Unlike the stored
# rows, whose owner refreshes them, nobody ever refreshes it.
VALUES_MAX_AGE = timedelta(hours=1)


def values_result_is_fresh(ran_at: Optional[datetime], now: Optional[datetime] = None) -> bool:
    """Whether a result of a run with chosen values may still be reused."""
    return _within(ran_at, VALUES_MAX_AGE, now)


def is_fresh(entity, ran_at: Optional[datetime], now: Optional[datetime] = None) -> bool:
    """Whether a result produced at ``ran_at`` may be served for ``entity``.

    Always True for an entity that is not live. For a live one, only a
    result younger than its max age (never one with an unknown time)."""
    limit = max_age(entity)
    if limit is None:
        return True
    return _within(ran_at, limit, now)


def _within(ran_at: Optional[datetime], limit: timedelta, now: Optional[datetime] = None) -> bool:
    if ran_at is None or limit <= timedelta(0):
        return False
    if ran_at.tzinfo is not None:  # stored times are naive UTC
        ran_at = ran_at.astimezone(timezone.utc).replace(tzinfo=None)
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    return (now - ran_at) <= limit
