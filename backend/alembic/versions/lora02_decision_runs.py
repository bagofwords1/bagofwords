"""Local decision runs have no cloud provider."""

import sqlalchemy as sa
from alembic import op

revision = "lora02"
down_revision = "lora01"
branch_labels = None
depends_on = None


def _columns(table):
    inspector = sa.inspect(op.get_bind())
    return {c["name"]: c for c in inspector.get_columns(table)} if inspector.has_table(table) else {}


def upgrade():
    if "decision_head" in _columns("model_training_runs"):
        return
    with op.batch_alter_table("model_training_runs") as batch:
        batch.add_column(sa.Column("decision_head", sa.JSON(), nullable=True))
        batch.alter_column("provider_id", existing_type=sa.String(36), nullable=True)


def downgrade():
    if "decision_head" not in _columns("model_training_runs"):
        return
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM model_training_runs WHERE provider_id IS NULL")):
        raise RuntimeError("Archive local decision runs before downgrading")
    with op.batch_alter_table("model_training_runs") as batch:
        batch.drop_column("decision_head")
        batch.alter_column("provider_id", existing_type=sa.String(36), nullable=False)
