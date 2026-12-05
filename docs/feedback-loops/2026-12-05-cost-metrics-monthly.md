# Feedback Loop — "admin API to show monthly cost/tokens per model and total"

Admins (and billing scripts using an API key) need LLM spend **per month, per
model, plus the total**. `GET /api/console/metrics/cost` already returned
per-model totals and an org-wide **daily** series for a date range. It had no
month buckets and no per-model series, so a month × model table meant pulling
daily data and re-aggregating it client-side. The claim validated here: the
endpoint now takes `granularity=month` and `item_series=true`. Its series are
dense and reconcile exactly with the headline totals, and default requests
are unchanged.

## Gap (validated)

- `backend/app/services/console_service.py` — `get_cost_metrics` always
  bucketed `timeseries` per UTC day (`created_at.date()`), with a dense
  day-by-day loop. There was no other granularity.
- `_cost_breakdown` grouped only by `(key, provider_type)`. Items carried
  totals only, with no time dimension.
- `backend/app/routes/console.py` — the route accepted only `group_by` plus
  the shared `MetricsQueryParams`. Unknown params such as `granularity=month`
  were silently ignored, so callers got daily data without noticing.

## Contract

| Param | Values | Effect |
|---|---|---|
| `granularity` | `day` (default) \| `month` | Bucket size of `timeseries` and of each item's `series`. Keys are `YYYY-MM-DD` or `YYYY-MM`, in UTC. Other values → **422**. |
| `item_series` | `false` (default) \| `true` | Adds a dense `series` to every `items[]` row, on the same periods as `timeseries`. |

- Series are **dense**: every period in `[start_date, end_date]` is present,
  and empty ones are 0. A range that starts or ends mid-month yields partial
  first and last months, holding only the in-range days.
- Each point now also carries `calls`. The response carries `granularity`.
- **Reconciliation:** Σ `timeseries` = headline totals (cost, tokens, calls).
  For each item, Σ `series` = that item's totals. For each period, Σ items =
  `timeseries`. This holds for `model` / `provider` / `scope` / `user`.
  `data_source` / `group` fan out by design (see the `get_cost_metrics`
  docstring), so their per-period item sums can exceed the total.
- Tokens use the same cache-safe accounting as the rest of the console.
  Anthropic cache tokens are added once. OpenAI cache reads are already
  inside `prompt_tokens`, so they are not added again.
- Auth is unchanged: `console_scope` (org admins see the whole org, agent
  managers see their own agents, plain members get 403), plus the
  `cost_dashboard` enterprise feature. API keys (`X-API-Key`) work.

## Loop A — deterministic reproduction (no external services)

`backend/tests/e2e/rbac/test_cost_metrics_granularity.py` goes through the
real HTTP route with `test_client`. It seeds usage rows directly, because no
public API writes usage without a real LLM. The rows span Sep and Nov 2026,
leave Oct empty, sit at month edges (`09-30 23:59:30`, `11-01 00:00:05`),
and include one out-of-range Dec row.

```bash
cd backend
uv sync --frozen --extra dev
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/e2e/rbac/test_cost_metrics_granularity.py -m e2e --db=sqlite -q
```

**Before the change** (the same tests against unchanged code):

```
8 failed, 1 passed
E   KeyError: 'granularity'                         (x4)
E   KeyError: 'series'                              (x2)
E   AssertionError: assert ['2026-09-15', ...] == ['2026-09', '2026-10', '2026-11']   # month ignored → daily
E   assert 200 == 422                               # granularity=week silently accepted
```

(The one pass is `test_plain_member_cannot_read_monthly_cost`, the existing
403 gate.)

**After:**

```
9 passed in 7.80s          # --db=sqlite
28 passed in 109.84s       # + test_cost_metrics_attribution.py + test_rbac_console_scope.py, --db=external on Postgres 16
```

For the Postgres leg without Docker, start a throwaway local cluster (as
root):

```bash
D=/var/tmp/bowpg; mkdir -p $D && chown postgres $D
su postgres -c "/usr/lib/postgresql/16/bin/initdb -D $D/data -A trust -U postgres"
su postgres -c "/usr/lib/postgresql/16/bin/pg_ctl -D $D/data -o '-p 55432 -k $D' -l $D/log start"
psql -h 127.0.0.1 -p 55432 -U postgres -c "create database bow_test"
TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:55432/bow_test \
  uv run pytest tests/e2e/rbac/test_cost_metrics_granularity.py -m e2e --db=external -q
```

That run matters because the per-item series groups by `date(created_at)`.
SQLite returns a `'YYYY-MM-DD'` string and Postgres returns a `date`, and
both are normalised by `_cost_period_of`.

## Loop B — live backend over HTTP with an API key

This runs the real backend (`main:app` under uvicorn) against a migrated
SQLite DB. The cost endpoint is license-gated, so
`serve_with_test_license.py` (next to this doc) swaps in the test-suite
license key from `tests/e2e/test_scim.py` before importing the app.
Throwaway sandboxes only.

```bash
cd backend
export TESTING=true ENVIRONMENT=production BOW_DATABASE_URL=sqlite:///db/agent.db TEST_DATABASE_URL=sqlite:///db/agent.db
rm -f db/agent.db && uv run alembic upgrade head
setsid uv run python ../docs/feedback-loops/2026-12-05-cost-metrics-monthly/serve_with_test_license.py > /tmp/bow-agent/backend.log 2>&1 &
uv run python ../tools/agent/seed_org.py > /tmp/seed.json          # admin + org through the real API
ORG=$(python3 -c "import json;print(json.load(open('/tmp/seed.json'))['organization']['id'])")
python3 ../docs/feedback-loops/2026-12-05-cost-metrics-monthly/seed_usage.py db/agent.db $ORG
JWT=$(curl -s -X POST localhost:8000/api/auth/jwt/login -d "username=$BOW_EMAIL&password=$BOW_PASSWORD" | jq -r .access_token)
KEY=$(curl -s -X POST localhost:8000/api/api_keys -H "Authorization: Bearer $JWT" -H "X-Organization-Id: $ORG" \
        -H 'Content-Type: application/json' -d '{"name":"billing-export"}' | jq -r .key)
curl -s "localhost:8000/api/console/metrics/cost?group_by=model&granularity=month&item_series=true&start_date=2026-09-01T00:00:00&end_date=2026-11-30T00:00:00" \
  -H "X-API-Key: $KEY" -H "X-Organization-Id: $ORG"
```

(`seed_org.py` defaults to the sandbox admin `admin@example.com`. Export
`BOW_EMAIL`/`BOW_PASSWORD` to match.)

Observed (summarised from the JSON):

```
granularity: month  total_cost_usd: 0.1004  total_tokens: 16150  calls: 5
timeseries: [('2026-09', 0.073, 11700, 2), ('2026-10', 0.0, 0, 0), ('2026-11', 0.0274, 4450, 3)]
  Claude Sonnet 4.5  total=0.059   [('2026-09', 0.042, 6000), ('2026-10', 0.0, 0), ('2026-11', 0.017, 1700)]
  GPT-5              total=0.0414  [('2026-09', 0.031, 5700), ('2026-10', 0.0, 0), ('2026-11', 0.0104, 2750)]

default (no params)          -> granularity day, 30 points, first 2026-11-01, item series [None, None]
granularity=week             -> HTTP 422
group_by=provider, full 2026 -> 12 months; spend only in 2026-09, 2026-11, 2026-12
```

The December row ($9.00) is absent from the Sep–Nov query and appears in the
full-year one. The Claude Sep tokens (1200+300+4000+500 = 6000) include cache
reads and writes. The GPT Sep tokens (5000+700 = 5700) do not add its 3000
cache reads, which are already inside `prompt_tokens`.

## The change

- `backend/app/schemas/console_schema.py`:
  - `CostTimeSeriesPoint.calls`
  - `CostBreakdownItem.series` (optional)
  - `CostMetrics.granularity`
- `backend/app/routes/console.py`: `granularity: Literal["day","month"]` and
  `item_series: bool` query params on `/console/metrics/cost`.
- `backend/app/services/console_service.py`:
  - `get_cost_metrics` builds the period list once (`_cost_period_keys`) and
    buckets rows by period.
  - With `item_series`, `_cost_breakdown` also groups by `date(created_at)`
    and folds days into periods.
  - `_dense_cost_series` emits dense points for both.
  - The existing ~400-point safety cap now applies to both granularities.

## What this proves / regression notes

- The month × model table needed for billing comes from one call. It
  reconciles to the cent with the totals the cost dashboard already shows.
- The existing callers are unaffected: the cost page
  (`frontend/pages/monitoring/cost.vue`), `test_cost_metrics_attribution.py`
  and `test_rbac_console_scope.py` all pass on SQLite and Postgres. Response
  changes are additive only.
- Months are UTC, like the existing daily buckets. Org timezones are not
  applied, which matches the rest of the console.
- A day-granularity range over ~400 days is still truncated by the safety cap
  (pre-existing behavior). Use `granularity=month` for long ranges.
