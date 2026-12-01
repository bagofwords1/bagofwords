# Feedback Loop — per-engine SQL text rules: log only where the database refuses writes

The read-only check that #1741 added runs per-engine *text rules*: places where an
engine may read query text differently from sqlglot (comments, quotes, line breaks,
spaces, digits). They also refuse ordinary queries, e.g. a lone carriage return
between two words. The goal was to keep the single checkpoint every query passes
and stop the text rules from refusing where that is safe, logging what they would
have refused instead.

The claim this loop validates: **a text rule can only log where the database itself
refuses every write the query could make.** Anywhere else, a misread text hides a
write that the core check (one statement, a read, no write node) does not see.

## Root cause (validated)

- The text rules live in `backend/app/ai/code_execution/sql_guard.py`
  (`check_engine_reading`, `_check_nonparsing`). The core is `_check_parsed`,
  `_refuse_writes`, `check_unparsed` and the Postgres lexer (`_check_postgres`).
- A text rule protects writes, not only reads. Measured by running every escape
  test in `tests/unit/test_sql_guard_dialects.py` with the rules off, then checking
  which texts the core alone still let through:
  - **SQL Server:** `SELECT x = $1.into t3 FROM orders`. sqlglot reads a name, a dot
    and a field, so the core finds no INTO. SQL Server reads the money constant
    `1.` and `SELECT … INTO t3`. **Run on SQL Server 2019: with the rule off, the
    query passed the guard and the table `t3` was created.**
  - **Db2, IBM i, Vertica, SQL Anywhere, HANA, Pinot (no parser dialect):**
    `SELECT 1 // '\n; DELETE FROM orders --'`, a nested comment, a line break other
    than a newline, a Vertica `$$` string. Each hides a DELETE or DROP from the
    readings the core uses.
  - Lone carriage return inside a `--` comment: **SQL Server 2019 ends the comment
    there and ran the DELETE after it.** On parsed dialects sqlglot ends it there too,
    so the core catches it. On the engines without a parser it does not.
- So a rule may only log where the database is the backstop. Today that is SQLite:
  `sqlite_client.py` opens the file `mode=ro` behind an authorizer that denies
  ATTACH and setting pragmas (`_authorize_read`), and its driver runs one statement
  per call. That holds only when file connectors are not unrestricted
  (`_open`: the unrestricted path opens read-write with no authorizer). Postgres
  and Redshift run in a read-only transaction, but their text is read by their own
  lexer, which is core, so no text rule applies there.

## The change

- `backend/app/ai/code_execution/text_rules.py` (new): rule names; the policy
  `policy_for(client)`; `text_rules_for(client)` (a context variable for the
  duration of one check); `apply` / `check`, which refuse or log
  `sql_guard.text_rule_log_only rule=… family=… dialect=… connection=…` (never the
  query text). A rule only logs when **all** hold:
  - the family is registered in `_DATABASE_REFUSES_WRITES` and its check says the
    database refuses writes for this client (SQLite, not unrestricted);
  - the connection's table selection disables no table (table selection has no
    database behind it, so every rule stays on while it restricts);
  - the family is not DuckDB in the API process;
  - `features.sql_text_rules_enforced` is off (kill switch, `bow_config.py`).
  Otherwise, and for any check made outside a client's policy (a client's own
  dispatch-time check, a caller with no client), every rule refuses.
- `sql_guard.py`: each text rule now raises through `text_rules.apply/check`;
  `ensure_read_only` runs under `text_rules_for(client)`.
- `table_scope.py`: `enforce_table_scope` runs under the same policy.
- `dremio_client.py`, `hive_client.py`: their dispatch-time `check_sql` runs under
  their own policy.
- Moving an engine to log-only = adding its database-level read-only (follow-up
  PR) and registering it in `_DATABASE_REFUSES_WRITES`.

## Loop A — deterministic (no external services)

```bash
cd backend
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"
uv run pytest -q tests/unit/test_text_rules_policy.py
uv run pytest -q -n 3 tests/unit/test_sql_guard_dialects.py tests/unit/test_table_scope_guard.py \
  tests/unit/test_query_params.py tests/unit/test_sql_guard_postgres.py tests/unit/test_legit_query_corpus.py
```

Observed: `238 passed` (policy) and `9742 passed, 1 skipped` (guard suites).
`test_sql_guard_dialects.py` runs with every rule enforced (it pins what each rule
refuses). `test_text_rules_policy.py` pins where rules log and where they refuse,
including `HIDDEN_WRITES` (the texts above), which must be refused on every
engine whose database does not refuse writes.

## Loop B — live engines (Docker: SQLite file, Postgres 16, SQL Server 2019)

`backend/tests/integrations/test_text_rules_live.py` seeds connection rows, builds
clients through `DataSourceService.construct_clients` (the one place every agent
path gets them), and runs agent code through `StreamingCodeExecutor` (the query
wrapper). SQL Server needs `msodbcsql18` on the host.

```bash
cd backend
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"
uv run pytest -q tests/integrations/test_text_rules_live.py
```

### Before — `origin/main` (b72e65fc), same test file

```
FAILED tests/integrations/test_text_rules_live.py::test_sqlite_runs_a_read_a_text_rule_used_to_refuse_and_logs_the_rule
  UnsafeSQLError: The query has a line break other than a newline (a lone carriage return, …) outside a string, …
1 failed, 11 passed
```

### After — this branch

```
12 passed
```

| Check | Engine | Before | After |
|---|---|---|---|
| Ordinary read runs; DELETE / `SELECT 1; DELETE` / DROP / UPDATE refused, data unchanged | SQLite, Postgres, SQL Server | ✅ | ✅ |
| `SELECT COUNT(*) … FROM orders\rWHERE amount > 100` | SQLite | 🔴 refused | 🟢 returns 2; rule logged with family + connection id, no query text |
| Client called directly (past every check): DELETE, ATTACH, `PRAGMA user_version(5)` | SQLite | refused by the database | refused by the database |
| Same read while a table is disabled; read of the disabled table | SQLite | refused | refused |
| Kill switch on | SQLite | n/a | refused ("line break") |
| Same CR read | Postgres | ✅ (lexer) | ✅ (lexer) |
| Client called directly: DELETE | Postgres | "read-only transaction" | "read-only transaction" |
| `SELECT x = $1.into hidden_t FROM orders` | SQL Server | refused; **sent straight to the server it creates `hidden_t`** | refused (same) |
| `SELECT 1 AS a -- note\rDELETE FROM orders WHERE id = 3` | SQL Server | refused; **sent straight to the server it deletes the row** | refused (same) |
| `… WHERE amount > $100` (money literal) | SQL Server | refused | refused (known cost until SQL Server has a database backstop) |

## What this proves / regression notes

- The single checkpoint stays. On SQLite, ordinary text the rules used to refuse
  runs, and the would-be refusals are logged for review. Nothing is looser on any
  engine whose database does not refuse writes.
- The "relax every engine, keep only live-proven rules" variant was tried first and
  rejected by this loop: SQL Server's currency-sign rule was not in the live-proven
  list and its absence let `SELECT … INTO` create a table.
- Full unit suite: see the PR. The pre-existing failure
  `tests/unit/test_connector_egress.py::test_every_connector_on_requests_has_a_row_in_the_matrix`
  (Trino missing from the egress matrix) fails identically on `origin/main`.
- `tests/unit/test_query_concurrency.py::test_a_burst_waits_its_turn_first_come_first_served`
  failed once under `-n 8` and passes alone; timing-sensitive under load.
