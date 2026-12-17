"""The agent's schema context builds for a user whose per-user catalog is
larger than one SQL statement can bind.

Drivers cap the bind parameters one statement may carry (PostgreSQL/asyncpg:
32767; SQLite: 32766). The builder used to send every visible overlay table id
— and, for the canonical lookup, every overlay name AND every linked id — in a
single ``IN (...)``, so a delegated (user_required) agent whose user can see
more tables than that failed the whole build, and with it the request. These
tests hold the contract at a catalog just past the ceiling:

  * the build succeeds and renders exactly the tables the agent manager
    activated, out of everything the user can reach;
  * a column the user lost (``is_accessible=False``) still never renders;
  * an unlinked legacy overlay row still resolves its canonical row by name;
  * instruction reference counts are still attached (their lookup used to fail
    and be swallowed silently).
"""
import uuid
from datetime import datetime

import pytest
import pytest_asyncio
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

import main  # noqa: F401 — registers all mappers
from app.models.base import BaseSchema
from app.models.organization import Organization
from app.models.user import User
from app.models.data_source import DataSource
from app.models.connection import Connection
from app.models.datasource_table import DataSourceTable
from app.models.instruction import Instruction
from app.models.instruction_reference import InstructionReference
from app.models.user_data_source_overlay import UserDataSourceTable, UserDataSourceColumn
from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
from app.services.data_source_service import DataSourceService

# Just past every driver's ceiling (SQLite 32766, PostgreSQL 32767).
CATALOG = 33_000


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(BaseSchema.metadata.create_all)
    maker = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


def _uid() -> str:
    return str(uuid.uuid4())


async def _seed_large_delegated_catalog(db, *, active: set[int], unlinked: set[int] = frozenset()):
    """A user_required agent whose user can reach CATALOG tables. Each table
    has one column the user can read (`ok_<i>`) and one they lost
    (`revoked_<i>`). Tables in `active` are activated by the agent manager;
    tables in `unlinked` are legacy overlay rows with no id link to their
    canonical row (resolved by name).

    Bulk Core inserts: seeding 33k tables through the ORM (or the API, which
    would need a live delegated warehouse) is minutes per test; the rows are
    exactly what DataSourceService._upsert_user_overlay writes."""
    org = Organization(name="o")
    db.add(org)
    await db.flush()
    ds = DataSource(name="agent", organization_id=str(org.id), is_active=True)
    db.add(ds)
    await db.flush()
    conn = Connection(name="pbi", type="postgresql", config={}, is_active=True,
                      auth_policy="user_required", organization_id=str(org.id))
    conn.data_sources.append(ds)
    db.add(conn)
    user = User(name="u", email=f"{_uid()}@x.com", hashed_password="x")
    db.add(user)
    await db.flush()
    await db.refresh(ds, attribute_names=["connections"])

    now = datetime.utcnow()
    canon, overlay, cols = [], [], []
    canon_ids = {}
    for i in range(CATALOG):
        name = f"t_{i:05d}"
        cid = _uid()
        canon_ids[i] = cid
        canon.append({
            "id": cid, "name": name, "datasource_id": str(ds.id), "is_active": i in active,
            "columns": [{"name": f"ok_{i}", "dtype": "int"}, {"name": f"revoked_{i}", "dtype": "text"}],
            "pks": [], "fks": [], "created_at": now, "updated_at": now,
        })
        oid = _uid()
        overlay.append({
            "id": oid, "data_source_id": str(ds.id), "user_id": str(user.id),
            "connection_id": str(conn.id), "table_name": name,
            "data_source_table_id": None if i in unlinked else cid,
            "is_accessible": True, "status": "accessible", "created_at": now, "updated_at": now,
        })
        cols.append({"id": _uid(), "user_data_source_table_id": oid, "column_name": f"ok_{i}",
                     "is_accessible": True, "is_masked": False, "data_type": "int",
                     "created_at": now, "updated_at": now})
        cols.append({"id": _uid(), "user_data_source_table_id": oid, "column_name": f"revoked_{i}",
                     "is_accessible": False, "is_masked": False, "data_type": "text",
                     "created_at": now, "updated_at": now})
    for table, rows in ((DataSourceTable, canon), (UserDataSourceTable, overlay), (UserDataSourceColumn, cols)):
        for start in range(0, len(rows), 5_000):
            await db.execute(insert(table), rows[start:start + 5_000])
    await db.commit()
    return org, ds, user, canon_ids


@pytest.fixture
def delegated(monkeypatch):
    """The caller runs delegated (their own token) on every connection —
    the classification a user with a valid OAuth/OBO identity gets."""
    async def _classify(self, db, data_source, current_user):
        return [], [str(c.id) for c in data_source.connections], []
    monkeypatch.setattr(DataSourceService, "classify_connection_access", _classify)


async def _tables(db, org, ds, user, **kw):
    ctx = await SchemaContextBuilder(db, [ds], org, None, user=user).build(with_stats=False, **kw)
    return {t.name: t for d in ctx.data_sources for t in (d.tables or [])}


@pytest.mark.asyncio
async def test_activated_tables_render_from_a_catalog_past_the_bind_ceiling(db, delegated):
    # Activated tables spread across the catalog, so no single chunk holds them.
    active = {0, 7, 12_345, 32_766, 32_767, CATALOG - 1}
    org, ds, user, _ = await _seed_large_delegated_catalog(db, active=active)

    tables = await _tables(db, org, ds, user)

    assert set(tables) == {f"t_{i:05d}" for i in active}
    for i in active:
        assert [c.name for c in tables[f"t_{i:05d}"].columns] == [f"ok_{i}"]


@pytest.mark.asyncio
async def test_whole_catalog_renders_without_revoked_columns_when_inactive_tables_are_included(db, delegated):
    org, ds, user, _ = await _seed_large_delegated_catalog(db, active={3})

    tables = await _tables(db, org, ds, user, active_only=False)

    assert len(tables) == CATALOG
    revealed = [c.name for t in tables.values() for c in t.columns if c.name.startswith("revoked_")]
    assert revealed == []
    assert all(len(t.columns) == 1 for t in tables.values())


@pytest.mark.asyncio
async def test_unlinked_legacy_overlay_rows_resolve_by_name_in_a_large_catalog(db, delegated):
    # Legacy rows carry no id link; activation must still be read off the
    # canonical row found by name — for an active and an inactive one alike.
    unlinked = {11, 20_000, 32_900}
    active = {11, 32_900, 5}
    org, ds, user, _ = await _seed_large_delegated_catalog(db, active=active, unlinked=unlinked)

    tables = await _tables(db, org, ds, user)

    assert set(tables) == {f"t_{i:05d}" for i in active}
    assert "t_20000" not in tables  # unlinked AND inactive: gated out


@pytest.mark.asyncio
async def test_instruction_reference_counts_survive_a_large_catalog(db, delegated):
    org, ds, user, canon_ids = await _seed_large_delegated_catalog(db, active=set())
    instruction = Instruction(text="use t_30000 for revenue", organization_id=str(org.id),
                              status="published")
    db.add(instruction)
    await db.flush()
    for i in (30_000, 30_000, 4):
        db.add(InstructionReference(instruction_id=str(instruction.id), object_type="datasource_table",
                                    object_id=canon_ids[i]))
    await db.commit()

    tables = await _tables(db, org, ds, user, active_only=False)

    assert tables["t_30000"].referenced_instructions_count == 2
    assert tables["t_00004"].referenced_instructions_count == 1
    assert tables["t_00005"].referenced_instructions_count is None


@pytest.mark.asyncio
@pytest.mark.parametrize("per_table_limit", [None, 2])
async def test_column_usage_loads_for_more_tables_than_one_statement_can_bind(db, per_table_limit):
    """A filtered schema build ranks the columns of every matched wide table,
    so the usage lookup can be asked for a catalog's worth of tables at once."""
    from app.models.column_stats import ColumnStats
    from app.services.column_usage_service import ColumnUsageService

    org = Organization(name="o")
    db.add(org)
    await db.flush()
    ds = DataSource(name="agent", organization_id=str(org.id), is_active=True)
    db.add(ds)
    await db.flush()
    used = []
    for name in ("first", "middle", "last"):
        t = DataSourceTable(name=name, datasource_id=str(ds.id), is_active=True, columns=[])
        db.add(t)
        await db.flush()
        used.append(str(t.id))
        for rank, col in enumerate(("a", "b", "c")):
            db.add(ColumnStats(org_id=str(org.id), data_source_id=str(ds.id), datasource_table_id=str(t.id),
                               column_name=col, usage_count=3 - rank, rank_weight=float(3 - rank)))
    await db.commit()
    ids = [_uid() for _ in range(CATALOG)]
    ids[0], ids[CATALOG // 2], ids[-1] = used

    stats = await ColumnUsageService().load_stats(db, ids, per_table_limit=per_table_limit)

    assert set(stats) == set(used)
    expected = {"a", "b"} if per_table_limit == 2 else {"a", "b", "c"}
    assert all(set(cols) == expected for cols in stats.values())
