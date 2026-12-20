"""Read tuning knobs from environment variables.

One implementation for the ``_env_int`` / ``_env_float`` helpers that were
copied into several modules. A value that is unset, empty or not a number
gives the default; these knobs must never stop a module from importing.
"""
from __future__ import annotations

import os
from typing import Optional


def env_int(name: str, default: int, low: Optional[int] = None, high: Optional[int] = None) -> int:
    """Integer from ``$name``. A parsed value is clamped to ``[low, high]``
    when a bound is given; the default is returned as is."""
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    if high is not None:
        value = min(high, value)
    if low is not None:
        value = max(low, value)
    return value


def env_float(name: str, default: float, *, non_negative: bool = False) -> float:
    """Float from ``$name``. With ``non_negative`` a negative value gives the
    default instead."""
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    if non_negative and not value >= 0:
        return default
    return value


def env_seconds(name: str, default: float) -> float:
    """A duration in seconds from ``$name``. Zero, a negative value or anything
    that is not a number gives the default: a timeout or interval of 0 is never
    what an operator meant."""
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default
