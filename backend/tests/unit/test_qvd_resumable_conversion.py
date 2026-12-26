"""QVD → Parquet conversion is resumable and still ends in one Parquet file.

An interrupted conversion (crash, cancel, timeout) keeps the parts it had
durably written; the next attempt for the same version of the file continues
from the first missing part, and the result is row-for-row what an
uninterrupted conversion produces. Runs the real ``qvd2parquet`` converter on
``orders_150k.qvd`` (150,000 rows, so a tiny part size gives several parts);
skips when the converter is not built.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

import duckdb
import pytest

import app.data_sources.clients.qvd_client as qvd_client
from app.data_sources.clients.progress import IndexingCancelled
from app.data_sources.clients.qvd_client import QVDClient

_REPO_ROOT = Path(__file__).resolve().parents[3]
_FIXTURE = Path(__file__).resolve().parents[1] / "config" / "orders_150k.qvd"
_ROWS = 150_000
_CHUNK_ROWS = 16_384  # CHUNK_ROWS in tools/qvd2parquet/src/main.rs: the smallest part
_BUILT_BIN = _REPO_ROOT / "tools" / "qvd2parquet" / "target" / "release" / "qvd2parquet"


def _find_binary() -> str | None:
    override = os.environ.get("QVD2PARQUET_BIN")
    if override and os.path.isfile(override):
        return override
    if _BUILT_BIN.is_file():
        return str(_BUILT_BIN)
    return shutil.which("qvd2parquet")


_BIN = _find_binary()

pytestmark = pytest.mark.skipif(
    _BIN is None,
    reason="qvd2parquet binary not built (run `cargo build --release` in tools/qvd2parquet)",
)


@pytest.fixture
def qvd(tmp_path, monkeypatch) -> Path:
    """A private copy of the fixture (its mtime is the source version), an
    isolated cache, and a part size small enough for one part per chunk."""
    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", _BIN)
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", tmp_path / "qvd_cache")
    monkeypatch.setenv("BOW_QVD_PART_BYTES", "1")
    path = tmp_path / "orders.qvd"
    shutil.copy2(_FIXTURE, path)
    return path


def _reference(qvd: Path, tmp_path: Path) -> Path:
    """The same QVD converted in a single uninterrupted pass."""
    out = tmp_path / "reference.parquet"
    QVDClient(file_paths=str(qvd)).convert_to_parquet(str(qvd), out)
    return out


def _rows_differing(a: Path, b: Path) -> int:
    """Rows that differ when the two files are lined up by position."""
    return duckdb.sql(f"""
        with a as (select file_row_number as rn, hash(t) as h
                   from read_parquet('{a}', file_row_number = true) t),
             b as (select file_row_number as rn, hash(t) as h
                   from read_parquet('{b}', file_row_number = true) t)
        select count(*) from a full outer join b using (rn) where a.h is distinct from b.h
    """).fetchone()[0]


def _warm(qvd: Path, **kwargs) -> Path:
    return asyncio.run(QVDClient(file_paths=str(qvd)).aensure_warm(str(qvd), **kwargs))


def _interrupt_after_first_part(qvd: Path) -> None:
    """Start a conversion and cancel it once a part is saved."""
    saved: list[int] = []
    with pytest.raises(IndexingCancelled):
        _warm(qvd, saved_cb=lambda rows, _total: saved.append(rows),
              cancel_check=lambda: any(rows > 0 for rows in saved))


def _cache_files() -> list[Path]:
    return sorted(qvd_client._CACHE_DIR.glob("*.parquet"))


def _saved_parts() -> list[Path]:
    return sorted(qvd_client._CACHE_DIR.glob("*.parts/part-*.parquet"))


def test_an_interrupted_conversion_resumes_to_the_same_rows(qvd, tmp_path):
    reference = _reference(qvd, tmp_path)

    _interrupt_after_first_part(qvd)
    assert _cache_files() == [], "an interrupted conversion must not publish a cache file"
    assert _saved_parts(), "the saved parts were discarded"

    resumed: list[tuple[int, int]] = []
    result = _warm(qvd, saved_cb=lambda rows, total: resumed.append((rows, total)))

    assert resumed[0][0] >= _CHUNK_ROWS, f"the retry started over instead of resuming: {resumed[0]}"
    assert resumed[-1][0] == _ROWS
    assert _rows_differing(reference, result) == 0
    assert duckdb.sql(f"select count(*) from read_parquet('{result}')").fetchone()[0] == _ROWS


def test_a_finished_conversion_leaves_one_parquet_file(qvd):
    result = _warm(qvd)

    entries = sorted(p.name for p in qvd_client._CACHE_DIR.iterdir() if p.name != "convert.lock")
    assert entries == [result.name], f"parts or temporary files left behind: {entries}"


def test_parts_of_an_older_version_of_the_file_are_not_reused(qvd):
    _interrupt_after_first_part(qvd)
    old_parts = {p.parent for p in _saved_parts()}
    assert old_parts

    stat = qvd.stat()
    os.utime(qvd, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))  # the QVD was rewritten

    saved: list[int] = []
    _warm(qvd, saved_cb=lambda rows, _total: saved.append(rows))

    assert saved[0] == 0, "a changed source must convert from row 0"
    assert not any(d.exists() for d in old_parts), "the older version's parts were kept"


def test_warming_reports_saved_rows_to_a_callback_that_accepts_them(qvd):
    phases: list[str | None] = []
    saved: list[tuple[int, int]] = []

    def progress(phase, _item, _done, _total):
        phases.append(phase)

    progress.report_saved = lambda rows, total: saved.append((rows, total))

    asyncio.run(QVDClient(file_paths=str(qvd)).awarm_all(progress_callback=progress))

    assert "converting" in phases
    assert saved, "no saved-row reports reached the callback"
    assert [rows for rows, _ in saved] == sorted(rows for rows, _ in saved)
    assert saved[-1] == (_ROWS, _ROWS)
