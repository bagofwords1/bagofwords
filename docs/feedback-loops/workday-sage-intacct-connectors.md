# Feedback Loop — Workday and Sage Intacct connectors

Adds two native, read-only data source connectors — **Workday** (HCM /
Financials, via WQL and RaaS custom reports) and **Sage Intacct** (cloud
financials, via the REST query service or the XML Web Services gateway) — with
config/credential schemas, registry entries, per-user OAuth wiring, read-only
guard declarations, icons, and protocol-level mocks so the whole path is
verifiable without a licensed tenant. Background research (API surfaces, auth
models, limits, vendor MCP servers) is in
`docs/design/workday-sage-connectors-research.md`.

Neither vendor offers a public sandbox, so everything below runs against the
mocks in `tools/workday/` and `tools/sage_intacct/`. **No live tenant was
used**; the open items at the end say what a real tenant must confirm.

## What was added

| Layer | File | Change |
|---|---|---|
| Client | `backend/app/data_sources/clients/workday_client.py` | `WorkdayClient(DataSourceClient)` |
| Client | `backend/app/data_sources/clients/sage_intacct_client.py` | `SageIntacctClient(DataSourceClient)` |
| Schemas | `backend/app/schemas/data_sources/configs.py` | `WorkdayConfig` + 3 credential variants; `SageIntacctConfig` + 2 variants |
| Registry | `backend/app/schemas/data_source_registry.py` | `workday` and `sage_intacct` entries (`category="services"`, `version="beta"`, explicit `client_path`, catalog nouns) |
| OAuth | `backend/app/services/connection_oauth_service.py` | `workday` and `sage_intacct` branches (per-tenant / per-API-URL endpoints) |
| Member mode | `backend/app/services/connection_service.py` | `default_user_auth_modes`: sign-in becomes the member default when an OAuth client is configured |
| Guard | `backend/app/ai/code_execution/client_profiles.py` | Workday: `ansi` renderer + read-only-language exemption; Intacct: JSON-spec params refusal + spec exemption |
| Agent context | `backend/app/ai/context/sections/tables_schema_section.py` | `_TABLE_META_KEYS`: `workday` (`kind`, `title`, `prompts`), `sage_intacct` (`title`) |
| Icons | `frontend/public/data_sources_icons/{workday,sage_intacct}.png` | resolved by convention |
| Mocks | `tools/workday/mock_server.py`, `tools/sage_intacct/mock_server.py` | protocol-level tenants |
| Tests | `backend/tests/unit/test_workday_client.py` (44), `test_sage_intacct_client.py` (47) | driven over real HTTP against the mocks |
| UI loop | `tools/agent/connector_ui_flow.mjs` | generic connect → index → chat Playwright driver |

Driver dependencies: none new — `requests`, `defusedxml`, `PyJWT` are already
in the backend.

## Design decisions

### Workday

- **Two surfaces, one connection.** WQL data sources (`allWorkers`, …) are
  tables queried with WQL text; each configured RaaS report is a table named
  `report/<Report_Name>` queried with `{"report": ..., "prompts": {...}}`.
  `metadata_json.workday.kind` (`wql` / `raas`) reaches the agent so it picks
  the right form, and a report's default prompts render too.
- **Auth.** `oauth_refresh` (API Client for Integrations + refresh token of an
  Integration System User — the standard setup, default), `jwt` (x509 /
  JWT-bearer, `aud = "wd"`), `isu_basic` (RaaS only: Basic never reaches WQL,
  and the client says so instead of failing obscurely), and per-user `oauth`
  (authorization code; queries run under the member's own Workday security).
  Token endpoint `https://<host>/ccx/oauth2/<tenant>/token`, client auth HTTP
  Basic.
- **Refresh tokens must be non-expiring.** Nothing in BOW can store a rotated
  system credential. If Workday returns a new refresh token, the client uses it
  for its lifetime and `test_connection` warns, naming the fix.
- **Host paste-friendliness.** The admin may paste the REST endpoint from
  *View API Clients*; host and tenant are both read from it.
- **Curated catalog.** Tenants expose hundreds of data sources; the default
  indexes a curated HCM/Financials set, `data_sources` narrows it,
  `discover_all` opens it, and a tenant sharing none of the curated aliases
  falls back to everything rather than an empty catalog.
- **Instance fields.** WQL returns `{descriptor, id}` objects; results split
  them into a name column and a `<field>_id` / `<field>_ids` column, so the
  agent can show names and still join or filter by Workday ID. RaaS values are
  all strings; types come from the report's XSD (`?xsds`).
- **Paging.** WQL pages at 10,000 (`limit`/`offset`, `total`), long queries go
  in a POST body (> 2,048 chars), a row cap with a `bow_notice` when hit.

### Sage Intacct

- **One JSON spec, two transports.** The spec mirrors the REST query service
  (`object, fields, filters, filterExpression, orderBy, limit`). On the XML
  transport the client translates operators into the `query` function's
  filter tree (numbered expressions like `1 and (2 or 3)` included), ISO dates
  into `MM/DD/YYYY` and back, and pages with `pagesize`/`offset`.
- **Auth.** `oauth_client` (REST client + Web Services user via
  client-credentials, `username = user@company`, default), `xml_sender` (Web
  Services sender ID + company user → `getAPISession`), per-user `oauth`
  (authorization code on the same REST client).
- **Catalog.** REST: `core/models` + `core/model` — fields, groups and
  references flattened to dotted columns (`vendor.name`), references to FKs,
  enum values in the column description. XML: `inspect` + `lookup` — fields,
  valid values, relationships to FKs. An object the user's role cannot read is
  skipped, not fatal.
- **Concurrency.** Intacct caps concurrent requests per company by tier.
  Every request passes a per-company semaphore sized by the connection's *Max
  Concurrent Requests*; 429s and Cloudflare challenge pages are retried with
  backoff, then reported with an actionable message.
- **GL detail guard.** `journal-entry-line` / `GLENTRY` / `GLDETAIL` must be
  filtered — an unfiltered read pages through the whole ledger.

## Mocks

Both mocks are FastAPI apps, deterministic, all data synthetic.

`tools/workday/mock_server.py` — token endpoint (refresh / JWT-bearer /
authorization-code grants), `/{tenant}/authorize`, WQL `dataSources`,
`fields`, `data` (GET and POST) with a real WQL evaluator (WHERE with
and/or/not/IN/IS EMPTY, GROUP BY with count/sum/avg/min/max, ORDER BY,
LIMIT), RaaS JSON/CSV/XSD. Faithful details: Basic → 401 on WQL; API client
without the *System* scope → 403; instance fields compare by WID; RaaS values
are strings; missing required prompt → 400 naming it; unshared report → 403;
row-level security for a signed-in user (sees only her organization);
`--rate-limit`, `--rotate-refresh-tokens`, `FAULTS` injection.

`tools/sage_intacct/mock_server.py` — REST OAuth (client credentials with
`user@company`, authorization code, rotating refresh), `core/models`,
`core/model`, `core/query` (numbered filter expressions, `size` ≤ 4,000,
`ia::meta.next`), entity header; XML gateway with sender/user auth,
`getAPISession`, `inspect`, `lookup`, `query` (`pagesize` ≤ 2,000, MM/DD/YYYY
dates, single-record results as one element). `--concurrency N` (429 past N in
flight, counted in `THROTTLED`) and `FAULTS` (Cloudflare 503 page, 429).

```bash
cd backend
uv run python ../tools/workday/mock_server.py --port 8911
#   host = http://127.0.0.1:8911  tenant = acme
#   client bow-client / bow-secret, refresh token RT-ISU-BOW; ISU ISU_BOW / isu-password
#   reports: lmcneil/Headcount_by_Org, lmcneil/Compensation_Summary?Effective_as_of_Date=2026-12-01
uv run python ../tools/sage_intacct/mock_server.py --port 8921
#   api_url http://127.0.0.1:8921/ia/api/v1, xml_gateway_url http://127.0.0.1:8921/ia/xml/xmlgw.phtml
#   company ACME-DEMO; REST client bow-intacct / intacct-secret, user bow_ws;
#   XML sender bow_sender / sender-pw, user bow_ws / ws-password
```

## Loop A — deterministic (no external services)

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/unit/test_workday_client.py tests/unit/test_sage_intacct_client.py -q
uv run pytest tests/unit/test_renderer_completeness.py tests/unit/test_client_classification.py \
  tests/unit/test_query_params.py -q
```

Observed: **91 passed** (44 Workday, 47 Intacct); guard / renderer / literal
suites **all passed** (89 + 2,081).

Every test was checked to be able to fail. Two mutations:
- Workday paging stuck at offset 0 → `test_wql_pages_through_large_results` fails.
- Intacct XML expressions collapsed to `<and>` → both numbered-expression cases fail.

The concurrency test found a real bug while being hardened. It asserts the mock
never had to throttle (`THROTTLED == 0`), and it failed (`12 == 0`) whenever it
ran after other tests. The per-company gate was cached with the size of the
first client created, so a changed *Max Concurrent Requests* was ignored. The
gate is now keyed by its size as well. The test fails with the gate disabled
and passes with it, stable across repeated runs.

## Loop B — live UI pass (real stack, real LLM, mocks as tenants)

`tools/agent/boot_stack.sh --dev`, `seed_org.py`, both mocks running. The org's
LLM was an OpenAI-compatible endpoint (GLM 5.2 on Baseten, via
`setup_custom_llm.py`); the Anthropic key in the sandbox had no credit. The UI
was driven with `tools/agent/connector_ui_flow.mjs` (copy into
`frontend/.agent-tmp/` to run).

| Step | Workday | Sage Intacct |
|---|---|---|
| Catalog tile + icon | ✓ | ✓ |
| Schema-generated form (auth variant select, help text) | ✓ (`API Client (Refresh Token)`) | ✓ (`REST API Client (OAuth)`) |
| Connect → status | "Discovered 6 data sources" | "Discovered 9 objects" |
| Select tables → save | 6/6 (`allWorkers` … `report/Compensation_Summary`) | 9/9 |

Questions, with ground truth computed from the mock data:

1. *"For active workers only, which supervisory organization has the highest
   average annual base salary? Show every organization with its active
   headcount and average salary."* The agent wrote
   `SELECT supervisoryOrganization, count(*) AS headcount, avg(annualBaseSalary)
   … FROM allWorkers WHERE isActive = true GROUP BY supervisoryOrganization`.
   The answer was Executive Office (5, $159,500), then Sales EMEA $151,875 and
   Engineering $144,062.50. **Matches exactly.**
2. *"From the Workday Compensation Summary report as of 2026-12-01, total
   annual base salary per job profile, top 5."* The agent used
   `{"report": "report/Compensation_Summary", "prompts":
   {"Effective_as_of_Date": "2026-12-01"}}` and grouped in pandas. It returned
   Software Engineer $842,500 (7), Support Engineer $835,000 (7), and the rest.
   **Matches exactly.**
3. *"Which 3 vendors have the largest amount still due on AP bills that are
   posted or partially paid?"* The agent sent `{"object":
   "accounts-payable/bill", "fields": ["vendor.id", "vendor.name",
   "totalTxnAmountDue", "state"], "filters": [{"$in": {"state": ["posted",
   "partiallyPaid"]}}]}` and grouped in pandas. It returned Initech Software
   $109,877.08, Northwind Supplies $105,624.30, Umbrella Facilities $65,998.06.
   **Matches exactly.**

Screenshots: `media/pr/workday-sage-connectors/`.

## Base-branch drift fixed on the way

`test_renderer_completeness` / `test_client_classification` were already
failing on the base branch. The line citations in `client_profiles.py` for
`ExchangeOnpremClient`, `QVDClient` and `NetworkDirClient` had drifted after
recent edits to those clients; they are updated to the lines that now hold the
cited calls.

The SharePoint suites (`test_sharepoint_2010_client.py`,
`test_sharepoint_onprem_client.py`, `test_sharepoint_bounded_listing.py`) fail
identically with and without this change in this sandbox (146 failures on the
clean base). That is environmental and unrelated.

## Not covered / to confirm on a real tenant

- **Workday:** the WQL catalog endpoints (`/dataSources`,
  `/dataSources/{id}/fields`) and their response field names; the exact
  instance-field JSON shape; the RaaS XSD's annotation layout; the per-user
  authorization endpoint (configurable via *Authorization Endpoint*, because it
  usually sits on the UI host).
- **Sage Intacct:** `core/models` (the client falls back to a default object
  set if it is absent); the `core/model` response layout (`fields`, `groups`,
  `refs`, the parser tolerates variations); whether the client-credentials
  grant with `user@company` reaches tenant data for every company setup (the
  XML sender variant is the fallback); null filters (`$isNull`) syntax on REST.
- **Vendor MCP servers** (Workday Agent Gateway, Sage Intacct AI Gateway) are
  not added as presets. Both use pre-registered OAuth clients, so the
  existing `McpPreset(auth="oauth_app")` would fit; that is left as a
  follow-up.
- **Per-user OAuth** was wired and unit-tested (endpoints, client selection,
  member default mode) and the mocks implement the code flow, but the browser
  consent round trip was not driven through the UI.
