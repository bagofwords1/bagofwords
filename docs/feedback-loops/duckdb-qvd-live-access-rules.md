# Live access rules on DuckDB and QVD connections

## What changed

Live row and column rules (Manage connection → **Access rules**) worked on Fabric, SQL Server, PostgreSQL, Oracle and SQLite. DuckDB and QVD connections had no Access rules tab, and `bind_company_reader` refused them. Both connectors now enforce the same rules.

- `fabric_company_rls.protect_query` has a `duckdb` dialect. Like SQLite, tables are named without a schema (`sales`, or `main.sales`) and compared case-insensitively. Every protected read is rewritten to `main.<table>`, so a CTE can't shadow the table or the grant table. Keys match on `ENCODE(CAST(x AS VARCHAR))`, the UTF-8 bytes. No column collation (`NOCASE`) or session collation can widen a grant.
- `clients/_protected_duckdb.py` (`ProtectedDuckDB`) runs the compiled statement on the session the connector already opens and locks. Before each statement it checks the session catalog again. Every relation read must still be served, with the mapped columns and comparable key types (text, integer or UUID, the same on both sides of a grant).
  - **DuckDB over URIs:** the views the connection registers.
  - **DuckDB `.duckdb` file:** base tables in `main`. Views stored in the file are excluded, because they can read anything in the file's folder.
  - **QVD:** the tables whose Parquet cache is built. A file not warmed yet withholds reads.
- `DuckDBClient` and `QVDClient` use the mixin. A bound reader has no raw `connect()`, and `execute_query` goes through the policy.
- `fabric_company_policy` adds `duckdb` and `qvd` to `POLICY_CONNECTORS` and checks names without a schema. A per-connector destination check compares `uris` / `file_paths` while rules are live. It imports the Fabric (pyodbc) client only when the client isn't a `ProtectedSql`. Before, every protected read (SQLite included) failed on a host without `libodbc.so.2`.
- Frontend: `EditConnectionModal` shows the Access rules tab for `duckdb` and `qvd`.

## The scenario

The fixtures in `backend/tests/config/live_access` are the same data as CSV and as QVD. The QVD files were generated with `pyqvd`, and the CSVs are loaded into a `.duckdb` file by the tests.

| Table | Contents |
| --- | --- |
| `sales` | order_id, company, region, amount, margin. Two `ACME` orders, an `acme` (lowercase) order worth 999, two GLOBEX, one INITECH |
| `grants` | employee, company, resource. Alice holds ACME for `sales`. Bob holds GLOBEX for `sales` and INITECH for `targets` only |
| `targets` | company, region, quota, filtered by the `targets` resource |
| `payroll` | no rule, so hidden |

Rule: grant table with a resource column. `margin` is visible to `alice@example.com` only. Carol has no grants.

## Run it

```sh
# 1. Converter for QVD (skipped by the QVD tests when missing)
(cd tools/qvd2parquet && cargo build --release)

# 2. Tests
cd backend
.venv/bin/python -m pytest -q tests/unit/test_duckdb_live_policy.py
.venv/bin/python -m pytest -q tests/e2e/test_live_access_policy.py tests/e2e/dashboards/test_dashboard_data.py -k "sqlite or duckdb or qvd"

# 3. Live stack (BOW_LICENSE_KEY with the rls feature; pinned BOW_ENCRYPTION_KEY)
export QVD2PARQUET_BIN=$PWD/../tools/qvd2parquet/target/release/qvd2parquet
../tools/agent/boot_stack.sh --dev
uv run python ../tools/agent/seed_org.py --invite alice@example.com --invite bob@example.com --invite carol@example.com
# mark the four users verified (reader_source "verified_email"): UPDATE users SET is_verified=1 in db/agent.db
uv run python ../tools/agent/live_access_duckdb_qvd_setup.py --data-dir /tmp/live-access
STUB_DATA_SOURCE_ID=<agent_id> uv run python ../tools/agent/stub_llm_live_access.py &
uv run python ../tools/agent/setup_stub_llm.py
```

Then, as admin, open the Retail agent → Retail DuckDB → Manage connection → Access rules → Review & publish (same for Retail QVD). Sign in as each member and send a message that carries its query, for example:

```text
Sales by company and region [[client=Retail:Retail DuckDB|sql=SELECT company, region, SUM(amount) AS total FROM sales GROUP BY company, region ORDER BY company, region]]
```

The stub plays a model that writes exactly that SQL. The agent loop, the code sandbox, the policy compiler and the DuckDB / QVD reads are all real. A real Claude model wasn't used in this run because the sandbox's Anthropic key had no credit.

## Evidence

Before the change the unit regression failed at `bind_company_reader` ("Company-filtered connection unavailable"), and the connection modal had no Access rules tab. With the byte-exact key comparison replaced by a plain one, `test_duckdb_file_follows_live_rules` fails: Alice receives the lowercase `acme` order (999) through the `NOCASE` column.

Live stack, same published rules on both connections:

| Member | Query | Connection | Result |
| --- | --- | --- | --- |
| Alice | sales + margin by company, region | DuckDB | ACME AMER 200 / EMEA 100, margin shown. No `acme` row |
| Bob | same | DuckDB | Refused: "Column margin in sales isn't available to you." |
| Bob | sales by company, region | DuckDB | GLOBEX AMER 300 / APAC 400 |
| Bob | targets | QVD | INITECH EMEA 3000 (his `targets` grant only) |
| Alice | sales LEFT JOIN targets | QVD | Refused: no rows in targets for her (interactive runs explain a denial rather than returning empty) |
| Carol | COUNT(*) sales | QVD | Refused: the grant table has no entries for her |
| Alice | payroll | DuckDB | Refused: "Table payroll isn't available to you…" |
| Bob, after his GLOBEX row was deleted from `grants.csv` | sales by company, region | DuckDB | Refused on the next read, with no re-index or republish |

The connection's query history (Manage connection → Queries) records each agent and preview read. It shows the submitted SQL, the policy version and the rewritten statement. No member email appears in a statement: principals are bound as `$bow_policy_N`.

| Before | After |
| --- | --- |
| ![before](../../media/pr/live-access-rules/duckdb-before.png) | ![after](../../media/pr/live-access-rules/duckdb-after.png) |

[DuckDB rules live](../../media/pr/live-access-rules/duckdb-rules-live.png) · [QVD rules live](../../media/pr/live-access-rules/qvd-rules-live.png) · [Alice, DuckDB](../../media/pr/live-access-rules/duckdb-alice.png) · [Bob, DuckDB](../../media/pr/live-access-rules/duckdb-bob.png) · [Bob, QVD targets](../../media/pr/live-access-rules/qvd-bob-targets.png)

## Known limits

- A `.duckdb` file's own views can't carry a rule. Map the base table.
- QVD rules need the Parquet cache. Publishing fails, and later reads are withheld, for a file that isn't warmed.
- Rule keys must be text, an integer or a UUID, and the grant key must be the same kind.
- `tests/unit/test_duckdb_client_guard.py::test_a_relative_uri_with_its_working_directory_gone_is_refused_with_a_reason` fails in this container on the base branch too. It is unrelated.
