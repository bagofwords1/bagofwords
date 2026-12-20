"""broadcasts by WhatsApp: send inside the 24-hour window, else wait for it

WhatsApp lets a business send free text only within 24 hours of the person's
last message to it. A broadcast message for someone outside that window waits
until they next write to the bot (then goes out at once), and after seven
days falls back to the broadcast's next channel (email).

- external_user_mappings.last_inbound_at: when the person last wrote to the
  bot on that platform (opens the WhatsApp window).
- broadcast_deliveries.queued_until: set while the WhatsApp copy waits for
  the window; the fallback deadline. NULL once sent, replaced or fallen back.
- broadcast_deliveries.whatsapp_sent_at: when the WhatsApp copy went out, so
  the person's next WhatsApp message can continue that conversation.
- broadcast_runs.queued: how many of the run's messages are still waiting.

Revision ID: bcastwa01
Revises: entformer01
Create Date: 2026-12-20
"""
import sqlalchemy as sa

from alembic import op

revision = "bcastwa01"
down_revision = "entformer01"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def upgrade() -> None:
    if not _has_column("external_user_mappings", "last_inbound_at"):
        op.add_column("external_user_mappings", sa.Column("last_inbound_at", sa.DateTime(), nullable=True))
    if not _has_column("broadcast_deliveries", "queued_until"):
        op.add_column("broadcast_deliveries", sa.Column("queued_until", sa.DateTime(), nullable=True))
        op.create_index("ix_broadcast_deliveries_queued_until", "broadcast_deliveries", ["queued_until"])
    if not _has_column("broadcast_deliveries", "whatsapp_sent_at"):
        op.add_column("broadcast_deliveries", sa.Column("whatsapp_sent_at", sa.DateTime(), nullable=True))
    if not _has_column("broadcast_runs", "queued"):
        op.add_column("broadcast_runs", sa.Column("queued", sa.Integer(), nullable=False, server_default="0"))
    if not _has_column("broadcast_runs", "channel_counts"):
        op.add_column("broadcast_runs", sa.Column("channel_counts", sa.JSON(), nullable=True))


def downgrade() -> None:
    # batch mode so SQLite can drop columns too.
    with op.batch_alter_table("broadcast_runs") as batch:
        if _has_column("broadcast_runs", "channel_counts"):
            batch.drop_column("channel_counts")
        if _has_column("broadcast_runs", "queued"):
            batch.drop_column("queued")
    if _has_column("broadcast_deliveries", "queued_until"):
        op.drop_index("ix_broadcast_deliveries_queued_until", table_name="broadcast_deliveries")
    with op.batch_alter_table("broadcast_deliveries") as batch:
        if _has_column("broadcast_deliveries", "whatsapp_sent_at"):
            batch.drop_column("whatsapp_sent_at")
        if _has_column("broadcast_deliveries", "queued_until"):
            batch.drop_column("queued_until")
    if _has_column("external_user_mappings", "last_inbound_at"):
        with op.batch_alter_table("external_user_mappings") as batch:
            batch.drop_column("last_inbound_at")
