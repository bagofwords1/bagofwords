# Indexing resilience and run history — plan

Status: **plan only, nothing implemented.** To be built with the
`sandbox-feedback-loop` skill (reproduce → fix → verify), one loop doc per phase
in `docs/feedback-loops/`.

## Why

Two customer reports, two different failures:

| Report | What the user saw | What actually happened |
|---|---|---|
| Starburst, ~70,000 tables, Kerberos | "Catalog discovery incomplete; previous catalog retained (trino catalog)" after 2h 7m | The main catalog read failed after 94 min, the fallback re-read everything and failed after 33 min. Both real errors went to the server log only. |
| MSSQL | "Indexing stopped reporting for 23 minute(s) — … restarted or ran out of memory", log with 1 line | The run never left the queue. The worker holding it died or froze; the message blames memory without knowing. |

Neither user could tell what went wrong or what to do, and after a Retry the
failed run's log is no longer reachable from the product.

## What we established (evidence)

Measured on a local Trino 476 + Hive metastore, 10,000 tables × 20 columns, with
BOW's real `TrinoClient`:

| Measurement | Result |
|---|---|
| Whole-catalog column read, metastore latency 10 ms | 136 s (≈15 ms per table, sequential inside Trino) |
| Same, read per schema with 8 in parallel | 23 s (≈6× faster) |
| One schema (200 tables), `table_schema = 'x'` | 3–4 s |
| Table names only, whole catalog | 0.4 s |
| Columns / comment for one table | 0.16 s each |
| Table-comments query | Costs about as much as the column read (second pass over every table) |
| BOW `get_schemas()` end to end, no latency | 52 s, ~250 MB for 200k columns |
| One HTTP 401 injected mid-query | Kills the query. In the column read: whole read lost, fallback restarts from zero. In the comments read: every table comment silently lost. |
| Broken view / Iceberg table with missing metadata (Trino 476 and 413) | Skipped by Trino; does not fail the read |
| Idle watchdog with a silent Trino query | Fires correctly in the repro (customer's 94 silent minutes unexplained) |

From the Trino docs and source:

- `=` and `IN` on `table_schema` are pushed down; our current `NOT IN (…)` is
  not. More than 100 schema prefixes falls back to a whole-catalog listing.
- Client protocol: any HTTP status other than 200/429/502/503/504 means the
  query failed. The Python driver retries only connection errors, timeouts and
  429/502/503/504, 3 times. Our Kerberos hook returns `()` from
  `get_exceptions()`, so nothing Kerberos-related is retried
  (`_trino_kerberos.py`).
- Kerberos: the coordinator keeps no session; every poll needs a fresh token.
- `query.client.timeout` (5 min without client contact) abandons a query.
- Starburst Enterprise caches metastore responses 20 min by default (open-source
  Trino: off). Bulk metadata fetch arrived in Trino 426.

From the connector survey (`backend/app/data_sources/clients/`):

- About 15 clients share "all or nothing, real error hidden" (label only, e.g.
  "(bigquery catalog)").
- Hive, Spark, Iceberg, DuckDB isolate failures per unit but still fail the
  whole refresh.
- Reference patterns that already work: Athena (`aws_athena_client.py:764-931`,
  skip a database, keep its tables, record the reason), multi-tenant Postgres
  (`postgresql_multi_client.py:220-257`, parallel + isolated), Power BI
  (`powerbi_client.py:1590-1615, 2097-2132`, resume units + skip), SQLite (only
  SQL client using `unit_sink`).
- Run rows (`connection_indexings`) are kept forever, but only the latest is
  readable (`GET /connections/{id}/indexing`). Who triggered a run is not stored.
  The event log is capped at 200 lines, oldest dropped.

## Scope

In: phases 1–3 below. Out (for now): lazy / names-first loading, converting the
other connectors, memory work for multi-million-column catalogs.

---

## Phase 1 — Trino / Starburst: per-schema discovery

Files: `backend/app/data_sources/clients/trino_client.py` (Presto inherits it),
`_trino_kerberos.py`. No runner changes expected: `unindexed_table_prefixes` and
`unit_sink` are already honoured.

### Changes

1. **Read per schema.** `SHOW SCHEMAS FROM <catalog>` (minus system schemas,
   intersected with the configured Schema list), then per schema one
   `information_schema.columns … WHERE table_schema = :s` and one
   `information_schema.tables … WHERE table_schema = :s`.
2. **Parallel workers.** `ThreadPoolExecutor`, default 6, env
   `BOW_TRINO_DISCOVERY_WORKERS`. Progress reported from the submitting thread
   after each schema (pattern: `postgresql_multi_client.py`).
3. **Retry a failed schema** up to 2 times with a fresh connection and a fresh
   Kerberos token (`forget()`), short backoff.
4. **Skip and keep.** A schema that still fails is recorded
   `{catalog, schema, reason, query_id}` and reported through
   `unindexed_table_prefixes()` with `unindexed_table_prefix_separator = "."`
   (prefix `schema` in the primary catalog, `catalog.schema` elsewhere) and
   `index_stats()["unreadable_datasets"]`.
5. **When to fail the whole run instead:** every schema failed, or the first N
   (3) consecutive failures share an authentication/connection error. Raise with
   the real, redacted error.
6. **Comments.** `system.metadata.table_comments` filtered by
   `catalog_name = … AND schema_name = …`, inside the same schema unit. A
   comments failure never fails the schema: columns are published, the schema is
   flagged "comments not refreshed", and existing descriptions are kept.
7. **Fallback** (`_get_tables_basic`) only when the error says the `comment`
   column is unsupported, and only for that schema.
8. **Resume.** `get_schemas` accepts `unit_sink`; each finished schema is
   `put("schema:<catalog>.<schema>", payload)`; staged schemas are reused.
9. **Query hygiene.** Session `query_max_execution_time` on discovery queries
   (default 10 min, env override), `client_tags=["bow-indexing"]`, driver
   `max_attempts`/`request_timeout` raised, Trino error name + query id captured
   on every failure.

### To verify before coding

- Does the save step overwrite an existing table description with an empty one?
  (Decides how "keep previous comments" is implemented.)
- Prefix matching for `schema.` vs a table literally named like another
  schema's prefix (`s1.` vs `s10.` is safe; check dotted schema names).
- First index (no previous catalog): skipped schemas are simply absent and must
  be listed in the result.

### Loops (deterministic, no real Starburst)

Fake `TrinoClient.connect()` for unit loops; local Trino + proxies (recipe at
the end) for live confirmation.

| Loop | Before (today) | After |
|---|---|---|
| A1 one 401 during one schema | Whole run fails, "(trino catalog)" | Schema retried and succeeds; run completes |
| A2 one schema always fails | Whole run fails | Run completes; that schema skipped, old tables kept, reason shown |
| A3 every schema fails with 401 | "(trino catalog)" | Run fails with the real error |
| A4 comments query fails | All comments silently lost | Columns published, old comments kept, flagged |
| A5 run interrupted after N schemas, Reindex | Starts from zero | Continues; N schemas not re-read |
| A6 10k tables, 10 ms latency | 136 s + 130 s | ≈25–50 s incl. comments |
| A7 progress | No lines for the whole read | One line per schema; idle watchdog sees activity |

---

## Phase 2 — Shared: say what happened

Files: `backend/app/data_sources/clients/discovery.py`,
`backend/app/services/connection_indexing_service.py`,
`backend/app/models/connection_indexing.py` (+ Alembic migration),
`backend/app/services/scheduled_reindex.py` and the other `start()` callers.

1. **Carry the reason.** `mark_discovery_incomplete(scope, reason=None)`;
   `require_complete_discovery` includes a redacted reason
   (`user_facing_error`) in the message. Skipped-unit warn events show the
   reason, not names only.
2. **Queued line.** Append "Queued (worker pid, memory, N ahead)" when the run
   is created.
3. **Honest reap message.** `_reap_if_stale` distinguishes "never started
   (was queued)" from "stopped while running (last phase X)".
4. **Log cap.** When trimming to 200 lines keep the first lines and all
   warnings/errors; drop repetitive progress lines first.
5. **Who triggered.** New columns `trigger` (`manual` / `schedule` / `created` /
   `edited` / `sign_in`) and `triggered_by_user_id`. `start()` takes both; every
   caller passes them (`data_source_service.py:827,1058`,
   `connection_service.py:877,1247,1313`, `scheduled_reindex.py:165`,
   `routes/connection_oauth.py:470`, `routes/connection.py`). Old rows read as
   unknown.
6. **Retention.** Keep the last 50 runs or 90 days per connection and scope;
   older rows deleted by the existing sweep.

Loops: B1 a queued run whose worker dies → message says "never started", log has
the queued line. B2 a client failure → real reason in `error` and in the log.
B3 a 5,000-line run → start line and errors survive the cap. B4 each trigger
path records the right `trigger`.

---

## Phase 3 — Run history: API and the "Indexing" tab

### API (`backend/app/routes/connection.py`)

- `GET /connections/{id}/indexing/runs?limit&cursor&status` — list, no logs.
  Fields: id, status, trigger, triggered_by (name), scope (shared / user),
  started_at, finished_at, duration, result summary (counts or one-line error),
  skipped units count.
- `GET /connections/{id}/indexing/runs/{run_id}` — one run with events and stats.
- Permission: `manage_connection`, same as the Queries tab. Non-managers keep
  seeing only their own personal runs through the existing endpoints.

### UI (`frontend/components/EditConnectionModal.vue`, new `datasources/ConnectionIndexingPanel.vue`)

New tab **Indexing** next to Settings / Queries (same gate as Queries).

```
Settings   Queries   Indexing
──────────────────────────────────────────────────────────────────
 ✓ Indexed 3 tables · 3s · 12/4 12:53 PM              [ Reindex ]
 Auto-reindex: Every 12 hours (edit)     Next run: 12:53 AM
──────────────────────────────────────────────────────────────────
 Status       Started         Duration  Triggered by       Result
 ✓ Completed  12/4 12:53 PM   3s        Schedule           3 tables
 ✕ Failed     12/3 4:03 PM    2h 7m     Dana (manual)      <real error>
 ⊘ Cancelled  12/3 11:36 AM   23m       Connection created Stopped by Dana
 ▸ row expands: what happened, skipped units + reasons, worker pid/memory,
   full log, [Download log]
```

- The button becomes Stop while a run is active; the active run is a live row.
- Settings keeps its one-line status and button, plus a "View runs" link; the
  inline log moves to the tab.
- Wording: "Indexing" / "Reindex" everywhere (replaces "Refresh shared schema";
  "Reindex shared" / "Reindex mine" where personal catalogs exist).
- Per-user catalogs: managers see a Scope column.
- i18n: `en`, `es`, `he` catalogs in sync; RTL checked for `he`.
- `ui-evidence` skill: before/after screenshots are mandatory for this phase.

Loops: C1 fail a run, Retry, the failed run and its log are still listed.
C2 each trigger shows correctly. C3 a non-manager cannot read the list.
C4 Playwright: open the tab, expand a run, download the log.

---

## Later (not in this plan's scope)

- **Done for PostgreSQL and SQL Server:** the shared helper exists,
  `backend/app/data_sources/clients/schema_discovery.py` (per schema: isolate,
  retry, reason, stage, parallel; `BOW_SQL_DISCOVERY_*` settings). Reproduction
  and evidence: `docs/feedback-loops/2026-12-06-large-schema-indexing-failure.md`.
  The Trino default for parallel readers is now 3 (decision 4 below), because 6
  ran a 5 GiB coordinator out of memory on a 30,000-table catalog; a run halves
  it when the coordinator refuses or drops connections.
- Convert Hive, Spark, Iceberg, DuckDB to skip-and-keep, on the same helper.
- Snowflake: a semantic-view failure blocks the whole publish
  (`snowflake_client.py:331-337`) although its comment says otherwise.
- Azure Data Explorer: fallback returns tables without columns.
- Why the 15-minute idle watchdog did not stop the customer's 94 silent minutes.
- Names-first / on-demand loading — only if a real crawl is still too slow.
- Catalog picker from `SHOW CATALOGS`.

## Decisions needed

| # | Question | Recommended default |
|---|---|---|
| 1 | Reindex button in both Settings and the Indexing tab? | Yes, both |
| 2 | Rename "Refresh shared schema" to "Reindex"? | Yes |
| 3 | Run retention | Last 50 runs or 90 days |
| 4 | Default parallel schema readers | 6, configurable (now 3: see "Later") |
| 5 | Default per-query time limit for discovery | 10 minutes (`BOW_TRINO_DISCOVERY_QUERY_LIMIT`), under the 15-minute idle watchdog |
| 6 | Order of phases | 1 → 2 → 3 (1 unblocks the customer) |

## Ask the customers (no code)

- Starburst: restrict the Schema field; send the backend log lines
  `Trino enriched table introspection failed` and `Error retrieving tables`;
  Starburst version, metastore type and cache settings, access control in use;
  whether a non-Kerberos login is possible for the service account.
- MSSQL: other runs that failed around the same time, pod restarts/OOM, pod
  memory limit, `UVICORN_WORKERS`.

## Local Trino test rig (for Loop B / live confirmation)

Needs Docker. Not part of CI.

```bash
docker network create bowtrino
docker run -d --name metastore --network bowtrino -e SERVICE_NAME=metastore \
  -v $PWD/data:/data apache/hive:4.0.1
# catalog/hive.properties:
#   connector.name=hive
#   hive.metastore.uri=thrift://metastore:9083
#   fs.hadoop.enabled=true
#   hive.non-managed-table-writes-enabled=true
docker run -d --name trino --network bowtrino -p 8080:8080 \
  -v $PWD/catalog:/etc/trino/catalog -v $PWD/data:/data trinodb/trino:476
```

- Seed: `CREATE SCHEMA hive.sN WITH (location='file:///data/hive_sN')`, then
  `CREATE TABLE … (20 columns) COMMENT '…'` from 16 threads (≈50 tables/s).
- Metastore latency: a TCP proxy that sleeps N ms before relaying each
  metastore response, and a second catalog (`hiveslow`) pointing at it.
- Fault injection: an HTTP proxy in front of Trino that answers exactly one
  `GET /v1/statement/…` with a chosen status after N seconds.
- Connect BOW with `TrinoClient(host="localhost", port=8080, catalog="hive",
  user="bow", protocol="http")`.
