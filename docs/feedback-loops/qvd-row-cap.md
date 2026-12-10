# Feedback Loop — "Can we load a QVD but only part of it?"

A QVD connection converts each file whole into a cached Parquet before it can
be queried. A very large file (tens of GB) can fill the disk during that
conversion: indexing then reports *completed*, but the table never becomes
queryable. Admins asked for a way to load only the first N rows of such a file.
This loop builds and checks a **Max Rows per File** setting on the QVD
connector. It cuts only the files larger than N, keeps smaller files whole,
and tells the agent which tables are samples so it never presents sample
totals as complete.

## Root cause (validated)

- Before this change, the converter had no row bound.
  `tools/qvd2parquet/src/main.rs` streamed every record up to
  `header.no_of_records`, so the Parquet cache held the whole file.
- `QVDClient._ensure_parquet` (`backend/app/data_sources/clients/qvd_client.py`)
  always asked for a full conversion. The connection config
  (`QVDConfig`, `backend/app/schemas/data_sources/configs.py`) had no setting
  to bound it.
- The qvd crate's `QvdStreamReader.next_chunk` stops at
  `header.no_of_records`. Lowering that field before reading therefore reads
  exactly the first N records and never touches the rest of the bit-packed
  index. The symbol tables still load whole, because they come before the
  rows.

## Loop A — deterministic reproduction (no external services)

The converter, with a mutation check (removing the cap line makes the cap
tests fail):

```
cd tools/qvd2parquet && cargo test --release --locked
test result: ok. 20 passed; 0 failed
```

The backend runs on the real converter binary with copies of the checked-in
fixtures `orders_150k.qvd` (150,000 rows) and `test_source.qvd` (120 rows):

```
cd backend && TESTING=true QVD2PARQUET_BIN=../tools/qvd2parquet/target/release/qvd2parquet \
  .venv/bin/python -m pytest -q tests/unit/test_qvd_max_rows.py
38 passed
```

The tests assert the general invariants:

- Exactly the first N rows are kept, compared against the full conversion.
  The caps tested are 1, 119, 120, 15,000, 65,536, 65,537 and 149,999. They
  straddle the chunk and resumable-part boundaries, using
  `BOW_QVD_PART_BYTES=65536`.
- A cap above every file changes nothing.
- A capped cache and a whole cache are never served for each other.
- Changing the cap reconverts the file and keeps a single cache per file.
- Progress totals and index stats count the rows that are loaded.
- The connection test names the files that will be cut.
- The schema context marks exactly the cut tables. It includes the
  presentation note once, and nothing when no file is cut.
- The connection form offers the field.

Without the change, the file fails at import (`QVDClient` takes no `max_rows`),
and the converter rejects `--max-rows`.

## Loop B — live confirmation (full stack, stubbed LLM)

- **Stack:** `tools/agent/boot_stack.sh --dev` on SQLite, with the real
  converter.
- **Data:** synthetic files from `tools/agent/qvd_row_cap/make_qvds.py`:
  - `sales_orders.qvd`: 2,000,000 rows, 2,500 a day from 2019-01-01.
  - `regions.qvd`: 5 rows.
- **LLM:** `tools/agent/qvd_row_cap/stub_llm_qvd_sample.py`, an
  OpenAI-compatible stub that drives the real planner, code generation,
  sandbox and client. It also checks that the planner prompt carries the
  sample markers and the code-generation prompt carries the description line.
- **UI:**
  - `connect_ui.cjs` creates the agent and its connection through the wizard.
  - `chat_ui.cjs` asks the questions in a report.

What was observed:

| Step | Result |
|---|---|
| Connect form | "Max Rows per File" field, set to 500000 |
| Connection test (new) | "Connected successfully. Found 2 tables. 1 QVD file(s) have more than 500,000 rows: only their first 500,000 rows will be loaded." |
| Indexing | 500,005 / 500,005 rows; stats `row_count` 2,000,005, `loaded_row_count` 500,005, `sampled_file_count` 1 |
| Cache | `<hash>_<mtime>_v2_first500000.parquet` (3.9 MB) for sales_orders; plain `_v2.parquet` for regions |
| Planner context | `<qvd_sample kept_rows="500000" total_rows="2000000">` on sales_orders only; index item `kept_rows`/`total_rows`; presentation note once |
| Code-generation context | "Sampled tables: sales_orders (first 500,000 of 2,000,000 rows)." |
| Chat: "How many orders…" | 500000, 2019-01-01 → 2019-07-19, with the sample note |
| Chat: "Show orders by region" | the join with the whole regions table returns 5 × 100,000 rows |
| Cap → 250000, reindex | 250,005 rows loaded; only `_first250000.parquet` remains |
| Cap cleared, reindex | 2,000,005 rows; plain `_v2.parquet` (13.9 MB); no sample stats |
| Cap → 500000, test the saved connection | "Successfully verified 2 QVD file(s). 1 QVD file(s) have more than 500,000 rows: only their first 500,000 rows will be loaded." |

The loop found one problem, which is now fixed. Testing a *saved* connection
returns the client's message as is, and `notes` are dropped on that path
(`connection_service.test_connection`). So the sample warning is now also
written into the message. The new-connection test replaces the message and
appends the notes, so the warning is never shown twice.

Screenshots: `media/pr/claude-nifty-darwin-wwp5go/`.

## The fix

- **Converter**, `tools/qvd2parquet/src/main.rs`:
  - New `--max-rows N` option, in one-pass and resumable modes.
  - Resumable parts record their `row_limit`, so a part written under another
    cap is never resumed.
  - Parts from before this change read as uncapped.
- **Client**, `backend/app/data_sources/clients/qvd_client.py`:
  - `max_rows` config. A file is cut only when its record count is larger
    than the cap.
  - A cut file's cache name gets a `_first<N>` suffix, so a capped cache and
    a whole cache are never mixed up.
  - Cut tables carry `metadata_json.qvd_sample = {kept_rows, total_rows}`.
  - The connection test notes and stats report the cut.
  - The client description lists the sampled tables.
- **Config**, `backend/app/schemas/data_sources/configs.py`: an optional
  `max_rows`, at least 1. The form renders it as a number field.
- **Agent context**, `backend/app/ai/context/sections/tables_schema_section.py`:
  - A `<qvd_sample>` tag and index attributes mark sampled tables.
  - One presentation note: describe results as covering the sample, never as
    complete totals.

## What this proves / regression notes

- The rows kept are always the first N rows in file order. This is a head,
  not a random sample, which the agent note states. A random sample would
  need the whole index to be read.
- Known limit: two connections on the *same* file with different caps share
  one cache slot, one file per source. They would reconvert alternately.
  This is not expected in practice; give them the same cap.
- Unrelated, seen during the loop. Each reproduces without this change:
  - `test_sharepoint_2010_client` separator tests fail in this sandbox
    (CA-bundle environment).
  - The `test_duckdb_client_guard` relative-URI test fails.
  - The wizard's table step sometimes stays on "Loading schema…" until the
    page is reloaded.
  - The dev backend (`--reload`) can hang on "Waiting for background tasks"
    after a source edit.
