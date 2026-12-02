"""llm_providers.extra_secrets: encrypted secrets beyond the key/secret pair

Holds an AWS session token for Bedrock providers that use temporary
(STS) access keys. Encrypted JSON object, like api_key / api_secret.

Revision ID: llmxsec01
Revises: idxunits01
Create Date: 2026-12-02
"""
import sqlalchemy as sa

from alembic import op

revision = "llmxsec01"
down_revision = "idxunits01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "extra_secrets" not in {c["name"] for c in inspector.get_columns("llm_providers")}:
        with op.batch_alter_table("llm_providers") as batch_op:
            batch_op.add_column(sa.Column("extra_secrets", sa.Text(), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "extra_secrets" in {c["name"] for c in inspector.get_columns("llm_providers")}:
        with op.batch_alter_table("llm_providers") as batch_op:
            batch_op.drop_column("extra_secrets")
