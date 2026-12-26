"""A large custom-table load commits as it goes and is still all or nothing.

A 28M-row refresh held every row in one DuckDB transaction; DuckDB keeps a
transaction's uncommitted rows in memory, so the server ran out of it around
17M rows and the refresh was reaped as "stopped reporting". The loader now
commits every COMMIT_ROWS rows. What it promises, whatever the commit size:

* every row the source sent is stored exactly once;
* a load that fails — or whose process dies — after committing part of its
  rows leaves the file as it was before that load, so a windowed load still
  resumes from its last finished window.
"""

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pyarrow as pa
import pytest

from app.data_sources.fast import artifacts, loader
from app.data_sources.fast.extractor import ExtractionAborted
from app.data_sources.fast.incremental import RefreshConfig

BACKEND = Path(__file__).resolve().parents[2]


@pytest.fixture
def volume(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "_ARTIFACT_ROOT", tmp_path / "fast")
    return tmp_path / "fast"


def limits(**over):
    return loader.Limits(**{"max_rows": 10 ** 6, "max_bytes": 10 ** 9, "deadline": time.monotonic() + 60,
                            "max_seconds": 60, **over})


def batches_of(ids, size):
    return [pa.table({"id": ids[i:i + size], "v": [f"r{x}" for x in ids[i:i + size]]})
            for i in range(0, len(ids), size)]


class Source:
    def __init__(self, batches, fail_after=None, error=RuntimeError("source went away")):
        self.batches, self.fail_after, self.error = batches, fail_after, error

    def stream_batches(self, sql, batch_rows):
        for i, b in enumerate(self.batches):
            if self.fail_after is not None and i == self.fail_after:
                raise self.error
            yield b


def raw(part, key, sql):
    """What the part file holds right now, bookkeeping included."""
    con = artifacts.connect_encrypted(part, key, read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def published(outcome, sql):
    con = artifacts.connect_encrypted(outcome.artifact_path, outcome.artifact_key, read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


@pytest.mark.parametrize("commit_rows, batch", [(1, 1), (3, 2), (5, 5), (7, 3), (1000, 4)])
@pytest.mark.parametrize("windowed", [False, True])
def test_every_row_is_stored_once_whatever_the_commit_size(volume, monkeypatch, commit_rows, batch, windowed):
    monkeypatch.setattr(loader, "COMMIT_ROWS", commit_rows)
    part, key = loader.new_part("conn")
    first, second = list(range(0, 23)), list(range(23, 41))
    w0 = loader.load_window(Source(batches_of(first, batch)), "q", part, key, "t", "r1", limits(),
                            batch_rows=batch, window=0 if windowed else None)
    w1 = loader.load_window(Source(batches_of(second, batch)), "q", part, key, "t", "r2", limits(),
                            batch_rows=batch, window=1 if windowed else None, rows_before=len(first))
    outcome = loader.finalize(part, key, "t", RefreshConfig(), run_id="r2")
    assert (w0, w1) == (len(first), len(second))
    assert published(outcome, "SELECT id FROM t ORDER BY id") == [(i,) for i in first + second]
    assert outcome.row_count == len(first) + len(second)
    assert published(outcome, "SELECT table_name FROM duckdb_tables() WHERE database_name = 'artifact'") == [("t",)]


def test_a_column_widened_after_an_early_commit_keeps_the_rows_already_committed(volume, monkeypatch):
    monkeypatch.setattr(loader, "COMMIT_ROWS", 2)
    small = [pa.table({"id": [1, 2], "n": [1, 2]}), pa.table({"id": [3], "n": pa.array([None], pa.null())})]
    wide = [pa.table({"id": [4], "n": [2.5]}), pa.table({"id": [5], "n": ["text"]})]
    part, key = loader.new_part("conn")
    loader.load_window(Source(small + wide), "q", part, key, "t", "r1", limits(), batch_rows=2)
    outcome = loader.finalize(part, key, "t", RefreshConfig(), run_id="r1")
    assert [r[0] for r in published(outcome, "SELECT id FROM t ORDER BY id")] == [1, 2, 3, 4, 5]



# More rows than one DuckDB row group (122,880), so the rows a load has not
# committed yet are already written to disk when the table's schema changes.
ROW_GROUPS_OF_ROWS = 50_000


def _rows(lo, n, v):
    return {"id": pa.array(range(lo, lo + n), pa.int64()), "v": v}


SCHEMA_CHANGES = {
    # An integer column whose later rows need a wider type.
    "widened": lambda lo, n: pa.table(_rows(lo, n, pa.array([2 ** 40] * n, pa.int64()))),
    # A column the first rows did not have.
    "added": lambda lo, n: pa.table({**_rows(lo, n, pa.array([1] * n, pa.int32())),
                                     "extra": pa.array(["x"] * n)}),
}


@pytest.mark.parametrize("change", list(SCHEMA_CHANGES))
def test_a_schema_change_after_a_row_group_of_uncommitted_rows_loads_every_row(volume, monkeypatch, change):
    # DuckDB 1.5 failed the next append with "INTERNAL Error: Row group prev
    # allocated size is larger than currently allocated size" when the table
    # was altered in a transaction already holding that many appended rows.
    monkeypatch.setattr(loader, "COMMIT_ROWS", 10 ** 7)
    n = ROW_GROUPS_OF_ROWS
    narrow = [pa.table(_rows(i * n, n, pa.array([i] * n, pa.int32()))) for i in range(4)]
    later = [SCHEMA_CHANGES[change](i * n, n) for i in range(4, 6)]
    part, key = loader.new_part("conn")
    read = loader.load_window(Source(narrow + later), "q", part, key, "t", "r1",
                              limits(max_rows=10 ** 7), batch_rows=n)
    outcome = loader.finalize(part, key, "t", RefreshConfig(), run_id="r1")
    assert read == outcome.row_count == 6 * n
    assert published(outcome, "SELECT count(DISTINCT id), min(id), max(id) FROM t") == [(6 * n, 0, 6 * n - 1)]

FAILURES = {
    "source error": lambda: {"fail_after": 4},
    "stopped by a person": lambda: {"limits": {"should_abort": lambda: True}, "abort_late": True},
    "over the row limit": lambda: {"limits": {"max_rows": 12}},
}


@pytest.mark.parametrize("how", list(FAILURES))
@pytest.mark.parametrize("into_existing", [False, True])
def test_a_load_that_fails_after_committing_some_rows_leaves_the_file_as_it_was(
        volume, monkeypatch, how, into_existing):
    monkeypatch.setattr(loader, "COMMIT_ROWS", 2)
    part, key = loader.new_part("conn")
    before = []
    if into_existing:
        before = list(range(100, 105))
        loader.load_window(Source(batches_of(before, 2)), "q", part, key, "t", "r0", limits(),
                           batch_rows=2, window=0)
    spec = FAILURES[how]()
    lim = dict(spec.get("limits", {}))
    if spec.get("abort_late"):
        # Ask to stop only once several commits have happened.
        seen = {"n": 0}

        def late():
            seen["n"] += 1
            return seen["n"] > 5
        lim["should_abort"] = late
    if "max_rows" in lim:
        lim["max_rows"] += len(before)
    source = Source(batches_of(list(range(20)), 2), fail_after=spec.get("fail_after"))
    with pytest.raises((RuntimeError, ExtractionAborted)):
        loader.load_window(source, "q", part, key, "t", "r1", limits(**lim), batch_rows=2,
                           window=1 if into_existing else None, rows_before=len(before))

    if into_existing:
        assert sorted(raw(part, key, "SELECT id FROM t")) == [(i,) for i in before]
        # And the failed window loads cleanly afterwards.
        loader.load_window(Source(batches_of([7, 8, 9], 2)), "q", part, key, "t", "r2", limits(),
                           batch_rows=2, window=1, rows_before=len(before))
        outcome = loader.finalize(part, key, "t", RefreshConfig(), run_id="r2")
        assert sorted(published(outcome, "SELECT id FROM t")) == [(i,) for i in sorted(before + [7, 8, 9])]
    else:
        with pytest.raises(ExtractionAborted):
            loader.finalize(part, key, "t", RefreshConfig(), run_id="r1")


CRASHING_CHILD = textwrap.dedent("""
    import os, sys, time
    import pyarrow as pa
    from app.data_sources.fast import loader
    part, key, window, rows_before, commit = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
    loader.COMMIT_ROWS = commit

    class Dies:
        def stream_batches(self, sql, batch_rows):
            for i in range(10):
                yield pa.table({"id": [1000 + 2 * i, 1001 + 2 * i], "v": ["x", "y"]})
            os._exit(17)   # the server is killed mid-load: no except, no finally

    limits = loader.Limits(max_rows=10 ** 6, max_bytes=10 ** 9, deadline=time.monotonic() + 60, max_seconds=60)
    loader.load_window(Dies(), "q", part, key, "t", "crashed", limits, batch_rows=2,
                       window=None if window == "-" else int(window), rows_before=rows_before)
""")


def crash_a_load(part, key, window, rows_before):
    env = {**os.environ, "TESTING": "true", "PYTHONPATH": str(BACKEND)}
    done = subprocess.run([sys.executable, "-c", CRASHING_CHILD, str(part), key,
                           "-" if window is None else str(window), str(rows_before), "4"],
                          cwd=BACKEND, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 17, done.stderr[-2000:]


@pytest.mark.parametrize("into_existing", [False, True])
def test_a_load_whose_process_dies_is_undone_before_the_file_is_used_again(volume, monkeypatch, into_existing):
    part, key = loader.new_part("conn")
    before = []
    if into_existing:
        before = [1, 2, 3]
        loader.load_window(Source(batches_of(before, 2)), "q", part, key, "t", "r0", limits(),
                           batch_rows=2, window=0)
    crash_a_load(part, key, window=1 if into_existing else None, rows_before=len(before))

    # The dead load had committed rows of its own: they are on disk, not in memory...
    held = raw(part, key, "SELECT count(*) FROM t")[0][0]
    assert held > len(before)

    if into_existing:
        # ...and the resumed window does not stack on top of them.
        loader.load_window(Source(batches_of([50, 51], 2)), "q", part, key, "t", "r2", limits(),
                           batch_rows=2, window=1, rows_before=len(before))
        outcome = loader.finalize(part, key, "t", RefreshConfig(), run_id="r2")
        assert sorted(published(outcome, "SELECT id FROM t")) == [(1,), (2,), (3,), (50,), (51,)]
        assert published(outcome, "SELECT table_name FROM duckdb_tables() WHERE database_name = 'artifact'") \
            == [("t",)]
    else:
        # ...and are not published as if the load had finished.
        with pytest.raises(ExtractionAborted):
            loader.finalize(part, key, "t", RefreshConfig(), run_id="crashed")
