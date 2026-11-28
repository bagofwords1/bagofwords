# Saved entity and dashboard viewer execution

## Reproduction

Demo1 could create a protected sales query. Saving the result as an entity removed its sample, and the shared reader had no verified definition to run. The first regression test, `test_saved_entity_replays_authored_sql_and_requires_original_connection`, failed before the change. A second failure occurred when a dashboard loaded the entity. The sandbox discarded the fresh result along with unverified inputs.

The original read and sandbox decisions are in `backend/app/services/entity_service.py:317` and `backend/app/ai/code_execution/code_execution.py:2389`. The fix binds a saved definition to its source and connection. A server-resolved entity carries proof that its frame came from a fresh viewer read. A published document binds each referenced query to its released definition and rechecks access when a member opens or reruns it. Run-time tests exercise the same dashboard document and query endpoints used by the browser.

## Run the live loop

Use a disposable BOW workspace with enterprise features enabled, two independently authenticated Entra sessions, and access to the Fabric warehouse `demo_db`. In the verification workspace Demo1 could author, publish and manage the connection. Demo2 was a member with permission to read the published entity and dashboard. The local sandbox supplied the commercial entitlement. Entra authentication, Claude, the BOW policy compiler and the warehouse were live.

1. Copy the demo members' grants from `bow_shortcut_source.bow_rls` into a uniquely named disposable table in the same schema. Configure the protected connection to use that copy. Map the authenticated email and the sales relation to its company key. Verify sales contains the fixture pairs (101, 10) and (202, 90).
2. As Demo1, ask Claude to use `create_data` for a table showing `company_id, amount` from `bow_shortcut_source.sales`. Save the resulting step as a published entity. In the report, use a query returning `load_entity("<entity UUID>")` and create a document containing its visualization. Open the draft as Demo1, verify Demo2 lacks draft access, publish and share internally.
3. Put each BOW session's access token in `BOW_DEMO1_TOKEN` or `BOW_DEMO2_TOKEN` in the test process environment. From the repository root with the backend dependencies installed, run the command below. Open the same published URL in two independent browser contexts and compare the visible table with each API result.
4. Delete Demo2's sales grant for company 202 in the disposable table and commit. Rerun the command with `--stage revoked` using the same sessions and object IDs. Grant Demo2 company 101 in the disposable table and check that the entity and dashboard rerun return (101, 10). Drop the disposable table when finished.
5. Inspect the author's create_data trace and manager connection history. The protected trace should show the submitted sales SQL. History should associate the entity read with its submitted SQL, policy version and parameterized warehouse statement referencing the disposable grant table. Neither member's email should appear as a policy bind value in that statement. Demo2 should be denied management history and receive no entity code.

```sh
backend/.venv/bin/python tools/agent/check_protected_viewer_flow.py \
  --api "$BOW_API_BASE" --org "$BOW_ORG_ID" --entity "$BOW_ENTITY_ID" \
  --dashboard "$BOW_DASHBOARD_ID" --stage granted
```

The script checks the complete entity row, initial dashboard row, uncached viewer rerun and parsed CSV. It expects the single-table fixture above. Set the API base to the backend URL including its API prefix.

## Evidence

| Read | Demo1 | Demo2 | Demo2 after grant removal |
| --- | --- | --- | --- |
| Saved entity | 101, amount 10 | 202, amount 90 | Empty |
| Published chart | 101, amount 10 | 202, amount 90 | Empty |
| CSV | 101, amount 10 | 202, amount 90 | No data rows |
| Entity code | Authored code visible | Hidden | Hidden by the same member permission |

Granting Demo2 company 101 after removal changed both its entity and dashboard rerun to company 101, amount 10 in the same session. The live run also exercised a bound numeric threshold, draft access, native reads with the same viewer session after revocation, trace output and connection history. The two Chrome screenshots capture the granted state. [Demo1](../../media/pr/live-access-rules/obo-demo1.png) · [Demo2](../../media/pr/live-access-rules/obo-demo2.png)

Targeted regression entry points:

```sh
cd backend
.venv/bin/python -m pytest -q tests/unit/test_fabric_company_rls.py tests/unit/test_protected_dashboard.py \
  tests/e2e/test_live_access_policy.py tests/e2e/test_entity_run_params.py \
  tests/e2e/dashboards/test_dashboard_draft.py tests/e2e/dashboards/test_dashboard_exports.py \
  tests/e2e/dashboards/test_release_load_step.py
```

Screenshots and CSV downloads already delivered to a viewer remain in their possession. Revocation checks cover subsequent server reads. This loop exercises Fabric, a chart document and CSV. Independently test other connectors, column or membership revocation, queued delivery and in-flight responses before claiming those scenarios as verified.

## Review regressions on SQL Server

Use a disposable SQL Server with the sales and grants fixture described by `backend/tests/integrations/test_live_access_connectors.py`. Set `BOW_ACCESS_MSSQL` to its connector configuration in the process environment, `BOW_ACCESS_MSSQL_TABLE` to the qualified sales table and `BOW_ACCESS_MUTABLE_FIXTURE=1`. The native GUID test creates and drops its own uniquely named grant table. The dashboard API test uses two BOW accounts and the real database driver.

```sh
cd backend
.venv/bin/python -m pytest -q tests/integrations/test_live_access_connectors.py \
  tests/unit/test_protected_dashboard.py tests/e2e/dashboards/test_dashboard_data.py \
  tests/e2e/test_live_access_policy.py
```

- Before the fix, a lowercase directory GUID missed a native GUID grant in the probe, and a hidden chart field caused a 404 when listing a second, readable query. The two reproduction tests failed independently.
- A canonical GUID now matches either case for native GUID principal columns. A GUID-shaped text principal retains case-sensitive matching. A different GUID grants no rows. The native fixture exercises both the SQL Server client and the Fabric compiler on SQL Server 2022.
- The dashboard withholds the affected query and its dependent outputs. Inspect the query list, rows, run counts and exports for both a reader with restricted columns and a reader with full column access. A normal page refresh leaves owner materialization disabled for a verified viewer release.
- In the member preview, an identity property absent from the account yields **No grant**. A present property with no matching rows yields **No matching rows**. A grant-table rule checks the grant table before choosing the status.

## SQLite

Open **Manage connection → Access rules** on a file-backed SQLite connection. Pick the table by its indexed name (for example, `sales`). The agent can query it as `sales` or `main.sales`. SQLite policy keys use TEXT or INTEGER affinity. Configure ordinary tables in the main database. Views, virtual tables, generated columns and in-memory databases are excluded. The protected reader opens the file read-only and validates its physical relations and reads its grants in one transaction.

The SQLite fixtures create disposable databases locally. The connector test uses two case-distinct company keys on a NOCASE column. The API tests cover draft preview, activation, member-specific columns, a shared entity and dashboard, CSV and grant deletion between requests.

```sh
cd backend
.venv/bin/python -m pytest -q tests/unit/test_sqlite_live_policy.py
.venv/bin/python -m pytest -q tests/e2e/test_live_access_policy.py tests/e2e/dashboards/test_dashboard_data.py -k sqlite
```

Before adding support, the native reader regression failed at the indexed table name. After enabling it, each reader received their own projection, removal of a committed grant emptied subsequent reads and CSV, and a table replaced by a view was withheld. [Connection before](../../media/pr/live-access-rules/sqlite-before.png) · [SQLite access rules](../../media/pr/live-access-rules/sqlite-after.png)
