# Feedback Loop — "Add stop/kill button for query editor and preview of tables"

A query started from the query code editor (Run, Save), a widget card's
parameter re-run, a table preview or a custom table's preview is a single HTTP
request that can wait minutes on the source. Before this change the person who
started it had no way to stop it. Closing the modal did not stop it either:
the statement kept running at the source and held one of the connection's
`max_concurrent_queries` slots until it ended or a connection admin killed it
from the Queries panel. The claim this loop validates: **Stop ends the
statement at the source, within about a second, on every one of these
surfaces, whichever worker receives the Stop, and a stopped Save leaves no
step.**

## Root cause (validated)

Nothing linked the request to a cancellable unit of work, and previews were not
tracked at all:

- Table preview: `TablePreviewService.preview` ran the sample as
  `await asyncio.to_thread(self._sample, ...)` (HEAD
  `backend/app/services/table_preview_service.py:391`). The thread had no stop
  signal, and no `query_executions` row existed, so the Queries panel could not
  show or kill it either.
- Custom table preview: same pattern (HEAD
  `backend/app/services/custom_query_service.py:973`).
- Editor Run, Save and viewer re-run go through
  `StreamingCodeExecutor.execute_code_async`, which already cancels the source
  query when its task is cancelled. No route let the user cancel that task.
- SQLite sources had no cancel path at all: `query_cancellation._cancel` (HEAD
  `backend/app/data_sources/query_cancellation.py:173`) handled DuckDB's
  `interrupt()` but not `sqlite3.Connection.interrupt()`, and
  `SqliteClient` never registered its connection with `track()`.

## Loop A — deterministic reproduction (no external services)

`backend/tests/e2e/rbac/test_query_run_stop.py` uses a real SQLite source
whose statement never ends: a recursive CTE counting to 3·10⁹, or an `events`
view built from one after indexing, so the preview's own catalog-built
`SELECT` is the slow one.

```bash
cd backend
TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db" \
  uv run pytest tests/e2e/rbac/test_query_run_stop.py -m e2e -q --timeout 180
```

| Test | Asserts |
|---|---|
| `test_stop_cancels_the_run_at_the_source[table_preview\|custom_query_preview\|editor_preview\|viewer_rerun]` | 409 `query.run_stopped`; the history row is `cancelled` with `cancelled (sqlite interrupt)`; a second Stop returns `not_running` |
| `test_a_stop_received_by_another_worker_reaches_the_run[2]` | a stop written to the `query_runs` row is picked up by the owning worker's poll |
| `test_a_stopped_run_sent_again_does_not_run_again[2]` | re-sending the stopped request with the same run id returns 409 `query.run_invalid_id`, and nothing runs at the source |
| `test_a_stopped_save_leaves_no_step` / `test_a_completed_save_still_creates_its_step` | a stopped Save leaves the query's steps and default step unchanged; an unstopped Save is unchanged |
| `test_only_the_runs_own_user_can_stop_it` | another admin in the same org gets `not_running`, and the run continues |
| `test_stopping_an_unknown_run_stops_nothing[2]`, `test_a_malformed_run_id_is_refused[2]`, `test_a_preview_without_a_run_id_still_runs_and_is_recorded` | edges and old clients |

**Mutation checks** (each reverted afterwards). Every test above can fail:

| Mutation | Result |
|---|---|
| M1: drop the SQLite branch of `query_cancellation._cancel` | 4× `stop_cancels_the_run_at_the_source` FAIL ("history row never closed") |
| M2: make `_stop_local` a no-op | FAIL ("the run did not end after its Stop") |
| M3: disable `_poll_for_stop` | 2× `another_worker` FAIL |
| M4: remove `_discard_stopped_step` | `stopped_save_leaves_no_step` FAIL (2 steps vs 1) |
| M5: delete the `query_runs` row on end (the first version) instead of marking `ended_at` | 2× `stopped_run_sent_again` FAIL ("the re-sent run started the query again at the source") |

Final: **16 passed**. Related suites (table preview, custom tables, viewer
runs, query cancellation/concurrency/timeout units, audit contract, error
disclosure; 21 files): **584 passed, 3 skipped**. A rerun of the closest
suites after the single-use-id change gave 168 passed and 1 failed:
`test_query_concurrency::test_a_burst_waits_its_turn_first_come_first_served`
got order `[0,1,2,3,5,4]`. That is a timing flake under the combined-suite
load. It passes 5/5 on its own and does not involve previews or run ids.

## Loop B — live UI (real stack, stub LLM, no credentials)

`tools/agent/query_run_stop_probe.mjs` drives the real UI in Chromium. It
starts the endless query in each modal, presses Stop, and polls
`GET /api/connections/{id}/queries?scope=running` until the statement is
gone. Setup:

1. `tools/agent/boot_stack.sh --dev`, then `seed_org.py`.
2. Create a SQLite data source with `customers` and `events` tables, activate
   both (`PUT /api/data_sources/{id}/update_tables_status`), then replace
   `events` with the endless view.
3. Enable custom queries.
4. Run `tools/agent/stop_query_stub_llm.py` with `STUB_DS_FILE` pointing at
   the source, and `setup_stub_llm.py`. The chat message
   `List customers SQL: SELECT * FROM customers` creates the data card that
   opens the editor.

```bash
cd frontend
node ../tools/agent/query_run_stop_probe.mjs before <ds_id> <connection_id> <out>   # change stashed
node ../tools/agent/query_run_stop_probe.mjs after  <ds_id> <connection_id> <out>
```

| Surface | Before: Stop control / still running 3s later / still running after closing | After: Stop buttons / query gone at source after Stop / "Stopped" note |
|---|---|---|
| Table preview | none / yes / **yes** | 1 / 0.5 s / shown |
| Custom table preview | none / yes / **yes** | 1 / 0.5 s / shown |
| Query code editor (Run) | none / yes / **yes** | 1 / 0.2 s / shown |

Evidence: `media/pr/query-run-stop/` (before/after screenshots per surface,
`flow.gif`, and the probe's `before.json`/`after.json`).

The live loop found four defects that Loop A could not:

1. **Run stuck on "Stopping…".** `useStoppableRun` kept the handle in a deep
   `ref`, so `current.value` was a reactive proxy and
   `current.value === handle` in `end()` never held. The fix is a `shallowRef`
   (`frontend/composables/useStoppableRun.ts:65`).
2. **An unstoppable second run after Stop.** A stopped run answers 409, and
   ofetch re-sends a GET that answered 409 once by default. The table preview
   is a GET, so the retry reached the backend with the same run id after the
   first run had unregistered. It started the endless query again with no one
   waiting for it, and it later blocked uvicorn's reload. Fixed twice:
   - Client: `retry: 0` on every stoppable run
     (`useStoppableRun.ts:83`).
   - Server: a run id is single-use. The `query_runs` row is kept with
     `ended_at`, and a re-used id is refused with 409 `query.run_invalid_id`
     (`backend/app/services/query_run_service.py:253`).

   M5 above is the regression test.
3. **Two Stop buttons in the table preview** (toolbar and loading
   placeholder). The placeholder's Stop now shows only when the toolbar has
   none, which is the read-only preview.
4. **Editor "Stopped" note hidden.** Monaco's layers painted over the line
   directly below the editor, leaving only the icon visible. The note moved
   into the button row.

## The fix

- **Run registry**: `backend/app/services/query_run_service.py`.
  - `run()` wraps the request's work in a task (`:226`).
  - `stop()` stops it on this worker, or writes `stop_requested_at` on the
    `query_runs` row for the owning worker's 1 s poll (`:294`, `:211`).
  - Header `X-Query-Run-Id`; `POST /api/query-runs/{id}/stop`
    (`backend/app/routes/query_run.py:30`), audit-logged as
    `query.run_stopped`.
  - Migration `queryrun01`.
- **Tracked previews**: `backend/app/data_sources/tracked_call.py:41`.
  - Previews now open a `query_executions` row (sources `table_preview`,
    `custom_query_preview`), so they appear in the Queries panel, count
    against `max_concurrent_queries`, and can be killed there too.
  - On stop or kill, the watching thread cancels the statement at the source
    (`:113`).
- **SQLite cancel**:
  - `sqlite3.Connection.interrupt()` in `query_cancellation._cancel`
    (`:181`).
  - `SqliteClient` registers its connections with `track()`.
- **Stopped Save leaves no step**: `QueryService._discard_stopped_step`
  (`backend/app/services/query_service.py:766`).
- **UI**:
  - `useStoppableRun` (begin/end/stop; a run is stopped when its modal closes
    or the component unmounts).
  - The Run button turns into a red Stop in `TablePreviewModal`,
    `CustomQueryModal`, `QueryCodeEditorModal` (Run and Save) and
    `ToolWidgetPreview` (parameter re-run).
  - New `queryRun.*` strings and `errors.query.run_stopped` /
    `errors.query.run_invalid_id` in en, es and he.
  - `useMyFetch` never shares (dedupes) an in-flight GET that carries an abort
    signal.

## What this proves / regression notes

- Stop cancels the statement at the source (SQLite `interrupt`, confirmed by
  `cancel_outcome`), not just the HTTP request. This holds for all four entry
  points and across workers.
- Only the run's own user can stop it. Admins still have the Queries panel
  kill.
- The widget card's parameter re-run (`ToolWidgetPreview`) was exercised at
  the API level only (`viewer_rerun`). Driving it in the UI needs a query with
  declared params.
- Catalog sync: es and he already differ from en by 31 and 11 keys on HEAD
  (`onboarding.llm.*` and others). This change adds no drift.
- `yarn build` was not run because the dev server held the Nuxt lock. All
  changed components compiled and rendered under `nuxt dev`.
- Sandbox notes:
  - Killing the backend's reload worker by hand gave it a new encryption key,
    so the stub provider's stored credentials stopped decrypting ("Agent
    failed:"). Re-saving the provider fixed it.
  - Chat-mode reports show a created data result as a link: open it to reach
    the card's Edit button.
