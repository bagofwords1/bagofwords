# Feedback Loop — "every viewer of a row-level-security dashboard waits minutes for their own queries"

> **Status: implemented (first step), measured 2026-12-04.** Plan 2 of 2,
> on top of Plan 1 (`2026-12-04-dashboard-per-tile-loading.md`). What was
> built, how it differs from the design below and the measured results are in
> **Results** at the end; the design sections are kept as written.

A dashboard on a per-user sign-in connection (e.g. Power BI with OBO over a
model with row-level security) must run its queries as each viewer: their
rows differ. With 30–50 s per query, every viewer pays that wait on their
first visit of the day. Plan 1 makes the wait bearable (tiles fill in one by
one). This plan removes it for the people who actually use the dashboard:
their results are computed **before** they arrive.

**Goal.** Each morning, inside a set window (default 08:00–09:00, organization
timezone), run the dashboard for everyone it is shared with who visited it in
the last *X* days (default 14). A pre-run result is fresh for *T* hours
(default 24). A viewer who opens the dashboard with a fresh result sees it
immediately, with no spinner. Everyone else falls back to Plan 1.

## Root cause (validated in code)

1. **Viewer results are only ever produced on a visit.** The only producers
   of `StepUserResult` for a viewer are their own run (`dashboard_runs.viewer_run`,
   `backend/app/services/dashboard_runs.py`; `filter_run`, `dashboard_runs.py:510`).
   The scheduled refresh runs as one identity only (`refresh_identity`,
   `backend/app/services/dashboard_refresh.py:347`), which on a per-user
   connection cannot produce other people's rows.
2. **We don't know who uses a dashboard.** Dashboard view counts store a
   pseudonymous `viewer_hash` by design (`backend/app/models/artifact_resource.py:62`,
   `artifact_views`); conversations have a per-person watermark
   (`backend/app/models/report_view.py`, `ReportView`) but dashboards do not.
3. **Enumerating "shared with" is unbounded.** A dashboard shared with a
   1,000-person group or the whole organization has 1,000 candidates; running
   all of them is not possible (see Capacity).

## Scope

Applies only when **both** hold:

- the dashboard runs as each viewer (`artifacts.shared_run_identity = 'viewer'`), and
- at least one of its release's sources is a per-user connection
  (`auth_policy = 'user_required'`, see `connection_identity.py:89`).

Otherwise the scheduled refresh already produces what every viewer sees, and
pre-running adds nothing.

## Settings

Organization defaults, overridable per dashboard (dashboard settings,
`dashboard_settings_service.py`). Copy in `locales/{en,es,he}.json`.

| Setting | Default | Notes |
|---|---|---|
| `prerun_enabled` | off | owner or admin turns it on per dashboard |
| `prerun_window_start` / `prerun_window_end` | 08:00 / 09:00 | organization timezone, as scheduled refreshes use |
| `prerun_visited_within_days` | 14 | 1–90 |
| `prerun_fresh_for_hours` | 24 | 1–168 |
| `prerun_max_people` | 200 | hard cap per run |
| `prerun_start_after_source_refresh` | off | start when the source's data refresh finishes (D6); the window start is then the earliest time, the window end still stops it |

Filter values: **defaults only**. Other filter combinations run on visit (Plan 1).

## Design

### D1. Record who visits

New table `dashboard_visits`: `(artifact_id, user_id)` unique,
`last_visited_at`, `visits_30d` (rolling, recomputed on bump). Bumped by the
page-open path for signed-in viewers (the call that already loads the
published dashboard, `dashboard_access.open_published`), at most once per user
per dashboard per 10 minutes. Purged by the retention job
(`backend/app/services/retention/purge.py`) after 90 days. Anonymous and embed
sessions are not recorded.

### D2. Who is pre-run

Start from visits, not from shares — it is bounded by real use and gives the
same answer:

1. `dashboard_visits` rows for the dashboard with
   `last_visited_at >= now - prerun_visited_within_days`.
2. Keep those who **can still open it now** (`dashboard_access` checks used by
   `open_published`; still in the organization; share not revoked).
3. Keep those with **a stored sign-in for every per-user connection** of the
   release (`user_data_source_credentials_service`). Whether the sign-in can
   still be renewed is only known when the job runs (D4).
4. Drop those whose default-filter result for every chart is already **fresh**
   (D5).
5. Order: notification subscribers (`artifact.notification_subscribers`)
   first, then `last_visited_at` desc, then `visits_30d` desc. Cut at
   `prerun_max_people`.

### D3. The morning run

- APScheduler cron job per enabled dashboard, id `dashboard_prerun_<id>`,
  registered at startup like `dashboard_refresh.register_all_jobs`, fired once
  across workers with `claim_scheduled_run`
  (`backend/app/core/scheduler.py:133`).
- At fire time: build the list (D2), enqueue Plan 1 jobs with
  `priority='background'`, one per (person, chart), default params, with
  dependency edges, tagged with a new `prerun_id`.
- New table `dashboard_prerun_runs`: `id`, `artifact_id`, `release_id`,
  `window_end_at`, `people_selected`, `people_completed`,
  `people_needs_signin`, `people_not_reached`, `status`, timings. Shown to the
  owner in dashboard settings ("Last pre-run: 140 of 160 people, 12 need to
  sign in, 8 not reached before 09:00").
- **Window end**: at `window_end_at`, this pre-run's `queued` jobs become
  `cancelled`; `running` ones finish. No retry outside the window.
- A new release published during the window supersedes queued jobs (Plan 1
  D2) and the pre-run stops; the next window picks up the new release.

### D4. Sign-in and authorization at run time

- Each job runs through Plan 1's runner, so `run_identity`, identity binds,
  RLS handling and `resolve_step_data` apply exactly as for an interactive
  run. Pre-running never widens what a person can see: it produces only the
  rows that person's own sign-in returns.
- If the person's sign-in cannot be renewed, the job ends `failed` with
  `credentials_required`; the person's other jobs in this pre-run are
  cancelled and counted in `people_needs_signin`. They see "connect your
  account" on their next visit, as today.
- `no_access` (provider refuses the person) ends that person's jobs the same
  way and is counted separately.
- Every pre-run writes one audit entry (`dashboard.prerun`, counts only, no
  user list), next to the existing `dashboard.viewer_run`.
- Admin control: an organization setting `allow_background_runs_with_user_signins`
  (default on). Running with a person's stored sign-in while they are not
  present is new; admins can turn it off org-wide.

### D5. Freshness

A viewer's result for a chart is **fresh** when both hold:

- `last_run_at >= now - prerun_fresh_for_hours`, and
- `last_run_at >= release.data_refreshed_at` (Plan 1 D4) and, when known, the
  source's own last data refresh (D6).

On open (Plan 1 page logic): fresh → shown, no job enqueued; stale → shown
with spinner, job enqueued; missing → placeholder, job enqueued.

### D6. Source data refresh time (optional per connector)

New optional client method `data_last_changed_at(object_ref) -> datetime | None`.
Power BI: the semantic model's latest completed refresh (refresh history of
the dataset; confirm the endpoint and required permission in Loop B). Other
connectors return `None` (unknown → rely on the freshness window only).
Used to (a) skip people whose result is newer than the data, and (b) with
`prerun_start_after_source_refresh`, start the pre-run when the morning data
refresh completes instead of at a fixed time.

### D7. Never starve interactive use

- Plan 1 runner already limits background jobs per worker (`N_background`,
  default 2).
- Per connection: a background job is claimed only while the connection's
  running queries (`query_executions`) are below
  `limit - prerun_reserved_slots` (new connection/org setting, default
  `ceil(limit / 3)`; with the default limit of 12 → background may use 8).
  Interactive jobs may use all 12.
- A 9:00 viewer who opens the dashboard while their pre-run job is still
  queued: their interactive enqueue for the same work **upgrades** the
  existing job to `interactive` (single flight, Plan 1 D1) instead of adding
  a second one.

## Capacity (why the selection and cap exist)

Tile-runs that fit in one window:

```
capacity = window_seconds × background_concurrency ÷ average_query_seconds
people   = capacity ÷ tiles_per_dashboard
```

| Window | Background concurrency | Avg query | Tiles | People covered |
|---|---|---|---|---|
| 60 min | 8 | 40 s | 12 | 60 |
| 60 min | 8 | 40 s | 6 | 120 |
| 120 min | 8 | 40 s | 12 | 120 |
| 60 min | 4 | 50 s | 12 | 24 |

For a 1,000-person organization with ~150 recent visitors on a 12-tile,
40 s dashboard, one hour covers ~60 people: the most important 60 by the D2
order. The settings page shows this estimate live, using the median query
time from the dashboard's own job history (Plan 1 `started_at` /
`finished_at`), and warns when selected people exceed capacity ("~150 people,
~60 fit in this window"). Levers for the owner: widen the window, reduce
tiles, reduce the visit window. Power BI load during the window is bounded by
background concurrency, not by headcount.

## Loop A — deterministic reproduction (no external services)

Environment per `.agents/skills/sandbox-feedback-loop/SKILL.md` (DevBox:
`bow-stack`, admin from `tools/agent/devbox_env.sh`). Time is frozen in unit
tests; the per-user connection is a stub client whose rows depend on the
signed-in user (simulates RLS) and whose queries take a controllable time;
the e2e leg uses the 1M-row Postgres source from Plan 1 with `pg_sleep` and a
per-user filter.

Seed (`tools/agent/dashboard_prerun_seed.py`): 1,000 users in one group the
dashboard is shared with; 150 with visits in the last 14 days, 30 with visits
older than that; 20 subscribers; 10 with revoked sign-ins; 5 removed from the
share after visiting; 12 tiles.

| File | What it proves |
|---|---|
| `backend/tests/unit/test_dashboard_prerun_selection.py` | exactly the eligible people are selected (visited within X, can open, has sign-in, not fresh); order subscribers → recent → frequent; cap applied; out-of-scope dashboards (run as creator, or no per-user source) select nobody |
| `backend/tests/unit/test_dashboard_prerun_window.py` | fires once across two processes (`claim_scheduled_run`); queued jobs cancelled at window end, running ones finish; new release mid-window stops it; organization timezone respected (incl. a DST change day) |
| `backend/tests/unit/test_dashboard_prerun_capacity.py` | background never exceeds `limit - reserved`; an interactive job is claimed ahead of background ones; an interactive request for queued pre-run work upgrades it instead of duplicating |
| `backend/tests/e2e/test_dashboard_prerun_rls.py` | each pre-run result holds only that person's rows (stub RLS); a revoked sign-in ends as `credentials_required` and is counted; nobody receives another person's rows through any read path (step read, export, render) |
| `backend/tests/e2e/test_dashboard_prerun_freshness.py` | a fresh result is served with no job enqueued; after `fresh_for_hours` or a data refresh it is stale and re-run on open |
| `tools/agent/dashboard_prerun_flow.mjs` | Playwright: trigger the pre-run, then open as a selected viewer → all tiles render with no spinner; open as a non-selected viewer → Plan 1 per-tile loading. ui-evidence screenshots of the settings summary and capacity warning |

**Before the change (expected FAIL):**

```bash
cd backend
uv run pytest tests/e2e/test_dashboard_prerun_freshness.py -q
# FAIL: a selected viewer has no StepUserResult before their first visit
uv run pytest tests/unit/test_dashboard_prerun_selection.py -q
# FAIL: no record of who visited a dashboard (only pseudonymous artifact_views)
```

**Durability checks (after the change, each must PASS):**

1. Restart the backend at 08:20 → running jobs re-queued by Plan 1's sweep,
   the pre-run continues, `dashboard_prerun_runs` counts stay consistent.
2. Two replicas → the cron fires once; both run background jobs; per-connection
   limit never exceeded.
3. A viewer opens at 08:30 while their jobs are queued → their tiles load
   first (upgraded to interactive), no duplicate queries in `query_executions`.

**Metrics recorded in the doc after implementation:**

| Metric | Target |
|---|---|
| Selected viewer, first open after the window | all tiles visible < 1 s, no spinner |
| People covered vs estimate | within 10% of the settings estimate |
| Interactive query wait during the window | no worse than outside it (p95) |
| Rows of another person served | 0 |

## Loop B — live confirmation (optional, real Power BI with RLS)

Two RLS users in a test tenant (`docs/feedback-loops/powerbi-obo-rls.md` for
the OBO setup; secrets via env vars only). Confirm: pre-run results differ per
user and match what each sees interactively; a sign-in renewed in the
background works after the access token expired; the refresh-history call
used by D6 and the permission it needs; real query durations for the capacity
estimate. Record the Microsoft-documented `executeQueries` limits in effect.

## The fix (implementation order)

1. `dashboard_visits` + bump on open + retention (D1).
2. Settings (org defaults + per-dashboard) and the capacity estimate in the UI.
3. Selection (D2) with unit tests.
4. Cron job, `dashboard_prerun_runs`, window end, release supersede (D3).
5. Background claim rules and interactive upgrade in Plan 1's runner (D7).
6. Freshness in `resolve_step_data` / the page (D5).
7. Optional `data_last_changed_at` for Power BI (D6).
8. Re-run Loop A; paste flipped outputs and metrics here; ui-evidence for the
   settings page.

## What this proves / regression notes

- Pre-running produces only rows a person's own sign-in returns; every
  existing withholding and export test passes unchanged.
- Dashboards out of scope (run as creator, shared-login sources) are
  untouched.
- Not in scope: pre-running non-default filter values; sharing one result
  between people.


## Results (measured 2026-12-04)

### What was built (and how it differs from the design above)

The UX was simplified to fit the three refresh modes the settings dialog
already has (Off / On a schedule / When opened) instead of a new set of
pre-run settings:

| Design above | Built |
|---|---|
| `prerun_enabled` per dashboard, own window start/end | **On a schedule** on a per-reader dashboard *is* the pre-run. A dashboard is per-reader when no chart can show the shared rows to a reader (`dashboard_prerun.per_reader` → `snapshot_shown_to_readers`, the rule Plan 1's refresh-on-open uses). The owner's shared refresh is not run for nobody. |
| Window 08:00–09:00 | The scheduled time starts it; charts still queued at the **next fire** (6 h when unknown, 15 min–12 h) are cancelled (`window_ended`). |
| `prerun_fresh_for_hours` | A chart the reader ran within the last hour is not run again (`FRESH_SECONDS`); results stay current until the next scheduled run. |
| `prerun_visited_within_days` | Built, per dashboard (1–90, default 14), picker in the dialog. |
| `prerun_max_people` | Organization setting `dashboard_prerun_max_people` (200); subscribers first, then most recent. |
| D4 org setting `allow_background_runs_with_user_signins` | `dashboard_prerun_with_user_signins` (on). Off: the schedule refreshes as before. |
| `dashboard_prerun_runs` table | One `dashboard_refresh_runs` row (trigger `schedule`) with `people_total`, `window_end_at`; ended by the run-job sweep (`dashboard_prerun.settle`). |
| D6 source refresh time | Not built. |
| D7 reserved slots per connection | Partly: background jobs use Plan 1's 2 background slots per worker; a reader who opens while their chart waits joins it and moves it to the interactive queue. No per-connection reservation. |
| Owner | The person whose rows are the snapshot is refreshed the usual way when they opened it recently; subscribers are told once the pre-run ends. |

Code: `backend/app/services/dashboard_prerun.py`, `backend/app/models/dashboard_visit.py`,
migration `prerun01`, hooks in `dashboard_refresh.scheduled_refresh`,
`dashboard_run_jobs.enqueue` (promotion) and `sweep` (settle), `GET /api/artifacts/{id}/prerun-estimate`,
the visit recorded by `GET /api/d/{id}`. UI: the box under the schedule in
`DashboardSettingsModal.vue`; "Updated for you · 17:17" in `DashboardRunProgress.vue`.

### Loop A

`backend/tests/e2e/dashboards/test_dashboard_prerun.py` (11 tests: visits, who
is prepared, owner, nobody, joining a waiting chart, window end, organization
off, shared dashboards untouched, cap, estimate, retry). Before the change:
**10 failed** (the 11th, the retry, was added after Loop B found the bug and
failed on the code before its fix). After: **11 passed**. With the neighbouring
suites (refresh, refresh history, run jobs, migrations/corpus, RBAC viewer
runs): **194 passed**; unit run jobs/cancellation/settings: **37 passed**.

```bash
cd backend
TESTING=true ENVIRONMENT=production uv run pytest tests/e2e/dashboards/test_dashboard_prerun.py -m e2e --db=sqlite -q
```

### Loop B — Power BI with row-level security (two tenant users)

`tools/agent/dashboard_tiles_pbi_seed.py` (9 charts, one ≈ 31 s), then
`tools/agent/dashboard_prerun_flow.py` (visit → schedule → fire → wait → open), 2 workers:

| Step | Result |
|---|---|
| Estimate in the dialog | 2 people · 9 charts each · about 2 min of queries |
| Pre-run | 2 people, 18 charts, all refreshed in 40 s (first chart started 0.5 s after the fire) |
| Rows | reader 1: US only (revenue 9,000); reader 2: EMEA only (4,600); `executed_as = viewer` |
| Open after the pre-run | 0 charts left to run, both readers; the page shows every chart at once and "Updated for you · 5:17 PM" |
| Open without a pre-run (same dashboard, results 2 h old) | "Updating 0 of 9 charts"; 31 s until the last chart |

| Settings (en) | Settings (he, RTL) |
|---|---|
| ![settings en](assets/dashboard-prerun/settings-en.png) | ![settings he](assets/dashboard-prerun/settings-he.png) |

| Reader opens without a pre-run | Reader opens after the pre-run |
|---|---|
| ![before](assets/dashboard-prerun/reader-before-prerun.png) | ![after](assets/dashboard-prerun/reader-after-prerun.png) |

### Found by Loop B and fixed

1. **A failed chart counted as refreshed.** The first live run reported
   18/18 while one of reader 2's charts had hit `Connection reset by peer`
   from Power BI: the run counted jobs that ended, not queries that worked.
   Now a chart counts when its result is a success, and — nobody waits on a
   pre-run — a failed chart is tried once more before the run is counted
   (never for a missing sign-in or no access). Test:
   `test_a_chart_that_fails_is_tried_once_more_and_then_counted_as_failed`.

### Not verified / follow-ups

- Sign-ins older than the access token's life: the sandbox users' tokens come
  from a password grant (renewed by the seed); a real "Sign in with Microsoft"
  sign-in renewed by its refresh token at 07:00 was not exercised.
- PostgreSQL as the app database; more than 2 people; D6; per-connection
  reservation for background work.

## Prepare on share (added 2026-12-06)

**Problem.** The scheduled pre-run only knows people who opened the dashboard
lately. Someone it was just shared with has never opened it, so their first
open still waited for every chart (34 s for the 9-chart Power BI dashboard).

**Change.** Sharing a per-reader dashboard with new people or groups, or
approving an access request, starts `dashboard_prerun.prepare_shared` in the
background for just the people it newly reaches (groups expanded; the person
sharing and the owner left out). Same rules as the schedule: can open it,
working saved sign-in, the organization's cap and setting, never on a
dashboard whose readers see the shared rows. An org-wide or public visibility
names nobody and prepares nobody. The run is one refresh-history row with
trigger `share` ("Shared"); subscribers are not emailed for it, and a share
with nobody to prepare leaves no row (only the `dashboard.prerun` audit).

**Loop.** `backend/tests/e2e/dashboards/test_dashboard_prerun_share.py`
(9 tests, 5 failed before the change); live:
`tools/agent/dashboard_share_prerun_flow.py` (forget the readers, share,
wait, open; `--off` for the before).

| Live (Power BI, RLS, 9 charts) | Pre-run off | Prepare on share |
|---|---|---|
| First open: charts left to run | 9 | **0** |
| First open: until the last chart is current | 34 s | **0.1 s** |
| Share answered in | 0.1 s | 0.1 s (the pre-run is in the background) |
| Pre-run of 2 readers × 9 charts | — | 40 s, 18 / 18 |
| Newly shared readers with a working sign-in | — | 2 of 3 (the third, with no Power BI sign-in, skipped as `no_sign_in`) |

A reader without a sign-in is not slower than before: their open answers in
about 1 s with "Connect your account to see the data behind this query" on
each chart, so no new UI was needed for them.

| English | Hebrew |
|---|---|
| ![share history en](assets/dashboard-prerun/share-history-en.png) | ![share history he](assets/dashboard-prerun/share-history-he.png) |
