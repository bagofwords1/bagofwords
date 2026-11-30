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
