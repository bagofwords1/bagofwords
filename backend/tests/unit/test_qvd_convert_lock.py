"""QVD → Parquet conversion is single-flight across worker processes.

Every worker on a host shares the Parquet cache directory, and each tracks its
own in-flight conversions in memory. A scheduled warmup in one worker must not
start a second converter on a QVD another worker (say, a manual reindex) is
already converting: two converters on one large file exhausted host memory and
got the first one OOM-killed.

Uses a stand-in converter binary, so this runs without the real qvd2parquet.
"""

from __future__ import annotations

import asyncio
import multiprocessing as mp
import threading
import time
from pathlib import Path

import pytest

import app.data_sources.clients.qvd_client as qvd_client
from app.data_sources.clients.progress import IndexingCancelled
from app.data_sources.clients.qvd_client import QVDClient


def _fake_converter(tmp_path: Path, runs_log: Path, seconds: float) -> Path:
    """A converter that logs when each run starts and ends, takes a while,
    then writes its output."""
    script = tmp_path / "fake_qvd2parquet.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "trap '' PIPE\n"  # an orphan outlives its reader; keep it running
        f"echo \"start $(date +%s.%N)\" >> '{runs_log}'\n"
        "echo 'qvd2parquet: progress 0 10' 1>&2\n"
        f"sleep {seconds}\n"
        "echo 'qvd2parquet: progress 10 10' 1>&2 || true\n"
        "echo parquet > \"$2\"\n"
        f"echo \"end $(date +%s.%N)\" >> '{runs_log}'\n"
    )
    script.chmod(0o755)
    return script


def _runs(runs_log: Path) -> list[tuple[float, float]]:
    """(start, end) of every converter run, asserting none overlapped."""
    events = [line.split() for line in runs_log.read_text().splitlines()]
    assert [kind for kind, _ in events] == ["start", "end"] * (len(events) // 2), (
        f"converter runs overlapped: {events}"
    )
    stamps = [float(t) for _, t in events]
    return list(zip(stamps[::2], stamps[1::2], strict=True))


def _convert_in_worker(bin_path: str, cache_dir: str, qvd: str, out: mp.Queue) -> None:
    """Entry point of a separate worker process (fresh module state)."""
    qvd_client._QVD2PARQUET_BIN = bin_path
    qvd_client._CACHE_DIR = Path(cache_dir)
    try:
        out.put(str(QVDClient(file_paths=qvd)._ensure_parquet(qvd)))
    except Exception as exc:  # surface failures to the test
        out.put(f"error: {exc!r}")


@pytest.fixture
def qvd_file(tmp_path) -> Path:
    path = tmp_path / "sales.qvd"
    path.write_bytes(b"not a real qvd; the fake converter ignores it")
    return path


def test_concurrent_workers_run_the_converter_once(tmp_path, qvd_file):
    runs_log = tmp_path / "runs.log"
    bin_path = _fake_converter(tmp_path, runs_log, seconds=1.5)
    cache_dir = tmp_path / "qvd_cache"

    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    workers = [
        ctx.Process(target=_convert_in_worker, args=(str(bin_path), str(cache_dir), str(qvd_file), out))
        for _ in range(2)
    ]
    for w in workers:
        w.start()
    results = [out.get(timeout=60) for _ in workers]
    for w in workers:
        w.join(timeout=30)

    assert not [r for r in results if r.startswith("error")], results
    assert results[0] == results[1]
    assert Path(results[0]).read_text().strip() == "parquet"
    assert len(_runs(runs_log)) == 1, "converter launched more than once"
    assert not list(cache_dir.glob("*.tmp")), "a temporary file was left behind"


def test_waiting_worker_can_be_cancelled(tmp_path, qvd_file, monkeypatch):
    """A worker queued behind another's conversion still honors cancel, and
    leaves the other worker's conversion untouched."""
    runs_log = tmp_path / "runs.log"
    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", str(_fake_converter(tmp_path, runs_log, seconds=2)))
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", tmp_path / "qvd_cache")

    # Another worker holds the conversion lock for this file.
    _, cache_path = QVDClient._cache_key(str(qvd_file))
    holding, release = threading.Event(), threading.Event()

    def other_worker() -> None:
        with qvd_client._convert_lock():
            holding.set()
            release.wait(10)

    t = threading.Thread(target=other_worker)
    t.start()
    try:
        assert holding.wait(5)
        started = time.monotonic()
        with pytest.raises(IndexingCancelled):
            QVDClient(file_paths=str(qvd_file))._ensure_parquet(
                str(qvd_file), cancel_check=lambda: time.monotonic() - started > 0.5,
            )
    finally:
        release.set()
        t.join(10)

    assert not runs_log.exists(), "the cancelled waiter must not launch a converter"
    assert not cache_path.exists()


def test_one_converter_per_host_across_files(tmp_path):
    """Workers converting different QVD files still run one converter at a time."""
    runs_log = tmp_path / "runs.log"
    bin_path = _fake_converter(tmp_path, runs_log, seconds=1)
    cache_dir = tmp_path / "qvd_cache"
    files = []
    for name in ("a.qvd", "b.qvd"):
        f = tmp_path / name
        f.write_bytes(name.encode())
        files.append(f)

    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    workers = [
        ctx.Process(target=_convert_in_worker, args=(str(bin_path), str(cache_dir), str(f), out))
        for f in files
    ]
    for w in workers:
        w.start()
    results = [out.get(timeout=60) for _ in workers]
    for w in workers:
        w.join(timeout=30)

    assert not [r for r in results if r.startswith("error")], results
    assert len(set(results)) == 2
    assert len(_runs(runs_log)) == 2


def test_killed_worker_does_not_let_a_second_converter_start(tmp_path, qvd_file, monkeypatch):
    """A worker that dies mid-convert leaves its converter running; no other
    worker may start a converter until that orphan has exited."""
    runs_log = tmp_path / "runs.log"
    bin_path = _fake_converter(tmp_path, runs_log, seconds=2)
    cache_dir = tmp_path / "qvd_cache"
    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", str(bin_path))
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", cache_dir)

    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    doomed = ctx.Process(target=_convert_in_worker, args=(str(bin_path), str(cache_dir), str(qvd_file), out))
    doomed.start()
    deadline = time.monotonic() + 30
    while not (runs_log.exists() and runs_log.read_text()):
        assert time.monotonic() < deadline, "first converter never started"
        time.sleep(0.05)
    doomed.kill()  # the worker dies; its converter child keeps running
    doomed.join(10)

    result = QVDClient(file_paths=str(qvd_file))._ensure_parquet(str(qvd_file))

    assert result.read_text().strip() == "parquet"
    # The orphan never published its output, so a fresh run follows it.
    assert len(_runs(runs_log)) == 2
    assert not list(cache_dir.glob("*.tmp")), "a temporary file was left behind"


def test_a_waiting_worker_reports_that_it_is_waiting(tmp_path, qvd_file, monkeypatch):
    """While another worker converts, a waiting one keeps reporting activity
    (so its run does not look stuck), then stops once cancelled."""
    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", str(_fake_converter(tmp_path, tmp_path / "runs.log", 1)))
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", tmp_path / "qvd_cache")
    monkeypatch.setattr(qvd_client, "_CONVERT_WAIT_REPORT_S", 0.05)
    holding, release = threading.Event(), threading.Event()

    def other_worker() -> None:
        with qvd_client._convert_lock():
            holding.set()
            release.wait(10)

    t = threading.Thread(target=other_worker)
    t.start()
    reports: list[float] = []
    try:
        assert holding.wait(5)
        with pytest.raises(IndexingCancelled):
            asyncio.run(QVDClient(file_paths=str(qvd_file)).aensure_warm(
                str(qvd_file), wait_cb=lambda: reports.append(time.monotonic()),
                cancel_check=lambda: len(reports) >= 3,
            ))
    finally:
        release.set()
        t.join(10)
    assert len(reports) >= 3
