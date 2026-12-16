"""The limits one organization's custom tables are held to.

The defaults are the constants this feature shipped with, so an organization
that sets nothing behaves exactly as before. An organization can move them
through its settings, inside a range enforced here: a setting can raise or
lower a limit but cannot remove it.

The ranges, and why:

* **rows** 1,000 to 100,000,000. The artifact is a local DuckDB file, which
  handles tens of millions of rows; extraction is what costs. Past 100M the
  per-session filtered catalog built for row-level security (fast/rls.py) and
  the size of the file on the volume both stop being reasonable defaults to
  opt into from a settings page.
* **size** 1 to 64 GiB. Guards the estimated result and the artifact on disk;
  the volume is shared by every table of every connection.
* **source scan** 1 to 10,240 GiB (10 TiB). What a consumption-priced
  warehouse may read per refresh. The scan repeats on every refresh, so the
  ceiling is high enough for a large rollup and low enough that one setting
  cannot authorize an unbounded bill.
* **requests** 16 to 10,000 per extraction, for sources read over a
  request-per-page API. Power BI allows about 120 requests a minute, so the
  ceiling is roughly an hour and a half of one identity's rate budget.
* **refresh timeout** 1 to 1,440 minutes (a day). How long one refresh (each
  window of a chunked load) may run before it is stopped. The organization
  sets the default; each custom table may set its own inside the same range
  (`refresh_config.max_refresh_minutes`), so one slow warehouse rollup does
  not force a long limit on every table. `BOW_CUSTOM_TABLE_MAX_SECONDS` only
  seeds the default for an organization that has not set one.

Two layers apply the range: `validate_setting` refuses an out-of-range write,
and `resolve` clamps whatever is stored, so a value written before a range
changed (or straight into the database) still cannot lift a limit.
"""

import math
import os
from dataclasses import dataclass
from typing import NamedTuple, Optional

GIB = 1024 * 1024 * 1024
# Seconds in one minute of a refresh timeout. A module constant so a test can
# shrink a minute instead of waiting one out.
MINUTE = 60


def _env_default_seconds() -> int:
    """The deployment's default refresh timeout: `BOW_CUSTOM_TABLE_MAX_SECONDS`,
    else 30 minutes. Applies until the organization sets its own."""
    try:
        return max(1, int(os.environ.get("BOW_CUSTOM_TABLE_MAX_SECONDS", "1800")))
    except ValueError:
        return 1800


ENV_DEFAULT_SECONDS = _env_default_seconds()


class Bound(NamedTuple):
    default: int
    low: int
    high: int


# Setting key -> the range it is held to. Sizes are stored in whole GiB.
SETTINGS: dict = {
    "custom_table_max_rows": Bound(5_000_000, 1_000, 100_000_000),
    "custom_table_max_gb": Bound(2, 1, 64),
    "custom_table_max_scan_gb": Bound(100, 1, 10_240),
    "custom_table_max_requests": Bound(512, 16, 10_000),
    "custom_table_max_minutes": Bound(
        min(1_440, max(1, math.ceil(ENV_DEFAULT_SECONDS / 60))), 1, 1_440),
}


@dataclass(frozen=True)
class FastLimits:
    """What one extraction may read and store."""

    max_rows: int = SETTINGS["custom_table_max_rows"].default
    max_bytes: int = SETTINGS["custom_table_max_gb"].default * GIB
    max_scan_bytes: int = SETTINGS["custom_table_max_scan_gb"].default * GIB
    # Requests one extraction may make to a source read page by page.
    max_requests: int = SETTINGS["custom_table_max_requests"].default
    # The organization's refresh timeout in seconds; None when it has not set
    # one, so the deployment default (`extractor.DEFAULT_MAX_SECONDS`) applies.
    max_seconds: Optional[int] = None


DEFAULTS = FastLimits()


# Settings where 0 (or empty) means "not set": the deployment default applies.
OPTIONAL = frozenset({"custom_table_max_minutes"})


def validate_setting(key: str, value) -> int:
    """`value` as this setting's integer, or ValueError naming the range."""
    if key in OPTIONAL and (value is None or (value == 0 and not isinstance(value, bool))):
        return 0
    bound = SETTINGS[key]
    if isinstance(value, bool) or not isinstance(value, int) \
            or not bound.low <= value <= bound.high:
        raise ValueError(
            f"{key} must be a whole number between {bound.low:,} and {bound.high:,}."
        )
    return value


def _stored(config, key: str) -> int:
    """The stored value clamped into its range; the default when unusable."""
    value = _stored_or_none(config, key)
    return SETTINGS[key].default if value is None else value


def _stored_or_none(config, key: str) -> Optional[int]:
    """The stored value clamped into its range; None when nothing usable is stored."""
    bound = SETTINGS[key]
    raw = (config or {}).get(key)
    if isinstance(raw, dict):
        raw = raw.get("value")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if key in OPTIONAL and raw <= 0:
        return None
    return max(bound.low, min(bound.high, int(raw)))


def clamp_minutes(value) -> Optional[int]:
    """A refresh timeout in minutes held to its range; None when not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    bound = SETTINGS["custom_table_max_minutes"]
    return max(bound.low, min(bound.high, int(value)))


def refresh_seconds(limits: "FastLimits", table_minutes=None, default_seconds: Optional[float] = None) -> float:
    """How long one refresh of a table may run, in seconds.

    The table's own timeout wins, then the organization's, then the
    deployment default (`default_seconds`, `ENV_DEFAULT_SECONDS` when omitted).
    Every value is clamped into the setting's range, whoever stored it.
    """
    own = clamp_minutes(table_minutes)
    if own is not None:
        return own * MINUTE
    if limits.max_seconds is not None:
        return limits.max_seconds
    return ENV_DEFAULT_SECONDS if default_seconds is None else default_seconds


def resolve(organization_settings) -> FastLimits:
    """The limits for an organization, from its settings row (or None)."""
    config = getattr(organization_settings, "config", None)
    if not isinstance(config, dict):
        return DEFAULTS
    return FastLimits(
        max_rows=_stored(config, "custom_table_max_rows"),
        max_bytes=_stored(config, "custom_table_max_gb") * GIB,
        max_scan_bytes=_stored(config, "custom_table_max_scan_gb") * GIB,
        max_requests=_stored(config, "custom_table_max_requests"),
        max_seconds=_org_seconds(config),
    )


def _org_seconds(config) -> Optional[int]:
    minutes = _stored_or_none(config, "custom_table_max_minutes")
    return None if minutes is None else minutes * MINUTE


def of(client) -> FastLimits:
    """The limits attached to a client being extracted from.

    Sources are built from the client alone (`sources.source_for`), so the
    service attaches the organization's limits to the client it constructs and
    everything downstream reads them here. A client nobody attached limits to
    (a unit test, a script) gets the defaults.
    """
    limits = getattr(client, "extraction_limits", None)
    return limits if isinstance(limits, FastLimits) else DEFAULTS
