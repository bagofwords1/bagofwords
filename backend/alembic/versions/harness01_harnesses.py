"""Harnesses: named sets of AI-setting overrides for an agent run

A new `harnesses` table with the agents each harness applies to
(`harness_data_sources`), the harness a conversation picked
(`reports.harness_id`) and the harness each turn ran with
(`completions.harness_id`). Nothing existing changes: with no harness an
organization's runs use its AI settings exactly as before.

Revision ID: harness01
Revises: prehook01
Create Date: 2026-12-18
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "harness01"
down_revision: str | None = "prehook01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("harnesses"):
        op.create_table(
            "harnesses",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("organization_id", sa.String(length=36), nullable=False),
            sa.Column("owner_user_id", sa.String(length=36), nullable=True),
            sa.Column("name", sa.String(length=120), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_harnesses_organization"),
            sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], name="fk_harnesses_owner"),
        )
        op.create_index("ix_harnesses_id", "harnesses", ["id"], unique=True)
        op.create_index("ix_harnesses_organization_id", "harnesses", ["organization_id"])
    if not inspector.has_table("harness_data_sources"):
        op.create_table(
            "harness_data_sources",
            sa.Column("harness_id", sa.String(length=36), nullable=False),
            sa.Column("data_source_id", sa.String(length=36), nullable=False),
            sa.PrimaryKeyConstraint("harness_id", "data_source_id", name="pk_harness_data_sources"),
            sa.ForeignKeyConstraint(["harness_id"], ["harnesses.id"], name="fk_harness_data_sources_harness"),
            sa.ForeignKeyConstraint(["data_source_id"], ["data_sources.id"], name="fk_harness_data_sources_data_source"),
            sa.UniqueConstraint("harness_id", "data_source_id", name="uq_harness_data_source"),
        )
    if "harness_id" not in _columns("reports"):
        with op.batch_alter_table("reports") as batch:
            batch.add_column(sa.Column("harness_id", sa.String(length=36), nullable=True))
    if "harness_id" not in _columns("completions"):
        with op.batch_alter_table("completions") as batch:
            batch.add_column(sa.Column("harness_id", sa.String(length=36), nullable=True))
            batch.create_index("ix_completions_harness_id", ["harness_id"])


def downgrade() -> None:
    if "harness_id" in _columns("completions"):
        with op.batch_alter_table("completions") as batch:
            batch.drop_index("ix_completions_harness_id")
            batch.drop_column("harness_id")
    if "harness_id" in _columns("reports"):
        with op.batch_alter_table("reports") as batch:
            batch.drop_column("harness_id")
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("harness_data_sources"):
        op.drop_table("harness_data_sources")
    if inspector.has_table("harnesses"):
        op.drop_index("ix_harnesses_organization_id", table_name="harnesses")
        op.drop_index("ix_harnesses_id", table_name="harnesses")
        op.drop_table("harnesses")
