"""Agent folder model assignments and exact training completion timestamps."""
from alembic import op
import sqlalchemy as sa

revision = "trainingscope01"
down_revision = "jointrainharn01"
branch_labels = None
depends_on = None


def _columns(table):
    inspector = sa.inspect(op.get_bind())
    return {c["name"]: c for c in inspector.get_columns(table)} if inspector.has_table(table) else {}


def upgrade():
    runs = _columns("model_training_runs")
    for name in ("started_at", "trained_at"):
        if name not in runs:
            op.add_column("model_training_runs", sa.Column(name, sa.DateTime(), nullable=True))
    if "active_llm_model_id" not in _columns("folders"):
        with op.batch_alter_table("folders") as batch:
            batch.add_column(sa.Column("active_llm_model_id", sa.String(36), nullable=True))
            batch.create_foreign_key("fk_folder_active_model", "llm_models", ["active_llm_model_id"], ["id"])


def downgrade():
    if "active_llm_model_id" in _columns("folders"):
        with op.batch_alter_table("folders") as batch:
            batch.drop_constraint("fk_folder_active_model", type_="foreignkey")
            batch.drop_column("active_llm_model_id")
    runs = _columns("model_training_runs")
    for name in ("started_at", "trained_at"):
        if name in runs:
            op.drop_column("model_training_runs", name)
