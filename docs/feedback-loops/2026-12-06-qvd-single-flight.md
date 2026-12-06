# Feedback Loop — "Scheduled QVD warmup can start a duplicate conversion during manual reindexing"

Reported: on a multi-worker deployment, a manual reindex and the hourly QVD
cache warmup converted the same QVD at the same time. Each worker tracked
active conversions only in its own memory, so a second worker saw no Parquet
cache and launched a second converter writing the same temporary file. The
host ran out of memory, the original converter was killed, and the reindex
stopped at roughly 75% and was later marked failed.

Claim validated here: on `main`, concurrent workers start one converter each
for the same QVD (and share one temporary file); with the fix, exactly one
converter runs per host, every waiting worker reuses its result, and a worker
killed mid-convert cannot let a second converter start beside the orphan.

## Root cause (validated)

- `backend/app/data_sources/clients/qvd_client.py` (on `main`): `_ensure_parquet`
  serialized conversions with `_PARSE_LOCKS` (a `threading.Lock` per cache
  path) and `aensure_warm` deduplicated with `_INFLIGHT` (an asyncio dict).
  Both live in one process. Nothing coordinated separate worker processes.
- Every attempt wrote `<cache>.parquet.tmp`, so the second converter wrote the
  same file as the first; whichever finished first renamed it away and the
  other failed with `FileNotFoundError` (observed below).
- `warm_all_qvd_caches` runs hourly regardless of a connection's reindex
  schedule (`backend/main.py`, job `qvd_warmup`), so it overlaps long manual
  reindexes whenever they straddle the hour.

## Loop A — deterministic reproduction (no external services)

Unit tests with a stand-in converter, in real separate processes:

```bash
cd backend
TESTING=true ENVIRONMENT=production uv run pytest tests/unit/test_qvd_convert_lock.py -q
```

| Test | `main` | fix |
|---|---|---|
| two workers, same QVD → one converter run | FAIL (2 overlapping runs) | PASS |
| two workers, different QVDs → never overlap | FAIL | PASS |
| worker SIGKILLed mid-convert → next waits for the orphan | FAIL | PASS |
| cancel while waiting for the lock | FAIL (no lock exists to wait on) | PASS |

## Loop B — real converter, real data

A 1.0 GB QVD built from public data (NYC TLC yellow-taxi trips, Jan–Jun 2024,
20,332,093 rows × 19 columns), converted by the real `qvd2parquet`:

```bash
# data: https://d37ci6vzurychx.cloudfront.net/trip-data/yellow_tripdata_2024-0{1..6}.parquet
# merge the six months into h1.parquet (duckdb COPY ... union_by_name), then:
(cd tools/qvd2parquet && cargo build --release && cargo build --release --example parquet2qvd)
tools/qvd2parquet/target/release/examples/parquet2qvd h1.parquet trips_2024h1.qvd

cd backend
export TESTING=true ENVIRONMENT=production BOW_DATABASE_URL=sqlite:///db/app.db
H=../docs/feedback-loops/2026-12-06-qvd-single-flight.harness.py
BIN=../tools/qvd2parquet/target/release/qvd2parquet
uv run python $H --qvd trips_2024h1.qvd --bin $BIN --backend <checkout>/backend            # 2 workers, 1 s apart
uv run python $H --qvd trips_2024h1.qvd --bin $BIN --backend <checkout>/backend --workers 3
uv run python $H --qvd trips_2024h1.qvd --bin $BIN --backend <checkout>/backend --stagger 4 --kill-first-after 8
```

The harness wraps the binary to log every launch and samples converter RSS
from `/proc`.

| Scenario | `main` (ad4e30d8) | fix |
|---|---|---|
| 2 workers, same QVD | 2 converter runs, **2 concurrent**, peak **3,286 MB**; worker 2 **failed** (`FileNotFoundError`, shared `.tmp` renamed away) | 1 run, 1 concurrent, peak 1,906 MB; both workers got the same 20,332,093-row file |
| 3 workers | — | 1 run, peak 1,885 MB, all 3 succeed |
| worker 0 SIGKILLed 8 s in, worker 1 starts at 4 s | 2 runs, **2 concurrent**, peak **3,392 MB** | 2 runs, **never concurrent**, peak 1,882 MB, complete result |

Converter memory doubles on `main` because two full symbol-table loads are
resident at once; on a larger QVD that is the OOM in the report.

## The fix

`backend/app/data_sources/clients/qvd_client.py`:

- `_convert_lock()`: `flock(LOCK_EX)` on `qvd_cache/convert.lock`, one per
  host; waits polling `cancel_check`. `_ensure_parquet` re-checks the cache
  after acquiring, so a waiter reuses the conversion it waited for.
- The lock fd is passed to the converter (`pass_fds`) and released only by
  closing, so the lock lasts while either the worker or its converter lives.
- Each attempt writes `<cache>.<pid>.<uuid>.tmp`; the lock holder deletes
  leftover `*.tmp` from dead attempts.

## What this proves / regression notes

- The duplicate converter, the shared temp file and the doubled memory all
  reproduce on `main` with the real binary and are gone with the fix.
- The orphaned converter in the kill scenario dies soon after its stderr pipe
  closes; until it exits, no second converter starts.
- Not covered: separate hosts/pods (they share results through object storage,
  not this lock), and a live multi-worker uvicorn deployment.
- `tests/unit/test_client_classification.py` cites a line number in
  `qvd_client.py`; the fix moved that line and the citation was updated.
