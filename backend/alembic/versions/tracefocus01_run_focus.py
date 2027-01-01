"""The agents each run was focused on when it started and when it ended."""
from alembic import op
import sqlalchemy as sa

revision = "tracefocus01"
down_revision = "judge0002"
branch_labels = depends_on = None

COLUMNS = ("focus_start_ids", "focus_end_ids")


def upgrade():
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("agent_executions")}
    for name in COLUMNS:
        if name not in existing:
            op.add_column("agent_executions", sa.Column(name, sa.JSON(), nullable=True))


def downgrade():
    for name in COLUMNS:
        op.drop_column("agent_executions", name)
