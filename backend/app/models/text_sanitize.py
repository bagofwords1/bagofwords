"""Keep text the database cannot hold out of every ORM write.

Strings that come from outside (a data source's catalog, a query result, a
file, an inbound message) can carry characters Python holds without complaint
but the database will not:

* NUL (U+0000): PostgreSQL rejects it in TEXT/VARCHAR outright. A `json`
  column stores it, but every `->>` / `->` over that row then fails with
  "unsupported Unicode escape sequence", so one stored row breaks each query
  (and each expression index) that reads the column.
* Lone UTF-16 surrogates (U+D800-DFFF): they cannot be encoded as UTF-8, so
  the driver fails on a text column; in a `json` column they are stored and
  then fail on read like NUL does.

Either one used to fail the whole flush, and the session with it. This
listener cleans every String/Text and JSON column value of the objects a flush
writes (`sanitize_utf8`: lone surrogates become U+FFFD, NUL is dropped), so no
write path has to remember to. Values are rebuilt only when something had to
change, so clean data costs one UTF-8 check per string.

Core statements (`insert()` / `update()` with `.values`) do not go through the
ORM flush and are not covered.
"""
from __future__ import annotations

from sqlalchemy import JSON, String, event, inspect
from sqlalchemy.orm import Session

from app.utils.json_sanitize import sanitize_json_strings, sanitize_utf8

_COLUMNS_BY_MAPPER: dict = {}


def _text_columns(mapper):
    """(attribute key, is_json) for each String/Text/JSON column attribute.
    TypeDecorators (encrypted columns and the like) are left alone: their
    Python value is not what reaches the database."""
    cached = _COLUMNS_BY_MAPPER.get(mapper)
    if cached is not None:
        return cached
    columns = []
    for prop in mapper.column_attrs:
        if len(prop.columns) != 1:
            continue
        col_type = prop.columns[0].type
        if isinstance(col_type, JSON):
            columns.append((prop.key, True))
        elif isinstance(col_type, String):
            columns.append((prop.key, False))
    _COLUMNS_BY_MAPPER[mapper] = columns
    return columns


def _sanitize_object(obj, only_changed: bool) -> None:
    state = inspect(obj)
    for key, is_json in _text_columns(state.mapper):
        if only_changed and not state.attrs[key].history.has_changes():
            continue
        value = state.dict.get(key)
        if value is None:
            continue
        if is_json:
            clean = sanitize_json_strings(value)
        elif isinstance(value, str):
            clean = sanitize_utf8(value)
        else:
            continue
        if clean is not value:
            setattr(obj, key, clean)


@event.listens_for(Session, "before_flush")
def _sanitize_text_before_flush(session, flush_context, instances):
    for obj in session.new:
        _sanitize_object(obj, only_changed=False)
    for obj in session.dirty:
        _sanitize_object(obj, only_changed=True)
