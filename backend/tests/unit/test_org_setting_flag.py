"""org_setting_enabled: one reader for the on/off organization settings.

It replaces three identical copies (public sharing, access requests, user API
keys). Their shared contract: a setting that was never stored is ON, and a
stored value is read whether it is a FeatureConfig-like object, a bare
``{"value": ...}`` dict left by an older write, or a plain value.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.services import access_requests_policy, api_keys_policy, public_sharing_policy
from app.services.org_setting_flag import org_setting_enabled


class _Settings:
    def __init__(self, config):
        self._config = config

    def get_config(self, key):
        return self._config.get(key)


class _Db:
    """Stands in for the session: returns the organization's settings row."""

    def __init__(self, settings):
        self._settings = settings

    async def execute(self, _statement):
        return SimpleNamespace(scalar_one_or_none=lambda: self._settings)


POLICIES = [
    (public_sharing_policy.public_sharing_allowed, public_sharing_policy.SETTING_KEY),
    (access_requests_policy.access_requests_allowed, access_requests_policy.SETTING_KEY),
    (api_keys_policy.user_api_keys_allowed, api_keys_policy.SETTING_KEY),
]

STORED = [
    (SimpleNamespace(value=True), True),
    (SimpleNamespace(value=False), False),
    ({"value": True}, True),
    ({"value": False}, False),
    ({}, True),            # a partial entry with no value is on
    (True, True),
    (False, False),
    (0, False),
    ("", False),
]


def _run(coro):
    return asyncio.run(coro)


def test_an_organization_without_a_settings_row_has_the_feature_on():
    assert _run(org_setting_enabled(_Db(None), "org-1", "allow_anything")) is True


def test_a_setting_that_was_never_stored_is_on():
    assert _run(org_setting_enabled(_Db(_Settings({})), "org-1", "allow_anything")) is True


@pytest.mark.parametrize("stored, expected", STORED)
def test_a_stored_value_is_read_in_every_shape_it_is_stored_in(stored, expected):
    db = _Db(_Settings({"allow_anything": stored}))
    assert _run(org_setting_enabled(db, "org-1", "allow_anything")) is expected


@pytest.mark.parametrize("policy, key", POLICIES)
@pytest.mark.parametrize("stored, expected", STORED)
def test_each_policy_reads_its_own_setting(policy, key, stored, expected):
    other_keys = {k: SimpleNamespace(value=not expected) for _, k in POLICIES if k != key}
    db = _Db(_Settings({**other_keys, key: stored}))
    assert _run(policy(db, "org-1")) is expected


@pytest.mark.parametrize("policy, key", POLICIES)
def test_each_policy_is_on_by_default(policy, key):
    assert _run(policy(_Db(None), "org-1")) is True
    assert _run(policy(_Db(_Settings({})), "org-1")) is True
