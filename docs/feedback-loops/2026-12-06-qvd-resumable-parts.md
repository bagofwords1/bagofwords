# Feedback Loop — resumable QVD → Parquet conversion that still ends in one file

Follow-up to [`2026-12-06-qvd-single-flight.md`](2026-12-06-qvd-single-flight.md).
That loop stopped two converters running at once. This one covers the other half
of the report: a conversion that dies at ~75% (OOM kill, cancel, warm timeout)
started over from row 0 on the next attempt.

Claim validated here: the converter saves its output in size-bounded Parquet
parts (256 MiB by default). A retry for the same version of the file keeps the
verified parts and converts only the rest. The parts are then merged into **one**
Parquet file, row for row identical to an uninterrupted conversion, and the
parts directory is removed.

## Design (as built)

`tools/qvd2parquet/src/main.rs`, `--parts-dir <dir> [--part-bytes <n>]`:

- **Cut by size, not time or row count.** A part closes once its encoded size
  (`bytes_written + in_progress_size`) reaches `--part-bytes`, checked after each
  65,536-row chunk. A 1 GB QVD gives 2 parts at 256 MiB. There is no part cap.
- **Durable parts.** Each part is written to a hidden `.part-N.parquet.tmp`,
  `fsync`ed, renamed to `part-N.parquet`, and the directory is `fsync`ed. A part
  either exists whole or not at all.
- **Self-describing parts.** The footer key `qvd2parquet.part` records the format,
  the source size and mtime (ns), the total rows, and `start_row`/`end_row`.
- **Resume.** `reconcile_parts` keeps the leading run of contiguous parts whose
  footer matches this source, schema and row count. It deletes everything from
  the first bad, missing or foreign part on. Conversion restarts at that part's
  `start_row`.
- **Jump to a start row without re-reading.** `ShiftedReader` wraps the QVD so
  reads at or past the row index start skip `start_row × record_size` bytes.
  The `qvd` crate then decodes only the remaining rows. Symbol tables are still
  loaded, so memory is the same as before.
- **Merge in constant memory.** `SerializedRowGroupWriter::append_column` copies
  the compressed column chunks of every part into the output without decoding,
  and drops the part key from the footer.
- **stderr protocol** for the backend: `resume <start> <kept> <total>`,
  `part <idx> <start> <end> <bytes>`, `progress <done> <total>`.

Backend (`backend/app/data_sources/clients/qvd_client.py`):

- Parts live in `qvd_cache/<cache>.parts/`. They are kept on cancel, timeout and
  failure; only the temporary output is removed. They are deleted after the
  merged file is published.
- Parts of an older version of the same file are pruned before converting, as
  are any parts directory untouched for 7 days.
- `BOW_QVD_PART_BYTES` overrides the part size (default 256 MiB).
- Saved rows reach the indexing run as `stats_json.conversion_rows_saved` and
  `conversion_rows_total`. The progress line shows "· N% saved" while
  converting, and a stopped run says the next reindex continues from N%.
- While another worker holds the conversion lock, the phase reads "Waiting for
  another conversion to finish" instead of looking stuck.

## Loop A — deterministic tests (no external services)

```bash
(cd tools/qvd2parquet && cargo test --release && cargo build --release)
cd backend
TESTING=true ENVIRONMENT=production uv run pytest -q \
  tests/unit/test_qvd_resumable_conversion.py tests/unit/test_qvd_convert_lock.py \
  tests/unit/test_connection_indexing_liveness.py
```

Rust (8 new tests): merged parts equal a single pass; a large part size gives
one part; resume keeps valid parts; a gap is not trusted; a changed source is
discarded; a read from a start row equals the tail of a full read; empty QVD;
the footer record round-trips.

Python. These run the real binary on `backend/tests/config/orders_150k.qvd`
(150,000 synthetic rows, 774 KB) and skip without it. CI now builds it in the
`unit-tests` job.

| Test | Fails when |
|---|---|
| an interrupted conversion resumes to the same rows | parts are not used, or are discarded on cancel |
| a finished conversion leaves one Parquet file | parts are not removed after the merge |
| parts of an older version are not reused | a changed source resumes from stale parts |
| warming reports saved rows to a callback | saved rows are not reported |
| a waiting worker reports that it is waiting | the wait is silent |
| a conversion that stops short reports the rows it saved (service) | `report_saved` is not wired to the run |
| a finished conversion reports no saved rows (service) | a complete run still shows "% saved" |

Each was checked against the mutation in its row: it fails with the mutation and
passes without it.

## Loop B — real converter, real data

Same 1.0 GB QVD as the single-flight loop: NYC TLC yellow-taxi trips, Jan–Jun
2024, 20,332,093 rows × 19 columns (public data; how it was built is in that
doc). Helpers next to this doc:

```bash
BIN=tools/qvd2parquet/target/release/qvd2parquet
K=docs/feedback-loops/2026-12-06-qvd-resumable-parts.kill.py      # SIGKILL at 75% or during merge
C=docs/feedback-loops/2026-12-06-qvd-resumable-parts.compare.py   # row-for-row comparison
$BIN trips.qvd ref.parquet                                         # single-pass reference
python3 $K $BIN trips.qvd out.parquet parts 0.75 [part_bytes]      # killed, like the OOM
$BIN trips.qvd out.parquet --parts-dir parts [--part-bytes N]      # the retry
(cd backend && uv run python ../$C ../ref.parquet ../out.parquet)
```

| Scenario | Result | Time | Rows differing from single pass |
|---|---|---|---|
| single pass (no parts) | 1 file, 419 MB | 31.0 s, peak RSS 1,925 MB | — |
| parts at 256 MiB, uninterrupted | 2 parts (270 MB + 148 MB) → **1 file**, parts dir removed | 32.3 s, peak RSS 1,927 MB | 0 |
| SIGKILL at 75% (row 15.3M), 256 MiB parts | part 0 kept, torn `.tmp` dropped; resumed at row 13,107,200 | **16.8 s** vs 32 s | 0 |
| SIGKILL at 75%, 32 MiB parts | 9 parts kept; resumed at row 14,811,136 | **11.9 s** | 0 |
| SIGKILL during the merge | all 13 parts kept, no output; rerun only merges | **2.5 s** | 0 |
| last part truncated (torn write) | rejected; redone from row 19,726,336 | 5.2 s | 0 |
| middle part (5 of 13) deleted | parts 0–4 kept, 5+ redone (no gap trusted) | 22.1 s | 0 |
| part 3 footer corrupted (same size) | parts 0–2 kept, 3+ redone | 24.6 s | 0 |
| source QVD rewritten (new mtime) | all parts discarded; from row 0 | 31.8 s | — |

"0" means the same row count, schema and per-row hash at every position: no
gaps, duplicates or reordering. Peak memory does not change with parts. The
merge streams column chunks, and the symbol tables load once per run.

## Loop C — live stack (backend + UI)

`tools/agent/boot_stack.sh --dev` with `QVD2PARQUET_BIN` set to the release
binary. A QVD connection on the same 1 GB file was created through the API.
The converter was `SIGKILL`ed once the run reported its first saved part.

- The run **completed**: the catalog was indexed and the warm failure was
  non-fatal. `stats` reported `conversion_rows_saved: 13107200`,
  `conversion_rows_total: 20332093`.
- `qvd_cache/<hash>.parts/` held `part-00000.parquet` plus the torn
  `.part-00001.parquet.tmp`; the next attempt drops the `.tmp`.
- The Manage connection panel shows "64% of the data cache conversion is
  saved. The next reindex continues from there." Screenshots are in
  `media/pr/qvd-resumable-parts/`.

## What this proves / limits

- A conversion killed at 75% keeps what it saved, and the retry resumes rather
  than restarting. The output is still a single Parquet file, identical to the
  uninterrupted one. The parts are gone once it is published.
- Part validity is checked on the footer: source version, range, schema and row
  count. Corruption inside a part's data pages is not detected. Torn writes
  cannot happen because a part only appears after `fsync` and rename.
- Memory is unchanged: the converter still loads every symbol table. Parts
  bound the lost **work**, not the peak memory.
- PR #2054 (single-flight lock) was re-verified with its loop. Parts directories
  are only written by the lock holder.
