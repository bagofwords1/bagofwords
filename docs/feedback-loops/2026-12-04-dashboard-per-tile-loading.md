# Feedback Loop — "each user waits for every query before seeing anything on a shared dashboard"

> **Status: plan, not implemented.** Plan 1 of 2. Plan 2
> (`2026-12-04-dashboard-viewer-prerun.md`) builds on the job table defined here.

A viewer who opens a shared dashboard that runs as each viewer (per-user
sign-in connections, e.g. Power BI with OBO) sees a full-page loading screen
until **every** query of the dashboard has finished for them. With slow
sources (Power BI queries of 30–50 s, large Postgres scans over ~1M rows) a
10-tile dashboard keeps the viewer on that screen for minutes, even though
fast tiles finished long before. After every scheduled refresh the viewer's
results are deleted, so they start from an empty dashboard again.

**Goal.** Every tile loads on its own: it shows the viewer's last values
immediately (with an "as of" time and a spinner while it updates), or a
placeholder spinner when there is nothing yet. Runs survive a closed tab, a
dropped connection and a backend restart. The design holds for every connector,
not only Power BI, and for dashboards whose queries each take 30–50 s.

## Root cause (validated in code, to be reproduced by Loop A)

1. **One request runs every chart, one after another.** `POST /d/{ref}/run`
   (`backend/app/routes/dashboard.py:1324`) calls `dashboard_runs.viewer_run`,
   which loops over the targets sequentially
   (`backend/app/services/dashboard_runs.py:472`) and answers only at the end.
   10 tiles × 40 s ≈ 400 s for one HTTP request. The query timeout
   (`DEFAULT_QUERY_TIMEOUT_SECONDS = 60`,
   `backend/app/ai/code_execution/code_execution.py:284`) applies per query,
   not to the request, so proxies with a 60–120 s idle timeout cut it.
2. **The page gates the whole dashboard on that request.** `handleRun`
   (`frontend/components/dashboard/SharedDashboardView.vue:760`) sets
   `isRunning`, and `gateState` returns `'loading'` while it is set
   (`SharedDashboardView.vue:744`); `showViewerGate` covers the dashboard
   while running or while the viewer has no result of their own
   (`SharedDashboardView.vue:738`). Data is delivered to the iframe only after
   the run returns (`loadVisualizationData` → `deliverArtifactData`).
3. **Nothing survives the request.** The run lives in the request's
   coroutine. A closed tab, a dropped connection (see
   `tools/agent/chaos_proxy.mjs`) or a worker restart loses the remaining
   charts; the next open starts the whole run again.
4. **Refresh deletes viewers' results.** `dashboard_refresh.py:324` hard-deletes
   `StepUserResult` rows for the refreshed steps, so there is nothing to show
   while re-running (the model doc says the same:
   `backend/app/models/step_user_result.py`, "hard-deleted whenever the
   underlying step's shared snapshot is rewritten").
5. **The iframe has no per-tile state.** The runtime receives the whole
   payload (`window.__setArtifactData`, `frontend/public/libs/artifact-globals.js:58`);
   a visualization has rows but no `loading` / `stale` / `as_of` / `error`.

Validated facts above are from reading the code. Loop A turns 1–4 into failing
tests before any change.

## Scale target (both loops must meet it)

| Dimension | Target |
|---|---|
| Query duration | 30–50 s each (stubbed deterministically in Loop A) |
| Tiles per dashboard | 12, two of them depending on a third (a filter's option list, a loaded step) |
| Source size | ~1M rows scanned per query (Postgres in Loop A, Power BI in Loop B) |
| Concurrent viewers | 25 opening the same dashboard within 10 s |
| Rows stored per result | Bounded by the org row limit (`limit_row_count`, default 1,000; `code_execution.py:2925`). With the limit disabled (0), bounded by the new byte cap below |

Constraints that already exist and the design must respect, not bypass:

- **App-wide per-connection query limit**: `query_executions` slots, default
  12 per connection across all workers
  (`backend/app/data_sources/query_concurrency.py:35`), waiting at most
  `DEFAULT_SLOT_WAIT_SECONDS = 60` (`backend/app/data_sources/query_executions.py:81`)
  before `ConnectionBusyError`. With 50 s queries, a burst of 25 viewers × 12
  tiles will exceed the 60 s wait. Jobs must re-queue on `ConnectionBusyError`,
  not fail.
- **Per-worker execution threads**: `_CODE_EXEC_POOL` has at most 8 threads
  (`code_execution.py:414`). A 50 s query holds one thread for 50 s.
- **Power BI `executeQueries`** request timeout is 120 s
  (`backend/app/data_sources/clients/powerbi_client.py:2328`). Its per-query
  row/size caps and per-user request rate must be checked against current
  Microsoft documentation before setting defaults (Loop B records them).

## Design

### D1. A durable job per (viewer, chart, filter values)

New table `dashboard_run_jobs` (Alembic migration; SQLite and PostgreSQL):

| Column | Notes |
|---|---|
| `id` | uuid |
| `organization_id`, `artifact_id`, `release_id`, `step_id`, `query_id` | scope |
| `user_id` | whose result this produces (the viewer) |
| `credential_user_id` | whose credentials run it (viewer, or owner in "run as creator" mode) — resolved by `run_identity` as today |
| `params_fingerprint` | same fingerprint as `StepUserResult` (`''` = defaults) |
| `applied_params` | encrypted JSON |
| `status` | `queued` → `running` → `succeeded` \| `failed` \| `cancelled` \| `superseded` |
| `priority` | `interactive` (a viewer is waiting) or `background` (Plan 2) |
| `depends_on` | ids of jobs this one waits for (from `in_dependency_order`) |
| `attempts`, `max_attempts` | retry on transient errors (`ConnectionBusyError`, lost lease) |
| `lease_owner`, `lease_expires_at` | same lease/heartbeat model as `query_executions` (`LEASE_SECONDS = 30`, `HEARTBEAT_SECONDS = 5`) |
| `error_code`, `error` | `credentials_required` / `no_access` / `connection_failed` / `timeout` (reuse `access_errors.source_error_code`) |
| `queued_at`, `started_at`, `finished_at` | timing for the "as of" label and metrics |

Unique partial key on `(release_id, step_id, user_id, params_fingerprint)`
where `status in ('queued','running')`: a second request for the same work
returns the existing job (**single flight**). On SQLite, enforce with a
transaction + existence check (same `_sqlite_begin_immediate` approach as
`query_executions`).

The result is still written to `StepUserResult` (via
`viewer_result_store.store_viewer_result`), so every reader path
(`resolve_step_data`, exports, renders) keeps one source of truth. The job
table only tracks work, never rows.

### D2. A job runner in every backend worker

New module `backend/app/services/dashboard_run_jobs.py`:

- **Claim**: `UPDATE … SET status='running', lease_owner=:me, lease_expires_at=…
  WHERE id=:id AND status='queued'` and check the row count (works on SQLite
  and PostgreSQL; PostgreSQL may use `FOR UPDATE SKIP LOCKED` to pick
  candidates). Order: `interactive` before `background`, then `queued_at`.
  A job is claimable only when all `depends_on` jobs succeeded.
- **Capacity per worker**: at most `N_interactive` (default 4) +
  `N_background` (default 2) concurrent jobs, so dashboard runs never take all 8
  execution threads from chat and agents.
- **Execute**: reuse `_run_copy` (`dashboard_runs.py:320`) for one step,
  unchanged in authorization: `run_identity`, `refuse_strangers`, identity
  binds, RLS rules. The connection slot is still taken through
  `query_executions`; on `ConnectionBusyError` the job goes back to `queued`
  with a backoff (not counted as a failure).
- **Heartbeat**: renew the lease every 5 s while running.
- **Supervisor sweep** (every few seconds, any worker): jobs with
  `lease_expires_at` in the past go back to `queued` (attempt + 1) or `failed`
  after `max_attempts` (default 3). This is what makes a worker restart
  harmless.
- **Cancel**: jobs whose release is no longer live, or whose step changed,
  become `superseded`. Other cancellations follow D7 and D8.
- **Nobody watching**: a `running` or `queued` interactive job with no watcher
  seen for `UNWATCHED_GRACE_SECONDS = 30` (no stream, no poll from any tab) is
  cancelled. A reload reconnects within seconds and keeps its jobs; a closed
  tab frees them. Pre-run jobs (Plan 2) are always watched.
- **Watchers**: new table `dashboard_run_job_watchers (job_id, tab_id,
  last_seen_at)`. The page sends a random `tab_id` with every request; the
  stream heartbeat and each poll refresh `last_seen_at`. A job started by a
  pre-run (Plan 2) has a permanent `prerun` watcher. Used only to decide
  whether a superseded running job may be stopped (D7).
- **Startup**: started next to `scheduler.start()` (`backend/main.py:1024`);
  stopped gracefully (running jobs keep their lease until it expires, then the
  sweep re-queues them).

### D3. Endpoints

- `POST /d/{ref}/runs` — enqueue the viewer's jobs for the dashboard (all
  charts, default filter values, dependency edges). Returns immediately:
  `{ jobs: [{ job_id, query_id, status }] }`. Replaces the blocking
  `POST /d/{ref}/run` for viewers; the old route stays as a thin wrapper
  (enqueue, then wait) for API compatibility until callers move.
- `POST /d/{ref}/queries/{query_id}/runs` — one chart with filter values (the
  `filter_run` path, `dashboard_runs.py:510`); same single flight.
- `GET /d/{ref}/runs` — **snapshot**: the viewer's job states for this
  release (`status`, `finished_at`, `error_code`), index on
  `(release_id, user_id, status)`. Read on open and on every stream
  (re)connect.
- `GET /d/{ref}/runs/stream` — **deltas** over SSE: one event per job state
  change for this viewer and release.
- `GET /d/{ref}/queries/{query_id}/step` — unchanged: returns the viewer's
  latest result through `resolve_step_data`, now with `as_of` and `stale`.

**How job updates reach the page: one database watcher per worker, pushed
over SSE.** This is the repo's existing live-update pattern
(`backend/app/streaming/report_activity_hub.py`, served by
`backend/app/routes/report.py:155`), reused rather than invented:

- A per-worker watcher (new `dashboard_run_hub.py`, modelled on
  `ReportActivityHub`) runs only while someone is subscribed. Every
  `TICK_SECONDS = 2` it runs **one** indexed query for all subscribed
  `(release_id, user_id)` pairs on that worker — jobs whose `updated_at`
  moved since the last tick — and pushes the changes to those subscribers'
  queues. The database is the bus, so a job finished on worker 2 reaches a
  viewer connected to worker 0, across replicas, on SQLite and PostgreSQL.
- Same-worker fast path: the runner also publishes on the in-process bus
  (`completion_event_bus.py`), so a job finished on the viewer's own worker
  arrives without waiting for the tick.
- The stream releases its DB session (`release_request_db`), sends `:hb`
  heartbeats every 15 s and uses `NO_BUFFER_HEADERS`
  (`backend/app/streaming/delivery.py`), as the activity stream does.
- **Fallback**: if no event or heartbeat arrives within 20 s (buffering
  middlebox — see `docs/feedback-loops/2026-10-18-sse-buffering-middlebox.md`),
  the page switches to polling `GET /d/{ref}/runs` while any job is open:
  first after 1 s, then doubling up to every 10 s, back to 1 s after any
  change, and stops when no job is open.

Why not plain per-browser polling: cost grows with viewers, not with work.
150 open dashboards polling every 2 s is 75 authenticated requests per second,
each with a DB session, mostly answering "nothing changed". With the watcher it
is one query per worker per tick, zero when nobody is waiting. Why not
WebSockets: they were removed from this app (see the
`completion_event_bus.py` docstring); SSE already passes the shipped proxies.
Why not database notifications (PostgreSQL `LISTEN/NOTIFY`): not available on
SQLite, which is supported.

### D4. Keep old results, mark them stale

- `dashboard_refresh.py:324`: stop deleting `StepUserResult`; instead record
  the refresh time on the release (`data_refreshed_at`). A viewer result is
  **stale** when `last_run_at < data_refreshed_at` (or older than Plan 2's
  freshness window).
- `resolve_step_data` returns the stale result **plus** `stale: true` and
  `as_of`. The withholding rule does not change: a viewer is only ever shown
  rows their own run produced (or the owner's, in "run as creator" mode).
- Results whose step code changed (a new release) are still dropped: their
  rows may have a different shape.

### D5. Bounded result size

Rows kept per result are bounded by the org row limit today. When the org
disables it (`limit_row_count = 0`), a 1M-row result would be stored per
viewer as one encrypted JSON value. Add a byte cap per stored viewer result
(new org setting `viewer_result_max_bytes`, default 20 MB serialized): above
it, keep the first rows that fit, set `info.truncated = true` and keep
`info.total_rows` (already produced by `format_df_for_widget`,
`code_execution.py:2945`). Tables show "first N of M rows"; full data stays
available through export, which re-runs.

### D6. Page and iframe

- `SharedDashboardView.vue`: the full-page gate stays only for `signin`,
  `connect` and `no_access`. `'loading'` no longer covers the dashboard.
- On open: render whatever the viewer has (fresh or stale), call
  `POST /d/{ref}/runs` for stale/missing charts, open the stream (snapshot
  first), and on each `succeeded` fetch that chart's step and deliver it.
  Close the stream when no job is open.
- Per-visualization status in the payload (`artifactFramePayload.ts`):
  `status: 'ready' | 'stale' | 'loading' | 'error'`, `as_of`, `error_code`.
- New message `ARTIFACT_VIZ_UPDATE` `{ id, patch }` — merges one
  visualization into `window.ARTIFACT_DATA` and notifies listeners
  (`artifact-globals.js`), instead of resending the whole payload.
- Built-in components (`KPICard`, charts, `DataTable`) render: stale → values
  plus a small spinner and "as of 08:12"; loading with no rows → skeleton +
  spinner; error → an error on that tile only. Custom code can read
  `vizById(id).status`. Copy goes through `locales/{en,es,he}.json` (RTL for
  `he`).
- "Refresh" button: asks for a refresh of all charts (rules in D7). While any
  chart is updating it shows "Updating…" and is disabled; it is enabled again
  when no job is open.

### D7. Repeated requests: reloads, Refresh clicks, filter changes

The server enforces these rules; the page only mirrors them. Reloads and
Refresh clicks never cancel a running query: on a slow source the time
already spent would be lost. Only a newer filter value (below) or an explicit
Stop (D8) stops one.

| What the viewer does | What happens |
|---|---|
| Reloads the page (once or 10 times) | No new query. `POST /d/{ref}/runs` enqueues only charts with no fresh result **and** no open job; open jobs are returned as they are (single flight, D1). Each reload costs one snapshot read and one stream. |
| Opens the dashboard in several tabs | Same as reloading: the tabs share the same jobs. |
| Clicks Refresh while charts are running | Running and queued jobs are returned as they are, no second job. A chart whose running job **started before** the data changed (`data_refreshed_at` moved after `started_at`) gets one follow-up job, flagged `rerun_after`, queued after the running one finishes. At most one follow-up per chart, however many clicks. |
| Clicks Refresh 10 times after charts finished | The first click enqueues new jobs. Clicks within the **refresh cooldown** (new org setting `dashboard_refresh_cooldown_seconds`, default 60) of the last finished run return the existing results with `retry_after` and run nothing. |
| Changes a filter quickly (A → B → C) | One job per value. A newer value for the same chart supersedes that viewer's jobs for older values **requested from the same tab**: queued ones never start; a running one loses that tab as a watcher and is **stopped** when no watcher is left (no other tab showing that value, not a pre-run job) and the connection can cancel (`query_executions` kill; the source is asked to stop the statement). If the connection cannot cancel, it finishes and its result is kept for when the value is picked again. The page shows only the latest value's result. |
| Opens many dashboards or filter combinations at once | Per-viewer cap on open jobs across all dashboards (new org setting `max_open_dashboard_jobs_per_user`, default 50). Above it, new requests answer `429` with `retry_after`; the page shows "Too many updates in progress" on the affected tiles. |

Unit tests in `test_dashboard_run_jobs.py` cover each row (D1's single-flight
key plus these rules), including 10 concurrent `POST /runs` from two processes
producing exactly one job per chart.

### D8. Stop, and what a partly finished run leaves

The run is **not all-or-nothing**, unlike the dashboard's scheduled refresh:
each chart's result stands on its own. Example: 12 charts, 2 finished, 10
running, then the run is stopped.

| | What happens |
|---|---|
| The 2 finished charts | Kept and shown. They are the viewer's own rows, valid on their own. Their "as of" is the new time. |
| The 10 running | Stopped at the source when the connection can cancel; status `cancelled`. If it cannot, the runner stops waiting at once and the slot is freed when the source call returns; its late result is **discarded**. A cancelled job never writes a result. |
| Queued charts, and charts that depend on a stopped one (`depends_on`) | `cancelled`; never start. |
| What the stopped tiles show | Their previous result, if any, with its older "as of" and "Update stopped"; otherwise a placeholder "Not loaded" with a Run action. |
| The dashboard header | "Updated 2 of 12 charts · Run the rest". Tiles from different times are visible as such: each tile shows its own "as of". |
| Next Refresh / Run the rest | Enqueues only charts without a fresh result: the 10, not the 2 (the cooldown in D7 applies to charts that just finished, not to stopped ones). |
| Filter-driven runs | Same rules; results of the 2 finished charts stay cached for the old value and are shown again if it is picked. |

Who can stop:

- **The viewer**: a "Stop" action in the dashboard header while anything is
  updating (`POST /d/{ref}/runs/cancel`). It stops only that viewer's open
  jobs for this dashboard, and never a pre-run job's work for another person.
- **An administrator**: the existing kill on running queries
  (`query_executions`). The job ends `cancelled` with reason "Stopped by an
  administrator"; it is not retried.
- **The system**: a new release (`superseded`), the window end in Plan 2, or
  `max_attempts` reached (`failed`).

Closing the tab is a stop after the 30 s grace period (D2).

### D9. What stays the same

Authorization and data visibility: `run_identity`, `resolve_step_data`,
company policies, BOW source access, identity binds. "Run as creator"
dashboards and shared-login connections use the same per-tile loading (their
shared snapshot is shown as the "old values").

## Loop A — deterministic reproduction (no external services)

Environment: fresh sandbox per `.agents/skills/sandbox-feedback-loop/SKILL.md`
(DevBox: `bow-stack`, admin from `tools/agent/devbox_env.sh`).

**Slow, large source without external services.** A Postgres data source
(`devbox_use_postgres`, or the testcontainers leg of `pytest --db=postgres`)
seeded with a 1M-row table (`generate_series`), and chart queries that
aggregate it and add `pg_sleep(<n>)` with `n` in 30–50 s. Unit tests stub the
client with a fake whose `execute_query` sleeps on an `asyncio.Event` the
test controls (no real waiting).

New files:

| File | What it proves |
|---|---|
| `backend/tests/unit/test_dashboard_run_jobs.py` | claim is exclusive across two processes (pattern: `test_query_concurrency.py`); single flight (10 concurrent requests → one job per chart); Refresh while running → one follow-up at most; cooldown; filter changes supersede queued jobs and stop a running one only when it has no watcher left and the connection can cancel; Stop with 2 of 12 finished keeps the 2, cancels the rest and their dependents, and Run the rest enqueues only the 10; per-viewer open-job cap; dependency order; `ConnectionBusyError` re-queues without counting a failure; expired lease is re-queued by the sweep; `max_attempts` ends in `failed`; superseded on new release |
| `backend/tests/e2e/test_dashboard_per_tile_runs.py` | `POST /d/{ref}/runs` returns in < 1 s for 12 slow tiles; each tile's result appears as its job finishes; a second viewer's results are separate; withheld rules unchanged (a viewer never receives the owner's rows on a per-user connection) |
| `backend/tests/e2e/test_dashboard_refresh_keeps_viewer_results.py` | after a refresh, the viewer still gets their previous rows with `stale: true` and `as_of` |
| `tools/agent/dashboard_tiles_seed.py` | seeds the 12-tile dashboard on the 1M-row Postgres source, shared with 25 viewers |
| `tools/agent/dashboard_tiles_flow.mjs` | Playwright: opens as a viewer, records per-tile time-to-first-value, screenshots stale/loading/error/stopped states (Stop with 2 of 12 finished, then Run the rest), severs sockets mid-run (`chaos_proxy.mjs`) and reloads |

**Before the change (expected FAIL):**

```bash
cd backend
uv run pytest tests/e2e/test_dashboard_per_tile_runs.py -q
# FAIL: POST /d/{ref}/run blocks until all 12 tiles ran (~12 x stub delay)
# FAIL: no per-tile result is readable while the run is in flight
uv run pytest tests/e2e/test_dashboard_refresh_keeps_viewer_results.py -q
# FAIL: StepUserResult rows deleted by refresh (dashboard_refresh.py:324)
```

**Durability checks (run after the change, each must PASS):**

1. Close the tab after 10 s; reopen after 60 s → finished tiles render
   immediately, unfinished ones are still running or done; no job ran twice
   (count rows in `query_executions` per step).
2. `SIGUSR1` to `chaos_proxy.mjs` mid-run → the stream reconnects, the
   snapshot fills any missed change, no tile is lost.
3. Restart the backend mid-run (`bow-stack restart backend`) → running jobs are
   re-queued after `LEASE_SECONDS` and complete; `attempts = 2` on those jobs.
4. 25 viewers within 10 s → no `failed` job with `connection_busy`; the
   connection never exceeds its slot limit (max concurrent rows in
   `query_executions`); chat on the same worker still answers (an agent query
   during the burst completes).
5. Stream blocked by a buffering proxy (mock from the SSE-buffering loop) →
   page falls back to polling within 20 s and every tile still arrives.
6. Load: 150 viewers with open dashboards → backend requests per second and DB
   queries per tick recorded; DB queries per tick do not grow with viewers on
   one worker.

**Metrics recorded in the doc after implementation:**

| Metric | Before | After (target) |
|---|---|---|
| First tile visible (viewer with old results) | after all tiles (≈ minutes) | < 1 s |
| First tile visible (first visit) | after all tiles | ≈ fastest tile's query time |
| Tiles lost on tab close / socket drop / restart | all unfinished | 0 |
| `connection_busy` failures at 25 viewers | — | 0 |

## Loop B — live confirmation (optional, real Power BI)

Only to confirm timings and limits against a real tenant with RLS. Credentials
via env vars only (see `docs/feedback-loops/powerbi-obo-rls.md` for the OBO
setup). Record: real query durations, `executeQueries` row/size cap and
per-user rate limit as documented by Microsoft at the time, and the
time-to-first-tile for two RLS users. **Measure cancellation**: stop a
running `executeQueries` call (close the HTTP connection) and record whether
Power BI keeps the query running (capacity metrics / query duration on a
second identical call). Until measured, Power BI is treated as a connection
that cannot cancel: stopping frees BOW's side only. Never write tokens or tenant ids into
the doc.

## Results (measured 2026-12-04)

Tools: `tools/agent/dashboard_tiles_seed.py` (Postgres, 1M orders, 12 charts),
`tools/agent/dashboard_tiles_pbi_seed.py` (Power BI, RLS, 8 charts plus a
slow one), `tools/agent/dashboard_tiles_probe.py` (API timings, Stop, closed
tab), `tools/agent/dashboard_tiles_ui.mjs` (the page, second by second).

### Loop A — Postgres, 1M rows, 12 charts of 9–16 s each

| Metric | Before | After |
|---|---|---|
| Run accepted | — (the page blocked) | 0.23 s |
| First chart with new values | after all 12 (≈ 8 min serial) | 31.8 s |
| All 12 charts | ≈ 8 min | 132.5 s |
| Reload mid-run | runs lost | the page reattaches; 12 jobs, no duplicates |
| Stop after 3 | — | 4 kept, 8 marked "Not updated"; "Run the rest" runs exactly those 8 |
| Tab closed mid-run | queries ran to the end | jobs cancelled ≈ 30 s later (`unwatched`), Postgres queries cancelled at the source |
| 2 workers, 2 readers at once | — | 24 jobs, all succeeded |

![Charts filling in](assets/dashboard-per-tile/postgres-charts-filling-in.png)
![Stop keeps what finished](assets/dashboard-per-tile/postgres-stop-keeps-finished.png)

Run history (⋯ → Update history), English and Hebrew:

![History](assets/dashboard-per-tile/history-en.png)
![History, Hebrew](assets/dashboard-per-tile/history-he.png)

### Liveness: how the server knows a tab is still open

The app runs behind `BaseHTTPMiddleware`, so a route never sees its client
disconnect, and writes to a closed socket are dropped silently: an SSE stream
of a closed tab stayed open forever and kept its jobs "watched". The page now
says it is open: it answers the stream's frames (`:hb` every 10 s) with
`POST …/runs/heartbeat` at most every 8 s, and the snapshot GET counts too.
The hub closes the stream of a tab not seen for the grace period (30 s), and
a heartbeat adopts every open job of that reader on the dashboard, so a
reloaded tab keeps jobs another tab queued.

### Loop B — Power BI, per-user sign-in (OBO), row-level security

A semantic model with RLS by region; two tenant users mapped to two readers
(credentials and ids from the environment only, never in this doc).

| Check | Result |
|---|---|
| Each reader's rows | reader 1 sees US (9,000), reader 2 sees EMEA (4,600); every job `executed_as=viewer` |
| Two readers at once, 9 charts each | small charts in 2–5 s, the slow chart (≈ 31 s of DAX) at 36–38 s, the rest already on screen |
| Fair share (both start at the same instant) | 4 slots each in the first second; first chart 21.7 s for both; all charts 64.3 s / 64.5 s |
| Stop during the slow chart | every chart ends ≤ 1.1 s after Stop (2 workers, 3 runs out of 3); result discarded |
| Does Power BI stop the query? | **No.** `executeQueries` has no cancel: the stopped 50 s query still ran 50 s on the capacity. Recorded as `unsupported: Power BI runs the query to the end (executeQueries has no cancel)` |
| Memory | one big generated table (200M values) is refused: 1.7 GB against the capacity's 1 GB per-query limit |
| Capacity load | right after a few stopped slow queries, a 1-row DAX query took ≈ 21 s instead of ≈ 2 s: stopped queries keep using the capacity |

![Reader 1 (US)](assets/dashboard-per-tile/powerbi-reader1-us.png)
![Reader 2 (EMEA)](assets/dashboard-per-tile/powerbi-reader2-emea.png)

Fabric SQL (TDS, port 1433) could not be reached from the sandbox network;
not measured.

### Bugs found by the loops and fixed

1. **Stop served by another worker took 31 s.** The owning worker cancelled
   its run on every tick while the cancel was pending; the second cancel
   landed in the stopped run's final write, and the job stayed "running"
   until its lease ran out. Now cancelled once, and the final write is
   shielded (`test_a_job_stopped_on_another_worker_ends_at_once_not_when_its_lease_runs_out`).
2. **The first reader to open a slow dashboard took every slot.** Claiming was
   first in, first out across readers. Slots now go to the reader with the
   fewest charts running, every worker counted
   (`test_free_slots_go_to_the_reader_with_the_fewest_charts_running`).
3. **Power BI cancellation read as `not_running`** ("it had already
   finished"). A client with no source cancel now says so
   (`test_a_source_with_no_cancel_says_so_instead_of_reading_as_finished`).
4. **A slow shared refresh marked newer reader results stale.** A refresh on
   view ran 3 min 40 s on Power BI; when it wrote, it marked results the
   readers had written 20 s earlier as "Earlier data". Only results older
   than the shared run's start are marked now, for the dashboard refresh and
   the single-step rerun
   (`test_a_readers_result_newer_than_the_refresh_is_not_marked_stale`).
5. **Refresh on open ran the owner's whole dashboard for readers who never
   see it.** Where each reader signs in to the connection, every chart a
   reader sees is their own run; the owner's rerun (3 min 40 s on Power BI)
   only competed with theirs. Opening such a dashboard now starts only the
   reader's run; the owner opening it still refreshes their rows
   (`test_opening_a_dashboard_each_reader_signs_in_to_runs_only_their_own`).
6. **Sandbox note:** `pkill` of the serve script leaves its uvicorn workers
   running (they keep serving the old code). Kill the
   `multiprocessing.spawn` workers and the sandbox zygotes too.

### Follow-ups (not in this change)

- Power BI: since a stop does not free the capacity, consider holding a
  slow chart's rerun until its stopped query has ended. (Concurrency is
  already capped per connection: `max_concurrent_queries_per_connection`,
  default 12, or the connection's own `max_concurrent_queries`; a stopped
  query keeps its slot until Power BI answers.)
- The /d back button covers the first letter of an artifact's title.

## The fix (implementation order)

1. Migration + `dashboard_run_jobs` model + runner + sweep (D1, D2) and
   `test_dashboard_run_jobs.py`.
2. Endpoints (D3); old `/run` becomes enqueue-and-wait.
3. Stop deleting viewer results on refresh; `stale` / `as_of` in
   `resolve_step_data` (D4).
4. Result byte cap (D5).
5. Page + iframe per-tile states (D6), with **ui-evidence** before/after
   screenshots and a GIF of tiles filling in.
6. Re-run Loop A; paste the flipped outputs and the metrics table here.

## What this proves / regression notes

- Every existing viewer-data test must still pass unchanged:
  `viewer_data_policy` / withholding, exports, protected dashboards, "run as
  creator", company policy dashboards.
- Rollout behind an org setting `dashboard_per_tile_runs` (default on for new
  orgs after one release) so the old blocking path can be restored.
- Not in scope: sharing one result between viewers, and running ahead of a
  visit (Plan 2).
