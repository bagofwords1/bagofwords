"""llm_answer_cache: persistent answers of `llm.*` in generated code

Revision ID: llmanswercache01
Revises: appuserapi01
Create Date: 2026-12-14

A new, empty table (answers saved as they arrive, read by refreshes on any
worker), plus a one-time settings copy: orgs whose Auto router names a
decision model get it as their new default decision model
(``default_decision_model_id``), so `llm.*` in code, which used to borrow the
router's model, keeps the model it ran on. Nothing else changes.
"""
from collections.abc import Sequence
import json

import sqlalchemy as sa

from alembic import op

revision: str = "llmanswercache01"
down_revision: str | None = "appuserapi01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_KEY = "default_decision_model_id"


def _copy_router_decision_model() -> None:
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, config FROM organization_settings")).fetchall()
    for row_id, config in rows:
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except ValueError:
                continue
        if not isinstance(config, dict) or DEFAULT_KEY in config:
            continue
        routing = config.get("model_routing_decision")
        value = routing.get("value") if isinstance(routing, dict) and "value" in routing else routing
        model_id = value.get("decision_model_id") if isinstance(value, dict) else None
        if not model_id:
            continue
        config = dict(config)
        config[DEFAULT_KEY] = {
            "value": str(model_id),
            "name": "Default decision model",
            "description": "Copied from the Auto router's decision model.",
            "is_lab": False,
            "editable": True,
        }
        bind.execute(
            sa.text("UPDATE organization_settings SET config = :config WHERE id = :id"),
            {"config": json.dumps(config), "id": row_id},
        )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("llm_answer_cache"):
        op.create_table(
            "llm_answer_cache",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("organization_id", sa.String(length=36), nullable=False),
            sa.Column("model_record_id", sa.String(length=36), nullable=False),
            sa.Column("model_fingerprint", sa.String(length=64), nullable=False),
            sa.Column("spec_hash", sa.String(length=64), nullable=False),
            sa.Column("value_hash", sa.String(length=64), nullable=False),
            sa.Column("answer", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("organization_id", "model_record_id", "model_fingerprint", "spec_hash",
                                "value_hash", name="uq_llm_answer_cache_key"),
        )
        op.create_index("ix_llm_answer_cache_org_created", "llm_answer_cache", ["organization_id", "created_at"])
        op.create_index("ix_llm_answer_cache_model", "llm_answer_cache", ["model_record_id"])
    _copy_router_decision_model()


def downgrade() -> None:
    op.drop_index("ix_llm_answer_cache_model", table_name="llm_answer_cache")
    op.drop_index("ix_llm_answer_cache_org_created", table_name="llm_answer_cache")
    op.drop_table("llm_answer_cache")
