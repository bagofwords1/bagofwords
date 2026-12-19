# Feedback Loop — Power BI: more item-shared models than the probe cap

Live validation of PR #2221 against the real `bow14.onmicrosoft.com` tenant,
run 2026-12-19 in a cloud sandbox (branch `fix/powerbi-probe-limit` at
`cd3ec109`).

The claim under test: a user whose models are shared to them item-level (no
workspace role, the RLS setup) gets every model they can query into their own
catalog, even when the catalog knows more such models than the old cap of 60
probes; a refresh someone waits on stays fast and capped; nothing a run did not
check is revoked; the user's `executeQueries` budget (Microsoft: 120 requests
per minute per user, shared with their own queries) is respected; and nothing
is sent with a token that is about to expire.

## Why the loop is live

The premise is Power BI's own behaviour: item-shared models are invisible to
`GET /groups`, the tenant-level probe is the only way to find them, and the
rate limit is the tenant's. Loop A (`backend/tests/unit/test_powerbi_item_level_access.py`,
`backend/tests/e2e/test_powerbi_probe_cap_personal_catalog.py`) pins each
behaviour with a faked api.powerbi.com; this loop checks the same behaviour
against the real one.

## Tenant layout (measured, not assumed)

The service principal sees 4 workspaces, 16 models. demo2 holds a role in 2
workspaces (9 models, all listed for them), and reaches 5 more item-level
only: `rls_sales`, `Sales baseline 1M`, `Sales RLS 1M`, `Sales RLS 2M`,
`shared_orders` (tenant-level probe 200). `geo` and `bow_bench_open` are not
shared with them (404). demo1 reaches nothing item-level (control).

There are nowhere near 60 item-shared models in the tenant, and creating dozens
in it would be invasive. Instead the catalog is **padded with models Power BI
no longer has** (random dataset ids): the real API answers each probe with
404, so every probe is a real request against the real rate limit. Nothing is
written to the tenant.

## Setup

Secrets only in an env file outside the repo, never in a command line or log:

```bash
# pbi.env (outside the repo, chmod 600)
PBI_TENANT_ID=…  PBI_CLIENT_ID=…  PBI_CLIENT_SECRET=…
PBI_MEMBER_UPN=demo2@bow14.onmicrosoft.com  PBI_DEMO_PASSWORD=…
BOW_ENCRYPTION_KEY=<a fixed Fernet key>

cd backend && uv sync --frozen --extra dev && mkdir -p db
set -a; . /path/to/pbi.env; set +a
```

The hosted Microsoft login cannot render in the sandbox, so the delegated
token comes from a password grant: the same token the "Sign in with
Microsoft" callback stores (as in `powerbi-obo-rls.md`).

## Loop B1 — client level (`PowerBIClient.get_schemas`, real API)

```bash
BOW_DATABASE_URL=sqlite:///db/app.db uv run python \
  ../tools/agent/live_powerbi_probe_pacing_client.py <scenario>      # PAD=93 by default
```

Catalog: the 16 real models + 93 padded; 100 of them are unlisted for demo2.
A minute's pause between runs, so each starts with the user's budget full.

| Scenario | Probes sent | Result | Busiest minute | 429s | Time |
|---|---|---|---|---|---|
| `background` (tracked run, paced) | **100** (5×200, 95×404) | all 5 item-shared published, no padded one, complete | **100** | 0 | 64 s |
| `waited` (no tracked run, capped) | 60, random window | 40 unprobed, kept; complete | 60 | 0 | **4 s** |
| `forced` (background + force refresh) | 100 probes + 14 live reads | 9 listed + 5 item-shared read live, 0 diagnostics | 100 | 0 | 82 s |
| `near_expiry`, LEFT=340 (deadline 40 s ahead) | 77, last at 39.5 s | 23 unprobed (kept); all 5 item-shared published | 77 | 0 | 40 s |
| `near_expiry`, LEFT=310 (deadline 10 s ahead) | 47, paced | 53 unprobed (kept) | 47 | 0 | 9 s |
| `near_expiry`, LEFT=20 (past the expiry cut-off) | **0** | all 100 unprobed (kept), nothing sent | 0 | 0 | 3 s |

`near_expiry` sends real requests; only the client's notion of "how long the
token has left" is shifted (`PowerBIClient._probe_wallclock`).

## Loop B2 — through the product (API, overlay)

```bash
uv run python ../tools/agent/live_powerbi_probe_pacing.py serve &     # backend :8000, own SQLite
uv run python ../tools/agent/live_powerbi_probe_pacing.py setup       # --pad 93
uv run python ../tools/agent/live_powerbi_probe_pacing.py refresh --background
uv run python ../tools/agent/live_powerbi_probe_pacing.py refresh     # repeat
```

`setup` creates the admin and a member, a Power BI agent with "Require user
authentication" (service principal for the shared catalog, indexed by an admin
Reindex: 10 real models, 75 tables), signs the member in as demo2, and pads the
catalog with 93 retired models. `refresh` calls
`POST /api/connections/{id}/my-schema/refresh` as the member and reads their
overlay. `serve` records every `executeQueries` attempt at the HTTP layer
(time, kind, status only).

| Run | Job | Member's accessible models | Retired admitted | Revoked | executeQueries | Busiest minute | Time |
|---|---|---|---|---|---|---|---|
| background (Reindex) | completed | **11**: 9 listed + `Sales baseline 1M` + `shared_orders` | 0 | 0 | 98 probes (4×200, 94×404) + 11 reads | **100** | 73 s |
| waited #1 | 200 | 11 (one item-shared model not in the random 60: kept) | 0 | 0 | 61 probes + 10 reads | 71 | 5 s |
| waited #2 | 200 | 11 | 0 | 0 | 62 probes + 11 reads | 73 | 5 s |
| waited #3 | 200 | 11 | 0 | 0 | 62 probes + 11 reads | 73 | 5 s |

The tenant-level probe also serves the item-shared models' live reads (a
group-scoped read answers 401 for them, then the tenant-level one 200), which
is why probes:200 exceeds the 2 item-shared models.

## What this proves

- A background run of a user's own catalog probes **every** known model, not
  the first 60, and admits exactly the ones Power BI lets them query.
- The run stays under the per-user limit: 100 in the busiest minute (burst 40
  + 1/s), no 429 in any run.
- A refresh someone waits on stays capped and fast (~5 s); the models it did
  not check are **kept**, not revoked, and the window rotates between runs.
- Near the token's expiry the paced probe stops at its deadline and the
  capped one at the expiry cut-off; nothing is sent past either, and the
  unchecked models are kept.

## Not covered live

- A real model *losing* access between runs (needs a portal change in the
  tenant): covered by Loop A
  (`test_probe_cap_still_revokes_the_models_it_did_check`,
  `test_throttled_and_refused_with_nothing_granted_revokes_only_the_refused`).
- Power BI actually throttling (429): the runs never reached the limit, which
  is the point. Throttled probes and retries are covered by Loop A
  (`test_every_executequeries_attempt_shares_the_rate_limit`).
- A token that truly expires mid-run: the delegated token lives 60–90 min, so
  expiry is simulated by shifting the client's clock; the requests are real.
