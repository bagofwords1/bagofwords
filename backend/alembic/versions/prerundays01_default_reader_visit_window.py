"""Default new dashboards to preparing readers from the last seven days."""

import sqlalchemy as sa
from alembic import op

revision = "prerundays01"
down_revision = "prerunparams01"
branch_labels = None
depends_on = None


def _set_default(days: str) -> None:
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
