"""Custom decisions: the "clean context" action says which results it covers

One column on `harness_decisions`: `clean_kinds`, a JSON list of the kinds of
result a "clean context" decision may take out of the context (tables, files,
searches, instructions). NULL = all of them, and for every other action.

Revision ID: harnessdec03
Revises: appharn01
Create Date: 2026-12-26
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "harnessdec03"
down_revision: str | None = "appharn01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("harness_decisions")}


def upgrade() -> None:
    if "clean_kinds" not in _columns():
        op.add_column("harness_decisions", sa.Column("clean_kinds", sa.JSON(), nullable=True))


def downgrade() -> None:
    if "clean_kinds" in _columns():
        with op.batch_alter_table("harness_decisions") as batch:
            batch.drop_column("clean_kinds")
