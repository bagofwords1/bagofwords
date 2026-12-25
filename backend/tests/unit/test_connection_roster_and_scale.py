"""The context must name every connection an agent has, and stay flat in cost.

Three properties, all of which failed before:

1. ROSTER. Only the top-K tables render inside a <connection> block and the
   index is capped (agent_v2.INDEX_LIMIT), so on a large agent both are a
   sample. At 100 connections x 100 tables the agent saw 10 connections and
   had no way to learn the other 90 existed — it answered "1 PowerBI
   connection ... 18 tables total" for a three-connection agent, and would
   answer "10" for a hundred. <connections> is the complete list.

2. ROUND-ROBIN. Rank-ordered truncation clusters: the first 1000 rows all came
   from a handful of connections, so ninety connections had every table cut.
   Interleaving costs each connection depth, never existence.

3. ALIAS. Spelling the connection name onto every index item cost 30-52 bytes
   each — at the 1000-item cap, a third of the whole rendered context to
   repeat a handful of strings a thousand times.

Run:
    cd backend
    BOW_DATABASE_URL=sqlite:///db/app.db \
      python -m pytest tests/unit/test_connection_roster_and_scale.py -v
"""
import re

import pytest

from app.ai.context.sections.tables_schema_section import TablesSchemaContext
from app.ai.prompt_formatters import Table as PromptTable, TableColumn
from app.schemas.data_source_schema import DataSourceSummarySchema


def _table(name, conn_name, conn_type="postgresql", conn_id=None):
    return PromptTable(
        name=name,
        columns=[TableColumn(name="a", dtype="text"),
                 TableColumn(name="b", dtype="text")],
        pks=[], fks=[],
        connection_id=conn_id or f"id-{conn_name}",
        connection_name=conn_name,
        connection_type=conn_type,
        is_active=True,
    )


def _ds(n_conns, n_tables_each):
    return TablesSchemaContext.DataSource(
        info=DataSourceSummarySchema(id="ds-1", name="Big Agent", type="postgresql"),
        tables=[
            _table(f"schema_{c:03d}.table_{t:03d}", f"warehouse_{c:03d}")
            for c in range(n_conns) for t in range(n_tables_each)
        ],
    )


def _roster_entries(xml):
    """(id, name) per <connection> element, head and tail alike, in order."""
    out = []
    for el in re.findall(r'<connection\b[^>]*/>', xml):
        cid = re.search(r'\bid="([^"]*)"', el)
        name = re.search(r'\bname="([^"]*)"', el)
        out.append((cid.group(1) if cid else None, name.group(1) if name else None))
    return out


def test_alias_is_cheaper_than_the_name_it_replaces():
    ds = _ds(100, 100)
    index = ds._render_names_index(1000)
    alias_bytes = sum(len(m) for m in re.findall(r'\sc="[^"]*"', index))
    # What spelling the name out on every item would have cost.
    name_bytes = sum(
        len(' connection="%s"' % t.connection_name) for t in ds.tables[:1000]
    )
    # Measured 6,920B vs 27,000B here — a 74% cut, and this is the WORST case:
    # these fixture names are 13 characters. A real name like "Production
    # Snowflake EU-West Analytics" widens the gap, because the alias stays
    # 1-3 digits however long the name is.
    assert alias_bytes < name_bytes * 0.35, (
        f"alias {alias_bytes}B vs names {name_bytes}B — saving is only "
        f"{100 * (1 - alias_bytes / name_bytes):.0f}%"
    )
    # And the saving must grow, not shrink, with realistic names.
    long_names = sum(
        len(' connection="Production Snowflake EU-West Analytics"')
        for _ in ds.tables[:1000]
    )
    assert alias_bytes < long_names * 0.15


@pytest.mark.parametrize("n_conns", [3, 100, 260])
def test_every_roster_entry_carries_its_uuid(n_conns):
    """describe_tables takes connection_ids, not names or c= aliases. A roster
    entry without an id names a connection the agent can see but cannot scope a
    discovery call to — so the tail past the cap needs the id most of all."""
    ds = _ds(n_conns, 2)
    entries = _roster_entries(ds._render_connections_roster_xml())
    assert len(entries) == n_conns
    assert all(cid for cid, _ in entries), "some connections rendered without an id"
    assert entries[0] == ("id-warehouse_000", "warehouse_000")
    assert entries[-1] == (
        f"id-warehouse_{n_conns - 1:03d}", f"warehouse_{n_conns - 1:03d}"
    )
