"""whatsapp inbound buffer: photos sent together become one message

WhatsApp delivers each photo of an album as a separate webhook. They wait in
this table for a few seconds, whichever worker received them, and are then
handed to the agent as one message.

Revision ID: wainb01
Revises: harness01
Create Date: 2026-12-21
"""
import sqlalchemy as sa

from alembic import op

revision = "wainb01"
down_revision = "harness01"
branch_labels = None
depends_on = None

TABLE = "whatsapp_inbound_messages"


def upgrade() -> None:
    if TABLE in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Column("organization_id", sa.String(36),
                  sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("platform_id", sa.String(36),
                  sa.ForeignKey("external_platforms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("wa_id", sa.String(255), nullable=False),
        sa.Column("message_id", sa.String(255), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=True),
        sa.Column("batch_id", sa.String(36), nullable=True),
        sa.UniqueConstraint("platform_id", "message_id", name="uq_whatsapp_inbound_message"),
    )
    op.create_index("ix_whatsapp_inbound_messages_id", TABLE, ["id"], unique=True)
    op.create_index("ix_whatsapp_inbound_chat", TABLE, ["platform_id", "wa_id", "batch_id"])
    op.create_index("ix_whatsapp_inbound_created_at", TABLE, ["created_at"])


def downgrade() -> None:
    if TABLE not in sa.inspect(op.get_bind()).get_table_names():
        return
    op.drop_table(TABLE)
