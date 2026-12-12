#!/usr/bin/env python3
"""Seed the 10,000,000-row `shopdb` databases for the cache durability loop
(docs/feedback-loops/cache-durability.md): `shop.orders` (10M rows) and
`shop.customers` (100k) on PostgreSQL and SQL Server, generated on the server
so it takes about a minute each.

    cd backend && CACHE_SEED_PG_URL=postgresql://postgres:pw@127.0.0.1:5432/postgres \\
        CACHE_SEED_MSSQL_URL="mssql+pyodbc://sa:$MSSQL_PW@127.0.0.1:51433/master?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes" \\
        uv run python ../tools/agent/cache_durability_seed.py [--rows 10000000]

Give the URLs of the servers directly (not through the fault proxy) and of a
login that may create a database. Point them only at disposable servers: it
drops and recreates the `shop` schema of a database named `shopdb`.
Prints per engine the row count, sum(amount) and max(id) it left.
"""
import argparse
import json
import os
import sys

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

p = argparse.ArgumentParser()
p.add_argument("--rows", type=int, default=10_000_000)
p.add_argument("--customers", type=int, default=100_000)
args = p.parse_args()
ROWS, CUSTOMERS = int(args.rows), int(args.customers)

PG = [
    "DROP SCHEMA IF EXISTS shop CASCADE",
    "CREATE SCHEMA shop",
    f"""CREATE TABLE shop.customers AS
        SELECT g AS id, 'Customer ' || g AS name,
               (ARRAY['north','south','east','west','central'])[1 + g % 5] AS region,
               (ARRAY['enterprise','smb','consumer'])[1 + g % 3] AS segment
        FROM generate_series(1, {CUSTOMERS}) g""",
    "ALTER TABLE shop.customers ADD PRIMARY KEY (id)",
    f"""CREATE TABLE shop.orders AS
        SELECT g::bigint AS id,
               (1 + (g::bigint * 7919) % {CUSTOMERS})::int AS customer_id,
               (ARRAY['new','paid','shipped','returned'])[1 + g % 4] AS status,
               (ARRAY['north','south','east','west','central'])[1 + (g % 5)] AS region,
               ((g % 100000) / 100.0 + 1)::numeric(12,2) AS amount,
               TIMESTAMP '2024-01-01' + (g % 63072000) * INTERVAL '1 second' AS created_at,
               TIMESTAMP '2024-01-01' + (g * 6.3) * INTERVAL '1 second' AS updated_at
        FROM generate_series(1, {ROWS}) g""",
    "ALTER TABLE shop.orders ADD PRIMARY KEY (id)",
    "CREATE INDEX orders_updated_at ON shop.orders (updated_at)",
    "ANALYZE shop.customers",
    "ANALYZE shop.orders",
]

MSSQL = [
    "IF SCHEMA_ID('shop') IS NULL EXEC('CREATE SCHEMA shop')",
    "DROP TABLE IF EXISTS shop.orders",
    "DROP TABLE IF EXISTS shop.customers",
    f"""WITH n AS (SELECT TOP ({CUSTOMERS}) ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS g
                   FROM sys.all_objects a CROSS JOIN sys.all_objects b)
        SELECT CAST(g AS int) AS id, CONCAT('Customer ', g) AS name,
               CHOOSE(1 + g % 5, 'north','south','east','west','central') AS region,
               CHOOSE(1 + g % 3, 'enterprise','smb','consumer') AS segment
        INTO shop.customers FROM n""",
    "ALTER TABLE shop.customers ALTER COLUMN id int NOT NULL",
    "ALTER TABLE shop.customers ADD CONSTRAINT pk_customers PRIMARY KEY (id)",
    f"""WITH n AS (SELECT TOP ({ROWS}) ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS g
                   FROM sys.all_objects a CROSS JOIN sys.all_objects b CROSS JOIN sys.all_objects c)
        SELECT CAST(g AS bigint) AS id,
               CAST(1 + (g * 7919) % {CUSTOMERS} AS int) AS customer_id,
               CHOOSE(1 + g % 4, 'new','paid','shipped','returned') AS status,
               CHOOSE(1 + g % 5, 'north','south','east','west','central') AS region,
               CAST((g % 100000) / 100.0 + 1 AS numeric(12,2)) AS amount,
               DATEADD(second, CAST(g % 63072000 AS int), CAST('2024-01-01' AS datetime2(0))) AS created_at,
               DATEADD(second, CAST(g * 6.3 AS int), CAST('2024-01-01' AS datetime2(0))) AS updated_at
        INTO shop.orders FROM n""",
    "ALTER TABLE shop.orders ALTER COLUMN id bigint NOT NULL",
    "ALTER TABLE shop.orders ADD CONSTRAINT pk_orders PRIMARY KEY (id)",
    "CREATE INDEX orders_updated_at ON shop.orders (updated_at)",
]


def seed(url: str, create_db: str, statements: list) -> dict:
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(create_db))
    admin.dispose()
    engine = create_engine(make_url(url).set(database="shopdb"), isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for statement in statements:
            conn.execute(text(statement))
        n, total, top = conn.execute(text("SELECT COUNT(*), SUM(amount), MAX(id) FROM shop.orders")).one()
    engine.dispose()
    return {"rows": int(n), "sum_amount": float(total), "max_id": int(top)}


out = {}
if os.environ.get("CACHE_SEED_PG_URL"):
    url = os.environ["CACHE_SEED_PG_URL"]
    probe = create_engine(url, isolation_level="AUTOCOMMIT")
    with probe.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = 'shopdb'")).scalar()
    probe.dispose()
    out["postgres"] = seed(url, "SELECT 1" if exists else "CREATE DATABASE shopdb", PG)
if os.environ.get("CACHE_SEED_MSSQL_URL"):
    out["mssql"] = seed(
        os.environ["CACHE_SEED_MSSQL_URL"],
        "IF DB_ID('shopdb') IS NULL CREATE DATABASE shopdb; ALTER DATABASE shopdb SET RECOVERY SIMPLE", MSSQL)
if not out:
    sys.exit("Set CACHE_SEED_PG_URL and/or CACHE_SEED_MSSQL_URL.")
print(json.dumps(out, indent=2))
