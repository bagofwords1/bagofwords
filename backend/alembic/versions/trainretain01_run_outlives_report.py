"""A training run outlives the conversation it was prepared in.

Retention deletes old conversations. The run holds the trained model an agent
may still use, so it stays and only its link to the conversation is cleared.
"""
import sqlalchemy as sa
from alembic import op

revision = "trainretain01"
down_revision = "trainingscope01"
branch_labels = None
depends_on = None


def _columns(table):
    inspector = sa.inspect(op.get_bind())
    return {c["name"]: c for c in inspector.get_columns(table)} if inspector.has_table(table) else {}


def upgrade():
    column = _columns("model_training_runs").get("report_id")
    if column and not column["nullable"]:
        with op.batch_alter_table("model_training_runs") as batch:
            batch.alter_column("report_id", existing_type=sa.String(36), nullable=True)


def downgrade():
    column = _columns("model_training_runs").get("report_id")
    if not column or not column["nullable"]:
        return
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM model_training_runs WHERE report_id IS NULL")):
        raise RuntimeError("Remove training runs whose conversation was deleted before downgrading")
    with op.batch_alter_table("model_training_runs") as batch:
        batch.alter_column("report_id", existing_type=sa.String(36), nullable=False)
