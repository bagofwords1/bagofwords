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

def test_catalog_settings_are_well_formed():
    assert CATALOG, "a harness with nothing to change is no feature"
    for key, setting in CATALOG.items():
        assert setting.key == key
        assert setting.group in rules.GROUPS
        assert setting.type in (rules.BOOL, rules.INT, rules.CHOICE, rules.TEXT)
        if setting.type == rules.TEXT:
            assert setting.max_length and setting.max_length > 0
        if setting.type == rules.INT:
            assert setting.minimum is not None and setting.maximum is not None
            assert setting.minimum <= setting.maximum
        if setting.type == rules.CHOICE:
            assert len(setting.choices) >= 2


def test_every_type_is_represented():
    # The parametrized tests below would silently test nothing otherwise.
    assert INT_SETTINGS and BOOL_SETTINGS and CHOICE_SETTINGS


def test_rate_limit_windows_name_catalog_settings_where_zero_is_unlimited():
    assert set(rules.RATE_LIMIT_WINDOWS) == {"minute", "hour", "day"}
    for key in rules.RATE_LIMIT_WINDOWS.values():
        assert CATALOG[key].zero_is_unlimited is True
        assert CATALOG[key].minimum == 0


# ── saving: clean_config ─────────────────────────────────────────────────

@pytest.mark.parametrize("config", [None, {}])
def test_an_empty_config_changes_nothing(config):
    assert rules.clean_config(config) == {}


def test_an_unknown_setting_is_refused_and_named():
    with pytest.raises(HarnessConfigError) as exc:
        rules.clean_config({"not_a_real_setting": 1})
    assert exc.value.key == "not_a_real_setting"


def test_an_unknown_setting_is_refused_even_when_none():
    # None means "follow the organization" for a setting that exists; it does
    # not make an unknown key acceptable.
    with pytest.raises(HarnessConfigError):
        rules.clean_config({"not_a_real_setting": None})


@pytest.mark.parametrize("setting", list(CATALOG.values()), ids=_ids)
def test_none_means_follow_the_organization(setting):
    assert rules.clean_config({setting.key: None}) == {}


def test_none_is_dropped_without_dropping_the_rest():
    a, b = INT_SETTINGS[0], BOOL_SETTINGS[0]
    assert rules.clean_config({a.key: None, b.key: False}) == {b.key: False}


@pytest.mark.parametrize("setting", INT_SETTINGS, ids=_ids)
def test_an_integer_is_accepted_at_both_bounds_and_refused_past_them(setting):
    for ok in (setting.minimum, setting.maximum):
        assert rules.clean_config({setting.key: ok}) == {setting.key: ok}
    for bad in (setting.minimum - 1, setting.maximum + 1):
        with pytest.raises(HarnessConfigError) as exc:
            rules.clean_config({setting.key: bad})
        assert exc.value.key == setting.key


@pytest.mark.parametrize("setting", INT_SETTINGS, ids=_ids)
@pytest.mark.parametrize("bad", [True, False, "5", 5.0, 2.5, [5], {"value": 5}],
                         ids=["true", "false", "str", "float", "fraction", "list", "dict"])
def test_an_integer_setting_refuses_other_types(setting, bad):
    with pytest.raises(HarnessConfigError) as exc:
        rules.clean_config({setting.key: bad})
    assert exc.value.key == setting.key


@pytest.mark.parametrize("setting", BOOL_SETTINGS, ids=_ids)
def test_a_boolean_setting_takes_true_and_false_only(setting):
    assert rules.clean_config({setting.key: True}) == {setting.key: True}
    # False is a value, not "unset": a harness can switch a feature off.
    assert rules.clean_config({setting.key: False}) == {setting.key: False}
    for bad in (0, 1, "true", "false", "", []):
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


def test_one_bad_value_refuses_the_whole_config():
    good, bad = BOOL_SETTINGS[0], INT_SETTINGS[0]
    with pytest.raises(HarnessConfigError):
        rules.clean_config({good.key: True, bad.key: bad.maximum + 1})


def test_clean_config_does_not_change_its_input():
    config = {INT_SETTINGS[0].key: INT_SETTINGS[0].minimum, BOOL_SETTINGS[0].key: None}
    before = copy.deepcopy(config)
    rules.clean_config(config)
    assert config == before


def test_a_config_error_is_a_value_error_carrying_key_and_reason():
    setting = INT_SETTINGS[0]
    with pytest.raises(ValueError) as exc:
        rules.clean_value(setting, "nope")
    assert isinstance(exc.value, HarnessConfigError)
    assert exc.value.key == setting.key
    assert exc.value.message
    assert setting.key in str(exc.value)


# ── run time: effective_overrides ────────────────────────────────────────

@pytest.mark.parametrize("config", [None, {}])
def test_no_stored_config_means_no_overrides(config):
    assert rules.effective_overrides(config) == {}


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


def test_a_valid_config_is_the_same_at_save_and_at_run_time():
    config = {
        INT_SETTINGS[0].key: INT_SETTINGS[0].maximum,
        BOOL_SETTINGS[0].key: True,
        CHOICE_SETTINGS[0].key: CHOICE_SETTINGS[0].choices[-1],
    }
    assert rules.effective_overrides(config) == rules.clean_config(config) == config


# ── rate limits ──────────────────────────────────────────────────────────

def test_rate_limit_overrides_hold_only_the_windows_the_harness_sets():
    assert rules.rate_limit_overrides({}) == {}
    assert rules.rate_limit_overrides(None) == {}
    assert rules.rate_limit_overrides({"prompt_rate_limit_per_hour": 40}) == {"hour": 40}
    assert rules.rate_limit_overrides({
        "prompt_rate_limit_per_minute": 3,
        "prompt_rate_limit_per_hour": 40,
        "prompt_rate_limit_per_day": 500,
        INT_SETTINGS[0].key: INT_SETTINGS[0].minimum,   # not a rate limit
    }) == {"minute": 3, "hour": 40, "day": 500}


def test_a_window_set_to_zero_is_kept_as_zero():
    # 0 is "this harness lifts the limit", which is not the same as not
    # setting it: the window must reach the rate limiter.
    assert rules.rate_limit_overrides({"prompt_rate_limit_per_day": 0}) == {"day": 0}


def test_an_invalid_or_unset_rate_limit_is_not_an_override():
    assert rules.rate_limit_overrides({
        "prompt_rate_limit_per_minute": -1,
        "prompt_rate_limit_per_hour": "10",
        "prompt_rate_limit_per_day": None,
    }) == {}


def test_harness_limits_replace_the_organizations_per_window():
    org = {"minute": 10, "hour": 100}
    out = rate_limit_service._with_overrides(org, {"minute": 2, "day": 700})
    assert out == {"minute": 2, "hour": 100, "day": 700}
    assert org == {"minute": 10, "hour": 100}, "the organization's limits must not be modified"


def test_a_harness_limit_may_be_higher_than_the_organizations():
    assert rate_limit_service._with_overrides({"hour": 5}, {"hour": 50}) == {"hour": 50}


def test_zero_lifts_a_window_and_only_that_window():
    out = rate_limit_service._with_overrides({"minute": 10, "hour": 100}, {"minute": 0})
    assert out == {"hour": 100}
    # Lifting a window the organization does not limit is a no-op.
    assert rate_limit_service._with_overrides({"hour": 100}, {"day": 0}) == {"hour": 100}


@pytest.mark.parametrize("overrides", [None, {}])
def test_no_overrides_leaves_the_organizations_limits(overrides):
    assert rate_limit_service._with_overrides({"minute": 10}, overrides) == {"minute": 10}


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


def test_a_harness_value_replaces_the_organizations():
    base = FakeOrgSettings({"agent_max_steps": _feature(20), "limit_row_count": _feature(1000)})
    seen = _harness(base, {"agent_max_steps": 77})
    assert _value(seen.get_config("agent_max_steps")) == 77
    # Asked with a default, the override still wins.
    assert _value(seen.get_config("agent_max_steps", 5)) == 77


def test_a_setting_the_harness_leaves_alone_is_the_organizations():
    base = FakeOrgSettings({"agent_max_steps": _feature(20), "limit_row_count": _feature(1000)})
    seen = _harness(base, {"agent_max_steps": 77})
    assert _value(seen.get_config("limit_row_count")) == 1000
    assert seen.get_config("something_never_stored", "fallback") == "fallback"
    assert seen.get_config("something_never_stored") is None


def test_an_overridden_feature_keeps_the_organizations_labels():
    base = FakeOrgSettings({"agent_max_steps": _feature(20, name="Max steps")})
    feature = _harness(base, {"agent_max_steps": 77}).get_config("agent_max_steps")
    assert isinstance(feature, FeatureConfig)
    assert feature.name == "Max steps"


def test_an_override_answers_even_when_the_organization_stores_nothing():
    feature = _harness(FakeOrgSettings({}), {"agent_max_steps": 9}).get_config("agent_max_steps")
    assert _value(feature) == 9
    # Callers read `.value` off what get_config returns.
    assert hasattr(feature, "value")


@pytest.mark.parametrize("org_value,harness_value", [(True, False), (False, True)])
def test_a_boolean_override_moves_value_and_state_together(org_value, harness_value):
    """Readers check either ``.value`` or ``.state``: both must agree with the
    harness, or half the code would still follow the organization."""
    base = FakeOrgSettings({"enable_web_fetch": _feature(org_value)})
    feature = _harness(base, {"enable_web_fetch": harness_value}).get_config("enable_web_fetch")
    assert feature.value is harness_value
    assert feature.state == (FeatureState.ENABLED if harness_value else FeatureState.DISABLED)


def test_a_boolean_override_with_nothing_stored_also_sets_the_state():
    feature = _harness(FakeOrgSettings({}), {"enable_web_fetch": False}).get_config("enable_web_fetch")
    assert feature.value is False
    assert feature.state == FeatureState.DISABLED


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


def test_bad_stored_values_fall_through_to_the_organization():
    base = FakeOrgSettings({"agent_max_steps": _feature(20)})
    seen = _harness(base, {"agent_max_steps": 10_000_000, "gone_from_catalog": True})
    assert _value(seen.get_config("agent_max_steps")) == 20
    assert seen.overrides == {}
    assert "gone_from_catalog" not in seen.config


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


def test_the_organizations_row_is_never_changed():
    stored = {
        "agent_max_steps": _feature(20),
        "enable_web_fetch": _feature(True),
        "ai_features": {"nested": {"deep": [1, 2]}},
    }
    base = FakeOrgSettings(copy.deepcopy(stored))
    seen = _harness(base, {"agent_max_steps": 77, "enable_web_fetch": False, "limit_row_count": 5})
    for key in ("agent_max_steps", "enable_web_fetch", "limit_row_count"):
        seen.get_config(key)
    merged = seen.config
    # A reader that scribbles on the merged copy must not reach the row either.
    merged["agent_max_steps"]["value"] = 1
    merged["ai_features"]["nested"]["deep"].append(3)
    merged["brand_new"] = True

    assert base.config == stored
    assert merged is not base.config
    assert _value(base.get_config("agent_max_steps")) == 20


def test_other_attributes_are_the_rows_own():
    base = FakeOrgSettings({}, organization_id="org-9", id="settings-1")
    seen = _harness(base, {"agent_max_steps": 7}, name="Careful")
    assert seen.organization_id == "org-9"
    assert seen.id == "settings-1"
    assert seen.harness_id == "h-1"
    assert seen.harness_name == "Careful"
    with pytest.raises(AttributeError):
        seen.an_attribute_nothing_has


def test_overrides_is_a_copy():
    seen = _harness(FakeOrgSettings({}), {"agent_max_steps": 7})
    seen.overrides["agent_max_steps"] = 500
    assert _value(seen.get_config("agent_max_steps")) == 7


def test_a_harness_over_no_settings_row_still_answers():
    seen = _harness(None, {"agent_max_steps": 7})
    assert _value(seen.get_config("agent_max_steps")) == 7
    assert seen.get_config("limit_row_count", 123) == 123
    assert seen.config["agent_max_steps"]["value"] == 7


def test_an_empty_harness_is_the_organization():
    base = FakeOrgSettings({"agent_max_steps": _feature(20)})
    seen = _harness(base, {})
    assert _value(seen.get_config("agent_max_steps")) == 20
    assert seen.config == base.config


# ── the editor's catalog ─────────────────────────────────────────────────

def test_the_editor_catalog_lists_every_setting_with_its_bounds():
    described = rules.describe_catalog(FakeOrgSettings({}))
    assert [d["key"] for d in described] == list(CATALOG)
    for d in described:
        setting = CATALOG[d["key"]]
        assert d["group"] == setting.group
        assert d["type"] == setting.type
        assert (d["minimum"], d["maximum"]) == (setting.minimum, setting.maximum)
        assert d["choices"] == list(setting.choices)
        assert d["zero_is_unlimited"] == setting.zero_is_unlimited
        assert d["name"]                      # falls back to the key
        assert d["locked"] is False


def test_the_editor_catalog_shows_the_organizations_value_and_locks():
    base = FakeOrgSettings({
        "agent_max_steps": _feature(33, name="Max steps"),
        "enable_web_fetch": _feature(False, state="locked"),
        "limit_row_count": 250,                # a raw stored value
    })
    by_key = {d["key"]: d for d in rules.describe_catalog(base)}
    assert by_key["agent_max_steps"]["organization_value"] == 33
    assert by_key["agent_max_steps"]["name"] == "Max steps"
    assert by_key["agent_max_steps"]["locked"] is False
    assert by_key["enable_web_fetch"]["locked"] is True
    assert by_key["enable_web_fetch"]["organization_value"] is False
    assert by_key["limit_row_count"]["organization_value"] == 250


def test_the_editor_catalog_works_without_a_settings_row():
    described = rules.describe_catalog(None)
    assert len(described) == len(CATALOG)
    assert all(d["organization_value"] is None and d["locked"] is False for d in described)


# ── text settings ────────────────────────────────────────────────────────

TEXT_SETTINGS = _settings_of(rules.TEXT)


def test_a_text_setting_exists():
    assert TEXT_SETTINGS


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

STRICT_SETTINGS = [s for s in CATALOG.values() if s.strict]


def test_safety_and_limit_settings_all_have_a_strict_side():
    assert {s.group for s in STRICT_SETTINGS} == {rules.GROUP_SAFETY, rules.GROUP_LIMITS}
    for group in (rules.GROUP_SAFETY, rules.GROUP_LIMITS):
        assert all(s.strict for s in CATALOG.values() if s.group == group), \
            "a safety or limit setting with no strict side could be loosened by any harness creator"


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


@pytest.mark.parametrize("stored", [None, "agent_max_steps", 7, {"agent_max_steps": True}, ["not_a_setting"]])
def test_unreadable_locks_lock_nothing(stored):
    assert rules.locked_keys(_org(harness_locked_settings=stored)) == set()
    assert rules.locked_keys(None) == set()
