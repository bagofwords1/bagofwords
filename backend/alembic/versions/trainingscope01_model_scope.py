"""Agent folder model assignments and exact training completion timestamps."""
from alembic import op
import sqlalchemy as sa

revision = "trainingscope01"
down_revision = "jointrainharn01"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("model_training_runs", sa.Column("started_at", sa.DateTime(), nullable=True))
    op.add_column("model_training_runs", sa.Column("trained_at", sa.DateTime(), nullable=True))
    with op.batch_alter_table("folders") as batch:
        batch.add_column(sa.Column("active_llm_model_id", sa.String(36), nullable=True))
        batch.create_foreign_key("fk_folder_active_model", "llm_models", ["active_llm_model_id"], ["id"])


def downgrade():
    op.drop_column("model_training_runs", "started_at")
    with op.batch_alter_table("folders") as batch:
        batch.drop_constraint("fk_folder_active_model", type_="foreignkey")
        batch.drop_column("active_llm_model_id")
    op.drop_column("model_training_runs", "trained_at")
