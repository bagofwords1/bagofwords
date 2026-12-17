"""A catalog can name tables and columns with text the database cannot hold.

NUL (U+0000) and lone UTF-16 surrogates come back from real sources (keys of
ingested documents, legacy encodings, truncated emoji). PostgreSQL refuses NUL
in text and fails every JSON extraction over a row that holds one; neither
backend can encode a lone surrogate. The promise: indexing still succeeds, the
stored catalog holds only storable text, re-indexing is stable, and the stored
rows stay readable by JSON-path queries.
"""
import asyncio
import uuid

import pytest
from sqlalchemy import select

from app.ai.prompt_formatters import Table, TableColumn
from app.data_sources.clients.sqlite_client import SqliteClient
from app.dependencies import async_session_maker
from app.models.connection_table import ConnectionTable

UNSTORABLE = ("\x00", "\ud83d", "\udc80")


def _storable(text: str) -> bool:
    return not any(ch in text for ch in UNSTORABLE)


def _dirty(base: str) -> str:
    # Vary the position of each bad character: leading, inner, trailing.
    return f"\x00{base}\ud83d-x\udc80"


@pytest.fixture
def catalog_with_unstorable_text(monkeypatch):
    """Mock the source driver's catalog: append a table whose name, column
    names and metadata carry NUL and lone surrogates."""
    table_base = f"t_{uuid.uuid4().hex[:6]}"
    original = SqliteClient.get_tables

    def get_tables(self, *args, **kwargs):
        tables = list(original(self, *args, **kwargs))
        tables.append(Table(
            name=_dirty(table_base),
            columns=[
                TableColumn(name=_dirty("col"), dtype="string"),
                TableColumn(name="plain", dtype="integer"),
            ],
            pks=[TableColumn(name=_dirty("pk"), dtype="string")],
            fks=[],
            metadata_json={"schema": "main", "raw": {_dirty("key"): _dirty("value")}},
        ))
        return tables

    monkeypatch.setattr(SqliteClient, "get_tables", get_tables)
    return table_base


@pytest.mark.e2e
def test_indexing_a_catalog_with_unstorable_text_stores_it_cleanly(
    catalog_with_unstorable_text,
    dynamic_sqlite_db,
    create_data_source,
    refresh_schema,
    create_user,
    login_user,
    whoami,
):
    base = catalog_with_unstorable_text
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    ds = create_data_source(
        name=f"unstorable-{uuid.uuid4().hex[:6]}",
        type="sqlite",
        config={"database": dynamic_sqlite_db},
        credentials={},
        user_token=token,
        org_id=org_id,
    )

    first = refresh_schema(data_source_id=ds["id"], user_token=token, org_id=org_id)
    names = [t["name"] for t in first]
    # The source's ordinary tables still index alongside the bad one.
    assert {"users", "orders"} <= set(names)
    dirty_rows = [t for t in first if base in t["name"]]
    assert len(dirty_rows) == 1
    row = dirty_rows[0]
    assert _storable(row["name"])
    col_names = [c["name"] for c in row["columns"]]
    assert "plain" in col_names
    assert all(_storable(n) for n in col_names)

    # Re-indexing matches the stored (cleaned) row instead of adding another.
    second = refresh_schema(data_source_id=ds["id"], user_token=token, org_id=org_id)
    assert len(second) == len(first)
    assert len([t for t in second if base in t["name"]]) == 1

    async def stored_rows():
        async with async_session_maker() as db:
            rows = (await db.execute(
                select(ConnectionTable.name, ConnectionTable.columns, ConnectionTable.metadata_json)
                .where(ConnectionTable.name.contains(base))
            )).all()
            # A JSON-path read over the stored rows must not fail.
            schemas = (await db.execute(
                select(ConnectionTable.metadata_json["schema"].as_string())
                .where(ConnectionTable.name.contains(base))
            )).scalars().all()
            return rows, schemas

    rows, schemas = asyncio.run(stored_rows())
    assert len(rows) == 1
    name, columns, metadata = rows[0]
    assert _storable(name)
    assert all(_storable(c["name"]) for c in columns)
    assert all(_storable(k) and _storable(v) for k, v in metadata["raw"].items())
    assert schemas == ["main"]


@pytest.mark.e2e
def test_any_orm_write_of_unstorable_text_is_cleaned(
    dynamic_sqlite_db,
    create_data_source,
    refresh_schema,
    create_user,
    login_user,
    whoami,
):
    """The guard sits at the flush, not in one service: an ordinary update of
    a text and a JSON column through any session is cleaned too."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    ds = create_data_source(
        name=f"unstorable-{uuid.uuid4().hex[:6]}",
        type="sqlite",
        config={"database": dynamic_sqlite_db},
        credentials={},
        user_token=token,
        org_id=org_id,
    )
    refresh_schema(data_source_id=ds["id"], user_token=token, org_id=org_id)
    marker = uuid.uuid4().hex

    async def flow():
        async with async_session_maker() as db:
            table = (await db.execute(
                select(ConnectionTable).where(ConnectionTable.name == "users")
                .order_by(ConnectionTable.created_at.desc()).limit(1)
            )).scalars().first()
            assert table is not None
            table.description = _dirty(marker)
            table.metadata_json = {**(table.metadata_json or {}), "note": _dirty(marker)}
            await db.commit()
            table_id = table.id
        async with async_session_maker() as db:
            stored = await db.get(ConnectionTable, table_id)
            note = (await db.execute(
                select(ConnectionTable.metadata_json["note"].as_string())
                .where(ConnectionTable.id == table_id)
            )).scalar_one()
            return stored.description, note

    description, note = asyncio.run(flow())
    assert marker in description and _storable(description)
    assert marker in note and _storable(note)
