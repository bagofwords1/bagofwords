"""Contract of the at-rest cipher (app/core/crypto.py) and the settings that
steer it.

What an operator is promised:

* everything written before the AES-256-GCM format existed (Fernet tokens)
  still reads;
* new writes use AES-256-GCM by default, and the old format on request, so a
  downgrade stays possible;
* a retired key listed as "previous" keeps decrypting, and is never used to
  encrypt;
* a wrong key or a damaged token is an ``InvalidToken``, never garbage.
"""
import base64
import json
import os

import pytest
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import ValidationError

from app.core import crypto
from app.core.crypto import AtRestCipher, at_rest_cipher, is_v2_token
from app.settings.bow_config import BowConfig, SecurityConfig
from app.settings.config import settings

PAYLOADS = [b"", b"x", b"s3cret-p\xc3\xa4ss", os.urandom(31), os.urandom(4096), b"a" * 200_000]


def _key() -> str:
    return Fernet.generate_key().decode()


@pytest.fixture
def configured(monkeypatch):
    """Point the process-wide cipher at a fresh key; returns a setter for the
    rest of the configuration."""
    monkeypatch.setattr(settings.bow_config, "encryption_key", _key())
    monkeypatch.setattr(settings.bow_config, "encryption_keys_previous", [])
    monkeypatch.setattr(settings.bow_config.security, "encryption_at_rest_format", "aes256gcm")

    def configure(*, key=None, previous=None, write_format=None):
        if key is not None:
            monkeypatch.setattr(settings.bow_config, "encryption_key", key)
        if previous is not None:
            monkeypatch.setattr(settings.bow_config, "encryption_keys_previous", previous)
        if write_format is not None:
            monkeypatch.setattr(settings.bow_config.security, "encryption_at_rest_format", write_format)

    return configure


# --- the cipher itself ------------------------------------------------------


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: f"{len(p)}b")
@pytest.mark.parametrize("write_format", crypto.FORMATS)
def test_round_trip_in_both_formats(payload, write_format):
    cipher = AtRestCipher(_key(), write_format=write_format)
    token = cipher.encrypt(payload)
    assert len(payload) < 16 or payload not in token
    assert cipher.decrypt(token) == payload
    assert cipher.decrypt(token.decode("ascii")) == payload  # stored as text in most columns


def test_default_format_is_aes_256_gcm_under_a_256_bit_key():
    """The point of the new format. Checked from the outside: the token opens
    with AES-GCM under a 32-byte key and does not open as Fernet."""
    key = _key()
    cipher = AtRestCipher(key)
    token = cipher.encrypt(b"payload")
    assert is_v2_token(token)
    with pytest.raises(InvalidToken):
        Fernet(key).decrypt(token)

    _, key_id, body = token.decode().split(".")
    assert key_id == cipher.key_id
    blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    aes_key = crypto._hkdf(base64.urlsafe_b64decode(key), crypto._INFO_KEY, 32)
    assert len(aes_key) * 8 == 256
    assert AESGCM(aes_key).decrypt(blob[:12], blob[12:], None) == b"payload"


@pytest.mark.parametrize("payload", PAYLOADS, ids=lambda p: f"{len(p)}b")
def test_tokens_written_before_the_new_format_still_read(payload):
    key = _key()
    legacy = Fernet(key).encrypt(payload)
    assert AtRestCipher(key).decrypt(legacy) == payload


def test_fernet_format_stays_readable_by_a_release_without_this_module():
    """What makes ``encryption_at_rest_format: fernet`` a real rollback path:
    its output needs nothing but the key and stock Fernet."""
    key = _key()
    token = AtRestCipher(key, write_format="fernet").encrypt(b"payload")
    assert Fernet(key).decrypt(token) == b"payload"


def test_tokens_fit_the_envelopes_that_embed_them():
    # The text envelope splits on "$"; a JSON envelope stores the token as a string.
    token = AtRestCipher(_key()).encrypt(os.urandom(500)).decode("ascii")
    assert "$" not in token and token.isascii()
    assert json.loads(json.dumps({"v": token}))["v"] == token


def test_same_plaintext_never_encrypts_to_the_same_token():
    cipher = AtRestCipher(_key())
    assert len({cipher.encrypt(b"same") for _ in range(50)}) == 50


@pytest.mark.parametrize("write_format", crypto.FORMATS)
def test_wrong_key_is_invalid_token(write_format):
    token = AtRestCipher(_key(), write_format=write_format).encrypt(b"payload")
    with pytest.raises(InvalidToken):
        AtRestCipher(_key()).decrypt(token)


def test_any_damage_to_a_token_is_invalid_token():
    cipher = AtRestCipher(_key())
    token = cipher.encrypt(b"payload-to-protect").decode("ascii")
    prefix, key_id, body = token.split(".")
    damaged = [
        f"{prefix}.{key_id}.{'A' * len(body)}",                # whole body replaced
        f"{prefix}.{key_id}.{body[:10]}",                      # truncated below nonce+tag
        f"{prefix}.{key_id}.",                                 # empty body
        f"{prefix}.{'0' * len(key_id)}.{body}",                # unknown key id
        f"{prefix}.{key_id}",                                  # a part missing
        f"{prefix}.{key_id}.{body}!",                          # not base64url
        "not-a-token",
        "",
        "bw2.\u00e9",
    ]
    # Flipping one bit anywhere in the ciphertext must fail authentication.
    raw = bytearray(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    for index in range(len(raw)):
        flipped = bytearray(raw)
        flipped[index] ^= 0x01
        damaged.append(f"{prefix}.{key_id}.{base64.urlsafe_b64encode(bytes(flipped)).decode().rstrip('=')}")
    for bad in damaged:
        with pytest.raises(InvalidToken):
            cipher.decrypt(bad)


@pytest.mark.parametrize("bad_key", ["", "short", "not base64 !!", base64.urlsafe_b64encode(b"x" * 16).decode()])
def test_malformed_key_is_rejected_up_front(bad_key):
    with pytest.raises(ValueError):
        AtRestCipher(bad_key)


def test_unknown_write_format_is_rejected():
    with pytest.raises(ValueError):
        AtRestCipher(_key(), write_format="rot13")


# --- rotation ---------------------------------------------------------------


@pytest.mark.parametrize("old_format", crypto.FORMATS)
def test_retired_key_decrypts_and_never_encrypts(old_format):
    old, older, new = _key(), _key(), _key()
    from_old = AtRestCipher(old, write_format=old_format).encrypt(b"written-before-rotation")
    from_older = AtRestCipher(older, write_format=old_format).encrypt(b"written-long-ago")

    rotated = AtRestCipher(new, previous_keys=[old, older])
    assert rotated.decrypt(from_old) == b"written-before-rotation"
    assert rotated.decrypt(from_older) == b"written-long-ago"

    fresh = rotated.encrypt(b"written-after-rotation")
    assert AtRestCipher(new).decrypt(fresh) == b"written-after-rotation"
    for retired in (old, older):
        with pytest.raises(InvalidToken):
            AtRestCipher(retired).decrypt(fresh)


def test_dropping_a_retired_key_makes_its_rows_unreadable_not_wrong():
    old, new = _key(), _key()
    token = AtRestCipher(old).encrypt(b"payload")
    with pytest.raises(InvalidToken):
        AtRestCipher(new).decrypt(token)


def test_listing_the_current_key_as_previous_is_harmless():
    key = _key()
    cipher = AtRestCipher(key, previous_keys=[key, key])
    assert cipher.decrypt(cipher.encrypt(b"payload")) == b"payload"


# --- the configured, process-wide cipher ------------------------------------


def test_configured_cipher_follows_the_settings(configured):
    assert is_v2_token(at_rest_cipher().encrypt(b"a"))

    configured(write_format="fernet")
    token = at_rest_cipher().encrypt(b"b")
    assert not is_v2_token(token)
    assert Fernet(settings.bow_config.encryption_key).decrypt(token) == b"b"

    # Reads are never gated by the write format.
    configured(write_format="aes256gcm")
    assert at_rest_cipher().decrypt(token) == b"b"


def test_configured_cipher_survives_a_key_rotation(configured):
    old = settings.bow_config.encryption_key
    legacy = Fernet(old).encrypt(b"fernet-era")
    current = at_rest_cipher().encrypt(b"v2-era")

    configured(key=_key())
    for token in (legacy, current):
        with pytest.raises(InvalidToken):
            at_rest_cipher().decrypt(token)

    configured(previous=[old])
    assert at_rest_cipher().decrypt(legacy) == b"fernet-era"
    assert at_rest_cipher().decrypt(current) == b"v2-era"


# --- stored secrets, through the models' own methods -------------------------


def _models():
    from app.models.connection import Connection
    from app.models.external_platform import ExternalPlatform
    from app.models.user_connection_credentials import UserConnectionCredentials
    from app.models.user_data_source_credentials import UserDataSourceCredentials

    # (model, the column its encrypt_credentials/decrypt_credentials use)
    return [
        (Connection, "credentials"),
        (ExternalPlatform, "credentials"),
        (UserConnectionCredentials, "encrypted_credentials"),
        (UserDataSourceCredentials, "encrypted_credentials"),
    ]


@pytest.mark.parametrize("model,column", _models(), ids=lambda v: getattr(v, "__name__", ""))
def test_stored_credentials_written_as_fernet_still_decrypt(model, column, configured):
    """An upgraded install: the row was written by the old code path."""
    secret = {"password": "p-" + os.urandom(4).hex(), "nested": {"token": "t"}}
    row = model()
    setattr(row, column, Fernet(settings.bow_config.encryption_key).encrypt(json.dumps(secret).encode()).decode())
    assert row.decrypt_credentials() == secret


@pytest.mark.parametrize("model,column", _models(), ids=lambda v: getattr(v, "__name__", ""))
@pytest.mark.parametrize("write_format", crypto.FORMATS)
def test_stored_credentials_round_trip_in_the_configured_format(model, column, write_format, configured):
    configured(write_format=write_format)
    secret = {"password": "p-" + os.urandom(4).hex()}
    row = model()
    row.encrypt_credentials(secret)
    stored = getattr(row, column)
    assert secret["password"] not in stored
    assert is_v2_token(stored) == (write_format == "aes256gcm")
    assert row.decrypt_credentials() == secret


def test_payload_envelopes_written_as_fernet_still_decrypt(configured):
    """The enterprise JSON and text envelopes wrap the same token."""
    from app.ee.encryption import types as enc

    fernet = Fernet(settings.bow_config.encryption_key)
    rows = [{"n": i, "label": f"row-{i}"} for i in range(3)]
    legacy_json = {enc.ENVELOPE_MARKER: 1, "v": fernet.encrypt(json.dumps(rows).encode()).decode()}
    legacy_text = "$bow_enc$1$0$" + fernet.encrypt("select 1".encode()).decode()
    assert enc.decrypt_value(legacy_json) == rows
    assert enc.decrypt_text(legacy_text) == "select 1"

    for value in (rows, {"k": "v" * 2000}):  # below and above the compression floor
        envelope = enc.encrypt_value(value)
        assert is_v2_token(envelope["v"])
        assert enc.decrypt_value(envelope) == value
    for text in ("select 1", "x" * 5000):
        assert enc.decrypt_text(enc.encrypt_text(text)) == text


# --- settings ----------------------------------------------------------------


def test_format_setting_defaults_to_aes256gcm_and_reads_the_env(monkeypatch):
    monkeypatch.delenv("BOW_ENCRYPTION_AT_REST_FORMAT", raising=False)
    assert SecurityConfig().encryption_at_rest_format == "aes256gcm"
    monkeypatch.setenv("BOW_ENCRYPTION_AT_REST_FORMAT", " Fernet ")
    assert SecurityConfig().encryption_at_rest_format == "fernet"
    monkeypatch.setenv("BOW_ENCRYPTION_AT_REST_FORMAT", "des")
    with pytest.raises(ValidationError):
        SecurityConfig()


def test_previous_keys_come_from_config_or_env_and_are_validated(monkeypatch):
    first, second = _key(), _key()
    base = {"encryption_key": _key(), "database": {"url": "sqlite:///x.db"}}

    monkeypatch.delenv("BOW_ENCRYPTION_KEYS_PREVIOUS", raising=False)
    assert BowConfig(**base).encryption_keys_previous == []
    assert BowConfig(**base, encryption_keys_previous=[first]).encryption_keys_previous == [first]

    monkeypatch.setenv("BOW_ENCRYPTION_KEYS_PREVIOUS", f"{first}, {second},")
    assert BowConfig(**base).encryption_keys_previous == [first, second]

    # A typo must stop the app at startup, not at the first credential read.
    monkeypatch.setenv("BOW_ENCRYPTION_KEYS_PREVIOUS", f"{first},oops")
    with pytest.raises(ValidationError):
        BowConfig(**base)
