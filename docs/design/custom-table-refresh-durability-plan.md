# Custom table (cache) refresh durability — plan

Status: **plan only, nothing implemented.** To be built with the
`sandbox-feedback-loop` skill (reproduce → fix → verify), one loop doc per
phase in `docs/feedback-loops/`.

Model to follow: the indexing work in
`docs/design/indexing-resilience-and-run-history-plan.md` and
`docs/feedback-loops/indexing-durability.md`.

## Why

Admin reports about cached ("custom", `kind='bow'`) tables:

| Report | What happens in code |
|---|---|
| A refresh cannot be stopped | No stop endpoint or button. The only abort signal is the HTTP request being cancelled (`custom_query_service.py:1559`); scheduled and resumed runs have no request at all. |
| No logs | The run log holds only decision notes (21 call sites). A one-shot load buffers them in memory and writes them at the end, so a run that dies has an empty log (`:1605`). |
| No detailed errors | Source failures are stored as bare `str(e)` (`:1908`, `:1540`): no phase, type or cause, and no secret redaction. Every failure is HTTP 400 (`:1494`). |

Root cause: **a refresh is not a job.** Manual refresh, create and edit run
the whole extraction inside the HTTP request (`routes/connection.py:2025`,
`custom_query_service.py:1232`, `:1384`); scheduled runs run inside the
APScheduler callback (`:2221`). Indexing instead writes a row first, runs it on
a background loop, and every worker coordinates through that row.

Other gaps found (all read from code, none reproduced yet):

- A worker that dies leaves the run `running`; it only *reads* as
  `interrupted` after 45 minutes (`custom_table_runs.py:153`), and nothing
  resets the table's own `last_refresh_status = "running"`.
- A refresh waiting for the volume lock has no run row (`:1757`): queued runs
  are invisible.
- Abort and the 30-minute limit are checked only between batches
  (`loader.py:171`, `:474`): a source query that never returns a first row is
  neither stoppable nor bounded. `query_cancellation` exists but is used only
  by previews (`sources.py:389`).
- No heartbeat, no cap on concurrent refreshes per worker.
- No retry after a failure other than the table's next scheduled tick; a
  one-shot load that fails at 02:00 on a daily schedule stays failed for a day.

What already works and is kept: run history table + API + Runs tab, chunked
first load that pauses and resumes from a durable part file, atomic artifact
swap, "previous data keeps serving" on any failure, the cooperative abort flag
in the loader.

## Scope

In: phases 1–6 below.

Out: merging cached-table RLS with connection access rules; several tables in
one DuckDB file (joins across cached tables of one connection already work,
verified by running two encrypted artifacts through `FastQueryClient`); joins
across connections.

## Phases

### Phase 1 — the run row is the job

Files: `models/custom_table_run.py` (+ Alembic migration),
`services/custom_table_runs.py`, `services/custom_query_service.py`,
`routes/connection.py`.

1. New columns on `custom_table_runs`: `phase`, `last_activity_at`,
   `worker_host`, `worker_pid`, `cancel_requested_at`, `cancelled_by_user_id`,
   `attempt`, `retry_of_run_id`, `next_retry_at`. New status `pending`.
2. `start()` writes a `pending` row with a first log line
   ("Queued (worker pid, memory)") and hands the run to a background runner.
   Idempotent per table: a second request returns the active run.
3. Create, edit and Refresh return at once with the run; the response carries
   the run id. Scheduled and resume ticks go through the same `start()`.
4. A shared runner (background loop, concurrency gate, heartbeat, cancel poll)
   extracted from `connection_indexing_service.py` and used by both indexing
   and custom tables. Gate: `BOW_CUSTOM_TABLE_CONCURRENCY`, default 2.
5. The existing volume and table file locks stay as they are, under the runner.

### Phase 2 — Stop

1. `POST /connections/{id}/custom-queries/{cq_id}/refresh/stop`
   (`manage_connection`, audit-logged). Marks the row cancelled and signals the
   in-process event; a run on another worker sees its row on the next poll
   (2s).
2. On stop the runner also cancels the source query through
   `query_cancellation`, so a stop lands while the source is still computing.
3. A stopped run keeps the previous artifact serving, removes its unpublished
   file, and keeps a chunked load's finished windows for the next run.
4. A stopped scheduled run does not restart until its next scheduled time.
   A stop is never retried (phase 4).

### Phase 3 — liveness

1. Heartbeat every 30s (also while queued).
2. Reaper: a non-terminal run silent for the stale window is failed with an
   honest reason — "never started (was queued)" vs "stopped reporting while
   <phase>" — and the same write resets the table's `last_refresh_status`.
3. The per-window time limit is enforced by the runner (cancel at the source),
   not only between batches.

### Phase 4 — retry, like indexing

1. Failures are classified: **retryable** (connection lost, timeout, source
   busy, worker died) vs **not retryable** (budget refused, row/size limit,
   schema or config error, permission denied, stopped by a person).
2. A retryable failure schedules the next attempt with backoff (1, 5, 15
   minutes; 3 attempts), recorded on the run (`attempt`, `next_retry_at`) and
   visible in the log and UI. After the last attempt the table waits for its
   normal schedule.
3. A chunked load resumes from its finished windows; a one-shot load restarts.
4. A reaped run (worker died) is retried once automatically.
5. The existing "full rebuild failed 3 times → carry on incrementally, retry
   tomorrow" rule is kept.

### Phase 5 — logs and errors

1. Log lines for: queued, waiting for the volume, connecting, estimate
   (rows / bytes), query sent, first rows, every window, publishing, retry
   scheduled. Events are written as they happen. Trim rule copied from
   indexing: keep the first lines and every warning/error.
2. Errors: `<what> while <phase>: <Type>: <message> (caused by …)`, redacted
   with `user_facing_error` and the connection's secrets.
3. Typed errors (`AppError` + `ErrorCode`, every locale catalog) instead of a
   blanket 400.

### Phase 6 — UI

1. New **Caching** tab in `EditConnectionModal.vue` (same gate as Indexing:
   `manage_connection`, and only when the type supports caching and the org
   setting is on). New `datasources/ConnectionCachingPanel.vue`:
   table list (status, rows, size, last refreshed, next run, agents using it),
   Refresh / Full refresh / Stop / Edit / Delete, expandable run history with
   live log and Download log, "New cached table" with an agent picker.
2. `CustomQueryModal.vue` follows the run row instead of holding a request
   open; Refresh becomes Stop while a run is active; the Runs tab shows the
   live run, attempts and next retry.
3. Locale catalogs in sync for every enabled locale; RTL checked for `he`.
   `ui-evidence` before/after screenshots are mandatory.

## Test plan

### Rig

Fresh sandbox (not a DevBox: loops kill and restart workers). Stack via
`tools/agent/boot_stack.sh` with **two uvicorn workers**, seeded with
`tools/agent/seed_org.py`.

| Piece | How |
|---|---|
| PostgreSQL, 10,000,000 rows | `postgres:16` container (fallback: the sandbox's local PostgreSQL 16). `shop.orders` built with `generate_series`: id, customer_id, status, region, amount `numeric(12,2)`, created_at, updated_at; `shop.customers` 100,000 rows. |
| SQL Server, 10,000,000 rows | `mcr.microsoft.com/mssql/server:2022-latest` container (needs Docker; no fallback). Same two tables, built with a cross-joined tally. |
| Row limit | The org default is 5,000,000 rows / 2 GB. The rig raises `custom_table_max_rows` to 20,000,000 and `custom_table_max_gb` as measured; one case keeps the default to prove the refusal is clear. |
| Fault injection | A TCP proxy in front of each database (extend `tools/agent/pg_latency_proxy.py` / `chaos_proxy.mjs`): add latency, drop every connection on a signal, stall without closing. |
| LLM | Real Claude Haiku through `tools/agent/setup_haiku_llm.py`, key from `ANTHROPIC_API_KEY` in the environment only. Never written to the repo, a doc, a log or command output. |
| Seed + driver scripts | New `tools/agent/cache_durability_seed.py` (both databases, idempotent), `cache_durability_loop.py` (API + DB + disk + log assertions), `cache_durability_ui.mjs` (Playwright), `cache_durability_chat.py` (chat). |

To confirm at the start: the Docker daemon is usable in the sandbox, and the
ODBC driver for SQL Server is installed.

Every case is checked at four layers: HTTP response, `custom_table_runs` /
`connection_tables` rows, the artifact directory, the backend log. Each case
runs on **both** engines unless marked.

### A — caching works at 10M rows

| # | Case | Pass when |
|---|---|---|
| A1 | Full one-shot cache of `orders` | Run ends `success`; cached row count = source count; `SUM(amount)` and `MAX(id)` match the source exactly; duration, peak backend memory and artifact size recorded |
| A2 | Incremental: chunked first load, then insert 50,000 rows and update 10,000 | First load completes in windows; the next refresh is `incremental`, reads only the changed rows; totals match the source |
| A3 | Default limits (5M rows) | Refused before extraction with the real numbers; no artifact written; run is `failed`, not retried |
| A4 | Two cached tables on one connection, refreshed at the same time | Both finish; the second shows `pending` + "Queued" while it waits |
| A5 | Agent queries during a refresh | Queries keep answering from the previous artifact; no error during the swap |
| A6 | Backend memory during A1 | Stays bounded (batch-sized), no growth with row count |

### B — the job model (phase 1)

| # | Case | Before | After |
|---|---|---|---|
| B1 | Refresh returns | POST blocks for the whole load | Returns a `pending` run in under 1s |
| B2 | Browser/request dropped during create | First load cancelled | Load finishes; table usable |
| B3 | Refresh pressed twice | Second request queues behind the first | Same run returned |

### C — Stop (phase 2)

| # | Case | Before | After |
|---|---|---|---|
| C1 | Stop a manual refresh mid-load | No endpoint | `cancelled` within 5s; previous artifact serves; no leftover file |
| C2 | Stop sent to worker B, run on worker A | Impossible | Stops within 5s |
| C3 | Stop while the source is still computing (slow `GROUP BY`, no rows yet) | Not interruptible | Query gone from `pg_stat_activity` / `sys.dm_exec_requests`; run `cancelled` |
| C4 | Stop a scheduled run | Impossible | Stops; not restarted on the next tick; not retried |
| C5 | Stop a chunked load, then Refresh | — | Continues from the finished windows |
| C6 | Stop without `manage_connection` | — | 403 |

### D — failure and retry (phases 3–4)

| # | Case | Before | After |
|---|---|---|---|
| D1 | Proxy drops the connection at ~40% (one-shot) | `failed`; waits for the schedule | `failed` with the real error; attempt 2 scheduled; attempt 2 succeeds; both runs in history |
| D2 | Same, chunked load | Resumes only on next tick | Retries and continues from finished windows; rows not re-read |
| D3 | Source down for all attempts | — | 3 attempts with backoff, then waits for the schedule; previous data still serves |
| D4 | `kill -9` the worker mid-load | `running` for 45 min; table stuck `running` | Reaped with "stopped reporting while loading"; table status reset; retried once and succeeds |
| D5 | `kill -9` while queued | Same | "never started"; retried |
| D6 | Proxy stalls (no bytes, connection open) | Runs past the limit | Cancelled at the limit with a clear error |
| D7 | Wrong password / table dropped / permission revoked | Bare message | Clear error with phase; **not** retried |
| D8 | Backend restarted (graceful) mid-load | Run lost | Picked up after restart |
| D9 | Row-drop guard trips (source lost >N% rows) | — | Still refuses, keeps previous data, not retried |

### E — logs and errors (phase 5)

| # | Case | Pass when |
|---|---|---|
| E1 | Log of a successful 10M run | Has queued, connecting, estimate, query sent, first rows, progress, publishing lines with timestamps |
| E2 | Log after D4 | Lines up to the kill are present, plus the reaper's line |
| E3 | Error text for D1, D6, D7 | Names the phase, exception type and cause |
| E4 | Source error that echoes the password or connection string | Masked in the run, the table's last error, the API response and the backend log |
| E5 | 5,000-line run | First lines and all warnings/errors survive the cap |

### F — UI, Playwright (phase 6)

`tools/agent/cache_durability_ui.mjs`, screenshots and video via `ui-evidence`.

| # | Flow |
|---|---|
| F1 | Open a connection → Caching tab → "New cached table" on PostgreSQL → preview → save → the row appears as queued, then loading with a progress figure, then OK |
| F2 | Same on SQL Server |
| F3 | Press Stop mid-load → row shows Cancelled; expand the run → log visible; Download log works |
| F4 | Trigger D1 → row shows Failed with the real error and "Retrying in …"; after the retry it shows OK; both attempts listed |
| F5 | Refresh from the agent's Tables page and from the custom table modal both follow the same run |
| F6 | A member without `manage_connection` does not see the tab or the Stop button |
| F7 | Hebrew: tab renders right-to-left, no clipped labels |

### G — chat, real Claude Haiku

`tools/agent/cache_durability_chat.py`, driving the real chat endpoint.

| # | Prompt / situation | Pass when |
|---|---|---|
| G1 | "Total order amount by region" with `orders` cached | Answer matches the source; **zero** queries reach the source during the turn (checked in `pg_stat_activity` / SQL Server DMVs and the backend log); the tool result shows the cached badge |
| G2 | "Top 10 customers by revenue" with `orders` and `customers` cached | One DuckDB query joins both; answer matches the source |
| G3 | Ask while a refresh is running | Answers from the previous artifact, states its `as_of` |
| G4 | Ask after a failed refresh | Still answers from the previous artifact |
| G5 | Ask while the first load has never finished | Agent says the table is not ready or uses the live table; no crash, no empty answer presented as data |
| G6 | Ask after a stop, then after the retry succeeds | Numbers move to the new data only after the successful run |
| G7 | "How fresh is this data?" | Answer quotes the table's last refresh time |

Haiku answers vary, so each chat case asserts on facts (the number, the client
used, the queries sent), not on wording, and runs three times.

### Regression tests kept in the suite

Each loop's deterministic part becomes a pytest under `backend/tests`
(per `backend/tests/AGENTS.md`), on a SQLite source with a fake slow/failing
source — no containers, no key. The existing custom-table tests assume a
synchronous refresh and need a "wait for the run to end" helper; this is the
largest test cost of phase 1. The 10M rig, Playwright and chat loops are Loop B:
run on demand, not in CI.

## Order

1 → 2 → 3 → 4 → 5 → 6. Rig and section A first, before any code change, to
record today's numbers and reproduce B–E as failures.

## Decisions needed

| # | Question | Recommended default |
|---|---|---|
| 1 | Create returns immediately too, or stays synchronous for small tables? | Immediate everywhere |
| 2 | One shared runner for indexing and caching, or a copy? | Shared |
| 3 | Retry policy | 3 attempts, 1 / 5 / 15 min, retryable errors only; never after a stop |
| 4 | Concurrent refreshes per worker | 2 |
| 5 | Run history retention | Keep today's 30 days |
| 6 | Caching tab name | "Caching" |
| 7 | "10m" means 10,000,000 rows per engine | Yes (assumed) |

## As built

All seven decisions were taken as recommended, except #2. Results and evidence:
`docs/feedback-loops/2026-12-11-cache-durability.md`.

Where the build differs from the plan above:

- **No runner shared with indexing (decision 2).** Caching has its own runner,
  `app/services/custom_table_jobs.py`: jobs are tasks on each worker's event loop,
  gated to two per worker, with the run row in `custom_table_runs` as the job.
  Indexing was left untouched.
- **`wait=true`.** Create, edit and refresh return immediately by default; the
  routes accept `wait=true` to hold the request until the run ends. It is the same
  managed job, awaited (`refresh_now`): its failure is raised to the caller and is
  not retried.
- **One run per table is enforced by the database** (unique index
  `uq_custom_table_runs_active`), not only by a lookup.
- **An edit during a refresh** stops the running refresh and records a follow-up run
  of the new definition (`rerun_trigger`); a result loaded under the old definition
  is never published.
- **Stop is its own route:** `POST /connections/{id}/custom-queries/{cq_id}/refresh/stop`.
  It also calls off a retry that is waiting.
- **PostgreSQL cancel is the driver's cancel request, sent through libpq directly**
  (`app/data_sources/query_cancellation.py`), with a 5 s limit. psycopg2's own
  `cancel()` holds the interpreter lock and froze the worker when the source was
  silent; a `pg_cancel_backend` on a side connection would miss behind a pooler.
- **A run is closed even if the source never lets go.** Ten seconds after a stop or
  the time limit (`BOW_CUSTOM_TABLE_LET_GO_S`) the run is recorded as ended; its
  thread and connection are released whenever the source answers. From then on it
  no longer holds one of the worker's job slots, and a caller waiting for it is
  answered.
- **A limit is not retried.** The time limit is retried once, and only when the
  source had gone silent before it.
- **A run ends once.** The first ending recorded stands (owner or sweep).
- **A turn left to another server** (the load's file lives there) leaves no run.
- **Caching tab:** "New cached table" opens the editor on the connection with no
  agent picker; the table is activated per agent as before.
- **Test cases not run live** are listed under "Limits" in the feedback-loop doc.
- **Not done:** version bump and changelog entry (left for release), docs.bow.ai update.
