"""Harness rules (app.ai.harness): which settings a harness may change, and how
a run sees the organization's settings through one.

The promises under test:
- saving a harness refuses anything that is not a known setting with a valid
  value, and "None" means "follow the organization";
- at run time a bad stored value is skipped, never raised;
- the settings object a run is given answers a harness's keys with the
  harness's values, everything else with the organization's, never beats a
  locked organization setting and never changes the organization's row;
- a harness's prompt rate limits replace the organization's per window, and 0
  lifts the window's limit.
"""
import copy

import pytest

from app.ai import harness as rules
from app.ai.harness import CATALOG, HarnessConfigError, HarnessSettings
from app.schemas.organization_settings_schema import FeatureConfig, FeatureState
from app.services import rate_limit_service


def _settings_of(type_):
    return [s for s in CATALOG.values() if s.type == type_]


INT_SETTINGS = _settings_of(rules.INT)
BOOL_SETTINGS = _settings_of(rules.BOOL)
CHOICE_SETTINGS = _settings_of(rules.CHOICE)
_ids = lambda s: s.key  # noqa: E731


class FakeOrgSettings:
    """The slice of OrganizationSettings a harness reads: ``config`` (the
    stored dict) and ``get_config`` (a FeatureConfig for a stored feature)."""

    def __init__(self, config=None, **attrs):
        self.config = config or {}
        for name, value in attrs.items():
            setattr(self, name, value)

    def get_config(self, key, default=None):
        stored = self.config.get(key)
        if stored is None:
            return default
        if isinstance(stored, dict) and "name" in stored:
            return FeatureConfig(**stored)
        return stored


def _feature(value, state=None, name="a feature"):
    out = {"name": name, "description": "", "value": value}
    if state is not None:
        out["state"] = state
    return out


def _value(feature):
    return getattr(feature, "value", feature)


# ── the catalog ──────────────────────────────────────────────────────────


# ── saving: clean_config ─────────────────────────────────────────────────


def test_an_unknown_setting_is_refused_and_named():
    with pytest.raises(HarnessConfigError) as exc:
        rules.clean_config({"not_a_real_setting": 1})
    assert exc.value.key == "not_a_real_setting"


@pytest.mark.parametrize("setting", INT_SETTINGS, ids=_ids)
def test_an_integer_is_accepted_at_both_bounds_and_refused_past_them(setting):
    for ok in (setting.minimum, setting.maximum):
        assert rules.clean_config({setting.key: ok}) == {setting.key: ok}
    for bad in (setting.minimum - 1, setting.maximum + 1):
        with pytest.raises(HarnessConfigError) as exc:
            rules.clean_config({setting.key: bad})
        assert exc.value.key == setting.key


@pytest.mark.parametrize("setting", CHOICE_SETTINGS, ids=_ids)
def test_a_choice_setting_takes_its_choices_only(setting):
    for choice in setting.choices:
        assert rules.clean_config({setting.key: choice}) == {setting.key: choice}
    for bad in ("definitely-not-a-choice", setting.choices[0].upper(), "", 1, True, list(setting.choices)):
        with pytest.raises(HarnessConfigError) as exc:
            rules.clean_config({setting.key: bad})
        assert exc.value.key == setting.key


def test_clean_config_does_not_change_its_input():
    config = {INT_SETTINGS[0].key: INT_SETTINGS[0].minimum, BOOL_SETTINGS[0].key: None}
    before = copy.deepcopy(config)
    rules.clean_config(config)
    assert config == before


# ── run time: effective_overrides ────────────────────────────────────────


def test_bad_stored_values_are_skipped_and_good_ones_kept():
    integer, boolean, choice = INT_SETTINGS[0], BOOL_SETTINGS[0], CHOICE_SETTINGS[0]
    kept_int, kept_bool = INT_SETTINGS[1], BOOL_SETTINGS[1]
    stored = {
        "a_setting_removed_from_the_catalog": 3,
        integer.key: integer.maximum + 1,      # bounds were tightened since
        boolean.key: "yes",                    # type changed since
        choice.key: "a-choice-that-was-removed",
        CHOICE_SETTINGS[1].key: None,
        kept_int.key: kept_int.minimum,
        kept_bool.key: False,
    }
    assert rules.effective_overrides(stored) == {kept_int.key: kept_int.minimum, kept_bool.key: False}


# ── rate limits ──────────────────────────────────────────────────────────


def test_unknown_windows_are_ignored_and_limits_are_capped():
    out = rate_limit_service._with_overrides({}, {"fortnight": 4, "hour": rate_limit_service.MAX_RATE_LIMIT * 10})
    assert out == {"hour": rate_limit_service.MAX_RATE_LIMIT}


def test_a_harness_config_reaches_the_rate_limiter_end_to_end():
    """config → rate_limit_overrides → _with_overrides: the pipeline the
    completion service runs."""
    org = {"minute": 10, "hour": 100, "day": 1000}
    config = {"prompt_rate_limit_per_minute": 0, "prompt_rate_limit_per_hour": 7}
    assert rate_limit_service._with_overrides(org, rules.rate_limit_overrides(config)) == {"hour": 7, "day": 1000}


# ── HarnessSettings: what a run sees ─────────────────────────────────────

def _harness(base, config, name="Careful"):
    return HarnessSettings(base, harness_id="h-1", harness_name=name, config=config)


@pytest.mark.parametrize("key,locked_value,harness_value", [
    ("enable_web_fetch", False, True),
    ("agent_max_steps", 20, 400),
])
def test_a_locked_organization_setting_beats_the_harness(key, locked_value, harness_value):
    base = FakeOrgSettings({key: _feature(locked_value, state="locked")})
    seen = _harness(base, {key: harness_value})
    feature = seen.get_config(key)
    assert feature.value == locked_value
    assert feature.state == FeatureState.LOCKED
    # …and the raw-dict readers see the locked value too.
    assert seen.config[key]["value"] == locked_value
    assert seen.config[key]["state"] == "locked"


def test_the_merged_config_has_the_harness_values_and_the_rest_of_the_row():
    base = FakeOrgSettings({
        "agent_max_steps": _feature(20),
        "limit_row_count": _feature(1000),
        "ai_features": {"nested": {"deep": [1, 2]}},
    })
    seen = _harness(base, {"agent_max_steps": 77, "enable_web_fetch": False})
    merged = seen.config
    assert merged["agent_max_steps"]["value"] == 77
    assert merged["enable_web_fetch"]["value"] is False
    assert merged["enable_web_fetch"]["state"] == "disabled"
    assert merged["limit_row_count"] == base.config["limit_row_count"]
    assert merged["ai_features"] == {"nested": {"deep": [1, 2]}}


def test_other_attributes_are_the_rows_own():
    base = FakeOrgSettings({}, organization_id="org-9", id="settings-1")
    seen = _harness(base, {"agent_max_steps": 7}, name="Careful")
    assert seen.organization_id == "org-9"
    assert seen.id == "settings-1"
    assert seen.harness_id == "h-1"
    assert seen.harness_name == "Careful"
    with pytest.raises(AttributeError):
        seen.an_attribute_nothing_has


# ── the editor's catalog ─────────────────────────────────────────────────


# ── text settings ────────────────────────────────────────────────────────

TEXT_SETTINGS = _settings_of(rules.TEXT)


@pytest.mark.parametrize("setting", TEXT_SETTINGS, ids=_ids)
def test_text_is_trimmed_and_bounded(setting):
    assert rules.clean_config({setting.key: "  about our sales data  "}) == {setting.key: "about our sales data"}
    assert rules.clean_config({setting.key: "x" * setting.max_length}) == {setting.key: "x" * setting.max_length}
    with pytest.raises(HarnessConfigError) as too_long:
        rules.clean_config({setting.key: "x" * (setting.max_length + 1)})
    assert too_long.value.key == setting.key


@pytest.mark.parametrize("setting", TEXT_SETTINGS, ids=_ids)
@pytest.mark.parametrize("value", [1, True, ["a"], {"a": 1}])
def test_text_refuses_anything_that_is_not_text(setting, value):
    with pytest.raises(HarnessConfigError):
        rules.clean_config({setting.key: value})


# ── strict settings: tighten-only, locks, the strictest of several ───────


@pytest.mark.parametrize("key,strict_value,loose_value", [
    ("enable_web_fetch", False, True),
    ("enable_sandbox_browser", False, True),
    ("limit_row_count", 100, 1000),
    ("prompt_rate_limit_per_minute", 5, 50),
    ("prompt_rate_limit_per_hour", 5, 0),      # 0 = no limit: the loosest of all
    ("landlock", "yes", "default"),
    ("landlock", "default", "no"),
])
def test_looser_and_stricter_agree_on_the_strict_side(key, strict_value, loose_value):
    setting = CATALOG[key]
    assert rules.is_looser(setting, strict_value, loose_value) is True
    assert rules.is_looser(setting, loose_value, strict_value) is False
    assert rules.is_looser(setting, strict_value, strict_value) is False
    assert rules.stricter(setting, strict_value, loose_value) == strict_value
    assert rules.stricter(setting, loose_value, strict_value) == strict_value


def test_a_setting_with_no_strict_side_is_never_looser():
    assert rules.is_looser(CATALOG["agent_max_steps"], 5, 500) is False
    assert rules.is_looser(CATALOG["enable_follow_ups"], False, True) is False


def test_the_strictest_value_of_several_harnesses_per_strict_setting_only():
    floor = rules.strictest([
        {"limit_row_count": 500, "agent_max_steps": 3, "enable_web_fetch": True},
        {"limit_row_count": 200, "prompt_rate_limit_per_day": 0},
        {"enable_web_fetch": False, "prompt_rate_limit_per_day": 40},
        None, {"limit_row_count": "many"},        # unreadable configs change nothing
    ])
    assert floor == {"limit_row_count": 200, "enable_web_fetch": False, "prompt_rate_limit_per_day": 40}


def _org(**values):
    return FakeOrgSettings({k: _feature(v) for k, v in values.items()})


def test_a_run_never_goes_under_its_agents_harnesses():
    base = _org(enable_web_fetch=True, limit_row_count=1000, agent_max_steps=50, prompt_rate_limit_per_minute=0)
    picked = {"limit_row_count": 800, "agent_max_steps": 9}
    floors = {"enable_web_fetch": False, "limit_row_count": 300, "prompt_rate_limit_per_minute": 10}
    view = HarnessSettings(base, harness_id="h", harness_name="picked", config=picked, floors=floors)
    assert _value(view.get_config("enable_web_fetch")) is False        # the agent's harness turned it off
    assert _value(view.get_config("limit_row_count")) == 300           # stricter than the pick's 800
    assert _value(view.get_config("agent_max_steps")) == 9             # behaviour is the pick's alone
    assert rules.rate_limit_overrides(view.overrides) == {"minute": 10}
    # A pick that is already stricter than the floor keeps its own value.
    strict_pick = HarnessSettings(base, harness_id="h", harness_name="p", config={"limit_row_count": 50}, floors=floors)
    assert _value(strict_pick.get_config("limit_row_count")) == 50
    # A floor looser than the organization changes nothing.
    loose_floor = HarnessSettings(base, harness_id="h", harness_name="p", config={}, floors={"limit_row_count": 5000})
    assert _value(loose_floor.get_config("limit_row_count")) == 1000
    assert _value(base.get_config("limit_row_count")) == 1000, "the organization's row is never changed"


def test_a_locked_setting_is_the_organizations_whatever_harnesses_say():
    base = _org(agent_max_steps=50, limit_row_count=1000, harness_locked_settings=["agent_max_steps", "limit_row_count"])
    assert rules.locked_keys(base) == {"agent_max_steps", "limit_row_count"}
    view = HarnessSettings(base, harness_id="h", harness_name="n",
                           config={"agent_max_steps": 3, "agent_loop_retries": 1},
                           floors={"limit_row_count": 10})
    assert _value(view.get_config("agent_max_steps")) == 50
    assert _value(view.get_config("limit_row_count")) == 1000
    assert _value(view.get_config("agent_loop_retries")) == 1
    assert "agent_max_steps" not in view.overrides
    described = {d["key"]: d for d in rules.describe_catalog(base)}
    assert described["agent_max_steps"]["locked"] is True and described["agent_max_steps"]["lock"] == "organization"
    assert described["agent_loop_retries"]["locked"] is False and described["agent_loop_retries"]["lock"] is None
