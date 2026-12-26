"""Per-app chat harness

Revision ID: appharn01
Revises: harnessdec02
Create Date: 2026-12-26

* ``artifacts.chat_harness_id``: the harness every chat on this dashboard or
  app runs with, whoever is chatting. NULL = Automatic (the agents' harness,
  else the organization's default), as before.

Additive and idempotent (the dashboard test corpus applies migrations
unstamped, tests/fixtures/dashboard_corpus/alembic_at.py).
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "appharn01"
down_revision: str | None = "harnessdec02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _has_column() -> bool:
    return "chat_harness_id" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("artifacts")}


def upgrade() -> None:
    if not _has_column():
        op.add_column("artifacts", sa.Column("chat_harness_id", sa.String(length=36), nullable=True))


def downgrade() -> None:
    if _has_column():
        with op.batch_alter_table("artifacts") as batch:
            batch.drop_column("chat_harness_id")
