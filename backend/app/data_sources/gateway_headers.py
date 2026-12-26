"""Gateway headers: fixed HTTP headers a connection sends on every request.

Some servers are only reachable through an API gateway that wants a header of
its own (an API key, a subscription key, a routing tag) on top of the
connector's own sign-in. A connector whose config schema carries the
``gateway_headers`` field (``GatewayHeadersConfig``) takes them here.

The values are secrets, yet they live in the connection *config*, not in its
credentials: the credentials of a per-user connection are each member's own,
while these belong to the connection whoever signs in, and the config reaches
every place a client is built. So each value is stored encrypted, the API hands
back the names only, and the client opens the values when it builds its
session.

* ``seal_gateway_headers(incoming, stored)`` — what to store for a save: new
  values encrypted, a blank value keeps what is saved under that name.
* ``overlay_gateway_headers(incoming, stored)`` — the same merge for a test of
  unsaved changes; nothing is encrypted.
* ``mask_gateway_headers(value)`` — what the API returns: names, blank values.
* ``open_gateway_headers(value)`` — what a client sends: names and plain values.

Every function raises ``GatewayHeaderError`` (a ``ValueError``) with a message
that never holds a header value.

Wiring a connector (KMS Lighthouse is the reference):

1. Make its config schema inherit ``GatewayHeadersConfig``. The connection form
   then shows the field, and saving, testing and reading the connection already
   treat it as described above.
2. Give the client a ``gateway_headers`` argument, open it once with
   ``open_gateway_headers`` and set the result on every HTTP session the client
   creates, before the headers the connector sets itself.
3. Keep redirects to other hosts off, or drop the headers on one: they are
   meant for the configured host only.

``tests/unit/test_gateway_headers.py`` fails for a connector that did step 1
without step 2.
"""
from __future__ import annotations

import re
from typing import Any, Optional

FIELD = "gateway_headers"

MAX_HEADERS = 20
MAX_NAME_LENGTH = 100
MAX_VALUE_LENGTH = 4096

# A stored value: this marker, then a Fernet token of the plain value.
_SEALED_PREFIX = "enc:v1:"

# RFC 9110 token.
_NAME_RE = re.compile(r"\A[A-Za-z0-9!#$%&'*+.^_`|~-]+\Z")
# Visible ASCII with inner blanks or tabs: a value goes into the request as is.
_VALUE_RE = re.compile(r"\A[\x21-\x7e]([\x20\x09\x21-\x7e]*[\x21-\x7e])?\Z")

# Headers the connector or the HTTP client owns. A gateway header never
# replaces the connection's own sign-in or the framing of the request.
RESERVED_NAMES = frozenset({
    "authorization", "cookie", "host", "content-length", "transfer-encoding", "connection",
})


class GatewayHeaderError(ValueError):
    """A gateway header that cannot be stored or sent."""


def _fernet():
    from cryptography.fernet import Fernet

    from app.settings.config import settings

    return Fernet(settings.bow_config.encryption_key)


def is_sealed(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(_SEALED_PREFIX)


def _seal(value: str) -> str:
    return _SEALED_PREFIX + _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def _open(name: str, value: str) -> str:
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(value[len(_SEALED_PREFIX):].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        raise GatewayHeaderError(
            f"The saved value of gateway header {name!r} cannot be read. Enter it again and save."
        ) from None


def _as_mapping(value: Any) -> dict:
    if value is None or value == "":
        return {}
    if not isinstance(value, dict):
        raise GatewayHeaderError("Gateway headers must be a set of header names and values.")
    return value


def _check_name(name: Any) -> str:
    if not isinstance(name, str) or not name.strip():
        raise GatewayHeaderError("A gateway header needs a name.")
    name = name.strip()
    if len(name) > MAX_NAME_LENGTH or not _NAME_RE.fullmatch(name):
        raise GatewayHeaderError(
            f"Gateway header name {name[:MAX_NAME_LENGTH]!r} is not a valid HTTP header name."
        )
    if name.lower() in RESERVED_NAMES:
        raise GatewayHeaderError(f"The {name} header is set by the connection and cannot be a gateway header.")
    return name


def _check_value(name: str, value: Any) -> str:
    if not isinstance(value, str):
        raise GatewayHeaderError(f"The value of gateway header {name!r} must be text.")
    value = value.strip()
    if not value:
        raise GatewayHeaderError(f"Gateway header {name!r} needs a value.")
    if len(value) > MAX_VALUE_LENGTH:
        raise GatewayHeaderError(f"The value of gateway header {name!r} is too long.")
    if not _VALUE_RE.fullmatch(value) or is_sealed(value):
        raise GatewayHeaderError(
            f"The value of gateway header {name!r} can contain only plain letters, digits and punctuation."
        )
    return value


def _stored_by_name(stored: Any) -> dict:
    """Saved entries keyed by lower-case name (header names ignore case)."""
    try:
        mapping = _as_mapping(stored)
    except GatewayHeaderError:
        return {}
    return {str(name).strip().lower(): value for name, value in mapping.items() if isinstance(value, str) and value}


def overlay_gateway_headers(incoming: Any, stored: Any = None) -> dict:
    """``incoming`` checked, with each blank value replaced by the saved one.

    New values stay as entered (plain); kept values stay as stored. A name
    that is absent from ``incoming`` is dropped. Header names are unique
    whatever their letter case.
    """
    incoming = _as_mapping(incoming)
    if len(incoming) > MAX_HEADERS:
        raise GatewayHeaderError(f"A connection can have at most {MAX_HEADERS} gateway headers.")
    saved = _stored_by_name(stored)
    out: dict = {}
    seen: set = set()
    for raw_name, raw_value in incoming.items():
        name = _check_name(raw_name)
        key = name.lower()
        if key in seen:
            raise GatewayHeaderError(f"Gateway header {name!r} is listed more than once.")
        seen.add(key)
        kept = saved.get(key)
        if raw_value is None or (isinstance(raw_value, str) and not raw_value.strip()):
            if kept is None:
                raise GatewayHeaderError(f"Gateway header {name!r} needs a value.")
            out[name] = kept
        elif kept is not None and raw_value == kept and is_sealed(kept):
            out[name] = kept   # the saved entry sent back unchanged
        else:
            out[name] = _check_value(name, raw_value)
    return out


def seal_gateway_headers(incoming: Any, stored: Any = None) -> dict:
    """The value to store: ``overlay_gateway_headers`` with every plain value encrypted."""
    return {name: (value if is_sealed(value) else _seal(value))
            for name, value in overlay_gateway_headers(incoming, stored).items()}


def mask_gateway_headers(value: Any) -> dict:
    """Names with blank values: what the API returns for a saved connection."""
    try:
        mapping = _as_mapping(value)
    except GatewayHeaderError:
        return {}
    return {str(name): "" for name in mapping}


def open_gateway_headers(value: Any) -> dict:
    """Names and plain values, ready to send. Accepts stored (encrypted) and
    freshly entered (plain) values alike, and checks both."""
    mapping = _as_mapping(value)
    if len(mapping) > MAX_HEADERS:
        raise GatewayHeaderError(f"A connection can have at most {MAX_HEADERS} gateway headers.")
    out: dict = {}
    seen: set = set()
    for raw_name, raw_value in mapping.items():
        name = _check_name(raw_name)
        if name.lower() in seen:
            raise GatewayHeaderError(f"Gateway header {name!r} is listed more than once.")
        seen.add(name.lower())
        plain = _open(name, raw_value) if is_sealed(raw_value) else raw_value
        out[name] = _check_value(name, plain)
    return out


def gateway_header_secrets(config: Any) -> list:
    """The plain header values of a connection config, for masking them out of
    an error message. Best effort: an unreadable entry is skipped."""
    if not isinstance(config, dict):
        return []
    try:
        mapping = _as_mapping(config.get(FIELD))
    except GatewayHeaderError:
        return []
    out: list = []
    for name, value in mapping.items():
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            out.append(_open(str(name), value) if is_sealed(value) else value.strip())
        except GatewayHeaderError:
            continue
    return out


def supports_gateway_headers(connection_type: Optional[str]) -> bool:
    """True when the connector's config schema declares the field."""
    from app.schemas.data_source_registry import get_entry

    try:
        schema = get_entry(connection_type).config_schema
    except (ValueError, KeyError, AttributeError):
        return False
    return FIELD in getattr(schema, "model_fields", {})


def _config_change(connection_type: Optional[str], config: Any, stored_config: Any, merge) -> Any:
    if not isinstance(config, dict) or FIELD not in config or not supports_gateway_headers(connection_type):
        return config
    stored = stored_config.get(FIELD) if isinstance(stored_config, dict) else None
    merged = merge(config.get(FIELD), stored)
    out = {key: value for key, value in config.items() if key != FIELD}
    if merged:
        out[FIELD] = merged
    return out


def seal_config(connection_type: Optional[str], config: Any, stored_config: Any = None) -> Any:
    """A connection config as it should be stored (see ``seal_gateway_headers``).
    A config that omits the field is returned as is."""
    return _config_change(connection_type, config, stored_config, seal_gateway_headers)


def overlay_config(connection_type: Optional[str], config: Any, stored_config: Any = None) -> Any:
    """A connection config for a test of unsaved changes (see ``overlay_gateway_headers``)."""
    return _config_change(connection_type, config, stored_config, overlay_gateway_headers)


def mask_config(config: Any) -> Any:
    """A connection config as the API returns it: header names, no values."""
    if not isinstance(config, dict) or FIELD not in config:
        return config
    return {**config, FIELD: mask_gateway_headers(config.get(FIELD))}
