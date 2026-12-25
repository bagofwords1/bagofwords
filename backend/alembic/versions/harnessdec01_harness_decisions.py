"""Custom decisions on harnesses and on the organization

A new `harness_decisions` table (a yes/no question, when it is asked and what
a yes does; `harness_id` NULL = the organization's) and
`harnesses.decision_overrides` (what a harness changes on the organization's
decisions). Nothing existing changes: with no rows a run asks nothing new.

Revision ID: harnessdec01
Revises: shareorg01
Create Date: 2026-12-24
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "harnessdec01"
down_revision: str | None = "shareorg01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("harness_decisions"):
        op.create_table(
            "harness_decisions",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("organization_id", sa.String(length=36), nullable=False),
            sa.Column("harness_id", sa.String(length=36), nullable=True),
            sa.Column("question", sa.String(length=300), nullable=False),
            sa.Column("yes_when", sa.Text(), nullable=True),
            sa.Column("when", sa.String(length=8), nullable=False, server_default="turn"),
            sa.Column("sensitivity", sa.String(length=8), nullable=False, server_default="medium"),
            sa.Column("action", sa.String(length=16), nullable=False, server_default="record"),
            sa.Column("action_target_id", sa.String(length=36), nullable=True),
            sa.Column("answered_by_model_id", sa.String(length=36), nullable=True),
            sa.Column("show_in_conversation", sa.Boolean(), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("reads_result", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("reads_instructions", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("is_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_harness_decisions_organization"),
            sa.ForeignKeyConstraint(["harness_id"], ["harnesses.id"], name="fk_harness_decisions_harness"),
        )
        op.create_index("ix_harness_decisions_id", "harness_decisions", ["id"], unique=True)
        op.create_index("ix_harness_decisions_organization_id", "harness_decisions", ["organization_id"])
        op.create_index("ix_harness_decisions_harness_id", "harness_decisions", ["harness_id"])
    if "decision_overrides" not in {c["name"] for c in inspector.get_columns("harnesses")}:
        op.add_column("harnesses", sa.Column("decision_overrides", sa.JSON(), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "decision_overrides" in {c["name"] for c in inspector.get_columns("harnesses")}:
        with op.batch_alter_table("harnesses") as batch:
            batch.drop_column("decision_overrides")
    if inspector.has_table("harness_decisions"):
        op.drop_index("ix_harness_decisions_harness_id", table_name="harness_decisions")
        op.drop_index("ix_harness_decisions_id", table_name="harness_decisions")
        op.drop_index("ix_harness_decisions_organization_id", table_name="harness_decisions")
        op.drop_table("harness_decisions")
