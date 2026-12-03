"""Unit tests for license quota parsing (max_users / max_agents).

These cover the pure helpers without touching the DB or the signing key:
 - _coerce_limit normalization rules
 - LicenseInfo defaults to unlimited (-1)
 - get_max_users / get_max_agents read the live cache
"""
import pytest

import app.ee.license as license_mod
from app.ee.license import LicenseInfo, _coerce_limit, get_max_users, get_max_agents


@pytest.mark.parametrize("value,expected", [
    (None, -1),       # missing → unlimited
    (-1, -1),         # explicit unlimited
    (-5, -1),         # any negative → unlimited
    (0, 0),           # a deliberate cap of zero is preserved
    (10, 10),         # normal cap
    ("25", 25),       # numeric string coerced
    ("nope", -1),     # non-numeric → unlimited
    (3.0, 3),         # float coerced to int
])
def test_coerce_limit(value, expected):
    assert _coerce_limit(value) == expected


def test_license_info_defaults_to_unlimited():
    info = LicenseInfo()
    assert info.max_users == -1
    assert info.max_agents == -1


@pytest.fixture
def restore_license_cache():
    prev_cache = license_mod._cached_license
    prev_init = license_mod._cache_initialized
    yield
    license_mod._cached_license = prev_cache
    license_mod._cache_initialized = prev_init


def test_getters_read_active_license(restore_license_cache):
    license_mod._cached_license = LicenseInfo(
        licensed=True, tier="enterprise", max_users=7, max_agents=3
    )
    license_mod._cache_initialized = True
    assert get_max_users() == 7
    assert get_max_agents() == 3


def test_getters_unlimited_when_unlicensed(restore_license_cache):
    license_mod._cached_license = LicenseInfo(licensed=False, tier="community")
    license_mod._cache_initialized = True
    assert get_max_users() == -1
    assert get_max_agents() == -1


# ── Seat-type claims, through a real signature check ────────────────────────
#
# The issuer signs RS256 JWTs. Sign with a throwaway keypair and point the
# verifier at its public half, so the claim parsing is exercised end to end
# without the production signing key.

@pytest.fixture
def signer(monkeypatch):
    import time
    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    monkeypatch.setattr(license_mod, "LICENSE_PUBLIC_KEY", public_pem)

    def _sign(exp_offset: int = 3600, **claims):
        payload = {"iss": "bagofwords.com", "sub": "lic_test", "tier": "enterprise",
                   "org_name": "Acme", "exp": int(time.time()) + exp_offset, **claims}
        return "bow_lic_" + jwt.encode(payload, key, algorithm="RS256")

    return _sign


def test_legacy_license_has_unlimited_seat_types(signer):
    info = license_mod.validate_license_key(signer(max_users=12))
    assert info.licensed
    assert info.max_users == 12
    assert info.max_builder_users == -1
    assert info.max_regular_users == -1


@pytest.mark.parametrize("builders,regulars", [(3, 40), (1, 0), (-1, 5), (7, -1)])
def test_seat_type_claims_are_read(signer, builders, regulars):
    info = license_mod.validate_license_key(
        signer(max_users=50, max_builder_users=builders, max_regular_users=regulars)
    )
    assert info.licensed
    assert (info.max_builder_users, info.max_regular_users) == (builders, regulars)
    assert info.max_users == 50


def test_expired_license_drops_seat_type_caps(signer):
    info = license_mod.validate_license_key(signer(exp_offset=-60, max_builder_users=2, max_regular_users=2))
    assert not info.licensed
    assert info.max_builder_users == -1 and info.max_regular_users == -1


def test_seat_type_getters_read_active_license(restore_license_cache):
    from app.ee.license import get_max_builder_users, get_max_regular_users

    license_mod._cached_license = LicenseInfo(licensed=True, tier="enterprise",
                                              max_builder_users=4, max_regular_users=9)
    license_mod._cache_initialized = True
    assert (get_max_builder_users(), get_max_regular_users()) == (4, 9)
