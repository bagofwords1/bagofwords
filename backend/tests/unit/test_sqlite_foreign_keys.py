"""SQLite foreign keys are read with each table, as the schema states them."""
import sqlite3

from app.data_sources.clients.sqlite_client import SqliteClient


def _edges(tables):
    return {
        (t.name, fk.column.name, fk.references_name, fk.references_column.name)
        for t in tables for fk in (t.fks or [])
    }


def test_foreign_keys_cover_single_composite_and_implicit_primary_key_references(tmp_path):
    path = tmp_path / "fk.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE customer (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE region (country TEXT, code TEXT, PRIMARY KEY (country, code));
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            customer_id INTEGER REFERENCES customer(id),
            buyer INTEGER REFERENCES customer,
            country TEXT, code TEXT,
            FOREIGN KEY (country, code) REFERENCES region (country, code)
        );
    """)
    conn.close()

    tables = SqliteClient(database=str(path)).get_tables()

    assert _edges(tables) == {
        ("orders", "customer_id", "customer", "id"),
        ("orders", "buyer", "customer", "id"),  # no column named: the target's PK
        ("orders", "country", "region", "country"),
        ("orders", "code", "region", "code"),
    }
    orders = next(t for t in tables if t.name == "orders")
    assert {fk.column.name: fk.column.dtype for fk in orders.fks}["customer_id"] == "INTEGER"


class _Sink:
    """The `unit_sink` contract, in memory: {key: (version, payload)}."""

    def __init__(self, units=None):
        self.units = dict(units or {})
        self.reused = 0

    def staged(self, key, version=None):
        entry = self.units.get(key)
        if entry is None or (version is not None and entry[0] != version):
            return None
        self.reused += 1
        return entry[1]

    def put(self, key, payload, version=None):
        self.units[key] = (version, payload)

    def invalidate(self, key):
        self.units.pop(key, None)


def _catalog(tables):
    return {t.name: (tuple((c.name, c.dtype) for c in t.columns), _edges([t])) for t in tables}


def test_a_continued_crawl_returns_the_same_catalog_even_for_untyped_columns(tmp_path):
    """A column with no type and an FK to a table that doesn't exist both stage
    None values; the continued crawl must rebuild them, not drop the catalog."""
    path = tmp_path / "s.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE a (id INTEGER PRIMARY KEY, anything);
        CREATE TABLE b (id INTEGER PRIMARY KEY, ghost_id INTEGER REFERENCES missing(id));
    """)
    conn.close()
    client = SqliteClient(database=str(path))
    full = client.get_tables()

    sink = _Sink()
    client.get_tables(unit_sink=sink)
    resumed_sink = _Sink(sink.units)
    resumed = client.get_tables(unit_sink=resumed_sink)

    assert resumed_sink.reused == 2
    assert _catalog(resumed) == _catalog(full)


def test_a_table_changed_since_it_was_staged_is_read_again(tmp_path):
    path = tmp_path / "s.db"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE a (id INTEGER); CREATE TABLE b (id INTEGER);")
    conn.close()
    client = SqliteClient(database=str(path))
    sink = _Sink()
    client.get_tables(unit_sink=sink)

    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE b ADD COLUMN added TEXT")
    conn.commit()
    conn.close()

    resumed_sink = _Sink(sink.units)
    resumed = {t.name: [c.name for c in t.columns] for t in client.get_tables(unit_sink=resumed_sink)}
    assert resumed == {"a": ["id"], "b": ["id", "added"]}
    assert resumed_sink.reused == 1  # only the unchanged table


def test_an_unreadable_staged_unit_is_read_again_not_a_failed_crawl(tmp_path):
    path = tmp_path / "s.db"
    conn = sqlite3.connect(path)
    conn.executescript("CREATE TABLE a (id INTEGER);")
    conn.close()
    client = SqliteClient(database=str(path))
    sink = _Sink()
    client.get_tables(unit_sink=sink)
    version = sink.units["table:a"][0]
    broken = _Sink({"table:a": (version, {"name": "a"})})  # columns missing

    tables = client.get_tables(unit_sink=broken)
    assert [t.name for t in tables] == ["a"]
    assert [c.name for c in tables[0].columns] == ["id"]
