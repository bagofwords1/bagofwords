# Cached-table refreshes as durable jobs — feedback loop

Plan: `docs/design/custom-table-refresh-durability-plan.md` (see its "As built" section).
Screenshots: `media/pr/claude-determined-dirac-y4arx7/`.

## Root cause

A refresh of a cached ("custom", `kind='bow'`) table ran inside the HTTP request
or the scheduler tick that started it. Nothing outside that call knew it existed:

- **Not stoppable.** There was no stop route and nothing that reached the query on the source.
- **No log.** A run row had counts and one error string; a successful run had zero log lines.
- **Not durable.** A worker that died mid-refresh left the run and the table saying
  `running` with no end; nothing retried it.
- **Blocking.** Creating a 10M-row table held the request for the whole load.

Measured on the code before this change (same rig, PostgreSQL, 10,000,000 rows):

| What | Before |
|---|---|
| Create a 10M-row table | request held for 63 s |
| Log lines of a successful run | 0 |
| `POST …/refresh/stop` | 404, no such route |
| Workers killed 15 s into a refresh | 150 s later the run and table still say `running`; no retry |

## The fix

The run row (`custom_table_runs`) is now the job. `app/services/custom_table_jobs.py`
runs it, at most two per worker, one per connection; a refresh request writes the
row and returns. Each run carries its status, step, attempt, worker, heartbeat, an
event log, a stop request and a next-retry time.

- **Stop** — any worker accepts it; the worker that owns the run cancels the query on
  the source and closes the run as `cancelled`, naming who stopped it. The previous
  data keeps being served. If the source never answers the cancel, the run is closed
  after 10 s anyway.
- **Liveness** — the owner heartbeats; any worker's sweep closes a run whose owner
  went quiet, with the step it was in.
- **Retry** — after 1, 5 and 15 minutes, only for errors that can pass (lost
  connection, dead worker, restart). Never after a person's Stop, a rejected query,
  bad credentials or a limit. The time limit is retried once, and only when the
  source had gone silent before it; a query that was still loading is not run again.
- **Log and errors** — every step is logged with its time; a failure says which step
  failed and gives the source's own words, without credentials.
- **UI** — a Caching tab on the connection (status, rows, Refresh / Stop / Cancel
  retry, run history with a copyable log); the table's own modal follows the run.

## Loop A — deterministic (pytest)

```
cd backend
TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db .venv/bin/python -m pytest \
  tests/unit/test_custom_table_jobs.py tests/unit/test_query_cancellation.py \
  tests/e2e/rbac/test_custom_table_incremental_api.py -p no:cacheprovider -q
```

`test_custom_table_jobs.py` (34 tests) covers queueing, stop before and during a
run, stop when the source never lets go, the time limit, stale-run reaping, which
errors retry, the retry schedule and its end, and the log. The wider affected set
(custom tables, row and column security, limits, artifact lifecycle, cancellation,
SQL Server reader) ran green: **787 passed, 1 skipped**. Only the default SQLite
test database was used; the `--db=postgres` leg was not run.

## Loop B — live, 10,000,000 rows per engine

Rig: backend as `uvicorn --workers 2` on a PostgreSQL app database, a PostgreSQL
and a SQL Server source with a 10M-row `orders` table each, both reached through
`tools/agent/cache_durability_proxy.py` (drops, stalls or refuses connections on
command). Retry delays shortened to 15/30/45 s and the stale window to 45 s so the
cases finish in minutes.

```
python tools/agent/cache_durability_seed.py          # 10M rows per engine
python tools/agent/cache_durability_proxy.py …       # one per engine
python tools/agent/cache_durability_setup.py         # data sources, limits
python tools/agent/cache_durability_loop.py [--only a,b,c,d,e,r,t] [--engine postgres|mssql]
node   tools/agent/cache_durability_ui.mjs "Shop 10M (Postgres)" <out_dir>
python tools/agent/cache_durability_chat.py          # needs ANTHROPIC_API_KEY
```

| Case | PostgreSQL | SQL Server |
|---|---|---|
| A1 cache 10M rows; request returns at once; count, sum and max equal the source | pass — 67 s, request 0.08 s | pass — 130 s |
| A2 incremental refresh reads only changed rows | pass (1,000 rows) | pass |
| A3 over the row limit: refused, old data kept, not retried | pass | pass |
| B1/B2 create and edit return at once; reads keep working during a refresh | pass | pass |
| B3 six refreshes at once queue and all finish | pass | not run |
| C1 Stop mid-load: ends in seconds, query gone from the source | pass (0.3–2.3 s) | pass |
| C2 Stop sent to the other worker | pass | pass |
| C3 Stop while the source is silent | pass (~6 s) | pass |
| D1 connection dropped mid-load: failed "while loading rows", retry succeeds as attempt 2 | pass | pass |
| D2 `kill -9` of the worker: closed by the other worker (~45–53 s), retried there, data right | pass | pass |
| D3 query the source rejects: source's words shown, no retry | pass | pass |
| D4 wrong password: no retry, password not shown | pass | pass |
| D5 Stop calls off a waiting retry; source down throughout gives four attempts then stops; Refresh works once it is back | pass | pass |
| E1/E2 the log has every step; no secret in logs or errors | pass | pass |
| R1 graceful restart mid-refresh: recorded as interrupted, retried after restart | pass | not run |
| T1 source silent past a 40 s time limit: run ends with "exceeded the 40s limit", retry succeeds | pass (69 s) | pass (78 s) |

T1 ends about 30 s after the limit: 15 s grace, the cancel attempt, then the 10 s
wait for the source to let go.

**UI (Playwright, PostgreSQL): 19 of 19.** Caching tab present; 10M table listed;
Refresh returns in under a second and shows "Loading rows · N rows so far"; Stop
replaces Refresh; the open log grows live; Stop ends it in ~2 s and the row says
who stopped it with its 10,000,000 rows intact; a dropped connection shows "Retry
scheduled — trying again at …"; the retry can be cancelled; left alone it runs and
the table is up to date; the table's modal shows the same step, rows and Stop;
"New cached table" opens the editor on the connection; every button fits inside
the modal. Hebrew (right-to-left) and SQL Server tours of the tab also pass.

The first screenshots showed the tab's last column (the buttons) pushed outside
the modal, which no assertion had caught. The table now has fixed columns and the
loop checks that every button is inside the modal.

**Chat (Claude 4.5 Haiku, real API): 12 of 12, both engines.** A count over the
10M cached rows and a join of two cached tables match the source, with zero bytes
read from the source while answering; the agent answers from the previous data
while a refresh runs, after it is stopped, and while a table's refresh has failed
and its source is down. Answers took 7–12 s.

**Chat (Gemma 4 31B on an OpenAI-compatible endpoint): 6 of 6, PostgreSQL.** The
same loop with the organization's default model switched to
`google/gemma-4-31B-it` served by vLLM (`tools/agent/setup_custom_llm.py`,
provider type `custom`): the 10M-row count (2,500,000) and the two-table join
(833,300) match the source with 0 connections and 0 bytes read from it; the
count is still answered while a refresh is at 2,350,000 rows, after that refresh
is stopped, and for a table whose refresh failed with the source down (75,000).
Answers took 7–23 s. SQL Server was not rerun with this model.

**Add to agents (save dialog): 7 of 7 in the browser, 6 API tests.** A new table
lists the connection's agents with a toggle; the loop
(`tools/agent/cache_add_to_agents_ui.mjs`) leaves one of three agents unticked,
creates the table, and reads back through the API that it is switched on for the
other two only.

## What this proves

A refresh of a 10M-row cached table on PostgreSQL and SQL Server can be started
without waiting, watched, stopped from any worker, survives a dropped connection,
a killed worker, a restart and a silent source by retrying on its own, says what
went wrong and at which step, and never interrupts the agents reading the table.

## After review

A static review of the PR found four gaps; each has a fix and a regression test in
`test_custom_table_jobs.py` (now 42 tests).

| Finding | Fix |
|---|---|
| Two workers could both queue a run for one table | A unique index over the runs that are queued or running; the loser of the race returns the winner's run |
| An edit made while a refresh ran was dropped, and the old result could be published under the new query | The running refresh is stopped and a run of the new definition follows it; publication is refused when the definition or name no longer matches what the run read |
| A `wait=true` refresh had no heartbeat, so the sweep could fail and retry a healthy one | `wait=true` (refresh, create, edit) is now the same managed job, awaited; its failure is raised to the caller and not retried |
| Reaping a dead run expired every row in the caller's session | The reap claims in a session of its own and touches only that row |

Re-run after these changes: affected backend suites 1303 passed, 1 skipped, 1 failed
(`test_connected_application_upgrade`, which fails the same way on `main`); the live
PostgreSQL loop, groups A–E on two workers, all passed. Live on two workers: editing
a table 150,000 rows into its refresh answered in 0.2 s, the old run ended "Stopped:
the table's definition changed", and a `definition` run of the new query followed.

The one "8 of 9" seen on a re-run of the failure group was the loop script, not the
product: it counted new runs by the length of a paged list, which stops growing at
20. It now compares run ids.

## After the second review

Six more findings, each with a fix and a regression test (`test_custom_table_jobs.py`
now 52 tests, `test_query_cancellation.py` 28).

| Finding | Fix |
|---|---|
| A run closed over a silent source kept its job slot until the driver gave up (hours); two of them stalled every other refresh in the worker, and a `wait=true` caller hung | Once the run is recorded as ended it gives its slot back and its waiters are answered; only the volume lock stays with the thread |
| The time limit was retried: a query that is always too slow ran four times | A limit is not retried. One exception, once: the source had gone silent before the limit |
| PostgreSQL cancel used `pg_cancel_backend(pid)` on a new connection: wrong backend behind a pooler, and it lacked the connection's other settings | Back to the cancel protocol the driver uses, sent through libpq without holding the interpreter lock, 5 s limit |
| `wait=true` answered 409 "stopped" for runs nobody stopped | 409 only for a person's Stop. A turn left to another server is not an error and leaves no run; after someone else's edit the caller is answered by the run that follows |
| A run its owner finished could be overwritten as failed by a late sweep (and retried) | A run ends once: the first ending stands, the table is left as that ending set it, no retry is planned |
| Automatic retries and server restarts used up a chunked load's three-failure budget in minutes, discarding the windows already loaded | Only a failure that ends its chain of retries counts against the load; a restart never does |

Re-run after these changes: affected backend suites 1340 passed, 1 skipped; live on
PostgreSQL with two workers, the silent-source case (T1, 60 s limit) passed: the run
closed after 87 s, was retried as "attempt 2 of 2" and the retry succeeded. The main
loop (groups A–E and R, 10M rows, two workers) then passed 23 of 23; it ran on the
first five fixes, before the load-budget one, which only its unit tests cover. Cancel checked against real PostgreSQL:
direct and through a proxy the query ended in about 1 s; through a stalled proxy the
cancel was reported unanswered after 5 s and the longest freeze of the process was
0.05 s.

## Limits

- Plan cases not run live: memory ceiling (A6), stopping a scheduler-started run
  (C4), stop and retry of a chunked load (C5), a kill while queued (unit test
  only), the full UI drive on SQL Server (tour only), the member's view (F6), and
  chat cases G5–G7.
- B3 and R1 ran on PostgreSQL only.
- Stopping a PostgreSQL query sends the driver's own cancel request, but through
  libpq directly with a 5 s limit, because psycopg2's `cancel()` froze the whole
  worker for 60 s when the source was silent. Where psycopg2's libpq cannot be found
  (not Linux), the driver's `cancel()` is used as before. This path is shared with
  other query cancellation.
- Twice a worker stayed in "Waiting for background tasks to complete" on a graceful
  stop and had to be killed. A task dump traced it to the report-activity stream
  (`app/streaming/report_activity_hub.py`): requests opened by a browser page stay
  pending after the browser is gone. It happens after any browser session, with or
  without a refresh, and never after the API-only loops or the chat loop. It predates
  this change and is not fixed here.
- Status and error text from the server is English in every locale; the tab's own
  labels are translated.
- The frontend has no working lint configuration, so the new components were not linted.
