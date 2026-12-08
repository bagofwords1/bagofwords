# Feedback Loop — Published dashboard: retry a failed refresh, show freshness

**Issue.** When a published dashboard's scheduled refresh fails, the published
dashboard keeps serving the last good data while the editor shows current
data. The owner has no way to see this from the published page and no way to
retry it short of waiting for the next scheduled run.

**Change (revision `refretry01`).**

1. **Manual recovery.** On the published page (`/d/<id>`) the owner gets a
   freshness chip: "Data as of …", "Refresh failed" or "Refreshing…". Its panel
   has **Refresh now** or **Retry now**. In Settings → Refreshes the owner gets
   **Refresh published now**, plus **Retry refresh** on the newest failed run.
   Both call the existing `POST /artifacts/{id}/refresh` (now with
   `?background=true`). The schedule is not touched.
2. **Automatic retries.** A scheduled refresh that fails for a reason that may
   pass (unreachable source, timeout, busy or locked database, missing file or
   host) is retried after a wait. The wait starts at
   `refresh_retry_delay_minutes` (default 5) and doubles each try, up to
   `refresh_retries` more times (default 3, at most 5). A failure that waiting
   won't fix is not retried, and the owner hears at once. Those failures are
   invalid queries, missing tables or columns, expired, refused or missing
   sign-ins, and no access.
3. **Visible freshness.** The panel shows:
   - the last successful refresh;
   - the query that failed and its reason;
   - which automatic retry is waiting, and when it runs;
   - a note that readers keep seeing this data until a refresh succeeds whole.

   Rows were already written all-or-nothing, so old results stay served.
4. **Settings.** In General, under a recurring schedule: "If a scheduled
   refresh fails, retry up to N times, first after M minutes". Every try is a
   row in the Refreshes tab ("Automatic retry 2").
5. **Single flight.** Only one refresh of the published release runs at a
   time. A second one gets `409 dashboard.refresh_in_progress`. The check uses
   the refresh history rows, so it holds across workers.

Retry state lives on the artifact (`refresh_retry_attempt`, `refresh_retry_at`).
An APScheduler date job `dashretry_<id>` runs it. The leader's `keep_jobs` loop
restores a job that a restart lost. Any successful refresh of the published
release ends the chain, and so do the next scheduled run, turning retries off,
and unscheduling. Subscribers hear once per chain.

Not changed, by design: the editor's own refresh still does not touch the
published release. Recovery for the published release now comes from the
owner's Retry or Refresh now and from automatic retries.

## Loop A — deterministic (pytest)

```bash
cd backend
BOW_DATABASE_URL='sqlite:///db/app.db' TESTING=true uv run pytest \
  tests/unit/test_dashboard_refresh_retry.py \
  tests/e2e/dashboards/test_dashboard_refresh_retry.py \
  tests/e2e/dashboards/test_dashboard_refresh.py \
  tests/e2e/dashboards/test_dashboard_refresh_history.py \
  tests/e2e/dashboards/test_dashboard_settings.py -q
# -> 144 passed
```

- **Unit (54).** The classifier is checked against real driver messages in
  both stages (connect, query). The classifier must decide permanent first,
  then transient, then by stage. `RunFailure` keeps `stage` through copy and
  pickle. The wait doubles and is capped at a day, and settings are clamped.
- **E2E (17).** These cover:
  - the chain: schedule fails → retry 1 → retry 2, waits doubling, with a
    single failure notice at the end;
  - a retry that succeeds updates the rows and tells subscribers;
  - permanent failures are never retried; retries off does nothing;
  - the owner's Refresh ends a waiting chain and keeps the schedule;
  - turning retries off or unscheduling drops a waiting retry;
  - the next scheduled run starts its own chain;
  - a restart restores a lost job; a retry finds the dashboard unscheduled;
  - settings validation and RBAC;
  - background refresh: single flight (409), an interrupted run doesn't
    block, back-to-back refreshes both run, and RBAC;
  - a source the connection sweep took down is probed by the refresh.
- **Mutation check.** With the "transient → retry" branch removed from
  `retryable`, **40 tests fail**. With it restored, all pass.

## Loop B — live (real backend scheduler + UI)

Tools: `tools/agent/refresh_retry_seed.py` seeds three charts over a SQLite
warehouse file, publishes them and shares them. `tools/agent/refresh_retry_flow.py`
drives the scenario. An outage is the warehouse file moved away; new data is
added orders.

```bash
flow() { uv run python ../tools/agent/refresh_retry_flow.py --artifact $AID --warehouse $WH "$@"; }
flow settings refresh_retries=2 refresh_retry_delay_minutes=1
flow outage; flow add-orders 5; flow fire-in 1     # real scheduler fires the cron
flow wait-run 3                                    # schedule failed, retry 1 failed (+1 min)
flow restore; flow wait-run 4                      # retry 2 (+2 min, doubled) succeeds
```

Observed (server scheduler, not a test clock):

| Time  | Trigger            | Result  | last_run after                                   |
|-------|--------------------|---------|--------------------------------------------------|
| 19:05 | Schedule           | Failed  | `retry_attempt 1 of 2, retry_at 19:06`           |
| 19:06 | Automatic retry 1  | Failed  | `retry_attempt 2 of 2, retry_at 19:08` (doubled) |
| 19:08 | Automatic retry 2  | Success | no retry waiting; orders 40 → 45, north bar up   |

Then the issue's own scenario, with retries running out and the owner
recovering by hand:

- `retries=1`, outage, `fire-in 1`. Schedule failed at 19:09, retry 1 failed
  at 19:10. The chain ended with no retry waiting, and the chip reads "Refresh
  failed" with the failed query.
- Restore and add 3 orders. In Settings → Refreshes, click **Retry refresh**
  (Playwright). The new run is "Refresh button · Success" and the page shows
  48 orders. Settings afterwards: `cron_schedule '9 19 * * *'` (kept).
- On `/d`, in the failed state, restore and add 2 orders, then click **Retry
  now** in the chip's panel. The chip goes to "Refreshing…" and then "Data as
  of 7:11 PM". Orders went 48 → 50 with **0 main-frame navigations**, so the
  charts reloaded in place. Repeated at 20:41 with retry 1 of 3 waiting:
  51 → 53, and the waiting retry was cleared.
- Two background refreshes fired at once got `200 started` and
  `409 dashboard.refresh_in_progress`. One fired 3 s later got `200`.

### Findings the loop surfaced (fixed)

**1. A source the connection sweep had taken down broke the refresh without
saying why.** After a backend restart, the same outage reported
`Revenue by region: StopIteration:` instead of the driver's error, and the
refresh was not retried. The cause:
- The connection-status sweep (`connection_status_sweep`, every 5 minutes)
  marks a shared connection, and its agent, inactive after 3 failed probes in
  a row.
- `construct_clients` then builds **no client and reports no error** for that
  connection, so the dashboard's code ran with an empty `ds_clients` and
  failed in a query.
- The query stage plus an unknown message meant no retry.
- Worse, once the source was back, every refresh kept failing until the next
  sweep reactivated it.

This affects any real outage longer than about 15 minutes. Now
`run_release_copies` probes a needed source whose shared connections are
marked down before it runs anything, the same probe the sweep runs
(`test_data_source_connection`, `persist=True`):
- If it answers, it is active again at once and the refresh runs.
- If it is still down, the run fails as a connection failure with the probe's
  reason, e.g. `Warehouse 721e: database file not found`, which is retried.

Live, a Refresh during the outage gave that clear message, and the Refresh
right after restoring succeeded (51 orders) without waiting for the sweep.
Tests: `test_a_source_the_sweep_took_down_is_probed_by_the_refresh_and_retried`
and `test_the_owners_refresh_brings_a_source_the_sweep_took_down_back_at_once`.
Both fail with the probe disabled.

**2. A SQLite outage was not classed as transient.** The first live outage was **not retried**. SQLite's client reports a missing
file at the *query* stage as `database file not found: …`, which matched no
transient pattern, so the stage rule treated it as a bad query. The fix adds
the "source isn't there right now" messages to the transient patterns:
`database file not found`, `No such file or directory`,
`Name or service not known`, `getaddrinfo`, `No route to host`,
`Max retries exceeded`, `Can't connect to`, and SSL EOF. Real driver messages
are now in the unit table.

Also fixed during the loop:

- **Duplicate retry jobs.** APScheduler keeps every `add_job` while the
  scheduler is not started yet, even with `replace_existing`.
  `register_job` now removes the old job first.
- **409 on a second Refresh right after the first.** The 10-second
  scheduled-run claim was refusing it. This was replaced with the
  history-row single flight described above.
- **Tooltip under the open panel.** The chip's tooltip stayed visible under
  the opened panel, so it was dropped; the panel says it all.

RTL: the chip, panel and settings were checked in `he`. Error text is wrapped
in `<bdi>`, so an English driver reason keeps its direction.
