# Feedback Loop: "Indexing failed while reading the catalog: Catalog discovery incomplete; previous catalog retained" on large schemas

Customers with large catalogs (Starburst, SQL Server, Postgres) cannot index a
connection. On Starburst the run log shows `reading_columns` for 94 minutes,
then `metadata_fallback` for another 33 minutes, then:

```
Indexing failed while reading the catalog: Catalog discovery incomplete;
previous catalog retained (trino catalog)
```

The "Retry" button and "Refresh shared schema" give the same result.
Small connections on the same deployment index normally.

**Claim validated:** a big schema alone does not fail. It fails when the catalog
read on a big schema runs into a limit on the source side, such as a statement
timeout, a maximum run time or a cost governor. Every client reads the whole
catalog in **one statement**. Its fallback is **one other statement** of about
the same cost. So both hit the same limit. The real database error is then
swallowed, and the user sees a generic message.

Reproduced on Postgres, Trino and SQL Server. Each failed only when the database
was big, and the same limit let a small database through.

## Status on latest `main` (`585fba940`, 2026-12-06)

The bug was first reproduced on `2e5d52e1e` (Nov 24, the customer's line). All
scenarios were then re-run on latest `main`, with the same databases and the same
source limits.

| Scenario (30k tables, source limit on) | `2e5d52e1e` | `main` `585fba940` |
|---|---|---|
| **Trino** re-index, `query.max-run-time=60s` | ❌ "incomplete (trino catalog)" | ✅ **Fixed.** Read 152 schemas, 6 at a time; 30,000 tables in 160s (`8b3a9aaaa`) |
| **Postgres** re-index, `statement_timeout=2s` | ❌ "incomplete (postgresql catalog)" | ❌ **Still fails.** The message now includes the reason: `…(postgresql catalog: OperationalError: (psycopg2.errors.QueryCanceled) canceling statement due to statement timeout …)` |
| **Postgres** create | ❌ 400, generic | ❌ 400, now with the reason |
| **SQL Server** re-index, cost limit 50 | ❌ 8649 cost-limit error | ❌ **Still fails**, same message |
| **SQL Server** create | ❌ 400, 8649 | ❌ 400, 8649 |
| **SQL Server** FK discovery, no limit | ~33 min (one query per table) | ✅ **Fixed.** 0.15s; full 30k-table index in 48s (`62c13bcc9`) |
| **SQL Server** create, no limit | over 10 min, request blocked | ⚠️ 30.7s. Still a full catalog read in the request, but no longer blocking |

**New on `main`:** the Trino per-schema reads run 6 at a time
(`BOW_TRINO_DISCOVERY_WORKERS`, `trino_client.py:155`). On the 5 GiB test coordinator
this got Trino **OOMKilled three times** during the run. The run still completed:
7 schema reads were retried (`BOW_TRINO_DISCOVERY_RETRIES`). On a shared or small
Starburst cluster, 6-way metadata reads are a load risk.

**Fix in review: #2045** reads PostgreSQL and SQL Server one schema per
statement with retry and skip-and-keep, validates connections with a table
count, and lowers Trino's default parallelism to 3 with back-off. On the same
databases and limits as below, all three engines index the full 30,000 tables,
and creating a connection on a 30,000-table database takes 0.9s.

**Still open on `main`:** the Postgres and SQL Server parts of fixes 2, 3, 4 and 5
below, and the plain-language hint in fix 1. Done: fix 1's raw reason (Postgres and
Trino; SQL Server always showed its error), fixes 4–5 for Trino (#2029, released in
#2030) and fix 6 (released in #1990, which also added durable indexing progress,
resume and a working Stop).

## Root cause (validated)

1. **The whole catalog is read in one statement, so its cost grows with the schema.**
   - Postgres: `_get_tables_enriched` reads `information_schema.columns` joined to
     `pg_statio_all_tables` and `pg_description` in one query
     (`backend/app/data_sources/clients/postgresql_client.py:208`). *Unchanged on `main`.*
   - Trino (as of `2e5d52e1e`): `information_schema.tables`,
     `system.metadata.table_comments` and `information_schema.columns` per catalog.
     Each was one statement for the whole catalog. On Trino and Starburst the cost is
     much higher, because the coordinator fetches metadata from the underlying
     connector table by table. *Fixed on `main` by `8b3a9aaaa`: one statement per
     schema (`trino_client.py:784`, `_read_schema` at `:955`).*
   - SQL Server: `INFORMATION_SCHEMA.COLUMNS` joined to `sys.columns` and
     `sys.extended_properties` (`backend/app/data_sources/clients/mssql_client.py:513`). *Unchanged on `main`.*
2. **The fallback cannot recover from a size-related failure.** Every
   `get_tables()` catches any exception from the enriched query and runs
   `_get_tables_basic()`. That is the same full-catalog read without comments, so it
   fails on the same limit (`postgresql_client.py:198`, `mssql_client.py:503`).
   *Still the case on `main` for Postgres and SQL Server; both logs still show
   `metadata_fallback` after the timeout.*
3. **The real error was swallowed** (as of `2e5d52e1e`). When the basic query
   failed, Postgres and Trino called `mark_discovery_incomplete("<engine> catalog")`
   and returned `[]`. The exception only went to stdout or the server log, and
   `require_complete_discovery` raised the generic
   `Catalog discovery incomplete; previous catalog retained (<engine> catalog)`
   (`backend/app/data_sources/clients/discovery.py:128` on `main`). An admin could
   not tell from the UI that a timeout or limit had killed the query.
   *Fixed on `main`:* `mark_discovery_incomplete(scope, reason)`
   (`discovery.py:52`) adds the masked reason to the message, and Postgres passes
   it (`postgresql_client.py:405`). 42 clients call `mark_discovery_incomplete`,
   so check that each one passes its reason.
   SQL Server's `_get_tables_basic` raises instead, so on MSSQL the user always saw
   the real error (`mssql_client.py:577`).
4. **There is no progress during the read.** `reading_columns` produces no events
   until the full result has been fetched. Trino spent 185s with no events. The
   customer's run shows 94 minutes in `reading_columns` with nothing logged. The
   15-minute no-progress timeout (`_IDLE_TIMEOUT_SECONDS`,
   `backend/app/services/connection_indexing_service.py:316`) should have stopped
   that run. *Hypothesis:* the customer has `BOW_INDEXING_IDLE_TIMEOUT_S` raised.
   To confirm with the customer.

### Two more big-schema problems found while reproducing

5. **SQL Server checks foreign keys with one query per table.**
   `attach_foreign_keys` calls `inspector.get_multi_foreign_keys(schema=...)`
   (`backend/app/data_sources/fk_reflection.py:109`). The MSSQL dialect has no
   batched version, so SQLAlchemy ran its `fk_info` query once per table. Measured
   on `2e5d52e1e`: 8,161 queries in 547s, about 67ms each. For 30k tables that is
   about 33 minutes, inside discovery and before anything is saved. *Fixed on `main`
   by `62c13bcc9`: one `sys.foreign_key_columns` query (`mssql_client.py:638`);
   measured 0.15s for 30k tables.*
6. **Creating or editing a connection runs the full catalog read inside the save
   request.** `_acount_tables_for_validation` uses a cheap `count_tables()` only if
   the client has one (`backend/app/services/connection_service.py:416`). Trino,
   Oracle, Teradata, Athena and SQLite have it; Postgres and MSSQL don't. For those
   two, validation calls the full `client.get_tables` in the request
   (`connection_service.py:3599`). *Still the case on `main`.* Effects:
   - A big SQL Server create blocked the HTTP request for more than 10 minutes.
   - Once the catalog is too big to read, **"Edit settings" can no longer be saved
     at all**: the PUT is rejected with "Updated configuration is invalid: Connected
     but cannot read schema …". So the admin can't fix the settings (for example,
     narrow the schema) from the UI.

## Loop A: live reproduction (DevBox + test databases)

The first runs used commit `2e5d52e1e`, the last commit before the late-November
indexing rework. The customer's message format exists from `4dab6e6bc` onward; the
incomplete-discovery check came in with #1583 (`62b37a8e5`). Every scenario was
then re-run on `main` `585fba940`; the results are in the status table above.
Line references in this doc are for `main` `585fba940`.

```bash
bow-stack switch 2e5d52e1e          # or: bow-stack switch main
                                    # DevBox; elsewhere: git checkout + boot_stack.sh
source tools/agent/devbox_env.sh
```

### Data sources

| Source | How it was run | Big catalog | Control |
|---|---|---|---|
| Postgres 16 | `devbox_postgres_deploy` sandbox | db `bigschema`: 150 schemas × 200 tables × 25 cols = **30,000 tables / 750,000 columns**, with table and column comments | `world_happiness` (1 table) |
| SQL Server 2022 (`mcr.microsoft.com/mssql/server:2022-CU16`) | Pod in namespace `bow-indexing-repro`, same image and environment as the Testcontainers MSSQL module (no Docker daemon in the DevBox) | db `bigschema` and `growing_db` (200 tables growing to 30,000), same shape, `MS_Description` comments | `small_db` (5 tables) |
| Trino 470 (`trinodb/trino:470`) | Pod in `bow-indexing-repro`, catalog `bigpg` = `postgresql` connector to the 30k-table Postgres db (stands in for a large federated Starburst catalog) | `bigpg` (30,008 tables) | `tpch` (72 tables) |

Helper scripts, next to this doc (`docs/feedback-loops/2026-12-06-large-schema-indexing-failure.*`):

| File | What it does |
|---|---|
| `.make_pg_schema.py` | Builds the Postgres schemas with server-side `DO` loops (~80s for 30k tables). |
| `.make_mssql_schema.py` | Builds the SQL Server schemas with T-SQL loops (~8 min for 30k tables). Running it again with a larger count grows an existing DB. |
| `.drive.py` | Logs in through `/api/auth/jwt/login`, then `POST /api/connections` or `POST /api/connections/{id}/reindex`, and polls `GET /api/connections/{id}/indexing?scope=org`, printing every event and the final status. |
| `.k8s.yaml` | Namespace `bow-indexing-repro` with SQL Server and Trino (with the 60s run-time cap), ClusterIP only. |

Passwords come only from environment variables or Kubernetes secrets, never from
the scripts, this doc or logs.

### Commands

```bash
L=docs/feedback-loops/2026-12-06-large-schema-indexing-failure
# 1. Sources (any cluster the backend can reach; ClusterIP services)
kubectl apply -f $L.k8s.yaml        # plus the two secrets listed at the top of the file
# 2. Big catalogs: Postgres and SQL Server, 150 schemas x 200 tables x 25 columns
python $L.make_pg_schema.py "postgresql://$PG_USER:$PG_PASSWORD@$PG_HOST:5432/postgres" bigschema 150 200 25
SA=$MSSQL_SA_PASSWORD python $L.make_mssql_schema.py mssql.bow-indexing-repro.svc.cluster.local bigschema 150 200 25
# 3. Baseline: index with no limit (passes)
PG_PASSWORD=... python $L.drive.py "PG big" $PG_HOST bigschema
# 4. Turn on the source limits (table below), then re-index the same connection
python $L.drive.py x x x --reindex <connection_id>
# SQL Server "schema grew" case: build growing_db with 1 schema, create the
# connection, then run make_mssql_schema.py again with 150 schemas and re-index.
```

### Source-side limits (one per engine, standing in for the customer's)

| Engine | Limit | Small catalog | 30k-table catalog |
|---|---|---|---|
| Postgres | `ALTER DATABASE … SET statement_timeout = '2s'` | ms | enriched 4.8s, basic 3.4s |
| Trino | `query.max-run-time=60s` in `config.properties` (like a Starburst cluster or resource-group cap) | ~1s | basic `information_schema.columns` **184s** |
| SQL Server | `sp_configure 'query governor cost limit', 50` | estimated cost 0.15 | estimated cost **181.7** |

### Observed

Baselines with no limit: all 30k-table catalogs indexed successfully.
Postgres took 66s, Trino 213s (185s of it with no events in `reading_columns`).

**Postgres, re-index under the limit (FAIL):**
```
Phase: reading_columns
Phase: metadata_fallback          (+2s)
Phase: catalog_ready              (+2s)
Indexing failed while reading the catalog: Catalog discovery incomplete;
previous catalog retained (postgresql catalog)
# backend log only:
Error retrieving tables: (psycopg2.errors.QueryCanceled) canceling statement due to statement timeout
```
Creating a new connection under the limit gives
`400 Connected but cannot read schema: Catalog discovery incomplete; previous catalog retained (postgresql catalog)`.

**Trino, re-index under the limit (FAIL; same as the customer's screenshot):**
```
10:07:03 Phase: reading_columns
10:08:06 Phase: metadata_fallback         (+60s)
10:09:06 Phase: catalog_ready             (+60s)
10:09:07 Indexing failed while reading the catalog: Catalog discovery incomplete;
         previous catalog retained (trino catalog)
# backend log only:
Error retrieving tables: TrinoQueryError(type=INSUFFICIENT_RESOURCES, name=EXCEEDED_TIME_LIMIT,
  message="Query exceeded maximum time limit of 60.00s")
```

**SQL Server, schema grew after setup (`growing_db`: 200 tables indexed, then grown to 30,000), re-index (FAIL):**
```
Phase: reading_columns
Phase: metadata_fallback
Indexing failed during the metadata fallback phase: Failed to refresh schema:
(pyodbc.ProgrammingError) … The query has been canceled because the estimated cost
of this query (180) exceeds the configured threshold of 50. (8649)
```
Creating a new connection and editing its settings also fail, with
`Connected but cannot read schema: … (8649)`.

### Observed on latest `main` (`585fba940`), same limits

**Postgres, re-index (still FAIL; the reason is now shown):**
```
Phase: reading_columns
Phase: metadata_fallback
Phase: catalog_ready
Indexing failed while reading the catalog: Catalog discovery incomplete; previous
catalog retained (postgresql catalog: OperationalError: (psycopg2.errors.QueryCanceled)
canceling statement due to statement timeout [SQL: SELECT table_schema, table_name, …])
```
Creating a new connection also fails: `400 Connected but cannot read schema: …(same)`.

**Trino, re-index (PASS):**
```
Phase: listing_schemas
Reading 152 schema(s) in 1 catalog(s), 6 at a time
Retrying bigpg.sch_0056 (attempt 2 of 3): TrinoConnectionError: … NewConnectionError   (x7, coordinator OOMKilled)
schemas (152/152)
Read 152 of 152 schema(s): 30,000 table(s); 7 retried read(s)
Completed: 30000 tables in 159.668s
```

**SQL Server, re-index of `growing_db` (still FAIL, unchanged):** the same 8649
cost-limit error during `metadata_fallback`. Creating a new connection also fails
with 400 and the same error.

**SQL Server with no limit (FK fix check):** `columns (750000/750000)` at
10:45:37.56, then `Phase: relationships` at 10:45:37.94 and `catalog_ready` at
10:45:38.09. That is **0.15s for foreign keys** across 30k tables (was ~33 min), and
the full index completed in 47.6s. A new connection on the same DB took 30.7s to
create, because the save request still runs the full catalog read.

### Controls

Every small catalog indexed successfully under the same limit, on both commits.
In every failed re-index the previous catalog was kept: table counts stayed at
30,000 for Postgres and Trino, and 200 for `growing_db`.

## Suggested fixes

In priority order. 1–3 are small and fix the customer's symptom. 4–6 remove the
underlying size limit.

### 1. Surface the real error (small, all engines). ✅ Done on `main` for Postgres and Trino
In every `_get_tables_basic` that calls `mark_discovery_incomplete`, include the
redacted exception class and message in the label, not just the engine name.
`discovery.py` already joins up to five labels into the message.

```python
except Exception as e:
    self.mark_discovery_incomplete(f"trino catalog: {type(e).__name__}: {short_reason(e)}")
    logger.exception("Error retrieving tables")
```

Use `app.errors.redact.user_facing_error` (or a short form of it) so secrets stay
masked. Map known causes to plain text, for example:
- Trino `EXCEEDED_TIME_LIMIT`: "the cluster stopped the catalog query after its
  maximum run time; narrow Schema / Additional catalogs or raise
  query.max-run-time for this user"
- Postgres `QueryCanceled`: "statement_timeout"
- SQL Server 8649: "query governor cost limit"

Also replace `print(...)` in `postgresql_client.py:406` with
`logger.exception`. *Still open on `main`.*

*Status:* on `main` the reason appears in the message, but as the raw exception,
including the SQL text. A short plain-language hint per known cause (above) is
still open.

### 2. Don't run a fallback that fails the same way (small). ❌ Open for Postgres and SQL Server; fixed in #2045
`get_tables()` should run `_get_tables_basic()` only when the enriched query failed
for a reason the basic query avoids: a missing `comment` column, or a permission
error on `system.metadata` / `pg_description` / `sys.extended_properties`. On a
timeout, cancel or resource-limit error, re-raise straight away. Today the fallback
doubles the time before the user sees a failure: 94 + 33 minutes for the customer.

### 3. Validate with a cheap count on create and edit (small). ❌ Open for Postgres and SQL Server; fixed in #2045
Add `count_tables()` to `PostgresqlClient` and `MssqlClient`, as Trino and Oracle
already have (`trino_client.py:1235`, `oracledb_client.py:232`). Use `information_schema.tables` for Postgres
(plus materialized views from `pg_class`) and `sys.objects` /
`INFORMATION_SCHEMA.TABLES` for SQL Server. Then the request no longer runs
`get_tables()` (`connection_service.py:3599`), creates return in seconds, and admins
can edit the settings of a connection whose full read currently fails.

### 4. Read the catalog in pages per schema (main fix). ✅ Done for Trino (#2029); ❌ open for Postgres and SQL Server; fixed in #2045

For Postgres and SQL Server, follow the Trino implementation on `main`
(`trino_client.py:784`): list schemas, read each with its own statement, run a few
in parallel with a bounded worker count, retry, skip-and-keep, and stage units.
Replace the single full-catalog statement with one query per schema. For very
large schemas, page by table-name range or keyset (`table_name > :last`,
`LIMIT N`). Each statement then stays small enough for the source's limits. Each
chunk also reports progress through `discovery_items`, which feeds the idle
watchdog with real activity instead of one long silent fetch. Trino: list the
schemas from `information_schema.schemata`, then read
`information_schema.columns WHERE table_schema = :s`. Starburst answers
schema-scoped metadata queries much faster than whole-catalog ones.

### 5. Partial success instead of all-or-nothing. ✅ Done for Trino (skip-and-keep); ❌ open for Postgres and SQL Server; fixed in #2045
With per-schema reads (fix 4), a schema that still fails can be reported through
the existing `unindexed_table_prefixes()` contract
(`discovery.py:85-114`): keep that schema's previous tables and selections, and
refresh the rest. The user then gets "Indexed 148 of 150 schemas; `sch_0042`
timed out" rather than nothing.

### 6. Batch FK reflection on SQL Server. ✅ Done on `main` (`62c13bcc9`, #1990)
`get_multi_foreign_keys` on the MSSQL dialect is one query per table. Replace it
for MSSQL with one set query per schema (or per database) over
`sys.foreign_keys` / `sys.foreign_key_columns`, and do the same for any other
dialect without a native multi-reflection. On a 30k-table database this takes FK
discovery from about 33 minutes to seconds.

### Follow-ups
- **Trino parallel discovery load (new on `main`; addressed in #2045).** 6 schema reads at a time got a
  5 GiB coordinator OOMKilled three times on a 30k-table catalog. Retries absorbed
  it, but on a customer's shared Starburst cluster this is real load. Consider a
  lower default for `BOW_TRINO_DISCOVERY_WORKERS`, or backing off when connections
  are refused, and document the setting for admins.
- Ask the customer for `BOW_INDEXING_IDLE_TIMEOUT_S` and the Starburst cluster's
  `query.max-run-time` / resource-group limits. That confirms which limit stopped
  their 94-minute query.
- Regression tests (per `backend/tests/AGENTS.md`, assert the invariant, not the
  scenario):
  - When a client's catalog statement raises a timeout or cancel error, the
    resulting `IncompleteDiscoveryError` message contains the underlying reason.
  - The basic fallback is not attempted after a timeout.
  - Connection validation does not call `get_tables` for clients that have
    `count_tables`.
  - Discovery issues more than one bounded statement for a multi-schema catalog.
  - All of these can be driven with a stub SQLAlchemy connection that raises
    `QueryCanceled` / `TrinoQueryError(EXCEEDED_TIME_LIMIT)` on the full-catalog
    statement, with no external services.

## What this proves / regression notes

- The failure depends on size only through a limit on the source side. With the
  same limit, every small catalog indexed. With no limit, every 30k-table catalog
  indexed. That makes the general invariant: **no single discovery statement may
  grow with the size of the whole catalog.**
- On latest `main` (`585fba940`), the customer's Starburst/Trino case is fixed and
  the SQL Server FK slowness is fixed. Postgres and SQL Server still fail the same
  way under a source-side limit. Postgres now names the reason; SQL Server already
  did.
- On `2e5d52e1e`, Trino reproduces the customer's phase sequence and message exactly. Postgres
  gives the same message with `(postgresql catalog)`. SQL Server fails for the same
  reason but already shows the real database error. An MSSQL report reading "…
  incomplete … (mssql …)" would need a different code path, so confirm it against
  the customer's own log.
- No pre-existing unrelated failures were hit.
- Not verified: Starburst Galaxy/Enterprise itself (Trino 470 OSS with a federated
  `postgresql` catalog stood in for it), and the exact limit on the customer's side
  (see Follow-ups). The SQL Server and Postgres limits are emulations chosen to make
  cost grow with catalog size; production limits differ in value, not in kind.
