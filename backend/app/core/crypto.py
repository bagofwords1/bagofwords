"""The one cipher for data this app encrypts at rest with ``encryption_key``.

Every stored secret (connection credentials, LLM keys, git tokens, webhook
keys, payload envelopes) goes through :func:`at_rest_cipher`. It replaces the
``Fernet(settings.bow_config.encryption_key)`` call that used to be repeated in
each model, and is shaped like ``Fernet`` on purpose (``encrypt(bytes) ->
bytes``, ``decrypt(...) -> bytes``, ``InvalidToken`` on failure) so a call site
changes by one line.

Two token formats
-----------------
* **Fernet** (``gAAAA…``): AES-128-CBC + HMAC-SHA256. Everything written before
  this module existed. Read forever.
* **v2** (``bw2.<key id>.<base64url(nonce || ciphertext || tag)>``):
  AES-256-GCM. Written by default.

AES-256 is the reason for v2. A symmetric cipher needs no post-quantum
replacement, only a key long enough that Grover's quadratic speed-up leaves a
comfortable margin; 256 bits does, 128 does not.

No new key to manage: the AES-256 key is derived (HKDF-SHA256) from the 32
random bytes of the existing Fernet key, so ``BOW_ENCRYPTION_KEY`` stays the
only thing an operator pins and backs up.

Rotation
--------
A v2 token names the key that wrote it (``key id``, a short HKDF output that
reveals nothing about the key). ``encryption_keys_previous`` /
``BOW_ENCRYPTION_KEYS_PREVIOUS`` lists retired keys: they decrypt, they never
encrypt. Rows move to the current key as they are rewritten.

Rollback
--------
A release older than this module cannot read v2 tokens. Set
``security.encryption_at_rest_format: fernet`` to keep writing the old format
(reads of both formats are unaffected) for as long as a downgrade must stay
possible.
"""
from __future__ import annotations

import base64
import binascii
import os
from typing import Iterable, Optional, Union

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

FORMAT_AES256GCM = "aes256gcm"
FORMAT_FERNET = "fernet"
FORMATS = (FORMAT_AES256GCM, FORMAT_FERNET)

# ``.`` never appears in a Fernet token (url-safe base64), in the ``$``-separated
# text envelope of app/ee/encryption/types.py, or in base64url itself, so the
# three parts split unambiguously and a v2 token is never mistaken for Fernet.
V2_PREFIX = "bw2."
_NONCE_BYTES = 12
_TAG_BYTES = 16
_KEY_ID_BYTES = 4

_INFO_KEY = b"bow/at-rest/v2/aes-256-gcm"
_INFO_KEY_ID = b"bow/at-rest/v2/key-id"

KeyLike = Union[str, bytes]


def _key_bytes(key: KeyLike) -> bytes:
    """The 32 random bytes of a Fernet-format key (same check Fernet makes)."""
    try:
        raw = base64.urlsafe_b64decode(key)
    except (binascii.Error, ValueError, TypeError) as exc:
        raise ValueError("Encryption key must be 32 url-safe base64-encoded bytes.") from exc
    if len(raw) != 32:
        raise ValueError("Encryption key must be 32 url-safe base64-encoded bytes.")
    return raw


def _hkdf(raw: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=None, info=info).derive(raw)


class _Key:
    """One operator key, in both of the forms the two formats need."""

    def __init__(self, key: KeyLike):
        raw = _key_bytes(key)
        self.fernet = Fernet(key)
        self.aead = AESGCM(_hkdf(raw, _INFO_KEY, 32))
        self.key_id = _hkdf(raw, _INFO_KEY_ID, _KEY_ID_BYTES).hex()


class AtRestCipher:
    """Encrypts with the current key; decrypts with it or any previous key."""

    def __init__(
        self,
        key: KeyLike,
        previous_keys: Iterable[KeyLike] = (),
        write_format: str = FORMAT_AES256GCM,
    ):
        if write_format not in FORMATS:
            raise ValueError(f"Unknown at-rest format {write_format!r}; expected one of {FORMATS}.")
        self._current = _Key(key)
        keys = [self._current]
        for previous in previous_keys:
            candidate = _Key(previous)
            if all(candidate.key_id != known.key_id for known in keys):
                keys.append(candidate)
        self._by_id = {k.key_id: k for k in keys}
        self._fernets = MultiFernet([k.fernet for k in keys])
        self.write_format = write_format

    @property
    def key_id(self) -> str:
        return self._current.key_id

    def encrypt(self, data: bytes) -> bytes:
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("data must be bytes")
        if self.write_format == FORMAT_FERNET:
            return self._current.fernet.encrypt(bytes(data))
        nonce = os.urandom(_NONCE_BYTES)
        sealed = self._current.aead.encrypt(nonce, bytes(data), None)
        body = base64.urlsafe_b64encode(nonce + sealed).rstrip(b"=")
        return f"{V2_PREFIX}{self._current.key_id}.".encode("ascii") + body

    def decrypt(self, token: KeyLike) -> bytes:
        """The plaintext, or ``cryptography.fernet.InvalidToken``.

        The exception type is Fernet's so every existing ``except
        InvalidToken`` keeps catching a wrong key, a tampered or a truncated
        token, whichever format it was written in.
        """
        if isinstance(token, str):
            try:
                token = token.encode("ascii")
            except UnicodeEncodeError:
                raise InvalidToken from None
        if not isinstance(token, (bytes, bytearray)):
            raise TypeError("token must be bytes or str")
        token = bytes(token)
        if not token.startswith(V2_PREFIX.encode("ascii")):
            return self._fernets.decrypt(token)
        try:
            _, key_id, body = token.decode("ascii").split(".", 2)
            key = self._by_id[key_id]
            blob = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
            if len(blob) < _NONCE_BYTES + _TAG_BYTES:
                raise InvalidToken
            return key.aead.decrypt(blob[:_NONCE_BYTES], blob[_NONCE_BYTES:], None)
        except (KeyError, ValueError, binascii.Error, InvalidTag):
            # Unknown key id (a retired key that is no longer listed), bad
            # base64, or a failed authentication tag.
            raise InvalidToken from None


def is_v2_token(value: object) -> bool:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).startswith(V2_PREFIX.encode("ascii"))
    return isinstance(value, str) and value.startswith(V2_PREFIX)


# Building a cipher runs two HKDFs and parses the key; these sit on the hottest
# read paths in the app (payload envelopes), so the instance is memoized against
# everything it was built from and rebuilt if any of it changes (tests swap keys).
_cache: dict[tuple, AtRestCipher] = {}


def _configured() -> tuple[tuple[str, ...], str]:
    from app.settings.config import settings

    config = settings.bow_config
    previous = tuple(getattr(config, "encryption_keys_previous", None) or ())
    security = getattr(config, "security", None)
    write_format = getattr(security, "encryption_at_rest_format", None) or FORMAT_AES256GCM
    return previous, write_format


def at_rest_cipher(key: Optional[KeyLike] = None) -> AtRestCipher:
    """The cipher for ``bow_config.encryption_key`` (or for ``key``, when a
    caller has already resolved and checked it).

    Raises ``ValueError`` for a missing or malformed key, as ``Fernet(key)`` did.
    """
    if key is None:
        from app.settings.config import settings

        key = settings.bow_config.encryption_key
    if isinstance(key, (bytes, bytearray)):
        key = bytes(key).decode("ascii", "replace")
    if not key:
        raise ValueError("Encryption key must be 32 url-safe base64-encoded bytes.")
    previous, write_format = _configured()
    cache_key = (key, previous, write_format)
    cached = _cache.get(cache_key)
    if cached is None:
        cached = AtRestCipher(key, previous, write_format)
        _cache.clear()
        _cache[cache_key] = cached
    return cached
