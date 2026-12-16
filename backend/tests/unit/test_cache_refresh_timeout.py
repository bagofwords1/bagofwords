"""Which refresh timeout a cache (custom table) runs under.

Order: the cache's own `refresh_config.max_refresh_minutes`, then the
organization's `custom_table_max_minutes` (AI settings), then the deployment
default (`BOW_CUSTOM_TABLE_MAX_SECONDS`). Every value is held to 1-1,440
minutes whoever stored it. The end-to-end enforcement is in
test_custom_table_jobs.py (`_run_against_a_deaf_source`).
"""
from types import SimpleNamespace

import pytest

from app.data_sources.fast import incremental, limits as fast_limits


def _org(minutes):
    return SimpleNamespace(config={"custom_table_max_minutes": {"value": minutes}})


@pytest.mark.parametrize(
    "table_minutes, org, expected",
    [
        (None, None, 777),                 # nothing set: the deployment default
        (None, _org(0), 777),              # 0 in AI settings means "not set"
        (None, _org(45), 45 * 60),         # organization default
        (10, _org(45), 10 * 60),           # the cache's own wins
        (10, None, 10 * 60),
        (0, _org(45), 45 * 60),            # a cache's 0 is "not set" too
        (99_999, _org(45), 1_440 * 60),    # clamped to a day
        (None, _org(99_999), 1_440 * 60),
        (None, SimpleNamespace(config={"custom_table_max_minutes": {"value": "x"}}), 777),
    ],
)
def test_refresh_timeout_resolution(table_minutes, org, expected):
    limits = fast_limits.resolve(org)
    assert fast_limits.refresh_seconds(limits, table_minutes, default_seconds=777) == expected


def test_the_ai_setting_accepts_empty_and_the_range_only():
    assert fast_limits.validate_setting("custom_table_max_minutes", 0) == 0
    assert fast_limits.validate_setting("custom_table_max_minutes", None) == 0
    assert fast_limits.validate_setting("custom_table_max_minutes", 90) == 90
    for bad in (-1, 1_441, 1.5, True, "30"):
        with pytest.raises(ValueError):
            fast_limits.validate_setting("custom_table_max_minutes", bad)
    # The other limits still refuse 0.
    with pytest.raises(ValueError):
        fast_limits.validate_setting("custom_table_max_rows", 0)


def test_a_caches_timeout_round_trips_and_is_validated():
    config = incremental.RefreshConfig.from_dict({"max_refresh_minutes": 120})
    assert incremental.RefreshConfig.from_dict(config.to_dict()).max_refresh_minutes == 120
    config.validate("SELECT 1")
    for bad in (0, 1_441):
        with pytest.raises(incremental.IncrementalConfigError):
            incremental.RefreshConfig.from_dict({"max_refresh_minutes": bad}).validate("SELECT 1")


def test_changing_the_timeout_never_restarts_a_load():
    """The checkpoint is kept across a timeout edit: it is not part of what
    decides which rows belong in the table."""
    base = {"mode": "append", "cursor_column": "updated_at"}
    before = incremental.RefreshConfig.from_dict(base)
    after = incremental.RefreshConfig.from_dict({**base, "max_refresh_minutes": 240})
    assert incremental.definition_hash("SELECT 1", None, before) == \
        incremental.definition_hash("SELECT 1", None, after)
