"""Migration llmanswercache01: an org that picked a decision model for the
Auto router keeps using it for llm.decide and the tool judge -- it becomes
the new org-level default_decision_model_id, unless one is already set."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

PATH = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "llmanswercache01_llm_answer_cache.py"


def _load():
    spec = importlib.util.spec_from_file_location("llmanswercache01", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_router_decision_model_becomes_the_org_default():
    mod = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE organization_settings (id TEXT PRIMARY KEY, config TEXT)"))
        rows = {
            "router": {"model_routing_decision": {"value": {"method": "decision", "decision_model_id": "dm-1"}}},
            "already": {"model_routing_decision": {"value": {"decision_model_id": "dm-1"}},
                        "default_decision_model_id": {"value": "dm-2"}},
            "none": {"model_routing_decision": {"value": {"method": "llm"}}},
            "empty": {},
        }
        for k, v in rows.items():
            conn.execute(sa.text("INSERT INTO organization_settings VALUES (:id, :c)"), {"id": k, "c": json.dumps(v)})
        conn.execute(sa.text("INSERT INTO organization_settings VALUES ('broken', 'not json')"))
        mod.op = Operations(MigrationContext.configure(conn))
        mod._copy_router_decision_model()
        got = {r[0]: r[1] for r in conn.execute(sa.text("SELECT id, config FROM organization_settings"))}
    assert json.loads(got["router"])["default_decision_model_id"]["value"] == "dm-1"
    assert json.loads(got["already"])["default_decision_model_id"]["value"] == "dm-2"
    assert "default_decision_model_id" not in json.loads(got["none"])
    assert "default_decision_model_id" not in json.loads(got["empty"])
    assert got["broken"] == "not json"
