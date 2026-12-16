# Access rules: a default rule for every table with the filter column

**Status:** verified on a live stack (SQLite warehouse; synthetic data)
**Area:** `backend/app/data_sources/fabric_company_rls.py` (`DefaultRule`, `expand_policy`),
`backend/app/services/fabric_company_policy.py` (`effective_policy`, `policy_problems`),
`frontend/components/datasources/ConnectionAccessRules.vue`

## What it does

A connection's access rules can set one **default rule**: every table that has one
of its filter columns (`company_id`, then `org_id`, ...) shows only the rows whose
value is granted to the reader in the grant table. Tables without the column are
hidden, or shown in full ("all rows", for reference data). A table's own rule, or
"Hide this table", overrides the default.

The default is resolved against the indexed catalog each time a reader is bound
(`expand_policy`), so a table indexed after publishing is protected at once. The
result is ordinary per-table rules, so the query compiler, column limits, preview
and catalog filters are unchanged. Anything the default can't describe safely
(names the compiler can't address, grant-table values that would collide) gets no
rule and stays hidden.

Publishing checks every resulting table on the warehouse in one pass (one column
read per schema) and lists the tables that can't be protected as set up; the
editor offers to hide them. `POST /company-policy/check` runs the same check
without publishing.

## Loop

```bash
cd backend
BOW_ENCRYPTION_KEY=<fernet key> uv run python ../tools/agent/access_default_rule_live.py serve &   # backend :8000, EE license faked
uv run python ../tools/agent/access_default_rule_live.py seed                                      # admin, member, 30-table warehouse
cd ../frontend && yarn dev &
```

The warehouse (`access_default_rule_warehouse.sqlite`): `grants(employee, company_id)`
(admin → 1, member → 2), 24 tables with an INTEGER `company_id`, `crm_accounts`
keyed on `org_id`, `legacy_ledger` whose `company_id` is TEXT (incompatible with the
grant table), and three reference tables without the column.

Playwright, as the admin, in Manage connection → Access rules:

1. Turn on **Default rule**, set the grant table (`grants`: `employee` → `company_id`),
   filter columns `company_id, org_id`, tables without the column: **All rows**.
   Counts: 26 filtered · 3 all rows.
2. **Review & publish**: the check reports `legacy_ledger` ("The filter column on
   legacy_ledger must match the type of grants.company_id."), Publish disabled.
   **Hide these tables** → "25 tables will be filtered, 3 visible in full to
   everyone, and 1 hidden." → Publish → "Live · 28 tables".
3. Open `orders` (follows the default) → preview as the member: 3 rows, all company 2.
4. Open `invoices` → **Give it its own rule** (starts from `company_id`), hide `note`,
   publish → status "Own rule".

As the member, through the real agent loop (a scripted model writes the SQL; the
agent, sandbox, policy compiler and SQLite reads are real; the sandbox Anthropic
key had no credit):

| Asked for | Rule | Result (from `query_executions` / `steps`) |
|---|---|---|
| `SUM(amount)` by `company_id` from `orders` | default | `[{company_id: 2, total: 36}]`: the grant-table rewrite, company 2 only |
| `legacy_ledger` | hidden at publish | not offered to the agent at all |
| `countries` | default, all rows | 3 rows |
| `id, note` from `invoices` | own rule hides `note` | refused: "Column note in invoices isn't available to you." |

## Performance

A second connection with 3,000 tables (2,700 with `company_id`, 300 without):

| Call | Time |
|---|---|
| indexing | 3.3 s |
| coverage of the unpublished draft (page of 12, warm) | ~50 ms |
| `check` (warehouse validation of 3,000 tables) | 330–400 ms |
| publish | 300 ms |
| protected read, default rule (bind + compile + query, median) | 130 ms |
| same read, one explicit rule instead | 110 ms |
| same read, rules off | 49 ms |

The protected SQLite read path itself costs ~60 ms on a 3,000-table file (a
fresh connection per read); the default rule adds ~20 ms there. The catalog is
read once per connection per worker and cached by a fingerprint (table count and
newest update), as are expansions.

## Bugs found by the loop (fixed)

- Turning the default rule on posted an incomplete draft to coverage, the 422
  replaced the whole tab with "Couldn't load access rules." An incomplete draft
  now keeps the last complete coverage; only the first load can fail the tab.
- While the draft was incomplete the counts read "0 filtered" and rows said
  "Hidden: no column": the list now keeps its last complete state and hides the
  counts until the rule is complete.
- Copy: alternatives read "company_id, org_id is granted" (now a localized
  "company_id or org_id"), the publish dialog said tables without a rule would be
  hidden even with "All rows", the live intro said the same.

## Not verified

- Fabric, PostgreSQL, SQL Server and Oracle against real warehouses (validators
  are unit-tested: generic SQL on reflected SQLite, Fabric with a fake cursor).
- A shared reindex while rules are live needs the catalog-reader fix in #1997; the
  e2e test writes the new table's catalog row directly for that reason.

Evidence: `media/pr/access-rules-default-rule/`.
