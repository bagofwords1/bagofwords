"""Encrypted custom-table artifacts must be writable on a host that cannot
download DuckDB extensions and has no writable $HOME.

Writing an encrypted DuckDB file needs the httpfs extension (it carries the
OpenSSL crypto; without it DuckDB only reads encrypted files). By default DuckDB
downloads httpfs into ``$HOME/.duckdb`` on first use, which fails air-gapped and
under OpenShift's arbitrary UID (``$HOME`` not writable). The image therefore
ships httpfs in ``BOW_DUCKDB_EXTENSION_DIR``, and writes must use that copy.

Each scenario runs in a fresh interpreter: DuckDB resolves ``$HOME`` and loads
extensions per process, so an httpfs already loaded by another test here would
hide the failure.
"""

import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import duckdb
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2]

_ROUND_TRIP = textwrap.dedent(
    """
    import sys
    from app.data_sources.fast import artifacts

    path, key, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
    con = artifacts.connect_encrypted(path, key)
    con.execute(f"CREATE TABLE t AS SELECT range AS v FROM range({n})")
    con.close()
    con = artifacts.connect_encrypted(path, key, read_only=True)
    print(con.execute("SELECT count(*), sum(v) FROM t").fetchone())
    """
)


def _make_bundle(bundle: Path) -> None:
    """Build a bundled extension dir the way the Dockerfile does: from a local
    httpfs build when one exists, else by downloading it (CI has network; only
    the code under test runs offline). Skip only if neither works."""
    source = _local_httpfs()
    seed = duckdb.connect()
    try:
        seed.execute(f"SET extension_directory = '{bundle}'")
        seed.execute(f"INSTALL '{source}'" if source else "INSTALL httpfs")
    except duckdb.Error as e:
        pytest.skip(f"cannot obtain httpfs for this DuckDB to bundle: {e}")
    finally:
        seed.close()


def _local_httpfs() -> Path | None:
    """An httpfs binary for this DuckDB already on disk, if any."""
    candidates = []
    if os.environ.get("BOW_DUCKDB_EXTENSION_DIR"):
        candidates.append(Path(os.environ["BOW_DUCKDB_EXTENSION_DIR"]))
    candidates.append(Path.home() / ".duckdb" / "extensions")
    platform = duckdb.execute("PRAGMA platform").fetchone()[0]
    for base in candidates:
        f = base / f"v{duckdb.__version__}" / platform / "httpfs.duckdb_extension"
        if f.is_file():
            return f
    return None


def _offline_env(extension_dir: Path | None) -> dict:
    env = dict(os.environ)
    # A HOME nothing can create (not even root), and no route out.
    env["HOME"] = "/dev/null/no-home"
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        env[var] = "http://127.0.0.1:9"
    env.pop("NO_PROXY", None)
    env.pop("no_proxy", None)
    if extension_dir is None:
        env.pop("BOW_DUCKDB_EXTENSION_DIR", None)
    else:
        env["BOW_DUCKDB_EXTENSION_DIR"] = str(extension_dir)
    return env


def _round_trip(tmp_path: Path, env: dict, n: int) -> subprocess.CompletedProcess:
    artifact = tmp_path / f"{uuid.uuid4().hex}.db"
    return subprocess.run(
        [sys.executable, "-c", _ROUND_TRIP, str(artifact), uuid.uuid4().hex, str(n)],
        cwd=BACKEND_DIR, env=env, capture_output=True, text=True, timeout=180,
    )


@pytest.mark.parametrize("n", [1, 2500])
def test_encrypted_artifact_writes_offline_with_bundled_httpfs(tmp_path, n):
    bundle = tmp_path / "duckdb_extensions"
    _make_bundle(bundle)

    result = _round_trip(tmp_path, _offline_env(bundle), n)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == str((n, n * (n - 1) // 2))


def test_encrypted_artifact_write_fails_offline_without_bundle(tmp_path):
    """The condition the bundle exists for: with nothing bundled, no network and
    no writable $HOME, DuckDB cannot write an encrypted file. If this starts
    passing, DuckDB changed and the bundle may no longer be needed."""
    result = _round_trip(tmp_path, _offline_env(None), 1)

    assert result.returncode != 0
    assert "crypto" in result.stderr.lower()
