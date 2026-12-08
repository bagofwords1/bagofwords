"""Add a Verify SSL switch to git repositories (instruction sync).

Existing rows keep verifying (server default true).
"""

import sqlalchemy as sa

from alembic import op

revision = "gitverifyssl01"
down_revision = "prerundays01"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    return any(c["name"] == "verify_ssl" for c in sa.inspect(op.get_bind()).get_columns("git_repositories"))


def upgrade() -> None:
    # Idempotent: the dashboard test corpus applies this unstamped.
    if _has_column():
        return
    with op.batch_alter_table("git_repositories") as batch:
        batch.add_column(
            sa.Column("verify_ssl", sa.Boolean(), nullable=False, server_default=sa.true())
        )


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table("git_repositories") as batch:
        batch.drop_column("verify_ssl")
