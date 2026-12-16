"""sbxlatest01: an environment saved with the old versioned default image moves
to the `latest` image, and nothing else does."""
import importlib.util
from pathlib import Path

import sqlalchemy as sa

MIGRATION = (
    Path(__file__).resolve().parents[2] / "alembic" / "versions" / "sbxlatest01_sandbox_builtin_image_latest.py"
)
LATEST = "bagofwords/sandbox:latest"


def _upgrade(monkeypatch, rows, *, create_table=True):
    spec = importlib.util.spec_from_file_location("sbxlatest01", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        if create_table:
            conn.execute(sa.text("CREATE TABLE sandbox_environments (id TEXT PRIMARY KEY, image TEXT, image_digest TEXT)"))
            for row_id, (image, digest) in rows.items():
                conn.execute(sa.text("INSERT INTO sandbox_environments VALUES (:i, :m, :d)"),
                             {"i": row_id, "m": image, "d": digest})
        monkeypatch.setattr(mod.op, "get_bind", lambda: conn, raising=False)
        mod.upgrade()
        if not create_table:
            return {}
        return {r[0]: (r[1], r[2]) for r in conn.execute(sa.text(
            "SELECT id, image, image_digest FROM sandbox_environments"))}


def test_a_versioned_default_moves_to_latest_and_drops_its_digest(monkeypatch):
    out = _upgrade(monkeypatch, {
        "one": ("bagofwords/sandbox:0.0.641", "sha256:aaa"),
        "two": ("bagofwords/sandbox:v1.2.3", None),
        "three": ("bagofwords/sandbox:12.0", "sha256:bbb"),
    })
    assert out == {"one": (LATEST, None), "two": (LATEST, None), "three": (LATEST, None)}


def test_any_other_image_is_left_alone(monkeypatch):
    rows = {
        "already": (LATEST, "sha256:ccc"),
        "custom-tag": ("bagofwords/sandbox:dev", "sha256:ddd"),
        "by-digest": ("bagofwords/sandbox@sha256:" + "e" * 64, None),
        "other-image": ("bagofwords/sandbox-caddy:0.0.641", None),
        "mirror": ("registry.example.com/bagofwords/sandbox:0.0.641", "sha256:fff"),
        "third-party": ("python:3.12-slim", None),
    }
    assert _upgrade(monkeypatch, rows) == rows


def test_a_database_without_the_table_is_fine(monkeypatch):
    assert _upgrade(monkeypatch, {}, create_table=False) == {}
