# AppDynamics: EUM discovery through the Controller, and optional Analytics (ADQL)

**Scenario:** "Show traffic for every web and mobile app without a hand-maintained list."
**Evidence level:** synthetic only. Every check below ran against strict fakes and a
loopback simulator. No live Controller or Events Service was contacted (Loop B was not run).

## What changed

Two independent capabilities on the AppDynamics connector. Each works when the other is
unavailable or switched off.

| | Change 1 — EUM discovery | Change 2 — Analytics (ADQL) |
|---|---|---|
| New query type | `eum_applications` (+ `eum_discovery_status`) | `adql` |
| New settings | none required; `eum_discovery` (Advanced, default on) turns it off | `analytics_enabled` (default off), `events_service_url`, `analytics_account_name`, credential `analytics_api_key` |
| Upstream calls | ≤ 3 read-only Controller GETs with the connection's own login (Basic or OAuth) | one `POST /events/query` per query, own pinned session, own headers |
| Code | `backend/app/data_sources/clients/appdynamics_eum.py` | `backend/app/data_sources/clients/appdynamics_events.py` |

Wiring for both is in `appdynamics_client.py`; the key-handling rules are in
`connection_service.py` (`_rebind_appdynamics_analytics_key`, `_require_appdynamics_analytics`).

### Behaviour worth knowing

- `applications` is unchanged. Mobile rows in `eum_applications` carry the **parent**
  `controller_application_id` (what metric queries need) plus `mobile_app_id` for the child.
- Discovery is cached 30 s per client (one connection + identity), dropped on refresh, and
  failures are never cached. A partial inventory is returned with a per-capability status
  (`ok / empty / partial / denied / unsupported / malformed / unavailable / disabled`).
- An incomplete inventory never looks complete: every row carries `coverage`
  (`complete` / `partial`), and each part that was not read in full has its own
  `kind='coverage_gap'` row (first, so a row limit cannot hide it) — also when there are no
  app rows at all. A missing collection is `malformed`, not `empty`; entries without a
  usable ID make their part `partial` (or `malformed` when none could be read).
- A row limit that leaves apps out is a gap too: the first row is a `coverage_gap` named
  `row_limit` (`discovery_status='truncated'`) that says what `limit` fits them all,
  coverage is `partial`, and `total_apps` on every row is the size of the inventory. An
  inventory that exactly fits the limit stays `complete`.
- ADQL: one `SELECT` statement (any event type the account has; an unknown type or a malformed `FROM` is the Events Service's error), no `;`, no `SINCE/UNTIL`
  (the window comes from `start_time`/`end_time`, max 90 days), limit ≤ 1,000 (the Events API's
  ceiling for a single query; a full page is reported as possibly cut short), response
  ≤ 32 MiB, redirects refused, no retry. Errors surface as categories
  (`authentication`, `authorization`, `rate_limited`, `unavailable`, `redirect`, `too_large`,
  `invalid_query`, `malformed`, `query_error`), never upstream bodies.
- The Analytics key follows its destination:
  - Events Service origin (scheme, host, port) changed → the saved key must be entered again
    (400 naming the field); members' own keys for that connection are dropped.
  - Analytics turned off → the shared key is removed; Controller credentials are untouched.
  - Setup and edits are strict: Analytics on and not working (no key on shared
    credentials, wrong key, incomplete settings) → test and save are refused, with
    `connectivity: true` so the Controller result is still reported.
  - Ongoing health follows the Controller only: the health check of a saved connection
    reports a failing Analytics in `capabilities.analytics` and in the message, and never
    counts it as a failed probe, so an Events Service outage cannot deactivate the connection.
  - Test Connection on the edit form (the saved connection plus unsaved settings) is a
    rehearsal of Save: it is as strict as Save, and its result is never recorded as the
    saved connection's health.
  - Per-user connection: each member's stored credentials replace the shared ones entirely,
    so a member without a key gets `analytics: no_key` and no Events request is made.

## Gates — observed

| Gate | Baseline (before) | Observed (after) |
|---|---|---|
| A1 capability probe | `PASS existing APM inventory` / `FAIL missing query types: eum_applications, adql` | all three `PASS` |
| A2 unit regression (`test_appdynamics_client.py`, `test_appdynamics_eum.py`, `test_appdynamics_adql.py`) | 124 failed, 41 passed (failures are capability errors, not import errors) | 174 passed |
| A3 route-level (`tests/e2e/test_appdynamics_connection.py`, 13 tests) | file did not exist | 13 passed |
| Mutation: `_rebind_appdynamics_analytics_key` made a no-op | — | lifecycle + per-member tests fail |
| Mutation: strict Analytics rule for setup/edits made a no-op (before review) | — | missing-key + lifecycle tests fail |
| Mutation: client fails the probe on an Analytics error (the pre-review behaviour) | — | the outage e2e test fails |
| Review regression tests run against the pre-review clients | — | 11 fail (coverage, limit, health) |
| Mutation: edit-form Test treated as a plain health check (the behaviour before the second review) | — | the edit-flow e2e test fails (Test passes a key Save refuses) |
| Read-only guard + egress matrix (`test_client_classification.py`, `test_connector_egress.py`) | 2 failures (QVD line citation; trino rows missing from the matrix) | the same 2 failures, nothing new; the new `appdynamics_events` rows pass |
| UI evidence | `media/pr/appdynamics-eum-adql/before-form-{en,es,he}.png` | `after-*.png` (default, Analytics on in en/es/he, keyboard focus, narrow en/he) and `flow-connect-with-analytics.gif` |

The e2e lifecycle covers create → test → save → reopen → rotate key → mask refused →
move Events Service → disable → reconnect, for both sign-in methods on the Controller-only
path, and asserts after every test that the simulator saw no request it does not know.

Run them:

```bash
cd backend && TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db \
  .venv/bin/python -m pytest -q --db=sqlite tests/unit/test_appdynamics_client.py \
  tests/unit/test_appdynamics_eum.py tests/unit/test_appdynamics_adql.py
```

```bash
cd backend && TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db \
  .venv/bin/python -m pytest -q --db=sqlite -m e2e tests/e2e/test_appdynamics_connection.py
```

Simulator for manual UI work: `tools/appdynamics/mock_synthetic.py` (`serve(Sim())` returns a
Controller server and a separate Events server; it never forwards anywhere).

## Not verified

- **Loop B (live compatibility) was not run.** The `restui` routes, their response shapes,
  whether they accept Basic/OAuth API credentials without a UI session, the Events Service
  v2 response layout, and the ADQL field names in the catalog are taken from the plan and
  modelled in the simulator. Treat them as assumptions until one real Controller confirms.
- **Agent acceptance prompts were not run against an LLM.** Parity is covered only at the
  client level (a scripted walk that browses `eum_applications` and sums metric rows gives
  the same totals as known-ID queries; 1,440, not the double-counted 1,860).
- **Edit-mode form in a browser.** Create was driven end to end in the browser; the edit
  path (toggle Analytics on a saved connection, rotate the key) is covered through the API
  in the e2e test but the form's auto-unlock of credentials was not exercised in a browser.
- The member credential modal shows "Analytics API Key" as an optional field even when the
  connection has Analytics off (the modal has no access to the connection's settings).
- After a successful create, the modal shows indexing progress; the per-capability counts
  (Browser, Mobile, Analytics) appear in the Test Connection message on a saved connection.

## Found along the way (not changed here)

- An edit made while the previous edit's reindex is still running joins that run
  (`ConnectionIndexingService.start` returns the active run), so the catalog can lag one
  edit behind until the next reindex. For this change it means Analytics tables can stay
  listed briefly after disabling; queries against them are refused regardless. The e2e test
  waits for indexing between edits.

## Rollback (no connection needs recreating)

| To undo | Do |
|---|---|
| EUM discovery on one connection | set `eum_discovery` off (Advanced) — no `restui` calls are made |
| Analytics on one connection | turn `Enable Analytics (ADQL)` off — key removed, catalog entries drop on reindex |
| The whole change | revert the commits; the extra config keys and credential field are ignored by the previous client (constructor arguments are filtered by signature) |
