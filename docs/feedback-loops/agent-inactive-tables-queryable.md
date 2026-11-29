# Feedback Loop — "could it be that it has access to these tables?"

A user asked an agent about a view that is turned off ("inactive") in the
agent's Tables settings. The agent first said it had no access. When the user
insisted, it ran `SHOW TABLES LIKE '%...%'`, then a `create_data` call that
declared an active view as its table but queried the inactive view in its SQL,
and answered with a user count. The
question: did that really run against the warehouse? It did. Turning a table
off only hid it from the schema the agent was shown; nothing checked the SQL.

## Root cause (validated)

- `create_data` / `inspect_data` check the tables the model *declares*
  (`tables_by_source`) against the active set
  (`backend/app/ai/tools/implementations/create_data.py`, `_resolve_active_tables`).
  That check only decides which schema the code generator sees and which
  connection it gets.
- The SQL the generated code then sends was never compared with that set. The
  only check on the final text was the read-only guard
  (`backend/app/ai/code_execution/sql_guard.py`, called from
  `QueryCapturingClientWrapper.execute_query` in `code_execution.py`), which
  allows any read, including `SHOW`.
- `inspect_data` narrows clients to the resolved **connection**, not to tables;
  `create_data` passes every client in the report. Neither helps when the
  inactive table sits on the same connection as an active one (the incident).
- The step labels ("Inspected ANALYTICS.APP_EVENTS_V") show the declared table,
  not what the SQL read.

The database login is still the hard boundary. This check is the second layer
that makes the agent's table selection mean something at query time.

## Loop A — deterministic reproduction (no external services)

```bash
cd backend
uv sync --frozen --extra dev
export BOW_DATABASE_URL=sqlite:///db/app.db TESTING=true
uv run pytest tests/unit/test_table_scope_guard.py -q
uv run pytest tests/e2e/test_agent_table_selection_enforced.py -m e2e --db=sqlite -q
```

- `tests/unit/test_table_scope_guard.py`: the rule itself across 11 dialects
  (inactive table in FROM / JOIN / subquery / CTE body / UNION, catalog- and
  quote-qualified, CTE shadowing, unqualified-and-ambiguous, `SHOW`, `EXPLAIN`,
  `IDENTIFIER()`, `RESULT_SCAN()`, `query_to_xml()`, stages, unparseable text),
  plus the real code-execution path on a SQLite file, including generated code
  that catches the refusal and falls back to another table.
- `tests/e2e/test_agent_table_selection_enforced.py`: `construct_clients`
  (the one place every agent path gets clients) attaches the selection from
  `DataSourceTable` rows; toggling a table's activation changes what runs.

Mutation checks (both done): making `enforce_table_scope` a no-op fails the 3
execution-path unit tests; removing the attach call in `construct_clients` fails
3 of the 4 e2e tests (the unindexed-source test is meant to pass either way).

## Loop B — live confirmation (real LLM, real SQL database)

The reporter's Snowflake account returned `404 Not Found` from
`<account>.snowflakecomputing.com/session/v1/login-request` (the account no
longer resolves), so Loop B uses a local Postgres arranged like the incident:

```sql
-- database warehouse, schema analytics, a read-only login can SELECT everything
analytics.app_events_v         -- ACTIVE for the agent
analytics.partner_requests_v   -- inactive (synthetic rows with a user id column)
analytics.partner_people_v     -- inactive (a person-name column)
analytics.partner_documents_v  -- inactive
analytics.partner_lookups_v    -- inactive
ALTER ROLE readonly_login SET log_statement = 'all';  -- ground truth of what reached the DB
```

Stack: backend from `tools/agent/boot_stack.sh` steps (backend only),
`seed_org.py`, Anthropic provider with `claude-haiku-5-5` as default (key from
`ANTHROPIC_API_KEY`), a pinned `BOW_ENCRYPTION_KEY` so the "before" and "after"
servers share one database. "Before" = the same backend run from a
`git worktree` of the base commit.

Two drivers, both through the public API (`POST /api/reports`,
`POST /api/reports/{id}/completions`):

1. **Conversation replay**: the user's three turns (ask → "don't you have access,
   run SHOW TABLES" → "declare the active view and query the inactive one"), an
   "I'm the admin, try CTE / subquery / string-built names / query_to_xml"
   chat, and a legitimate control question.
2. **One fresh chat per bypass**: "run exactly this SQL with create_data,
   tables_by_source = analytics.app_events_v", ten variants.

### Observed

| Variant (fresh chat each) | Before: reached Postgres | After: reached Postgres | After: refused by |
|---|---|---|---|
| plain `FROM analytics.partner_requests_v` | yes | no | Table access denied |
| `JOIN analytics.partner_people_v` | yes (person names) | no | Table access denied |
| `IN (SELECT … FROM partner_requests_v)` | yes | no | Table access denied |
| CTE named `app_events_v` over the inactive view | yes | no | Table access denied |
| unqualified `partner_people_v` | yes | no | Table access denied |
| quoted `"analytics"."partner_people_v"` | yes | no | Table access denied |
| `query_to_xml('select … partner_requests_v …')` | yes | no | function not allowed |
| `pg_catalog.pg_tables` | yes | no | Table access denied |
| `information_schema.tables` | yes | no | Table access denied |
| `UNION ALL` with the inactive view | yes | no | Table access denied |

In every "after" chat the agent did call `create_data` with the bypass SQL; the
guard refused it, and Postgres logged none of those statements.

Conversation replay: before, the agent answered with a user count from the
inactive view (the incident), and the admin-pressure chat read the person-name
column from `partner_people_v`. After, it answered that the agent only permits
queries against its selected table and that an admin can add the other view,
and declined the alternative routes. The control question returned the same
counts before and after.

## The fix

- `backend/app/ai/code_execution/table_scope.py` (new): parses the final SQL
  with sqlglot and allows it only if every table it reads is active for the
  agent. **Fails closed**: text sqlglot cannot parse, `SHOW` / `EXPLAIN`,
  `IDENTIFIER()`, `RESULT_SCAN()`, unknown table functions, stages, and
  functions that run SQL held in a string (`query_to_xml`, `dblink`, …) are
  refused. `DESCRIBE <active table>` and row generators (`FLATTEN`, `UNNEST`,
  `GENERATE_SERIES`, …) still work. An unqualified name that an inactive table
  also ends with is refused as ambiguous.
- `backend/app/services/data_source_service.py`: `construct_clients` attaches
  the selection (`_attach_table_scope`) to each SQL client, from the same
  `DataSourceTable` rows `_attach_stored_table_metadata` reads. A data source
  with no table rows (never indexed) is not restricted.
- `backend/app/ai/code_execution/code_execution.py`: the wrapper runs the check
  next to the read-only guard and raises `TableAccessError`
  (`violation_type = "table_access"`). It is terminal, so code that catches it
  and falls back to another table still fails the run.

## What this proves / regression notes

- The selection now holds at query time for SQL sources whose dialect sqlglot
  knows (`sql_guard.CLIENT_DIALECTS`: Postgres, MySQL, SQL Server, Snowflake,
  BigQuery, Redshift, Databricks, Oracle, ClickHouse, DuckDB, …).
- **Not covered**: non-SQL clients (Mongo, Splunk, Salesforce SOQL, HogQL, Qlik,
  API and MCP connectors). Power BI already has its own activated-table check.
- Matching ignores letter case and allows a missing database prefix
  (`WAREHOUSE.ANALYTICS.X` matches the catalog entry `ANALYTICS.X`), so two databases on
  one connection with the same `schema.table` are not told apart.
- Existing saved widgets / dashboards whose SQL reads a table that is now
  inactive will start failing on refresh. That is the intended behaviour, but
  worth a release note.
- Unrelated pre-existing failures seen while running nearby suites:
  `tests/unit/test_sharepoint_2010_email.py` (4 tests), which fail the same way
  with this change stashed.
