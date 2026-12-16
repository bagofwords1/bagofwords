# Feedback Loop — "caching timeout should be configured per caching … currently it is set as env"

A cache (custom table, `ConnectionTable.kind='bow'`) refresh was stopped after
one process-wide limit: `BOW_CUSTOM_TABLE_MAX_SECONDS` (default 1,800 s). An
admin could not give one slow warehouse rollup a longer limit without raising
it for every cache in the deployment, and nothing in the product exposed it.
The claim validated here: the limit now resolves **per cache → organization
(AI settings) → deployment default**, and each level is enforced by a real
refresh.

The same change renames the feature to **Cache** in the UI and turns it on by
default.

## Root cause (validated)

- `backend/app/data_sources/fast/extractor.py:41` read
  `BOW_CUSTOM_TABLE_MAX_SECONDS` once at import into `DEFAULT_MAX_SECONDS`.
- Every enforcement point used that constant directly:
  `custom_query_service.py` `_limits` (loader deadline), `_within_limit` (the
  source-cancel watchdog), `_over_limit` (the error and retry decision) and
  `LOAD_RUN_BUDGET_SECONDS` (how long a chunked load runs before pausing).
- `fast/limits.py` already carried the organization's other cache limits
  (rows, GB, scan, requests) from AI settings to the client being extracted
  (`limits.of(client)`), but had no time limit. The table's `refresh_config`
  had no field for one.

## Loop A — deterministic reproduction (no external services)

```bash
cd backend
uv sync --frozen --extra dev
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"; mkdir -p db
uv run pytest -q tests/unit/test_custom_table_jobs.py -k "timeout" \
  tests/unit/test_cache_refresh_timeout.py
```

The `world` fixture drives the real `CustomQueryService` refresh job against
a real SQLite source; only the moment the source answers is faked (a "deaf"
source that never returns a row). The deployment default is patched to
3,600 s and one "minute" to 0.2 s (`fast_limits.MINUTE`), so only a cache's
or an organization's own timeout can end the run inside the test's wait.

On the code before this change (app stashed, tests kept, the `MINUTE` patch
made tolerant), both refreshes are still `running` when the test's 10 s
wait runs out:

```
FAILED test_a_caches_own_timeout_stops_its_refresh
E   AssertionError: [('running', None)]
FAILED test_the_organizations_timeout_applies_to_a_cache_without_its_own
E   AssertionError: [('running', None)]
```

## The fix

- `fast/limits.py`: new setting `custom_table_max_minutes` (1 to 1,440,
  in `OPTIONAL`: 0/empty means "not set"), `FastLimits.max_seconds`, and
  `refresh_seconds(limits, table_minutes, default_seconds)`, the single
  resolution order. `ENV_DEFAULT_SECONDS` keeps `BOW_CUSTOM_TABLE_MAX_SECONDS`
  as the deployment default.
- `fast/incremental.py`: `RefreshConfig.max_refresh_minutes` (validated to
  the same range, stored in `refresh_config` JSON, so no schema migration).
  It is deliberately **not** in `definition_hash`: editing the timeout never
  restarts a load.
- `custom_query_service.py`: `_Run.snapshot()` resolves `max_seconds` once
  per run; the loader deadline, watchdog, over-limit error and load-run budget
  all read it. The error names the limit as set ("30-minute limit").
- `organization_settings_schema.py`: the AI setting ships as `0` (server
  default), not 30, so the env var keeps working for organizations that never
  chose a value. (`FeatureConfig` turns `None` into `True`, hence 0.)
- Cache on by default: schema default `True`, and migration `cachedef01` moves
  a stored `False` (the old default every org got) to `True`, skipping locked
  entries, the same way `queryexec03` moved a default.
- UI: AI settings shows the timeout under Cache with an empty "Server default"
  field; the cache modal's Settings tab has "Stop a refresh after … minutes"
  with the organization's default as placeholder. "Custom table(s)" is
  "Cache" in en/es/he, including the `/agents/<id>/tables` header.

After the fix:

```
tests/unit/test_cache_refresh_timeout.py ............   (resolution, range, round-trip, hash)
tests/unit/test_custom_table_jobs.py ...                 (3 timeout tests, real refresh)
tests/unit/test_cache_default_on_migration.py ..
tests/e2e/rbac/test_custom_table_limits_api.py ..............
611 passed across the custom-table / incremental / limits / settings suites
```

## Loop B — live UI

`tools/agent/boot_stack.sh --dev`, `seed_org.py --demo`, onboarding dismissed
via `PUT /api/organization/onboarding`. In the browser: AI settings → Agent
capabilities → Cache → "Cache refresh timeout (minutes)" set to 45, page
reloaded, value still 45 (`GET /api/organization/settings` →
`custom_table_max_minutes.value == 45`). On `/agents/<id>/tables` → "+ Cache"
→ Settings, the timeout field's placeholder reads "Organization default
(45 min)". Screenshots: `media/pr/ai-lucid-ride-cwx73k/`.

## What this proves / regression notes

- A cache's own timeout and the organization's both stop a refresh whose
  source never answers, under a long deployment default; a cache's longer
  timeout outranks a shorter organization one.
- Existing tests that patch `extractor.DEFAULT_MAX_SECONDS` and
  `LOAD_RUN_BUDGET_SECONDS` keep working: an org that has not set the
  timeout still falls through to that constant, read at run time.
- Two existing range tests (`test_custom_table_limits.py`,
  `tests/e2e/rbac/test_custom_table_limits_api.py`) asserted every limit
  refuses 0/None. They now exempt `fast_limits.OPTIONAL`, where 0 clears
  the setting.
- Locale key drift between en/es/he (31/11 keys) predates this change and is
  unchanged by it.
