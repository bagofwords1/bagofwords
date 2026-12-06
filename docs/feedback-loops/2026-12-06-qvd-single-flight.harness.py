"""Feedback-loop harness: do concurrent workers start duplicate QVD converters?

Spawns N separate worker processes (as uvicorn workers are) that each ask
QVDClient._ensure_parquet for the same QVD, staggered like a manual reindex
followed by the hourly warmup. The real qvd2parquet binary is wrapped so every
launch is logged, and converter memory is sampled from /proc.

Run from backend/ against any checkout (default: this one):

    uv run python ../docs/feedback-loops/2026-12-06-qvd-single-flight.harness.py \
        --qvd /path/to/big.qvd --bin ../tools/qvd2parquet/target/release/qvd2parquet \
        [--backend /path/to/other/checkout/backend] [--workers 2] [--stagger 1.0] \
        [--kill-first-after SECONDS]

Prints JSON: converter runs, max concurrent converters, peak combined RSS,
and whether every worker got the same complete Parquet.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import sys
import tempfile
import threading
import time
from pathlib import Path


def _worker(backend: str, bin_path: str, cache_dir: str, qvd: str, delay: float, out) -> None:
    time.sleep(delay)
    sys.path.insert(0, backend)
    from app.data_sources.clients import qvd_client

    qvd_client._QVD2PARQUET_BIN = bin_path
    qvd_client._CACHE_DIR = Path(cache_dir)
    t0 = time.monotonic()
    try:
        path = qvd_client.QVDClient(file_paths=qvd)._ensure_parquet(qvd)
        out.put({"ok": True, "path": str(path), "s": round(time.monotonic() - t0, 1)})
    except Exception as exc:  # report, don't hide
        out.put({"ok": False, "error": repr(exc), "s": round(time.monotonic() - t0, 1)})


def _converter_rss_mb(real_bin: str) -> float:
    total = 0
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if cmd and cmd[0].decode(errors="ignore") == real_bin:
                for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1])
        except OSError:
            continue
    return total / 1024


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qvd", required=True)
    ap.add_argument("--bin", required=True)
    ap.add_argument("--backend", default=str(Path.cwd()))
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--stagger", type=float, default=1.0)
    ap.add_argument("--kill-first-after", type=float, default=0.0,
                    help="SIGKILL worker 0 this many seconds in (a worker dying mid-convert)")
    args = ap.parse_args()

    real_bin = os.path.realpath(args.bin)
    work = Path(tempfile.mkdtemp(prefix="qvd-single-flight-"))
    runs_log = work / "runs.log"
    wrapper = work / "qvd2parquet-logged.sh"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        f"echo \"start $$ $(date +%s.%N)\" >> '{runs_log}'\n"
        f"'{real_bin}' \"$@\"; rc=$?\n"
        f"echo \"end $$ $(date +%s.%N) rc=$rc\" >> '{runs_log}'\n"
        "exit $rc\n"
    )
    wrapper.chmod(0o755)
    cache_dir = work / "qvd_cache"

    peak = {"mb": 0.0}
    stop = threading.Event()

    def sample() -> None:
        while not stop.is_set():
            peak["mb"] = max(peak["mb"], _converter_rss_mb(real_bin))
            time.sleep(0.1)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()

    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    procs = [
        ctx.Process(target=_worker, args=(os.path.abspath(args.backend), str(wrapper), str(cache_dir),
                                          os.path.abspath(args.qvd), i * args.stagger, out))
        for i in range(args.workers)
    ]
    for p in procs:
        p.start()
    expected = len(procs)
    if args.kill_first_after:
        time.sleep(args.kill_first_after)
        procs[0].kill()
        expected -= 1
    results = [out.get(timeout=3600) for _ in range(expected)]
    for p in procs:
        p.join(60)
    stop.set()
    sampler.join(2)

    events = [line.split() for line in runs_log.read_text().splitlines()] if runs_log.exists() else []
    running = max_running = 0
    for ev in events:
        running += 1 if ev[0] == "start" else -1
        max_running = max(max_running, running)

    import duckdb
    paths = {r.get("path") for r in results if r.get("ok")}
    rows = {p: duckdb.sql(f"select count(*) from read_parquet('{p}')").fetchone()[0] for p in paths}
    print(json.dumps({
        "backend": args.backend,
        "workers": results,
        "converter_runs": sum(1 for ev in events if ev[0] == "start"),
        "max_concurrent_converters": max_running,
        "peak_converter_rss_mb": round(peak["mb"]),
        "distinct_results": len(paths),
        "rows": rows,
        "leftover_tmp": [p.name for p in cache_dir.glob("*.tmp")] if cache_dir.exists() else [],
    }, indent=2))


if __name__ == "__main__":
    main()
