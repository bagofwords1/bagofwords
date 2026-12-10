"""A QVD connection with a row cap (``max_rows``) loads only the first rows of
each file larger than the cap, and the agent is told which tables are samples.

The contract, for any cap N:

* a file with more than N rows converts to exactly its first N rows, in file
  order (row for row what an uncapped conversion has first);
* a file with N rows or fewer loads whole, from the same cache an uncapped
  connection uses (no second conversion);
* the first-N cache and the whole-file cache are never served for each other;
* the catalog marks exactly the cut tables, and the schema context the agent
  reads says they are samples;
* an unusable cap is a config error, never silently "no cap".

Runs the real ``qvd2parquet`` converter on two fixtures (150,000 and 120 rows);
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
from app.data_sources.clients.qvd_client import QVDClient

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONFIG = Path(__file__).resolve().parents[1] / "config"
_BIG, _BIG_ROWS = _CONFIG / "orders_150k.qvd", 150_000
_SMALL, _SMALL_ROWS = _CONFIG / "test_source.qvd", 120
_BUILT_BIN = _REPO_ROOT / "tools" / "qvd2parquet" / "target" / "release" / "qvd2parquet"


def _find_binary() -> str | None:
    override = os.environ.get("QVD2PARQUET_BIN")
    if override and os.path.isfile(override):
        return override
    if _BUILT_BIN.is_file():
        return str(_BUILT_BIN)
    return shutil.which("qvd2parquet")


_BIN = _find_binary()
_needs_bin = pytest.mark.skipif(
    _BIN is None,
    reason="qvd2parquet binary not built (run `cargo build --release` in tools/qvd2parquet)",
)


@pytest.fixture
def folder(tmp_path, monkeypatch) -> Path:
    """A folder with one large and one small QVD, and an isolated cache."""
    monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", _BIN)
    monkeypatch.setattr(qvd_client, "_CACHE_DIR", tmp_path / "qvd_cache")
    monkeypatch.setenv("BOW_QVD_PART_BYTES", str(64 * 1024))  # several parts per file
    qvd_client._RECORD_COUNTS.clear()
    data = tmp_path / "qvd"
    data.mkdir()
    shutil.copy2(_BIG, data / "orders.qvd")
    shutil.copy2(_SMALL, data / "small.qvd")
    return data


def _client(folder: Path, max_rows=None) -> QVDClient:
    return QVDClient(file_paths=str(folder / "*.qvd"), max_rows=max_rows)


def _warm(client: QVDClient, **kwargs):
    return asyncio.run(client.awarm_all(**kwargs))


def _count(client: QVDClient, table: str) -> int:
    return int(client.execute_query(f"SELECT COUNT(*) AS n FROM {table}")["n"][0])


def _first_rows_match(capped: Path, whole: Path, n: int) -> bool:
    """`capped` holds exactly the first `n` rows of `whole`, in order."""
    differing = duckdb.sql(f"""
        with a as (select file_row_number as rn, hash(t) as h
                   from read_parquet('{capped}', file_row_number = true) t),
             b as (select file_row_number as rn, hash(t) as h
                   from read_parquet('{whole}', file_row_number = true) t
                   where file_row_number < {n})
        select count(*) from a full outer join b using (rn) where a.h is distinct from b.h
    """).fetchone()[0]
    return differing == 0


# Caps below, inside and above the two files' row counts, including chunk
# (65,536) and part boundaries.
_CAPS = [1, 119, 120, 15_000, 65_536, 65_537, 149_999]


@_needs_bin
@pytest.mark.parametrize("cap", _CAPS)
def test_each_file_loads_its_first_rows_up_to_the_cap(folder, cap):
    whole = _client(folder)
    _warm(whole)
    whole_paths = {name: whole._key(str(folder / f"{name}.qvd"))[1] for name in ("orders", "small")}
    # Reference copies: converting a cut replaces the file's other cache.
    reference = {}
    for name, path in whole_paths.items():
        reference[name] = folder.parent / f"reference-{name}.parquet"
        shutil.copy2(path, reference[name])

    capped = _client(folder, max_rows=cap)
    _warm(capped)

    for name, rows in (("orders", _BIG_ROWS), ("small", _SMALL_ROWS)):
        want = min(cap, rows)
        assert _count(capped, name) == want, name
        path = capped._key(str(folder / f"{name}.qvd"))[1]
        assert _first_rows_match(path, reference[name], want), name
        if rows <= cap:
            # Not cut: the very cache the uncapped connection uses.
            assert path == whole_paths[name]
        else:
            assert path != whole_paths[name]


@_needs_bin
def test_a_cap_above_every_file_changes_nothing(folder):
    whole, capped = _client(folder), _client(folder, max_rows=_BIG_ROWS)
    for f in folder.glob("*.qvd"):
        assert capped._key(str(f)) == whole._key(str(f))
    _warm(capped)
    assert _count(capped, "orders") == _BIG_ROWS
    assert all("qvd_sample" not in t.metadata_json for t in capped.get_tables())
    assert "Sampled tables" not in capped.description


@_needs_bin
@pytest.mark.parametrize("cap", [1, 15_000, 149_999])
def test_catalog_marks_exactly_the_cut_tables(folder, cap):
    client = _client(folder, max_rows=cap)
    _warm(client)
    meta = {t.name: t.metadata_json for t in client.get_tables()}
    for name, rows in (("orders", _BIG_ROWS), ("small", _SMALL_ROWS)):
        if rows > cap:
            assert meta[name]["qvd_sample"] == {"kept_rows": cap, "total_rows": rows}
            assert f"{name} (first {cap:,} of {rows:,} rows)" in client.description
        else:
            assert "qvd_sample" not in meta[name]
            assert f"{name} (first" not in client.description


@_needs_bin
def test_first_rows_and_whole_file_are_never_served_for_each_other(folder):
    """Whichever variant is converted, a connection that wants the other one
    reports the table as not ready instead of serving the wrong rows."""
    capped = _client(folder, max_rows=15_000)
    _warm(capped)
    with _client(folder)._open() as (_con, views, not_ready):
        assert "orders" in not_ready and "orders" not in views
        assert "small" in views  # loads whole either way: one shared cache

    for f in qvd_client._CACHE_DIR.glob("*.parquet"):
        f.unlink()
    _warm(_client(folder))
    with capped._open() as (_con, views, not_ready):
        assert "orders" in not_ready and "small" in views
    with _client(folder, max_rows=20_000)._open() as (_con, views, not_ready):
        assert "orders" in not_ready


@_needs_bin
def test_changing_the_cap_converts_again_with_the_new_cap(folder):
    _warm(_client(folder, max_rows=15_000))
    client = _client(folder, max_rows=40_000)
    _warm(client)
    assert _count(client, "orders") == 40_000
    # One cache per source file: the previous cut is not kept around.
    orders = [p for p in qvd_client._CACHE_DIR.glob("*.parquet")
              if p.name.startswith(client._key(str(folder / "orders.qvd"))[0])]
    assert [p.name for p in orders] == [client._key(str(folder / "orders.qvd"))[1].name]


@_needs_bin
def test_progress_and_stats_count_the_rows_actually_loaded(folder):
    cap = 15_000
    client = _client(folder, max_rows=cap)
    seen: list[tuple] = []

    def cb(phase, item, done, total):
        seen.append((phase, done, total))

    _warm(client, progress_callback=cb)
    converting = [e for e in seen if e[0] == "converting"]
    assert converting
    # The bar's total and end are the rows converted, not the files' sizes.
    assert converting[-1][2] == cap + _SMALL_ROWS
    dones = [d for _, d, _ in converting]
    assert dones == sorted(dones) and dones[-1] == cap + _SMALL_ROWS

    stats = client.index_stats()
    assert stats["row_count"] == _BIG_ROWS + _SMALL_ROWS
    assert stats["loaded_row_count"] == cap + _SMALL_ROWS
    assert stats["sampled_file_count"] == 1


@_needs_bin
def test_connection_test_says_which_files_will_be_cut(folder):
    result = _client(folder, max_rows=15_000).test_connection()
    assert result["success"]
    assert result["details"]["sampled_files"] == 1
    assert any("15,000" in n for n in result.get("notes", []))
    # Testing a saved connection shows the client's message as is.
    assert "only their first 15,000 rows" in result["message"]
    whole = _client(folder).test_connection()
    assert "notes" not in whole and "rows" not in whole["message"]


@_needs_bin
def test_the_converter_rejects_a_cap_of_zero(folder, tmp_path):
    with pytest.raises(RuntimeError):
        _client(folder).convert_to_parquet(
            str(folder / "small.qvd"), tmp_path / "o.parquet", max_rows=0,
        )


@pytest.mark.parametrize("value,expected", [
    (None, None), ("", None), ("  ", None), (5, 5), ("5000", 5000), ("5,000,000", 5_000_000),
    (5000.0, 5000), (1, 1),
])
def test_cap_setting_accepts_blank_and_whole_numbers(value, expected):
    assert qvd_client._parse_max_rows(value) == expected


@pytest.mark.parametrize("value", [0, -1, "0", "-5", "abc", "1.5", 1.5, True, False, [5], {"n": 5}])
def test_an_unusable_cap_is_an_error_not_no_cap(value):
    with pytest.raises(ValueError):
        QVDClient(file_paths="/nonexistent/*.qvd", max_rows=value)


def test_schema_context_tells_the_agent_which_tables_are_samples():
    from app.ai.context.sections.tables_schema_section import TablesSchemaContext
    from app.ai.prompt_formatters import Table, TableColumn
    from app.schemas.data_source_schema import DataSourceSummarySchema

    cols = [TableColumn(name="id", dtype="BIGINT")]
    cut = Table(name="orders", columns=cols, pks=[], fks=[], metadata_json={
        "qvd": {"source_file": "/data/orders.qvd"},
        "qvd_sample": {"kept_rows": 15_000, "total_rows": 150_000},
    })
    whole = Table(name="regions", columns=cols, pks=[], fks=[],
                  metadata_json={"qvd": {"source_file": "/data/regions.qvd"}})

    def render(tables):
        ctx = TablesSchemaContext(data_sources=[TablesSchemaContext.DataSource(
            info=DataSourceSummarySchema(id="1", name="Qlik", type="qvd"), tables=tables,
        )])
        return ctx.render_combined(top_k_per_ds=10, index_limit=200), ctx.render()

    for out in render([cut, whole]):
        assert out.count("<qvd_sample ") == 1
        entry = out[out.index("<qvd_sample "):]
        assert 'kept_rows="15000"' in entry[:200] and 'total_rows="150000"' in entry[:200]
        assert out.count("<presentation_note>") == 1
        # The entry sits on the cut table, not on the whole one.
        assert out.rfind('name="orders"', 0, out.index("<qvd_sample ")) > out.rfind(
            'name="regions"', 0, out.index("<qvd_sample "))
    for out in render([whole]):
        assert "qvd_sample" not in out and "<presentation_note>" not in out


def test_a_sampled_table_outside_the_rendered_sample_is_marked_in_the_index():
    from app.ai.context.sections.tables_schema_section import TablesSchemaContext
    from app.ai.prompt_formatters import Table, TableColumn
    from app.schemas.data_source_schema import DataSourceSummarySchema

    cols = [TableColumn(name="id", dtype="BIGINT")]
    tables = [Table(name=f"dim_{i:02d}", columns=cols, pks=[], fks=[], metadata_json={"qvd": {}})
              for i in range(12)]
    tables.append(Table(name="orders", columns=cols, pks=[], fks=[], metadata_json={
        "qvd": {}, "qvd_sample": {"kept_rows": 7, "total_rows": 9}}))
    ctx = TablesSchemaContext(data_sources=[TablesSchemaContext.DataSource(
        info=DataSourceSummarySchema(id="1", name="Qlik", type="qvd"), tables=tables,
    )])
    out = ctx.render_combined(top_k_per_ds=3, index_limit=200)
    assert "<qvd_sample " not in out  # orders is not among the rendered tables
    item = next(line for line in out.splitlines() if line.startswith('<item name="orders"'))
    assert 'kept_rows="7"' in item and 'total_rows="9"' in item
    assert all("kept_rows" not in line for line in out.splitlines() if line.startswith('<item name="dim_'))
    assert out.count("<presentation_note>") == 1


def test_connection_form_offers_the_cap():
    from app.schemas.data_source_registry import config_schema_for

    props = config_schema_for("qvd").model_json_schema()["properties"]
    assert "max_rows" in props
    assert "max_rows" not in config_schema_for("qvd").model_json_schema().get("required", [])
