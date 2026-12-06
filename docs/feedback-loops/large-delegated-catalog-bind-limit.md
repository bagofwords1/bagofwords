# Feedback Loop — schema context on a delegated catalog past the bind limit

A user on an agent with **Require user authentication** (`user_required`)
whose own catalog holds more tables than one SQL statement can bind lost the
agent's schema. `SchemaContextBuilder` sent every visible overlay table id in
one `IN (...)`; asyncpg caps a statement at **32767** parameters, so the build
raised before the query was sent. Production logs showed statements with
more than 40,000 arguments.

What the user saw was quiet. `ContextHub` catches a failed builder and goes on
**without the schema section**, so the planner got no tables, and `create_data`
(which runs the same builder to resolve tables) then failed with *"Table
resolution failed due to an internal error"*. With a real model the agent
answers as if the agent had no tables.

## Root cause (all in `backend/app/ai/context/builders/schema_context_builder.py`)

| Statement | Binds before | Notes |
|---|---|---|
| overlay columns `user_data_source_table_id IN (...)` | one per visible table | the logged failure |
| canonical lookup `name IN (...) OR id IN (...)` | ~2 per visible table | fails next once the first is fixed: the active-only canonical map misses almost every overlay row when few tables are activated |
| instruction reference counts `object_id IN (...)` | one per rendered table | failure swallowed by `except: pass`, counts silently dropped |
| wide-table column refs + `ColumnUsageService.load_stats` | 1 to 2 per matched wide table | reachable from filtered builds (name patterns) |

## Fix

- Every catalog-sized `IN` goes through `app.core.sql_chunk.chunked` (500;
  250 UNION branches in `load_stats`, two binds each).
- The canonical lookup now reads only `(id, name, is_active)` (`_CanonicalRef`),
  applies the activation gate, then loads whole rows (JSON, keys, connection)
  only for the tables that render. Ids are read first, so the id link wins
  the name buckets deterministically. Names are read only for overlay rows
  whose link did not resolve. The visibility rules are unchanged: same
  connection scope, same fallback by name for unlinked legacy rows, and a
  missing canonical row still means "not activated".
- Overlay columns are read **after** the gate, only for surviving tables,
  still filtered on `is_accessible IS true`.
- Overlay tables are selected as `(id, table_name, data_source_table_id)`
  rows instead of ORM entities (only fields the build reads).

## Loop A — unit (SQLite and PostgreSQL)

`backend/tests/unit/test_schema_context_large_catalog.py`, catalog of 33,000
(past SQLite's 32766 and PostgreSQL's 32767):

- activated tables spread across the catalog render, and nothing else;
- `active_only=False` renders all 33k with no revoked column;
- unlinked legacy rows resolve by name (active and inactive);
- instruction reference counts survive (fails alone when only that chunking
  is reverted);
- `load_stats` over 33k ids, with and without `per_table_limit`.

```bash
cd backend
BOW_DATABASE_URL=sqlite:///db/unit.db TESTING=true uv run pytest tests/unit/test_schema_context_large_catalog.py -q
# 6 passed. Without the fix: 6 failed, "too many SQL variables".
```

Run once against PostgreSQL 16 too (engine URL pointed at a throwaway
database): **6 passed with the fix; 6 failed without**, every failure being
`asyncpg ... InterfaceError: the number of query arguments cannot exceed 32767`.

## Loop B — live stack on PostgreSQL, 45,001-table warehouse

```bash
# PostgreSQL 16: app DB + warehouse
psql -v ON_ERROR_STOP=1 -v tables=45000 -f tools/agent/fixtures/large_catalog_warehouse.sql   # ~1 min
cd backend
export BOW_DATABASE_URL=postgresql://bow:bow@localhost:5432/bow_app BOW_ENCRYPTION_KEY=<fernet>
uv run alembic upgrade head && uv run python main.py &
uv run python ../tools/agent/seed_org.py
uv run python ../tools/agent/large_delegated_catalog.py setup      # agent, both catalogs, 4 active tables
uv run python ../tools/agent/large_delegated_catalog.py profile --all
```

`setup` uses the real API end to end. It creates a `user_required` PostgreSQL
agent, indexes the shared catalog with the service login (45,001 tables), saves
the admin's own `wh_analyst` login, builds that user's catalog (45,001 tables,
135k columns), and activates `sales_orders` plus `ledger_00007/32766/44999`.
To get a stored `is_accessible=false` column (a column the user lost), `GRANT
SELECT (margin)` to `wh_analyst`, refresh `my-schema`, `REVOKE` it, and refresh
again.

Chat through the UI (Playwright: sign in, open a report on the agent, ask
*"What is total revenue by region?"*). The model was a stub OpenAI-compatible
LLM because the sandbox's Anthropic key had no credit. The schema is built
before any model call, and the stub records the planner prompt it receives.

| | Original code | Fixed code |
|---|---|---|
| backend log | `schemas builder failed ... cannot exceed 32767` (and again in `create_data._resolve_active_tables`) | no errors |
| planner prompt | no schema (sales_orders absent) | exactly the 4 activated tables |
| `margin` (revoked) in planner and codegen prompts | n/a | absent |
| `create_data` | `error`, "Table resolution failed due to an internal error" | `success`, 4 rows (one per region), run under the user's own login |
| schema build (`profile`, active tables) | exception | **1.15 s**, 126 statements, widest 501 binds, 0.34 s SQL |

Intermediate result: chunking alone gave a correct build of 9.0 s, mostly
building ORM objects for 45k canonical rows (with their connection graph)
just to read `is_active`, plus 45k overlay entities (1.9 s alone). The
`(id, name, is_active)` lookup and the column-only overlay read bring it to
1.15 s. `active_only=False`, which renders all 45k tables and which no app
call site uses, takes ~15 s, mostly building the rendered tables.

## Not covered

- A real LLM (no credit in the sandbox). The schema text the planner receives
  was verified directly instead.
- The weekly freeze in the customer report. This error fails fast on our side
  and holds no locks, so it does not explain a freeze by itself. The build
  cost per uncached prompt on such a catalog (9 s of mostly CPU before this
  change, on the event loop) is a plausible contributor, not a proven one.
