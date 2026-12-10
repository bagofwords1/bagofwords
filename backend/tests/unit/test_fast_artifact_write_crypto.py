"""Writing an encrypted cache artifact needs DuckDB's httpfs (its built-in
crypto only decrypts). Air-gapped installs must get it from
BOW_DUCKDB_EXTENSION_DIR and never download it; when it is missing the
error names the fix instead of DuckDB's raw "read-only crypto" message."""

import duckdb
import pytest

from app.data_sources.fast import artifacts


@pytest.fixture
def offline_extension_dir(tmp_path, monkeypatch):
    d = tmp_path / "ext"
    d.mkdir()
    monkeypatch.setenv(artifacts.EXTENSION_DIR_ENV, str(d))
    return d


def _install_httpfs(into):
    con = duckdb.connect()
    con.execute(f"SET extension_directory = '{into}'")
    try:
        con.execute("INSTALL httpfs")
    except duckdb.Error as exc:  # no network to fetch it in this environment
        pytest.skip(f"httpfs not downloadable here: {exc}")
    finally:
        con.close()


def test_write_and_read_back_with_bundled_httpfs(offline_extension_dir, tmp_path):
    _install_httpfs(offline_extension_dir)
    path, key = tmp_path / "a.db", artifacts.new_artifact_key()

    con = artifacts.connect_encrypted(path, key)
    con.execute("CREATE TABLE t AS SELECT 42 AS x")
    con.close()

    ro = artifacts.connect_encrypted(path, key, read_only=True)
    assert ro.execute("SELECT x FROM t").fetchall() == [(42,)]
    ro.close()


def test_missing_httpfs_names_the_fix(offline_extension_dir, tmp_path):
    with pytest.raises(artifacts.CryptoExtensionUnavailable) as err:
        artifacts.connect_encrypted(tmp_path / "b.db", artifacts.new_artifact_key())
    assert artifacts.EXTENSION_DIR_ENV in str(err.value)
    assert not any(offline_extension_dir.rglob("*.duckdb_extension"))  # nothing downloaded
