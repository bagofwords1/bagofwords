"""Secrets: passwords and API keys the agent may use on a person's behalf

Two new tables. `secrets` holds one encrypted value per name, personal or
shared in the organization; `secret_uses` records each time a run used one
(who, which tool, where; never the value). Nothing existing changes.

Revision ID: secrets01
Revises: filereplace01
Create Date: 2026-12-30
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "secrets01"
down_revision: str | None = "filereplace01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("secrets"):
        op.create_table(
            "secrets",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("organization_id", sa.String(length=36), nullable=False),
            sa.Column("scope", sa.String(length=16), nullable=False),
            sa.Column("scope_key", sa.String(length=36), nullable=False),
            sa.Column("owner_user_id", sa.String(length=36), nullable=True),
            sa.Column("name", sa.String(length=64), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("is_org_wide", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("encrypted_value", sa.Text(), nullable=False),
            sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("value_updated_at", sa.DateTime(), nullable=True),
            sa.Column("value_updated_by_user_id", sa.String(length=36), nullable=True),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_secrets_organization"),
            sa.ForeignKeyConstraint(["owner_user_id"], ["users.id"], name="fk_secrets_owner"),
            sa.ForeignKeyConstraint(["value_updated_by_user_id"], ["users.id"], name="fk_secrets_value_updated_by"),
            sa.UniqueConstraint("organization_id", "scope_key", "name", name="uq_secret_name"),
        )
        op.create_index("ix_secrets_id", "secrets", ["id"], unique=True)
        op.create_index("ix_secrets_organization_id", "secrets", ["organization_id"])
        op.create_index("ix_secrets_owner_user_id", "secrets", ["owner_user_id"])
    if not inspector.has_table("secret_uses"):
        op.create_table(
            "secret_uses",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("organization_id", sa.String(length=36), nullable=False),
            sa.Column("secret_id", sa.String(length=36), nullable=False),
            sa.Column("secret_name", sa.String(length=64), nullable=False),
            sa.Column("secret_scope", sa.String(length=16), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=True),
            sa.Column("report_id", sa.String(length=36), nullable=True),
            sa.Column("tool_name", sa.String(length=120), nullable=True),
            sa.Column("tool_execution_id", sa.String(length=36), nullable=True),
            sa.Column("channel", sa.String(length=24), nullable=False),
            sa.Column("target", sa.String(length=255), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_secret_uses_organization"),
        )
        op.create_index("ix_secret_uses_id", "secret_uses", ["id"], unique=True)
        op.create_index("ix_secret_uses_organization_id", "secret_uses", ["organization_id"])
        op.create_index("ix_secret_uses_user_id", "secret_uses", ["user_id"])
        op.create_index("ix_secret_uses_secret_created", "secret_uses", ["secret_id", "created_at"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("secret_uses"):
        op.drop_table("secret_uses")
    if inspector.has_table("secrets"):
        op.drop_table("secrets")
