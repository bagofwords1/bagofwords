"""holdoff01: the saved-report hold becomes an organization setting, off by
default, so a workspace blocked by published access rules opens again on update."""
import importlib.util
from pathlib import Path

import sqlalchemy as sa

MIGRATION = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "holdoff01_stored_report_hold_setting.py"


def _run(monkeypatch, orgs, policies, step):
    spec = importlib.util.spec_from_file_location("holdoff01", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE organizations (id TEXT PRIMARY KEY, withhold_unverified_company_content BOOLEAN NOT NULL)"))
        conn.execute(sa.text("CREATE TABLE connections (id TEXT PRIMARY KEY, organization_id TEXT, active_company_policy JSON)"))
        for oid, held in orgs.items():
            conn.execute(sa.text("INSERT INTO organizations VALUES (:i, :h)"), {"i": oid, "h": held})
        for n, (oid, policy) in enumerate(policies):
            conn.execute(sa.text("INSERT INTO connections VALUES (:i, :o, :p)"), {"i": str(n), "o": oid, "p": policy})
        monkeypatch.setattr(mod.op, "get_bind", lambda: conn, raising=False)
        getattr(mod, step)()
        return {r[0]: bool(r[1]) for r in conn.execute(sa.text(
            "SELECT id, withhold_unverified_company_content FROM organizations"))}


def test_upgrade_lifts_every_hold_even_with_published_rules(monkeypatch):
    out = _run(monkeypatch, {"published": True, "removed-rules": True, "never": False},
               [("published", '{"tables": []}'), ("never", None)], "upgrade")
    assert out == {"published": False, "removed-rules": False, "never": False}


def test_downgrade_restores_the_hold_where_rules_are_published(monkeypatch):
    out = _run(monkeypatch, {"published": False, "never": False},
               [("published", '{"tables": []}'), ("never", None)], "downgrade")
    assert out == {"published": True, "never": False}
