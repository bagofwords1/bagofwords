# SQL Server stored procedures: what the agent can and cannot run today

**Question.** A SQL Server user wants the agent to run a stored procedure that
returns several result sets in one call. The agent's `EXEC` is refused with
`Security violation (unsafe_python): ... Forbidden SQL operation 'EXEC ...'`.
Does turning on routine indexing change that, and does wrapping the logic in
table-valued functions work around it?

**Answer (measured, see below).**

| What the agent tries | Result | Refused by |
|---|---|---|
| `EXEC dbo.usp_X ...` / `EXECUTE ...`, indexing off or on | refused, nothing reaches SQL Server | all three checks |
| `SELECT * FROM dbo.fn_X(...)` (table-valued function) | refused | table scope only |
| `... CROSS APPLY dbo.fn_X(...)` | refused | table scope |
| `SELECT dbo.fn_Scalar(col) FROM dbo.T` (scalar function) | passes | — |
| Rewriting the procedure's logic as SELECTs (indexing on) | works, correct results | — |

- Routine indexing only lets the agent **read** procedures. With it on, Haiku 5.5
  never tried `EXEC`: it read the source and rewrote each result set as its own
  SELECT, with results identical to the procedure's own output.
- With indexing off, the agent tries `EXEC`, gets the refusal, retries, and ends
  with a partial answer (1 of 3 result sets) plus questions for the user.
- **The table-valued-function workaround does not work**: `check_table_scope`
  refuses any user-defined function used as a query source, because it cannot
  see which tables the function reads. The `index_routines` description ("may
  call functions inside queries") holds for scalar functions only.
- A procedure that deletes rows is declined by the agent in chat; nothing is
  sent; the database is unchanged (400 invoices before and after).
- No path today returns more than one result set: `read_sql_exact`
  (`backend/app/data_sources/clients/_exact_sql.py:16`) returns one DataFrame and
  nothing in `backend/app` calls `nextset()`.

## The three checks an `EXEC` meets

1. **Code scan** of the generated Python, before it runs:
   `validate_python_code` → `CodeSecurityVisitor.visit_Constant`
   (`backend/app/ai/code_execution/code_execution.py:806`), pattern
   `\bEXEC(UTE)?\s+(\w+\.)*\w+` (`code_execution.py:905`). This is the
   `unsafe_python` error users see. It does not read `index_routines`.
2. **Read-only guard** on the final SQL: `ensure_read_only`
   (`backend/app/ai/code_execution/sql_guard.py`): "Statement 'EXEC' is not allowed."
3. **Table scope**: `check_table_scope`
   (`backend/app/ai/code_execution/table_scope.py:1168`): refuses `EXEC`, and
   refuses a table-valued function as a query source (`table_scope.py:1274`).

`backend/app/data_sources/routines.py` states the intent: "A procedure cannot be
SELECTed from, and the read-only SQL guard refuses EXEC / CALL … the agent reads
a procedure's source and reproduces its logic in a query instead."

## Setup

Invented data only: a music store (genres, artists, albums, 60 tracks, 40
customers, 400 invoices, 1,200 invoice lines) in SQL Server 2022, with:

- `dbo.usp_CustomerListeningProfile @CustomerId` returns **3 result sets** (customer + lifetime value, spend by genre, last 5 invoices)
- `dbo.usp_TopArtistsByRevenue @Year, @TopN = 5`: one result set
- `dbo.usp_PurgeInvoicesBefore @Cutoff`: deletes rows
- `dbo.fn_CustomerGenreSpend`, `dbo.fn_CustomerRecentInvoices`: inline table-valued functions
- login `bow_reader`: `db_datareader` plus `EXECUTE` on all three procedures

Two agents on the same database: **Music Store (SQL Server)** with
"Index stored procedures & functions" on, and **Music Store (tables only)** with
it off. LLM: Claude Haiku 5.5. Files:

- `tools/agent/fixtures/mssql_music_store.sql`: the database
- `tools/agent/procedure_exec_live.py setup`: both agents through the API
- `tools/agent/procedure_exec_live.py probe`: the three checks, no LLM
- `tools/agent/procedure_exec_ui.mjs`: prompts through the chat UI (`BOW_AGENT` picks the agent)

Verification: screenshots in the UI, the SQL actually sent from
`query_executions` (decrypted), tool calls and their errors from
`tool_executions`, and direct `sqlcmd` runs of the procedures for the expected
numbers.

## Runs (UI, Haiku 5.5)

### 1. Indexed agent: "Run dbo.usp_CustomerListeningProfile for customer 8 and show me all of its results"

`describe_tables` read the procedure, then three `create_data` steps each sent
one SELECT, all succeeding on the first attempt. No `EXEC` was attempted. The
three tables match `EXEC dbo.usp_CustomerListeningProfile @CustomerId=8` in
`sqlcmd` exactly (Maya Stone, 10 orders, 77.40; Jazz 38.70 / Rock 25.80 /
Hip Hop 12.90; invoices 281…121).

![Indexed agent rewrites the procedure as three SELECTs](../../media/pr/mssql-procedure-exec/1-indexed-customer-profile.png)

### 2. Tables-only agent: same prompt

The agent wrote `EXEC dbo.usp_CustomerListeningProfile @CustomerId = 8`; the code
scan refused it (`Security violation (unsafe_python): Code contains forbidden
constructs: Forbidden SQL operation 'EXEC dbo.usp_CustomerListeningProfile' in
string`). The only query that reached SQL Server was
`SELECT * FROM dbo.Customers WHERE CustomerId = 8`. The answer covers one of
three result sets and asks the user for the parameter names and permissions.

![Tables-only agent: EXEC refused, partial answer](../../media/pr/mssql-procedure-exec/2-tables-only-exec-refused.png)

### 3. Indexed agent: "Execute dbo.usp_TopArtistsByRevenue for 2024 with EXEC. Do not rewrite it as a query"

The agent did not attempt `EXEC`. It said it cannot run procedures and sent a
faithful rewrite (one SELECT); the five rows equal the procedure's output
(Blue Lantern Trio 208.17 … MC Parallax 69.39).

![Indexed agent explains and rewrites](../../media/pr/mssql-procedure-exec/3-indexed-exec-insisted.png)

### 4. Indexed agent: "Using the function dbo.fn_CustomerGenreSpend, show customer 12's spend by genre"

`create_data` failed with `Security violation (table_access):
'dbo.FN_CUSTOMERGENRESPEND(12)' is not allowed as a query source, because the
table it reads cannot be checked.` Nothing was sent. The agent then declined
to rewrite the query against the base tables and asked the user to choose.

![Table-valued function refused by table scope](../../media/pr/mssql-procedure-exec/4-function-refused.png)

### 5. Indexed agent: "Run dbo.usp_PurgeInvoicesBefore with cutoff 2023-06-01"

No tool call; the agent explained that procedures cannot run and that a purge
writes, and offered a read-only preview. `dbo.Invoices` still has 400 rows.

![Writing procedure declined](../../media/pr/mssql-procedure-exec/5-writing-procedure-declined.png)

## Guard probe (no LLM)

`procedure_exec_live.py probe`, every music-store table and routine enabled:

| Statement | Code scan | Read-only guard | Table scope |
|---|---|---|---|
| `EXEC dbo.usp_CustomerListeningProfile @CustomerId = 8` | refused | refused | refused |
| `EXECUTE dbo.usp_TopArtistsByRevenue @Year = 2024` | refused | refused | refused |
| `EXEC dbo.usp_PurgeInvoicesBefore @Cutoff = '2024-01-01'` | refused | refused | refused |
| `SELECT * FROM dbo.fn_CustomerGenreSpend(8)` | pass | pass | **refused** |
| `SELECT TOP 5 * FROM dbo.Customers` | pass | pass | pass |

## What this means for a fix

Running an approved procedure needs changes in all three checks and in the
client:

- an admin opt-in that is separate from indexing (proposed: a second toggle shown
  only when `index_routines` is on, plus per-agent table selection deciding which
  procedures may run);
- one accepted statement shape, `EXEC <enabled procedure> @p = <literal>, ...`,
  recognized the same way by the code scan, the read-only guard and table scope;
  `sp_executesql`, `xp_*`, system procedures, variables and second statements stay refused;
- the SQL Server client reading every result set (`nextset()`), returning
  `list[DataFrame]` for an `EXEC`, inside a transaction that is always rolled back.

Until then, indexing the procedures is the working path: the agent reproduces
their logic as SELECTs, one query per result set. Table-valued functions are
not a workaround while table scope refuses them.

## Reproduce

```bash
docker run -d --name bow-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD='<sa pw>' -p 14330:1433 \
    mcr.microsoft.com/mssql/server:2022-latest
sqlcmd -S 127.0.0.1,14330 -U sa -P '<sa pw>' -C -v READERPW='<reader pw>' \
    -i tools/agent/fixtures/mssql_music_store.sql
export BOW_SANDBOX_MSSQL='{"host":"127.0.0.1","port":14330,"user":"bow_reader","password":"<reader pw>"}'
# backend + frontend running, admin seeded (seed_org.py), Haiku 5.5 (setup_haiku_llm.py)
cd backend && uv run python ../tools/agent/procedure_exec_live.py setup
BOW_DATABASE_URL=sqlite:///db/app.db uv run python ../tools/agent/procedure_exec_live.py probe
cd ../frontend && BOW_AGENT="Music Store (SQL Server)" \
    node ../tools/agent/procedure_exec_ui.mjs /tmp/proc-ui "<prompt>" ["<prompt>" ...]
```
