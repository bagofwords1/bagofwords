"""Fast JSON bytes, through pydantic-core's Rust reader and writer.

Used where a payload carries a step's rows and the stdlib ``json`` module is
too slow. orjson did this before; every release of it has memory-safety bugs
with no fix (CVE-2026-120506, CVE-2026-111186, CVE-2026-111182), so it is kept
out of the environment (``exclude-dependencies`` in pyproject.toml).

Both functions raise ``ValueError`` for input they cannot handle but the stdlib
can (a lone surrogate, very deep nesting); callers fall back to the stdlib.
"""
import math
from typing import Any

from pydantic_core import from_json, to_json


def _has_null_key(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            k is None or (isinstance(k, float) and not math.isfinite(k)) or _has_null_key(v)
            for k, v in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_has_null_key(v) for v in value)
    return False


def dumps(value: Any) -> bytes:
    """``value`` as compact UTF-8 JSON; NaN and Infinity become ``null``."""
    body = to_json(value, inf_nan_mode="null")
    # to_json names a None key "None"; JSON writers name it "null". The walk
    # runs only when the bytes hold such a key (or a column really called None).
    if b'"None":' in body and _has_null_key(value):
        raise ValueError("a None or non-finite key")
    return body


def loads(raw: bytes) -> Any:
    """Parse JSON bytes; bare NaN and Infinity are accepted, as in the stdlib."""
    return from_json(raw, cache_strings="keys")
