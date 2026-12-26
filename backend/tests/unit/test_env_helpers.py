"""app.utils.env: the contract of the per-module ``_env_int`` / ``_env_float``
copies it replaces (trino_client, schema_discovery, _graph_throttle,
repo_cache, connection_status_sweep, viz_refinement).

Shared by all of them: unset, empty and unparsable values give the default.
Per caller: discovery clamps to a range, the status sweep has a floor, the
discovery floats refuse negatives, the Graph and viz floats do not.
"""
import pytest

from app.utils.env import env_float, env_int

VAR = "BOW_TEST_ENV_HELPER_VALUE"


@pytest.fixture
def setenv(monkeypatch):
    monkeypatch.delenv(VAR, raising=False)

    def _set(value):
        if value is None:
            monkeypatch.delenv(VAR, raising=False)
        else:
            monkeypatch.setenv(VAR, value)

    return _set


@pytest.mark.parametrize("raw", [None, "", "   ", "many", "1.5", "0x10", "1e3"])
def test_an_unset_empty_or_non_integer_value_gives_the_default(setenv, raw):
    setenv(raw)
    assert env_int(VAR, 7) == 7
    assert env_int(VAR, 7, 1, 32) == 7
    assert env_int(VAR, 7, 1) == 7


@pytest.mark.parametrize("raw, expected", [("12", 12), ("0", 0), ("-3", -3), (" 9 ", 9)])
def test_an_integer_is_read_as_is_when_no_bound_is_given(setenv, raw, expected):
    setenv(raw)
    assert env_int(VAR, 7) == expected


@pytest.mark.parametrize("raw, low, high, expected", [
    ("0", 1, 32, 1), ("-5", 1, 32, 1), ("99", 1, 32, 32), ("16", 1, 32, 16),
    ("0", 0, 5, 0), ("6", 0, 5, 5),
])
def test_a_parsed_integer_is_clamped_to_the_range(setenv, raw, low, high, expected):
    setenv(raw)
    assert env_int(VAR, 3, low, high) == expected


@pytest.mark.parametrize("raw, floor, expected", [("0", 1, 1), ("-10", 1, 1), ("50", 1, 50), ("2", 5, 5)])
def test_a_floor_alone_only_raises_low_values(setenv, raw, floor, expected):
    setenv(raw)
    assert env_int(VAR, 30, floor) == expected


def test_the_default_is_not_clamped(setenv):
    # The copies returned the default untouched on a bad value, even outside the range.
    setenv("many")
    assert env_int(VAR, 100, 1, 32) == 100
    assert env_int(VAR, 0, 1) == 0


@pytest.mark.parametrize("raw", [None, "", "  ", "fast", "1,5"])
def test_an_unset_empty_or_non_numeric_value_gives_the_float_default(setenv, raw):
    setenv(raw)
    assert env_float(VAR, 1.5) == 1.5
    assert env_float(VAR, 1.5, non_negative=True) == 1.5


@pytest.mark.parametrize("raw, expected", [("2", 2.0), ("0", 0.0), ("0.25", 0.25), ("1e2", 100.0), (" 3.5 ", 3.5)])
def test_a_number_is_read_as_a_float(setenv, raw, expected):
    setenv(raw)
    assert env_float(VAR, 9.0) == expected
    assert env_float(VAR, 9.0, non_negative=True) == expected


def test_a_negative_float_is_kept_unless_non_negative_is_asked_for(setenv):
    setenv("-2.5")
    assert env_float(VAR, 9.0) == -2.5
    assert env_float(VAR, 9.0, non_negative=True) == 9.0


# env_seconds replaces the _env_seconds copies in connection_indexing_service,
# custom_table_jobs and indexing_units: a duration must be positive.

@pytest.mark.parametrize("raw", [None, "", "  ", "soon", "0", "0.0", "-1", "-0.5", "nan"])
def test_a_missing_non_numeric_or_non_positive_duration_gives_the_default(setenv, raw):
    from app.utils.env import env_seconds

    setenv(raw)
    assert env_seconds(VAR, 30.0) == 30.0
    assert env_seconds(VAR, 600) == 600


@pytest.mark.parametrize("raw, expected", [("2", 2.0), ("0.25", 0.25), ("1e2", 100.0), (" 15 ", 15.0)])
def test_a_positive_duration_is_read_as_seconds(setenv, raw, expected):
    from app.utils.env import env_seconds

    setenv(raw)
    assert env_seconds(VAR, 30.0) == expected
