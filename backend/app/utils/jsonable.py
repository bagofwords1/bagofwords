"""Coerce a database cell to a value json.dumps accepts."""
from __future__ import annotations


def jsonable(v):
    """Preview rows go straight to JSON; Decimal/datetime/bytes need coercing."""
    import datetime as _dt
    import decimal

    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")
    return str(v)
