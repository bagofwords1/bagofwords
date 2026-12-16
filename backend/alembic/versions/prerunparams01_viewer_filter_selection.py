"""Track explicit viewer filter selections separately from refreshes."""

import sqlalchemy as sa
from alembic import op

revision = "prerunparams01"
down_revision = "umbr1204"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("step_user_results")
    if not any(column["name"] == "selected_at" for column in columns):
        op.add_column("step_user_results", sa.Column("selected_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("step_user_results", "selected_at")
