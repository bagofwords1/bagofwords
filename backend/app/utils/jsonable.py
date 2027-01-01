"""Coerce a database cell to a value json.dumps accepts."""
from __future__ import annotations

_BYTES = (bytes, bytearray, memoryview)


def _printable(raw):
    """``raw`` as text, or None when it is not readable text."""
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if all(c >= " " or c in "\t\n\r" for c in text) else None


def bytes_text(raw) -> str:
    """Binary values read as hex; ones that hold text (a VARBINARY name) as text."""
    text = _printable(raw)
    return bytes(raw).hex() if text is None else text


def _without_bytes(value):
    if isinstance(value, _BYTES):
        return bytes_text(value)
    if isinstance(value, dict):
        return {_without_bytes(k): _without_bytes(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_without_bytes(v) for v in value]
    return value


def bytes_columns_as_text(df):
    """``df`` with its binary cells replaced by text, ready to serialize.

    One form per column: hex as soon as one of its values is not text. pandas'
    ``to_json`` decodes bytes as UTF-8 before it consults ``default_handler``
    and raises on anything else, losing the whole result. Returns ``df`` itself
    when it holds no bytes; never modifies it.
    """
    import pandas as pd

    out = df
    for i in range(df.shape[1]):
        column = df.iloc[:, i]
        if "binary" in str(column.dtype):  # Arrow-backed
            column = column.astype(object)
        # infer_dtype names plain strings, numbers and dates without a Python loop.
        elif column.dtype != object or pd.api.types.infer_dtype(column, skipna=True) not in ("bytes", "mixed"):
            continue
        raw = [v for v in column if isinstance(v, _BYTES)]
        if raw:
            as_text = all(_printable(v) is not None for v in raw)
            values = [
                (bytes(v).decode("utf-8") if as_text else bytes(v).hex()) if isinstance(v, _BYTES) else _without_bytes(v)
                for v in column
            ]
        elif any(isinstance(v, (dict, list, tuple, set, frozenset)) for v in column):
            values = [_without_bytes(v) for v in column]
        else:
            continue
        if out is df:
            out = df.copy(deep=False)
        out.isetitem(i, pd.Series(values, index=df.index, dtype=object))
    return out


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
    if isinstance(v, _BYTES):
        return bytes_text(v)
    return str(v)
