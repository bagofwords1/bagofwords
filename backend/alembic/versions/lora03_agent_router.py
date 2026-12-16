"""Optional trained decision router for a focused agent."""

from alembic import op

revision = "lora03"
down_revision = "lora02"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "ALTER TABLE data_sources ADD COLUMN active_router_run_id VARCHAR(36) REFERENCES model_training_runs(id)"
    )


def downgrade():
    op.drop_column("data_sources", "active_router_run_id")
