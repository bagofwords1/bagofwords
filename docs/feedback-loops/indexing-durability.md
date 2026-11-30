# Feedback Loop — "if indexing fails it starts from scratch, and we don't have stop"

Schema indexing (the org-shared catalog run and each user's own catalog sync)
lost all of its work whenever it was interrupted — a failure, an idle/stage
timeout, a worker restart or OOM, or a stop — and the next run re-read the
whole source. Stop existed in the API but not in the UI, and it did not
reliably stop anything. This loop reproduces both, fixes them, and verifies
the fix against a 100,000-table SQLite file, a live Power BI test tenant
(service principal + `demo1` / `demo2` delegated), and the UI via Playwright.

## Root cause (validated)

**Nothing durable until the end.** `ConnectionService.refresh_schema`
(`backend/app/services/connection_service.py`, the single `db.commit()` after
agent sync) is the only write; discovery lives in memory in one worker. Any
exception, cancel or worker death rolls everything back. Reuse
(`prior_tables` / `prior_catalog`) only reads the *last successful* catalog.

**Stop did not stop.**
1. *Cross-worker:* `request_cancel` set an in-process `threading.Event`
   (`_cancel_events`). Production runs several uvicorn workers per pod; a stop
   served by another worker only flipped the row. The heartbeat noticed the row
   was no longer running and simply *returned* — the crawl ran to the end and
   published. (Repro: crawl kept going, 265/300 items after the stop.)
2. *Publish after stop:* the last cancel check ran after `refresh_schema` had
   already committed the catalog.
3. *Forced reindex* relabelled the old row `cancelled` without signalling it:
   two crawls ran, the slower one published last.
4. *Per-user runs* could not be stopped (`/indexing/cancel` never took a
   `user_id`), and the UI never rendered the Stop button (`allowCancel` was
   never set; nothing called the endpoint).
5. *SQLite wrapped the stop:* `SqliteClient.connect()` turned
   `IndexingCancelled` into `RuntimeError`, so a stopped SQLite crawl ended as a
   discovery failure; the failure handler then overwrote `cancelled` with
   `failed`.
6. *The scheduled sweep undid stops:* a never-synced connection is always "due",
   so `sweep_due_reindexes` restarted it ~1s after the user's stop (seen live).

**100k-table SQLite specifics.** After the table loop, FK reflection went
through SQLAlchemy's SQLite dialect, which re-scans `sqlite_master` once per
table — quadratic, not stoppable, no progress (the backend sat in
`_get_table_sql` for many minutes). The connection test also ran the full crawl
inside the HTTP request (no `count_tables()`).

## Loop A — deterministic (no external services)

```bash
cd backend
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"
uv run pytest tests/e2e/test_connection_indexing_durability.py -m e2e --db=sqlite
uv run pytest tests/unit/test_connection_indexing_units.py tests/unit/test_powerbi_indexing_units.py \
              tests/unit/test_sqlite_foreign_keys.py
```

Before the fix (observed):

```
test_stop_recorded_by_another_worker...      AssertionError: [{'items': 265, 'outcome': 'running'}]
test_forced_reindex_stops_the_run_it_replaces AssertionError: [{'items': 264, ...}, {'items': 261, ...}]
test_user_can_stop_their_own_catalog_sync...  assert 404 == 200   (no per-user stop route)
test_interrupted_org_run_continues...[stopped]   assert 0 >= (35 - 1)   (units_reused absent)
test_interrupted_org_run_continues...[timed_out] assert 0 >= (35 - 1)
test_stopped_run_is_not_restarted_by_the_scheduled_reindex  a new run id after the sweep
```

After: `51 passed` (durability e2e, indexing e2e, liveness, units, Power BI
units, SQLite FKs, FK reflection). The crawl is slowed or made to hang at the
driver boundary (`SqliteClient.get_tables`); the Power BI client test uses the
existing fake tenant.

## Loop B — live (real credentials, env only)

Secrets live in an untracked env file, never in the repo:
`PBI_TENANT_ID PBI_CLIENT_ID PBI_CLIENT_SECRET DEMO1_EMAIL DEMO1_PASSWORD
DEMO2_EMAIL DEMO2_PASSWORD`.

**Power BI client resume, three identities** —
`cd backend && uv run python ../tools/agent/live_powerbi_resume.py`:

```
service principal: full=74 tables; stopped with 2 model(s) staged; resume reused 2, re-introspected staged=0, introspected 11 remaining; catalog identical=True
demo1:             full=35 tables; stopped with 2 model(s) staged; resume reused 2, re-introspected staged=0, introspected 11 remaining; catalog identical=True
demo2:             full=95 tables; stopped with 2 model(s) staged; resume reused 2, re-introspected staged=0, introspected 7 remaining; catalog identical=True
```

**Per-user Power BI through the product** (`user_required`, OAuth mode; demo
users' delegated tokens stored via the ROPC pattern of
`tools/agent/e2e_obo_signin_ropc.py`, since the hosted Microsoft login page does
not render in the sandbox's headless Chromium), each user logged in as
themselves over the API:

| step | demo1 | demo2 |
|---|---|---|
| own sync (`my-schema/refresh?background=true`) | completed, 35 model tables | completed, 102 model tables |
| `POST my-schema/indexing/cancel` mid-crawl | `cancelled` | `cancelled`, `units_saved: 12` |
| next own sync | — | completed, `units_reused: 12`, `attempt: 2` |
| admin `POST indexing/cancel?user_id=<demo1>` | `cancelled` (demo1 sees "Cancelled by user") | — |
| demo2 tries the same on demo1's run | — | `403` |

**100,000-table SQLite** (`backend/db/big100k.db`, 4 columns per table):

| scenario | result |
|---|---|
| create connection | 18.7 s (was: request never returned; FK reflection quadratic) |
| org run, stopped via API at 73k | 0 tables published; next run (sweep) `Continuing … 73,600 item(s)` |
| org run killed by a worker restart mid-save | reaped `failed` after the stale window; next reindex `units_reused: 100000`, completed in 50 s |
| own (per-user) sync stopped at 56k | `units_saved: 56600`; next sync `units_reused: 56600`, 111 s (full: 185 s) |
| UI: Connect → Stop at ≥25% → Refresh shared schema | "26,800 item(s) already read are kept"; then "Discovered 100000 tables · 26,800 reused from the previous attempt" |

UI loop: `node tools/agent/e2e_indexing_stop_resume.js backend/db/big100k.db`
(signs in as `BOW_EMAIL`/`BOW_PASSWORD`). Evidence:
`media/pr/indexing-durability/` (`ui-1…ui-5*.png`, `flow-stop.gif`,
`flow-resume.gif`).

## The fix

**Durable progress — staging, not versioning.** New table
`connection_indexing_units` (`backend/app/models/connection_indexing.py`,
migration `idxunits01`): one row per finished unit of a run (`unit_key`,
`payload`, `indexing_id`, `connection_id`, `user_id`). The live catalog is not
versioned — agent selections and per-user overlays reference catalog rows by id
and catalog rows hold user-edited settings — so the existing publish stays the
only writer, still one commit.

- `backend/app/services/indexing_units.py`: `IndexingUnitSink` (worker thread →
  loop bridge, 200-unit batches in their own short transactions, like
  `FileIndexSink`), `crawl_fingerprint` (type, config, auth policy, stored
  credentials hash, scope), `find_resumable`, `adopt_units`, `purge_stale_units`.
- `ConnectionIndexingService.start()` continues the scope's most recent run
  when it ended `failed`/`cancelled` within `BOW_INDEXING_RESUME_TTL_S`
  (default 24 h) with the same fingerprint, by moving its units to the new run
  (`resumed_from_id`, `attempt`). Otherwise the scope's leftover units are
  dropped. A forced reindex (`?force=true`) never resumes.
- The runner hands the sink to `refresh_schema` / `refresh_user_connection_catalog`
  → `aget_schemas(unit_sink=…)` (forwarded only to clients that accept it).
  On completion the run's units are deleted and stats carry `units_reused`,
  `resumed_from`, `attempt`; an interrupted run records `units_saved` (the
  stale-run reaper too, with "Reindex to continue from the N item(s)…").
- Clients: **SQLite** — unit per table, FKs now read per table with
  `pragma_foreign_key_list` (same edges as before on chinook: 11/11; composite
  and implicit-PK cases covered), `count_tables()` for the connection test.
  **Power BI** — unit per semantic model (the rate-limited introspection),
  staged as soon as it is read; staged models without relationships still get
  the DAX relationships pass.
- Scopes never mix: units belong to one run; a user's run only continues that
  user's run.

**Stop.**
- `_heartbeat` now polls the row every `BOW_INDEXING_CANCEL_POLL_S` (1 s) and
  signals the in-process run when the row is no longer pending/running
  (heartbeat writes still every 30 s, counted in ticks).
- `before_publish` hook re-reads the row right before the catalog/overlay
  commit and abandons the publish if the run was stopped.
- Forced reindex goes through `request_cancel`.
- `POST /connections/{id}/indexing/cancel?user_id=` (managers) and
  `POST /connections/{id}/my-schema/indexing/cancel` (own run, any reader).
- A stop of the org run holds the scheduled sweep off until the next scheduled
  time (`next_retry_at`).
- `SqliteClient.connect()` re-raises `IndexingCancelled`; a stop that surfaces
  as a client error finalizes `cancelled`, and `_finalize_cancelled` no longer
  overwrites a reaped `failed`.
- UI: Stop wired in Add connection, Manage connection (org or "my account"),
  connection detail (own sync) and agent connections; the progress component
  shows "N item(s) already read are kept…" after a stop/failure and
  "N reused from the previous attempt" on completion (keys in all 10 locales).

## What this proves / regression notes

- Stop works from any worker, before publish, for org and per-user runs, from
  the UI and the API, and sticks against the scheduler.
- Interrupted work (stop, failure, idle timeout, worker death) is kept and the
  next run continues from it — validated at 100k tables and on the live tenant
  for three identities — and is never reused across users/scopes, after the
  connection changed, after a newer completed run, or past the resume window.
- Pre-existing, not changed here (seen while testing): on a `user_required`
  **SQLite** connection a *member*'s own sync fails with "User credentials
  required" (the admin's works); at 100k tables the per-user sync spends ~35 s
  before the table loop and ~100 s saving overlays; the org publish of 100k
  rows is one commit that a stop cannot interrupt mid-write (the stop lands
  before it, via `before_publish`, or the publish completes).
- `tests/e2e/test_connection_oauth_flow.py::TestUserOverlaySync` needs
  `libodbc.so.2` (`apt-get install unixodbc`); it fails identically without
  this change when the library is missing, and passes with it.

## Round 2 — review findings, and Postgres / SQL Server / Oracle

A code review of the PR found ten issues; all were checked against the code
and fixed (one — duplicate alembic heads — was already fixed by re-chaining
`idxunits01` after `main`'s newer revisions).

| # | Finding | Fix | Regression test |
|---|---|---|---|
| 1 | A resumed SQLite run could publish an empty catalog: `model_dump(exclude_none=True)` dropped a required `None` (`references_column.dtype` of an FK to a missing table), the staged unit failed to validate, `get_tables` returned `[]` | Full `model_dump(mode="json")`; a unit that fails to validate is a cache miss (`unit_sink.invalidate`) and the table is read again | `test_sqlite_foreign_keys.py::test_a_continued_crawl_returns_the_same_catalog_even_for_untyped_columns`, `…unreadable_staged_unit…` |
| 2 | Two alembic heads | `idxunits01` revises `main`'s latest head | `test_alembic_single_head.py` |
| 3 | Every completed run left its last partial batch of units behind (`_settle_units` flushed after the publish deleted them) | Settle reads the status first; a published run discards its queue | durability e2e: `_staged_unit_count(conn) == 0` after completion (fails with 26 rows on the old code) |
| 4 | Stale data on resume (source schema changed between attempts) | Units carry a version; SQLite uses a hash of the table's DDL from `sqlite_master`, so an altered table is read again. Power BI's dataset listing has no modified marker, so its units stay bounded by the resume window | `…a_table_changed_since_it_was_staged_is_read_again` |
| 5 | A stopped run's worker still flushing after a new run took its units over wrote rows that were never adopted | The sink drops a batch once a newer run has `resumed_from_id` = its run | `test_connection_indexing_units.py::test_late_writes_from_a_run_already_continued_are_dropped` |
| 6 | The row watch opened a new DB connection every second, also while queued | One autocommit connection per watch; 2 s while running (`BOW_INDEXING_CANCEL_POLL_S`), 10 s while queued (`BOW_INDEXING_PENDING_POLL_S`) | liveness suite (cadence is counted in sleeps) |
| 7 | A failed resume lookup deleted the scope's saved units | Lookup in a savepoint; on failure nothing is dropped | `…a_failed_resume_lookup_keeps_the_saved_work` |
| 8 | Staged payloads held twice in memory | Dedup keeps keys only; an adopted payload is handed to the client once and released | — (memory) |
| 9 | A failed `count_units` aborted the reaper's transaction on Postgres | Count in a savepoint | ran on Postgres (below) |
| 10 | Duplicate table-count SQL | One `_COUNT_TABLES_SQL` for the test and `count_tables`; the `_accepts_kwarg(self.get_tables, …)` check stays (tests replace `get_tables` with signatures that predate `unit_sink`) | — |

**Found while testing on Postgres (app DB):** Stop → immediate Reindex could
miss the stopped run's last batch — the row is `cancelled` at once, the worker
saves its queue a moment later. `start()` now waits up to
`BOW_INDEXING_SETTLE_WAIT_S` (10 s) for a run that ended moments ago to record
`units_saved` before looking for one to continue; every interrupted run records
it (0 included), so nothing else waits. The durability e2e caught it on
Postgres (it passed on SQLite only by timing); it now passes 3/3 there.

### Sources: Postgres 16, SQL Server 2022, Oracle 23ai Free

Local containers / server, seeded with `t_root` plus N tables `t_00000…`
each holding an FK to `t_root`; loop: `tools/agent/e2e_indexing_db_loop.py`.

| source | tables | stop mid-crawl | published after stop | reindex | 2nd reindex |
|---|---|---|---|---|---|
| Postgres 16 | 20,001 | during `saving` → `cancelled` | 0 | completed, 9.8 s | 9.3 s |
| SQL Server 2022 | 20,001 | during `columns` → `cancelled` | 0 | completed, 9.2 s | 7.2 s |
| Oracle 23ai Free | 5,001 | during `relationship_schemas` → `cancelled` | 0 | completed, 3.7 s | 2.2 s |

**SQL Server bug found and fixed.** SQLAlchemy's MSSQL dialect has no batched
FK reflection; `get_multi_foreign_keys` fell back to one round trip per table.
On 20,000 tables discovery ran for more than ten minutes with no progress
reported, so a Stop had to wait it out (and a dev-server reload hung on it).
`MSSQLClient._attach_foreign_keys` now reads `sys.foreign_key_columns` in one
query (`fk_reflection.attach_foreign_key_rows`, iterated through
`discovery_items` so a stop lands there), falling back to reflection if that
query fails: **20,001 tables / 20,000 edges in 2.9 s**. Edges are identical to
SQLAlchemy's reflection on a database with composite and cross-schema FKs.

**Resume on these three.** Their clients read a schema's catalog in one bulk
query plus one FK query, so a crawl has no finished-unit boundaries to resume
from; they don't stage units, an interrupted run reads again (seconds at 20k
tables). Stop, publish-guard, sweep hold-off and the per-user stop work the
same as for every source.

**App database on Postgres:** `--db=external` against a throwaway Postgres
16: indexing e2e (durability, indexing, user scope) and the dashboard corpus
tests that failed in CI — 65 passed after the settle fix.

**Two existing tests made robust (CI on the previous head):**
- `tests/e2e/sandbox/test_schema_agentsbx01.py` compared the schema at
  `agentsbx01`'s parent with the schema at *head*, so any later revision that
  adds a column (here `idxunits01`) failed it. It now applies `agentsbx01` alone
  on the same base and compares those two shapes.
- `tests/e2e/test_connection_query_limits.py` edited a connection while its
  first index was still running; the index's publish writes the connection
  (`last_synced_at`), and an edit racing that write is refused with 409 by the
  connection's optimistic-concurrency guard. The fixture now lets the first
  index settle (failed 5/5 → passes 3/3 runs).
