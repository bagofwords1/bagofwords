"""Agent-scoped model training runs and active assignments."""

import sqlalchemy as sa

from alembic import op

revision = "lora01"
down_revision = "mrgheads12"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "model_training_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime()),
        sa.Column("updated_at", sa.DateTime()),
        sa.Column("deleted_at", sa.DateTime()),
        sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False),
        sa.Column("report_id", sa.String(36), sa.ForeignKey("reports.id"), nullable=False),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("provider_id", sa.String(36), sa.ForeignKey("llm_providers.id"), nullable=False),
        sa.Column("output_model_id", sa.String(36), sa.ForeignKey("llm_models.id")),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("agent_ids", sa.JSON(), nullable=False),
        sa.Column("recipe", sa.JSON(), nullable=False),
        sa.Column("dataset", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("failure", sa.String()),
    )
    for col in ["organization_id", "report_id"]:
        op.create_index("ix_model_training_runs_" + col, "model_training_runs", [col])
    op.execute("ALTER TABLE data_sources ADD COLUMN active_llm_model_id VARCHAR(36) REFERENCES llm_models(id)")


def downgrade():
    op.drop_column("data_sources", "active_llm_model_id")
    op.drop_table("model_training_runs")
