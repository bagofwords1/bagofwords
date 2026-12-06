"""Large SQL Server catalog: <schemas> x <tables> tables x <cols> columns, with MS_Description comments.

Env: SA (sa password). Usage: python 2026-12-06-large-schema-indexing-failure.make_mssql_schema.py <host> <db> <schemas> <tables> <cols>
"""
import os, sys, time
import pyodbc

host, db, n_s, n_t, n_c = sys.argv[1], sys.argv[2], *map(int, sys.argv[3:6])
cs = f"DRIVER={{ODBC Driver 18 for SQL Server}};SERVER={host},1433;UID=sa;PWD={os.environ['SA']};TrustServerCertificate=yes"
c = pyodbc.connect(cs, autocommit=True)
c.execute(f"IF DB_ID('{db}') IS NULL CREATE DATABASE [{db}]")
c.execute(f"ALTER DATABASE [{db}] SET RECOVERY SIMPLE")
c.close()
c = pyodbc.connect(cs + f";DATABASE={db}", autocommit=True)
cols = ", ".join(["id bigint NOT NULL PRIMARY KEY"] +
                 [f"col_{i:03d} {'nvarchar(200)' if i % 3 else 'decimal(18,2)'}" for i in range(1, n_c)])
t0 = time.time()
for s in range(n_s):
    sch = f"sch_{s:04d}"
    c.execute(f"IF SCHEMA_ID('{sch}') IS NULL EXEC('CREATE SCHEMA {sch}')")
    c.execute(f"""
    SET NOCOUNT ON;
    DECLARE @t int = 0, @n sysname, @sql nvarchar(max);
    WHILE @t < {n_t}
    BEGIN
      SET @n = 'tbl_' + RIGHT('0000' + CAST(@t AS varchar(4)), 4);
      IF OBJECT_ID('{sch}.' + @n) IS NULL
      BEGIN
        SET @sql = N'CREATE TABLE {sch}.' + @n + N' ({cols})';
        EXEC (@sql);
        EXEC sp_addextendedproperty 'MS_Description', 'business table', 'SCHEMA', '{sch}', 'TABLE', @n;
        EXEC sp_addextendedproperty 'MS_Description', 'first business column', 'SCHEMA', '{sch}', 'TABLE', @n, 'COLUMN', 'col_001';
      END
      SET @t += 1;
    END""")
    if s % 10 == 0:
        print(f"schema {s+1}/{n_s} {time.time()-t0:.0f}s", flush=True)
print("tables:", c.execute("SELECT count(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA LIKE 'sch[_]%'").fetchone()[0],
      f"elapsed {time.time()-t0:.0f}s", flush=True)
