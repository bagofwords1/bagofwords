# Feedback Loop — IBM Cognos Analytics connector

A `cognos` connection type was added so agents can index a Cognos Analytics
content store and query it: data modules, packages, data sets, uploaded files,
saved reports, report views and dashboards, with Cognos security applied per
signed-in identity.

This loop validates the claim: **the connector registers, signs in four ways,
indexes everything the identity can read, answers model queries and report
runs with correct figures, and works end to end through the real connect form
and chat with a real LLM — without a licensed Cognos server.**

> **What this loop does not prove.** No Cognos Analytics server was available.
> Everything below ran against the simulator in `tools/cognos/`, which encodes
> our assumptions about how the REST service behaves. The simulator proves our
> sign-in, crawl, name resolution, query rendering, result parsing and error
> handling. It cannot prove that a real server accepts the report
> specification a model query generates, or saves a temporary report from a
> `specification` field. See [Not verified against a live server](#not-verified-against-a-live-server).

## What was built

- Client: `backend/app/data_sources/clients/cognos_client.py` (`CognosClient`).
- Form schemas: `backend/app/schemas/data_sources/configs.py` (`CognosConfig`,
  `CognosCredentials`, `CognosApiKeyCredentials`, `CognosWindowsCredentials`,
  `CognosKerberosCredentials`).
- Registry entry `cognos` in `backend/app/schemas/data_source_registry.py`:
  `category="bi"`, explicit `client_path`, four sign-in variants.
- Agent context: the `cognos` keys in
  `backend/app/ai/context/sections/tables_schema_section.py` (`_TABLE_META_KEYS`)
  and the client-only keys in
  `backend/app/ai/context/builders/schema_context_builder.py`.
- Icon: `frontend/public/data_sources_icons/cognos.png`; search aliases in
  `frontend/composables/useDataSourcePicker.ts`.
- Simulator: `tools/cognos/mock_cognos_server.py` (+ `docker-compose.yaml`).
- Tests: `backend/tests/unit/test_cognos_client.py`,
  `backend/tests/e2e/test_cognos_connection.py`; UI flow
  `tools/agent/cognos_ui_flow.mjs`.

### What gets indexed

| Cognos object | Catalog entry | `kind` |
|---|---|---|
| Data module, data set, uploaded file | one table per query subject, `<model path>/<query subject>`; relationships as foreign keys | `table` |
| Model calculations and filters | `<model path>/Calculations` | `calculations` |
| Package | same as a module; rebuilt from the query items its reports use when the server does not return package metadata | `table` |
| Report, report view | one entry named by its path: columns, prompts, filters, source model | `report`, `report_view` |
| Dashboard, story, exploration | one entry named by its path: fields per visualisation, source model | `dashboard` |

Every column carries its role (dimension / measure / filter), its default
aggregate, its description and the reference to use in an expression.

### How queries run

- **Model query** — `execute_query(model=..., dimensions=..., measures=...,
  filters=..., where=..., having=..., sort=..., max_rows=...)`. The client
  renders a report specification with one list, saves it as a temporary report
  in the signed-in account's *My content*, runs it, reads the typed result and
  deletes the report (also when the run fails).
- **Report run** — `execute_query(report=..., parameters={...})`.
- A run that outlasts the synchronous wait is restarted in the background and
  polled.

### Sign-in

| Variant | Use it when | Scope |
|---|---|---|
| Username / Password (+ namespace) | the namespace accepts passwords | system, user |
| API key | single sign-on namespaces, Cognos on Cloud | system, user |
| Windows credentials (NTLM) | a web gateway does integrated authentication | system, user |
| Kerberos service account | same, with a keytab mounted on the server | system |

## Bugs the loop caught

1. **A report could not be found by the planner.** Entries were first named
   `report::<path>` and `dashboard::<path>`. In a live chat the planner asked
   for `Samples/Reports/Orders by Country`, without the prefix, and the data
   tool answered "No active tables matched": it matches a requested name only
   at a `/` or `.` boundary (`create_data.py`, `name_patterns`). The agent then
   told the user the report "is not exposed as a runnable table" and rebuilt it
   from the model instead. Fix: entries are named by their content store path
   and nothing else; the kind stays in metadata. `_unique_table_names` covers
   the one possible collision (a report saved inside a package that has a
   query subject of the same name). Unit tests did not catch this; the live
   chat did. Regression test:
   `test_entries_are_named_by_their_content_store_path`.
2. **A zero timeout fell back to the default.** `int(query_timeout_sec or 600)`
   turned a deliberate `0` into ten minutes, and a test that expected a
   time-out spun for that long. The test now uses a one-second limit.

## Loop A — deterministic (no external services)

```bash
cd backend
uv sync --frozen --extra dev
TESTING=true ENVIRONMENT=production uv run pytest \
  tests/unit/test_cognos_client.py tests/e2e/test_cognos_connection.py \
  --db=sqlite -q
```

Observed: `98 passed`. The unit suite starts the simulator in-process and
computes every expected figure independently from the simulator's raw rows.
It covers sign-in in each variant and its failures, per-identity trimming of
the catalog, every indexed kind, name resolution, each filter operator,
`where` / `having`, top-N, expressions, the background-run fallback, the
temporary report's lifetime, and refusal of fields from tables an agent
manager did not enable.

Four tests were mutation-checked (the code was broken on purpose and each test
failed for the right reason): quote doubling in filter values, deletion of the
temporary report, refusal of non-enabled tables, and the anti-forgery header.

The connector is also listed in the cross-connector checks, which pass:
`tests/unit/test_connector_egress.py` (outbound policy),
`tests/unit/test_client_classification.py`,
`tests/unit/test_renderer_completeness.py`, `tests/unit/test_query_params.py`.

## Loop B — live UI with a real LLM

```bash
python3 tools/cognos/mock_cognos_server.py &          # simulator on :9300
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py
ANTHROPIC_API_KEY=... uv run python ../tools/agent/setup_haiku_llm.py
mkdir -p ../frontend/.agent-tmp && cp ../tools/agent/cognos_ui_flow.mjs ../frontend/.agent-tmp/
cd ../frontend/.agent-tmp
COGNOS_PASSWORD=alice123 node cognos_ui_flow.mjs connect <outdir>
node cognos_ui_flow.mjs chat <outdir> "<prompt>" <tag>
```

Copy the script before the dev server starts: a new file under `frontend/`
makes `nuxt dev` rebuild for several minutes.

Observed (Claude Haiku 5.5, signed in to Cognos as the non-administrator
`alice`):

| Step | Result |
|---|---|
| Catalog search "cognos" | tile with the icon, under BI & analytics |
| Connect, wrong password | "Sign-in failed (HTTP 401) … use an API key instead", nothing saved |
| Connect, right password | Connection saved, "Discovered 15 model items", restricted folder absent |
| Connect with an administrator's API key | 17 items, restricted folder present |
| "Total revenue and gross profit by product line, sorted" | model query; five lines, total 1,714,285.13 / 646,188.45 |
| "Top 5 customers by revenue in Canada and Japan during 2024, with segment and number of orders" | model query with filters, distinct count and sort; ten rows |
| "Run the Orders by Country report for Germany for 2023" | report run with `pCountry`, `pYear`; 53 lines, 152,580.88 |
| "Which dashboards show gross profit, which model to query, then gross profit by year" | names Sales Dashboard and its source model; 297,490.73 and 348,697.72 |

Every figure equals the value computed from the simulator's raw rows. All four
generated queries succeeded on the first attempt, with no failed tool call
(`steps` and `tool_executions` in the app database). The simulator's content
store held no leftover temporary report afterwards.

Screenshots: `media/pr/cognos-connector/`.

## Not verified against a live server

These rest on assumptions the simulator shares with the client, not on a
server we ran:

- **Saving a temporary report with a `specification` field**, and running it
  through the report execution service. This is the whole basis of model
  queries. If a server refuses it, model queries fail with a clear message and
  saved reports still run; *Model queries* can be turned off per connection.
- **The report specification dialect** the client writes (schema version
  `14.3` by default, configurable under Advanced), including where the server
  applies the row limit. The client sorts and cuts the result itself, so a
  top-N is right either way up to 200,000 rows.
- **The inline output of a synchronous run.** The parser accepts a typed XML
  data set, CSV in UTF-8 or UTF-16, and either wrapped in a JSON envelope.
- **Reading a report's or dashboard's specification through the content
  `fields` parameter.** If it is not returned, the entry is still indexed
  (without columns) and a report can still be run.
- **Package metadata.** Unavailable in the simulator by default, which is why
  packages are rebuilt from their reports.
- **Gateway single sign-on (Kerberos, NTLM).** Tested with the Windows-auth
  helper replaced by a stand-in; no gateway was involved.
- **Servers older than the report execution service.** They get an explicit
  "does not offer the report execution service" error.

The first hour on a real server should answer the first two points.

## Regression notes

Two unit tests fail on this branch and on the untouched base alike, neither
related to Cognos:
`test_client_classification.py::test_the_duckdb_exemptions_cite_the_lines_that_lock_and_check`
and
`test_connector_egress.py::test_every_connector_on_requests_has_a_row_in_the_matrix`.
