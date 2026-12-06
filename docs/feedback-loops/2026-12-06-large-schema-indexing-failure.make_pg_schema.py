"""Create a large Postgres catalog: N_SCHEMAS x N_TABLES tables with N_COLS columns each.

Usage: python 2026-12-06-large-schema-indexing-failure.make_pg_schema.py <admin_url> <db_name> <schemas> <tables_per_schema> <cols>
Server-side DO blocks per schema, so it is fast; idempotent (IF NOT EXISTS).
"""
import sys, time
import psycopg2

admin_url, db, n_s, n_t, n_c = sys.argv[1], sys.argv[2], *map(int, sys.argv[3:6])

c = psycopg2.connect(admin_url); c.autocommit = True
cur = c.cursor()
cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (db,))
if not cur.fetchone():
    cur.execute(f'CREATE DATABASE "{db}"')
c.close()

url = admin_url.rsplit("/", 1)[0] + "/" + db
c = psycopg2.connect(url); c.autocommit = True
cur = c.cursor()
cols_sql = ", ".join(
    ["id bigint primary key"] + [f"col_{i:03d} {'text' if i % 3 else 'numeric(18,2)'}" for i in range(1, n_c)]
)
t0 = time.time()
for s in range(n_s):
    schema = f"sch_{s:04d}"
    cur.execute(f"""
    DO $$
    BEGIN
      EXECUTE 'CREATE SCHEMA IF NOT EXISTS {schema}';
      FOR t IN 0..{n_t - 1} LOOP
        EXECUTE format('CREATE TABLE IF NOT EXISTS {schema}.tbl_%s ({cols_sql})', lpad(t::text, 4, '0'));
        EXECUTE format('COMMENT ON TABLE {schema}.tbl_%s IS %L', lpad(t::text, 4, '0'), 'table ' || t || ' of {schema}');
        EXECUTE format('COMMENT ON COLUMN {schema}.tbl_%s.col_001 IS %L', lpad(t::text, 4, '0'), 'first business column');
      END LOOP;
    END $$;
    """)
    if s % 10 == 0:
        print(f"schema {s+1}/{n_s}  {time.time()-t0:.0f}s", flush=True)
cur.execute("""SELECT count(*) FROM information_schema.tables
               WHERE table_schema LIKE 'sch\\_%'""")
print("tables:", cur.fetchone()[0])
cur.execute("SELECT pg_size_pretty(pg_database_size(current_database()))")
print("db size:", cur.fetchone()[0], f"elapsed {time.time()-t0:.0f}s")
