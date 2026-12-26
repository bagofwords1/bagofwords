"""Default new dashboards to preparing readers from the last seven days."""

import sqlalchemy as sa
from alembic import op

revision = "prerundays01"
down_revision = "prerunparams01"
branch_labels = None
depends_on = None


def _set_default(days: str) -> None:
    if op.get_bind().dialect.name == "sqlite":
        # SQLite cannot change a default in place, and batch_alter_table would
        # rebuild `artifacts`: with foreign keys on, dropping the old table
        # cascades into every child (artifact_host_applications, ...). Swap
        # the column with native statements instead, keeping its values.
        op.add_column("artifacts", sa.Column("prerun_days_new", sa.Integer(), nullable=False, server_default=days))
        op.execute("UPDATE artifacts SET prerun_days_new = prerun_visited_within_days")
        op.drop_column("artifacts", "prerun_visited_within_days")
        op.execute("ALTER TABLE artifacts RENAME COLUMN prerun_days_new TO prerun_visited_within_days")
        return
    with op.batch_alter_table("artifacts") as batch:
        batch.alter_column(
            "prerun_visited_within_days",
            existing_type=sa.Integer(),
            existing_nullable=False,
            server_default=days,
        )


def upgrade() -> None:
    _set_default("7")


def downgrade() -> None:
    _set_default("14")
