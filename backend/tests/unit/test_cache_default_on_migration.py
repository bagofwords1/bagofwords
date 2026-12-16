"""cachedef01: Cache (enable_custom_queries) is on by default, including for
organizations that only ever had the old default (off) stored."""
import importlib.util
import json
from pathlib import Path

import sqlalchemy as sa

MIGRATION = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "cachedef01_cache_on_by_default.py"
KEY = "enable_custom_queries"


def _run(monkeypatch, rows, step):
    spec = importlib.util.spec_from_file_location("cachedef01", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE organization_settings (id TEXT PRIMARY KEY, config JSON)"))
        for rid, cfg in rows.items():
            conn.execute(sa.text("INSERT INTO organization_settings VALUES (:i, :c)"), {"i": rid, "c": json.dumps(cfg)})
        monkeypatch.setattr(mod.op, "get_bind", lambda: conn, raising=False)
        getattr(mod, step)()
        return {r[0]: json.loads(r[1]) for r in conn.execute(sa.text("SELECT id, config FROM organization_settings"))}


def test_the_old_default_is_moved_and_everything_else_is_kept(monkeypatch):
    out = _run(monkeypatch, {
        "old-default": {KEY: {"value": False, "state": "disabled", "name": "n", "description": "d"}},
        "on": {KEY: {"value": True, "state": "enabled", "name": "n", "description": "d"}},
        "locked": {KEY: {"value": False, "state": "locked", "name": "n", "description": "d"}},
        "never-set": {"limit_row_count": {"value": 5}},
        "empty": {},
    }, "upgrade")
    assert out["old-default"][KEY]["value"] is True
    assert out["old-default"][KEY]["state"] == "enabled"
    assert out["on"][KEY]["value"] is True
    # A locked feature was forced elsewhere: left exactly as it was.
    assert out["locked"][KEY] == {"value": False, "state": "locked", "name": "n", "description": "d"}
    assert KEY not in out["never-set"] and out["never-set"]["limit_row_count"] == {"value": 5}
    assert out["empty"] == {}


def test_upgrade_is_idempotent_and_downgrade_reverses_it(monkeypatch):
    rows = {"org": {KEY: {"value": False, "state": "disabled", "name": "n", "description": "d"}}}
    once = _run(monkeypatch, rows, "upgrade")
    twice = _run(monkeypatch, once, "upgrade")
    assert once == twice
    back = _run(monkeypatch, twice, "downgrade")
    assert back["org"][KEY]["value"] is False and back["org"][KEY]["state"] == "disabled"
