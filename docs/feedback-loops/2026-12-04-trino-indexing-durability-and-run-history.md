# Trino indexing durability and the Indexing tab (run history)

Two reports started this: a Trino/Starburst catalog of about 70k tables whose
indexing failed after two hours with "Catalog discovery incomplete; previous
catalog retained", and a run that ended as "Indexing stopped reporting" with one
log line. Plan: `docs/design/indexing-resilience-and-run-history-plan.md`.

## What changed

- **Trino discovery reads one schema at a time** (`table_schema = '<name>'`,
  pushed down), six at once, each retried with backoff. A schema that still
  fails is skipped: its earlier tables stay in the catalog, the run completes,
  and the run records which schema, why, how many attempts and the query id.
  Comments are kept; when only the comment read fails, columns are kept and
  earlier descriptions are carried over.
- **Every run keeps its log and who started it** (`trigger_source`,
  `triggered_by_user_id`; migration `idxtrigger01`). The last 50 runs of the
  past 90 days are kept per catalog.
- **Manage connection → Indexing tab**: current state, Reindex / Stop, the run
  list (status, started, duration, triggered by, result) and each run's log
  with Copy and Download. "Refresh shared schema" is now "Reindex".

## The loop

Stack: `tools/agent/boot_stack.sh --dev`, Trino 476 with a Hive metastore in
Docker (10,001 tables in 52 schemas, plus a deliberately slow catalog), and a
small HTTP proxy between BOW and Trino that fails or delays statements by SQL
substring. The connection points at the proxy, so faults are injected without
touching the product. Driven first with the client alone, then through the UI
with Playwright (the retry, skip, all-fail and stop rows below).

| Injected fault | Observed |
|---|---|
| none, 10,001 tables | indexed in about 45 s; slow catalog 64 s (136 s before) |
| one 401 on a schema's result page | `Retrying hive.s7 (attempt 2 of 3)`, run completes with every table |
| 500 on every read of one schema | 3 attempts, `Skipped hive.s9 … Tables indexed for it earlier are kept`; run Completed, 2,401 tables still in the catalog, "1 part skipped" in the list with the reason |
| 403 on the comments read | columns kept, one note in the log |
| 401 on everything | run Failed in about 8 s: "Could not read the catalog: HTTP 401 … (3 schema(s) failed the same way, none could be read)" |
| slow reads, Stop pressed mid-run | Stopped; the next Reindex is "Attempt #2", reuses the 6 schemas already read |
| host unreachable | the connection error, not "discovery incomplete" |

Also checked in the browser: live phase and progress while running, status
filter, log copy and download, Hebrew (RTL) and dark mode, and that a member
without `manage_connection` gets 403 from both run endpoints.

Screenshots: `media/pr/indexing-run-history/`.

## Tests

```sh
cd backend
ENVIRONMENT=production .venv/bin/python -m pytest -p no:cacheprovider --db=sqlite \
  tests/unit/test_trino_client.py tests/unit/test_connection_indexing_run_log.py \
  tests/unit/test_user_facing_error.py -q
ENVIRONMENT=production .venv/bin/python -m pytest -p no:cacheprovider --db=sqlite \
  tests/e2e/test_connection_indexing_history.py -m e2e -q
```

## Found on the way

- The panel kept its idle 20-second poll after Reindex, so the headline said
  "Running" with no phase. Reindex now restarts the poll.
- A failure read as the same sentence three times ("Failed to refresh schema:
  X; caused by RuntimeError: X; caused by …"). `user_facing_error` no longer
  repeats a cause its wrapper already quotes.
- Log lines from reader threads could land before progress lines queued
  earlier; notes now flush progress first.

## Not done

- Other connectors still treat a partial read as all-or-nothing; only their
  "discovery incomplete" message now carries the reason.
- Table comments are stored for Trino only.
- Not run against a Kerberos-protected Starburst cluster of the reported size;
  the largest live run here is 10,001 tables.
