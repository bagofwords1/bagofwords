# Feedback loop — high peak memory during QVD indexing

Measure one resumable conversion in isolation. The synthetic input has 48
columns with 65,536 distinct labels each. No server, credentials or database
are needed.

## Root cause

At revision `53c4eb8d7`, `tools/qvd2parquet/src/main.rs:633–654` opened the
symbol tables once to plan and again to convert. The two readers ran in
sequence. Within each open, qvd 0.7.0 held raw bytes while building owned
symbols (`src/streaming.rs:51–65`). Each batch then cloned symbols for
every cell before constructing Arrow arrays (`src/streaming.rs:104–128`
and converter `src/main.rs:212–300`). Parquet also buffered dictionaries
across batches.

## Loop A — reproduce and verify

Use a recent stable Rust toolchain, Python 3 and macOS or Linux. Run from
the repository root with the benchmark present. The temporary directory
keeps the two release binaries separate.

```sh
work=$(mktemp -d)
git archive 53c4eb8d7 tools/qvd2parquet | tar -x -C "$work"
cd tools/qvd2parquet
cargo build --release --locked --manifest-path "$work/tools/qvd2parquet/Cargo.toml" --target-dir "$work/base"
python3 bench_memory.py "$work/base/release/qvd2parquet"
# The baseline exits 1 when it exceeds the fixture budget.
cargo build --release --locked --target-dir "$work/new"
python3 bench_memory.py "$work/new/release/qvd2parquet"
cargo test --release --locked --target-dir "$work/new"
```

Observed on Apple silicon with release builds

| Version | Peak resident memory | 256 MiB fixture budget |
| --- | ---: | --- |
| Baseline | 578.1 MiB | FAIL |
| Compact reader alone | 302.7 MiB | FAIL |
| Compact reader and writer flushing | 221.1 MiB | PASS |

## The fix and limits

`tools/qvd2parquet/src/reader.rs` decodes one field at a time, stores typed
Arrow dictionaries and gathers rows by index. Both modes use 16,384-row
batches. Resume seeks directly to the saved row with the same reader.
`write_batch` checks estimated writer memory after each batch and flushes
at 32 MiB. This can change row group boundaries and compression.

Peak RSS varies by allocator and platform. The budget applies only to this
fixture. All compact dictionaries remain resident, the largest field still
needs temporary decoding space, and a single batch can exceed the flush
threshold. Row caps limit output rows and still require dictionary loading.
