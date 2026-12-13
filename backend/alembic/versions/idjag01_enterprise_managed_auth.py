"""Enterprise-managed authorization: ID-JAG trust per OAuth application

Revision ID: idjag01
Revises: queryrun01
Create Date: 2026-12-13

`application_oauth_config.id_jag` holds the issuers an OAuth application
accepts ID-JAG assertions from (the organization's identity provider, a
Claude organization). `oauth_id_jag_replay` remembers spent assertions
(issuer + jti, hashed) until they expire, so each is redeemed once.

Additive only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "idjag01"
down_revision: str | None = "queryrun01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {c["name"] for c in inspector.get_columns("application_oauth_config")}
    if "id_jag" not in columns:
        with op.batch_alter_table("application_oauth_config") as batch:
            batch.add_column(sa.Column("id_jag", sa.JSON(), nullable=True))
    if not inspector.has_table("oauth_id_jag_replay"):
        op.create_table(
            "oauth_id_jag_replay",
            sa.Column("key_hash", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("key_hash"),
        )
        op.create_index("ix_oauth_id_jag_replay_expires_at", "oauth_id_jag_replay", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_oauth_id_jag_replay_expires_at", table_name="oauth_id_jag_replay")
    op.drop_table("oauth_id_jag_replay")
    with op.batch_alter_table("application_oauth_config") as batch:
        batch.drop_column("id_jag")
