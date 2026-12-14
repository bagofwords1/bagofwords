"""rate_limit_events: sliding-window counts for prompt and webhook rate limits

Revision ID: ratelimit01
Revises: fileindex02
Create Date: 2026-12-14

Backs the per-user prompt rate limit (prompt_rate_limit_per_minute/hour/day)
and the per-organization webhook rate limit (webhook_rate_limit_per_min and
the new webhook_rate_limit_per_hour), shared by every worker and replica.

Additive only: a new, empty table. Nothing reads or writes existing tables,
so the migration is instant whatever the size of the database.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "ratelimit01"
down_revision: str | None = "fileindex02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("rate_limit_events"):
        return
    op.create_table(
        "rate_limit_events",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("subject_id", sa.String(length=36), nullable=False),
        sa.Column("occurred_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_rate_limit_events_lookup", "rate_limit_events",
        ["scope", "organization_id", "subject_id", "occurred_at"],
    )
    op.create_index("ix_rate_limit_events_occurred_at", "rate_limit_events", ["occurred_at"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("rate_limit_events"):
        return
    op.drop_index("ix_rate_limit_events_occurred_at", table_name="rate_limit_events")
    op.drop_index("ix_rate_limit_events_lookup", table_name="rate_limit_events")
    op.drop_table("rate_limit_events")
