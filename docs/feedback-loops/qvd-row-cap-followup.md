# Feedback Loop — QVD "Max Rows per File": review follow-up

A review of the row cap (`docs/feedback-loops/qvd-row-cap.md`, PR #2077) found
eight ways it could load the wrong rows, hide a table, or mislead the agent.
This loop reproduces each one, fixes it, and checks the fixes on a running
stack.

## What was wrong (each validated by a failing test before the fix)

| # | What an admin or user saw | Cause |
|---|---|---|
| 1 | Two connections on the same file with different caps: one of them always "not ready", the file converted again every hour | A finished conversion deleted every other cache of the file (`_ensure_parquet`) |
| 2 | A table that answered questions disappears when its file grows past the cap, until the next conversion | The stale-cache lookup only accepted a cache with the same `_first<N>` suffix (`_find_any_parquet`) |
| 3 | The agent presents a count over the first N rows as the full total | `qvd_sample` is written to the catalog at indexing; the hourly warmup converted under the cap without updating it |
| 4 | The cap is ignored and the whole file converts (the disk-fill case the cap exists for) | A header with no readable row count read as 0 rows, "not over the cap" (`_applied_cap`) |
| 5 | One worker shows a table as not ready, or without its sample note, until restart | A failed header read was cached as 0 rows for the life of the process (`_record_count`) |
| 6 | One file deleted mid-run fails the whole indexing run when a cap is set | The pre-scan of a capped warm called `os.stat` outside the per-file error handling |
| 7 | A cap of 0 or 1.5 saves, then every query, refresh and warmup of the connection fails | `QVDConfig` was not validated on save; the form field had no `min` |
| 8 | Slower agent steps on a capped connection with many files | The client description re-read each sampled file's header on every prompt |

## Loop A — deterministic (real converter, checked-in fixtures)

```
cd backend && TESTING=true QVD2PARQUET_BIN=../tools/qvd2parquet/target/release/qvd2parquet \
  .venv/bin/python -m pytest -q tests/unit/test_qvd_max_rows.py
57 passed

.venv/bin/python -m pytest -q tests/e2e/test_connection.py -k qvd_row_cap -m e2e --db=sqlite
4 passed
```

With the application changes stashed, 16 of the unit cases and all 4 API cases
fail. The new tests state the contract for any cap:

- Connections with different caps on one file each keep their own table, and
  warming one never converts the file again for another (issue 1).
- A reloaded file keeps answering from the previous conversion until the next
  warm, whether it grew past the cap, shrank under it, or stayed cut; and the
  rows come from this connection's previous cache, not another connection's
  smaller cut (issue 2).
- `sample_state()` (what the catalog should say) follows the file after a
  reload (issue 3).
- A file with no readable row count obeys the cap; it is reported as a sample
  until its conversion shows it fits under the cap (issue 4).
- A failed header read raises, is not remembered, and costs only that file
  (issues 5, 6); a file that vanishes during a warm fails alone, with or
  without a cap (issue 6).
- An unusable cap is refused by `POST /api/connections`,
  `POST /api/connections/test-params` and `PUT /api/connections/{id}`; the
  form schema carries `minimum: 1` (issue 7).

## Loop B — live (full stack, enterprise license, real converter)

- **Stack:** `tools/agent/boot_stack.sh --dev` on SQLite.
- **Data:** `tools/agent/qvd_row_cap/make_qvds.py --rows 400000` and
  `--rows 2000000`; the connections read a folder that starts with the
  400,000-row `sales_orders.qvd`.
- **Connections on that one folder:** "Qlik sales QVD folder" with a cap of
  1,000,000, created through the agent wizard (`connect_ui.cjs`); "Qlik full"
  (no cap) and "Qlik first 100k" (cap 100,000), created through the API.
- **Script:** `tools/agent/qvd_row_cap/followup_live.py <phase>`: every line
  below is one of its checks.
- **LLM:** the stub `stub_llm_qvd_sample.py`. The sandbox's Anthropic key had
  no credit ("credit balance is too low"), so no real-model chat was run.

| Phase | Observed |
|---|---|
| `setup` | `max_rows` 0, -5 and 1.5 refused on create (400 `connection.config_invalid`), 0 refused on update |
| `setup` | Each connection reindexed twice in turn: all three keep answering (400,000 / 400,000 / 100,000 rows) from the same cache files (inodes unchanged, no reconversion) |
| `grow` | The file is replaced by the 2,000,000-row version. Before any conversion, all three connections still list `sales_orders` and answer 400,000 / 400,000 / 100,000 rows |
| `sweep` | `warm_all_qvd_caches()` converts: 1,000,000 / 2,000,000 / 100,000 rows. It logs `qvd.warmup.samples_changed` for the two capped connections and reindexes them; "Qlik full" is not reindexed |
| `sweep` | Catalog after: `{"kept_rows": 1000000, "total_rows": 2000000}` on the 1M connection (was: no sample), `total_rows` 2,000,000 on the 100k one (was 400,000), nothing on "Qlik full" |
| `sweep` | Three caches for `sales_orders`, one per cap, none left from the old file version |
| Chat (UI) | "How many orders…" on the 1M agent: 1000000 orders, with "the first 1,000,000 of 2,000,000 rows" note; the planner prompt carries `<qvd_sample kept_rows="1000000" total_rows="2000000">` |

| Form (UI) | "Max Rows per File" set to 0: the browser refuses it ("Value must be greater than or equal to 1"), no request is sent |

The first two asks after the sweep were answered from the planner's schema
cache, built by an ask made just before the sweep (see the notes below); the
ask in the table is the first one after it expired.

Screenshots: `media/pr/claude-clever-wozniak-2mobzj/`.

The loop found one bug in the first version of the fix. With "Qlik first
100k" on the same file, the 1M connection's fallback after the reload picked
the newest older cache, which was the 100,000-row cut, not its own previous
whole-file cache. The fallback now takes the older cache holding the most
rows (the whole file first); `test_a_reloaded_file_is_served_from_this_connections_previous_rows`
covers it.

## The fix

- **Client**, `backend/app/data_sources/clients/qvd_client.py`:
  - `_read_record_count` returns `None` for "the header gives no count" and
    raises on a read error; only real results are remembered. An unknown
    count converts under the cap.
  - `_drop_superseded` replaces the delete-everything cleanup: caches holding
    the same rows go at once; caches holding other rows go once no warm has
    used them for 24 hours (each warm marks the cache it uses).
  - `_find_any_parquet` serves an older-version cache holding other rows when
    none holds the same rows. A current-version cache holding other rows is
    still never served.
  - `_rows_to_load`, `index_stats` and `_sample_metadata` tolerate a file that
    cannot be read, and use the remembered header count.
  - `warm_all_qvd_caches` calls `_reindex_if_samples_changed` after each
    connection: when the catalog's `qvd_sample` entries differ from what the
    files are now, it starts a reindex (trigger `schedule`).
- **Save path**, `backend/app/services/connection_service.py`: QVD configs are
  validated with `QVDConfig` (`_validate_connection_config`).
- **Form**, `backend/app/schemas/data_sources/configs.py`: `minimum: 1` on the
  property, where `ConnectForm.vue` reads it.

## What this proves / regression notes

- Not changed on purpose: resumable parts of another cap are still removed
  when a conversion starts. They are what a whole-file conversion that filled
  the disk leaves behind, and the capped conversion needs that space. A
  second connection with another cap only loses the progress of an
  interrupted conversion.
- After a cap change, the previous cache stays for up to 24 hours (it may
  belong to another connection). Before, it was deleted at once.
- During the stale window after a reload, the planner's catalog and the data
  agree (both are the previous version); the code-generation description is
  computed live from the file header and can already name the new sample.
- The planner's schema context is cached per process for 5 minutes
  (`context_hub._SCHEMA_CACHE`). A reindex started in another process (as in
  this loop's `sweep` phase) reaches the planner after that, as before.
- Seen during the loop, unrelated: the dev backend (`--reload`) hung on
  "Waiting for background tasks" after a source edit and had to be restarted;
  the Nuxt dev server answered 503 for about 90 seconds after a restart.
