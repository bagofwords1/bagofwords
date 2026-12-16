# Power BI scheduled dashboard refresh with Claude Haiku 5.5

The test checks whether the creator and two concurrent viewers get the expected Power BI data after a scheduled refresh and measures how long it takes to retrieve all three charts. The local BOW backend and frontend run the upstream `main` revision `caf4c402fd99c396170c5269c650f03fc93aa10d`. The backend uses a dedicated SQLite database, a single worker, and subprocess isolation with the macOS-compatible sandbox setting.

## Fixtures

- Three Power BI Import models contain synthetic sales transactions. The shared baseline and first RLS model each contain 1 million rows. The second RLS model contains 2 million rows. Each of the four regions has one quarter of the rows.
- The creator published the BOW dashboard and can see all regions. Reader A has Build and belongs to `USOnly`. Reader B has Build and belongs to `EMEAOnly`. The viewer dashboards query Power BI with each viewer’s own Entra delegated token. The shared baseline uses a service principal and one shared snapshot.
- BOW authored the 2-million-row dashboard through the normal completion API using Anthropic’s `claude-haiku-5-5`. Its query declarations and layout have date range, region, and product category controls. The three prepared comparison dashboards use the same Power BI measures and chart groupings.

## Query filter reproduction

1. Create and publish a dashboard with three saved DAX queries over the synthetic Power BI sales model. Declare the same date range, region, and category inputs on each query.
2. Request `2024-02-01` through `2024-02-01`, `US`, and `Hardware` from each published query. On the original generated query code, all three returned `AttributeError: 'str' object has no attribute 'year'`. The generated code treated the date helper’s ISO strings as `date` objects. The totals query also composed `TREATAS` table expressions as Boolean predicates.
3. Use BOW’s query editor to canonicalize dates, validate the two enumerated inputs, and use valid DAX filter tables. Republish. All three queries returned **114 synthetic rows** for that case. The dashboard layout and bindings were reused.

The scheduler invokes `backend/app/services/dashboard_refresh.py:480` to prepare recently visited readers and refresh the creator’s snapshot. `backend/app/services/dashboard_prerun.py:279` builds the per-reader work. `backend/app/routes/run_jobs.py:137` handles the reader’s open, which queues work only for charts without a fresh result.

## Measurement

The deterministic regression runs through BOW’s published dashboard API with a synthetic data source. For a live Power BI rerun, use the published dashboards, an isolated test workspace, and three test identities. The existing `tools/agent/dashboard_prerun_flow.py` exercises the visit, schedule, and reopen sequence using local credentials supplied through the environment.

```sh
cd backend
TESTING=true ENVIRONMENT=production uv run pytest tests/e2e/dashboards/test_dashboard_prerun.py --db=sqlite -q
```

Each timed open includes the dashboard metadata and all chart data requests. An expired viewer open additionally includes enqueuing, polling at 200 ms intervals, and fetching the completed chart payloads. Authentication is performed before timing. The creator and two viewers open concurrently. The script ages cached results only on the selected test dashboard and uses the real scheduler to fire a temporary cron entry. It then clears that entry. The data-ready measurement excludes browser rendering and represents three queries over a large model, with two simultaneous viewers.

## Results

Median milliseconds until all chart data was available. Each viewer median uses six observations across two users and three trials. Each creator median uses three observations.

| Dashboard | Viewer with expired results | Viewer repeat open | Viewer after pre-run | Creator after schedule |
|---|---:|---:|---:|---:|
| Haiku 5.5, 2M RLS | 1,184 | 144 | 148 | 88 |
| Prepared 1M shared baseline | 104 | 106 | 230 | 256 |
| Prepared 1M RLS | 1,452 | 130 | 138 | 93 |
| Prepared 2M RLS | 1,056 | 128 | 151 | 109 |

On the Haiku dashboard, all three creator refreshes succeeded in 546–819 ms. Each pre-run completed six chart jobs, three per viewer, with the viewer recorded as the credential identity for every job. The pre-run history settled in 2.14–3.28 seconds. Both viewers queued three chart jobs per expired open and zero afterward. The creator consistently received 2 million rows. Reader A received 500,000 US rows and Reader B received 500,000 EMEA rows with the default filters. The shared baseline queued no viewer work and served its shared snapshot.

Chrome rendered the Haiku dashboard. Selecting US changed the creator’s total from 2 million to 500,000, and Reset restored 2 million.

## Saved filters can revert when the creator refresh overlaps the pre-run

Reader A saved a US Hardware selection for February 1, 2024. Reader B saved an EMEA Software selection for February 3, 2024. Each selection produced 114 rows per chart before the schedule. Requests for the opposite region returned no rows for both readers. After the first scheduled fire, Reader B kept all three selections. Reader A received 500,000 rows on two charts and 114 on the remaining chart. All of Reader A’s results still contained US rows only. Run history reported six successful viewer jobs and reopening queued zero new jobs. Both viewers kept their selections on the second trial, so the failure is intermittent.

The two jobs that returned default values started about 260 ms after the creator’s refresh committed. The job that kept its filters started about 480 ms before that commit. The schedule starts reader jobs and then runs the creator’s refresh in `backend/app/services/dashboard_refresh.py`. The creator’s write marks older viewer results stale. On the baseline, `backend/app/services/dashboard_runs.py` only reused parameters from results whose `stale_at` was null, so a late job could fall back to the release defaults. The viewer identity and Power BI RLS remained enforced.

One cleanup request encountered a SQLite lock deleting the APScheduler job after BOW had cleared the schedule field. The harness now retries cleanup and verifies both records. The timing table uses the completed default-filter trials, which had no schedule retries.

## Local fix and verification

The scheduler, dashboard open, and manual refresh now capture each chart’s input values and use their fingerprint when deciding whether a cached result is fresh. A viewer’s explicit selection carries a separate timestamp, so refreshing data or completing an older job cannot change the selection. Failed pre-runs retry the same inputs.

On unpatched `main`, `test_reader_filters_survive_the_owner_refresh_before_the_queued_charts_run` failed with `all` in place of the reader’s chosen `west`. The fixed test also changes the reader’s choice while the original job is queued. It verifies the new selection stays current and that the older result is available only by its own fingerprint. The focused dashboard suites passed **31 tests** on SQLite. The viewer input and hydration unit suites passed.

The live Haiku dashboard was rerun with the same 2-million-row Power BI model. The median over six viewer opens was **1,217 ms** with expired results, **134 ms** on repeat open, and **171 ms** after the scheduled pre-run. All six scheduled opens queued zero new chart jobs. Each schedule refreshed the creator and completed three jobs per viewer with their own delegated credentials.

The saved-filter rerun reproduced the ordering that originally failed. Two reader jobs started after the creator’s refresh completed, and all six carried the values captured at enqueue. Both viewers reopened with **114 rows on every tile**, their expected sales totals, and zero new jobs. Opposite-region requests still returned no rows. In Chrome both viewers reopened with their own date, region and category. Reader B’s manual Run showed Updating while keeping the matching 114 rows, then completed with the same filters and result.

The temporary schedules and scheduler jobs were cleared. The local stack used SQLite on macOS. PostgreSQL and production deployment were outside this run.

## Review follow-up

The original fix cleared rows while trying to match raw client inputs against normalized server values. A failed filter returned an error but left the tiles at zero, and the first value in a shared control could hide a chart published with another value. The queued run path also needed the same membership restriction as the direct filter handler. A pending input row could displace the published inputs, and the worker and queue could disagree on the key for a required-input wait.

```sh
cd backend
TESTING=true ENVIRONMENT=production uv run pytest --db=sqlite -q \
  tests/e2e/dashboards/test_dashboard_prerun.py \
  tests/e2e/dashboards/test_dashboard_run_jobs.py \
  tests/e2e/dashboards/test_dashboard_settings.py \
  tests/e2e/dashboards/test_dashboard_queries_with_steps.py \
  tests/e2e/dashboards/test_dashboard_data.py \
  tests/unit/test_dashboard_settings.py
cd ../frontend
node --test tests/unit/sharedDashboardDataNoCopies.mjs tests/unit/viewerInput.mjs \
  tests/unit/viewerRunHydration.mjs
```

The regressions initially reproduced empty charts after a failed filter, hidden alternate published values, a lost shared snapshot, and missing published inputs after an input wait. The view now keeps the prior rows visible during a filter request and marks failed charts explicitly. It uses the server’s fingerprint for the selected result, preserves per-chart published values, and uses the saved per-chart inputs on queued opens and refreshes. The backend shares the membership guard, keeps the copied step’s freshness timestamp even without its query link, and gives required-input waits a consistent cache key. The settings response uses seven days for an unset lookback.

### 2M Power BI rerun after review

Median milliseconds until all three chart payloads were available, excluding browser rendering. Each column uses six viewer opens, with two viewers opening concurrently in each of three trials.

| Viewer open | Before the original fix, default filters | Previous PR, default filters | After review, default filters | After review, saved filters |
|---|---:|---:|---:|---:|
| Expired results | 1,184 | 1,217 | 921 | 880 |
| Repeat open | 144 | 134 | 105 | 141 |
| After the scheduled pre-run | 148 | 171 | 292 | 133 |

With saved filters, the median scheduled open was **85% faster** than an open with expired results. With default filters it was **68% faster** in this rerun. In each saved-filter trial the creator got 2 million rows on each chart. Both viewers got their own expected 114 rows on each chart and queued zero work after the pre-run. Both opposite-region checks returned zero rows. Every scheduled trial completed six reader jobs under their own delegated sign-ins, and the temporary schedules were removed.
