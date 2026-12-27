"""Optional trained decision router for a focused agent."""

import sqlalchemy as sa
from alembic import op

revision = "lora03"
down_revision = "lora02"
branch_labels = None
depends_on = None


def _columns(table):
    inspector = sa.inspect(op.get_bind())
    return {c["name"]: c for c in inspector.get_columns(table)} if inspector.has_table(table) else {}


def upgrade():
    if "active_router_run_id" in _columns("data_sources"):
        return
    op.execute(
        "ALTER TABLE data_sources ADD COLUMN active_router_run_id VARCHAR(36) REFERENCES model_training_runs(id)"
    )


def downgrade():
    if "active_router_run_id" in _columns("data_sources"):
        op.drop_column("data_sources", "active_router_run_id")
