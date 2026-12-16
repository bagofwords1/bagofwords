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
def test_changing_the_cap_converts_again_with_the_new_cap(folder, monkeypatch):
    _warm(_client(folder, max_rows=15_000))
    client = _client(folder, max_rows=40_000)
    _warm(client)
    assert _count(client, "orders") == 40_000
    # The previous cut is dropped once no connection has used it for a while,
    # leaving one cache per source file.
    monkeypatch.setattr(qvd_client, "_OTHER_ROWS_GRACE_S", -1)
    _warm(client)
    assert _count(client, "orders") == 40_000
    orders = [p for p in qvd_client._CACHE_DIR.glob("*.parquet")
              if p.name.startswith(client._key(str(folder / "orders.qvd"))[0])]
    assert [p.name for p in orders] == [client._key(str(folder / "orders.qvd"))[1].name]


@_needs_bin
@pytest.mark.parametrize("caps", [(None, 15_000), (15_000, None), (15_000, 40_000), (None, 1, 149_999)])
def test_connections_with_different_caps_on_one_file_keep_their_own_tables(folder, caps):
    """Warming one connection never takes another connection's table away,
    and never makes it convert the file again."""
    clients = [_client(folder, max_rows=cap) for cap in caps]
    orders = str(folder / "orders.qvd")
    for client in clients:
        _warm(client)
    built = {i: (c._key(orders)[1], c._key(orders)[1].stat().st_ino) for i, c in enumerate(clients)}
    for _round in range(2):
        for client in clients:
            _warm(client)
            for i, (other, cap) in enumerate(zip(clients, caps)):
                assert _count(other, "orders") == (cap or _BIG_ROWS), (caps, cap)
                path, inode = built[i]
                assert path.stat().st_ino == inode, "converted again"


def _replace(target: Path, source: Path) -> None:
    """Overwrite a QVD the way a reload does: new content, a later mtime."""
    before = target.stat().st_mtime_ns
    shutil.copy2(source, target)
    os.utime(target, ns=(before + 5_000_000_000, before + 5_000_000_000))


@_needs_bin
@pytest.mark.parametrize("first,then,cap", [
    (_SMALL, _BIG, 1_000),   # grows past the cap
    (_BIG, _SMALL, 1_000),   # shrinks under it
    (_SMALL, _BIG, 100),     # cut before and after
])
def test_a_reloaded_file_stays_queryable_until_it_is_converted_again(folder, first, then, cap):
    """Whatever a reload does to the row count, the table keeps answering from
    the previous conversion until the next warm replaces it."""
    rows = {_SMALL: _SMALL_ROWS, _BIG: _BIG_ROWS}
    shutil.copy2(first, folder / "orders.qvd")
    client = _client(folder, max_rows=cap)
    _warm(client)
    before = min(cap, rows[first])
    assert _count(client, "orders") == before

    _replace(folder / "orders.qvd", then)
    with client._open() as (_con, views, not_ready):
        assert "orders" in views and "orders" not in not_ready
    assert _count(client, "orders") == before  # the previous conversion, until warmed

    _warm(client)
    assert _count(client, "orders") == min(cap, rows[then])


@_needs_bin
@pytest.mark.parametrize("other_caps", [(100,), (50, None), (None, 100, 60)])
def test_a_reloaded_file_is_served_from_this_connections_previous_rows(folder, other_caps):
    """Other connections on the file, with smaller caps, must not lend their
    cut to a connection that had the whole file before the reload."""
    shutil.copy2(_SMALL, folder / "orders.qvd")
    client = _client(folder, max_rows=1_000)  # 120 rows: loads whole
    _warm(client)
    for cap in other_caps:
        _warm(_client(folder, max_rows=cap))
    _replace(folder / "orders.qvd", _BIG)
    assert _count(client, "orders") == _SMALL_ROWS
    for cap in other_caps:
        assert _count(_client(folder, max_rows=cap), "orders") == min(cap or _SMALL_ROWS, _SMALL_ROWS)


@_needs_bin
def test_sample_state_follows_the_file_after_a_reload(folder):
    """What the catalog should say about a table changes when its file does:
    the scheduled warmup compares this with the stored catalog."""
    cap = 1_000
    shutil.copy2(_SMALL, folder / "orders.qvd")
    client = _client(folder, max_rows=cap)
    _warm(client)
    assert client.sample_state() == {"orders": None, "small": None}
    _replace(folder / "orders.qvd", _BIG)
    _warm(client)
    assert client.sample_state() == {
        "orders": {"kept_rows": cap, "total_rows": _BIG_ROWS}, "small": None,
    }
    assert {t.name: t.metadata_json.get("qvd_sample") for t in client.get_tables()} == client.sample_state()


@_needs_bin
@pytest.mark.parametrize("cap", [1, 15_000, 149_999, 150_000, 1_000_000])
def test_a_file_with_no_readable_row_count_still_obeys_the_cap(folder, cap, monkeypatch):
    """A header that gives no row count must not turn the cap off."""
    monkeypatch.setattr(qvd_client, "_read_record_count", lambda _path: None)
    client = _client(folder, max_rows=cap)
    # Not converted yet: nobody knows whether the cap cuts it, so it is
    # reported as a sample rather than as complete.
    assert client.sample_state()["orders"] == {"kept_rows": cap}
    _warm(client)
    assert _count(client, "orders") == min(cap, _BIG_ROWS)
    if cap > _BIG_ROWS:
        # The conversion showed the whole file fits under the cap.
        assert client.sample_state()["orders"] is None
        assert "orders (" not in client.description
    else:
        assert client.sample_state()["orders"] == {"kept_rows": cap}
        assert f"orders (at most the first {cap:,} rows)" in client.description


@_needs_bin
def test_a_failed_header_read_is_not_remembered_as_a_small_file(folder, monkeypatch):
    """A read error on one call (a network share hiccup) must not make the
    process treat the file as uncut from then on."""
    client = _client(folder, max_rows=15_000)
    orders = str(folder / "orders.qvd")
    real_open = open

    def failing_open(path, *args, **kwargs):
        if str(path).endswith("orders.qvd"):
            raise OSError(5, "Input/output error")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(qvd_client, "open", failing_open, raising=False)
    with pytest.raises(OSError):
        client._key(orders)
    # The warm and the stats survive it: one file's failure, not the run's.
    paths = _warm(client)
    assert [p.name for p in paths] == [client._key(str(folder / "small.qvd"))[1].name]
    assert client.index_stats()["file_count"] == 2

    monkeypatch.setattr(qvd_client, "open", real_open, raising=False)
    assert client._key(orders)[1].name.endswith("_first15000.parquet")
    _warm(client)
    assert _count(client, "orders") == 15_000


@_needs_bin
@pytest.mark.parametrize("cap", [None, 15_000])
def test_a_file_that_vanishes_during_a_warm_fails_alone(folder, cap):
    """A file deleted between the listing and its conversion (a Qlik reload
    replacing it) costs that file only, with or without a cap."""
    class Racing(QVDClient):
        def _resolve_files(self):
            return super()._resolve_files() + [str(folder / "gone.qvd")]

    client = Racing(file_paths=str(folder / "*.qvd"), max_rows=cap)
    paths = _warm(client)
    assert len(paths) == 2
    stats = client.index_stats()
    assert stats["file_count"] == 3 and stats["row_count"] == _BIG_ROWS + _SMALL_ROWS
    assert _count(_client(folder, max_rows=cap), "orders") == (cap or _BIG_ROWS)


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
    # The form reads the lower bound from the property itself.
    assert props["max_rows"]["minimum"] == 1
    assert "max_rows" not in config_schema_for("qvd").model_json_schema().get("required", [])
