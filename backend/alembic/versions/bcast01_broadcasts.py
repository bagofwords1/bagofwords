"""broadcasts: one message sent to many people, each with their own data

Adds the broadcast tables (definition, runs, per-recipient deliveries,
collaborators, deliveries attached to a recipient's report) and lets a
scheduled task target a broadcast instead of a prompt.
See docs/design/broadcasts-plan.md.

Revision ID: bcast01
Revises: entlink01
Create Date: 2026-12-05
"""
import sqlalchemy as sa

from alembic import op

revision = "bcast01"
down_revision = "entlink01"
branch_labels = None
depends_on = None


def _has_table(name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in sa.inspect(op.get_bind()).get_columns(table))


def _base():
    return [
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
    ]


def upgrade():
    # Idempotent: the dashboards test corpus runs this on its own, unstamped,
    # before `upgrade head` reaches it (tests/fixtures/dashboard_corpus/alembic_at.py).
    if not _has_table("broadcasts"):
        op.create_table(
            "broadcasts",
            *_base(),
            sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("report_id", sa.String(36), sa.ForeignKey("reports.id"), nullable=False),
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("title", sa.String(), nullable=False),
            sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
            sa.Column("recipients_step_id", sa.String(36), sa.ForeignKey("steps.id"), nullable=True),
            sa.Column("key_column", sa.String(), nullable=True),
            sa.Column("match_attribute", sa.String(), nullable=True),
            sa.Column("run_as_recipient", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("audience_group_ids", sa.JSON(), nullable=True),
            sa.Column("audience_user_ids", sa.JSON(), nullable=True),
            sa.Column("shared_step_ids", sa.JSON(), nullable=True),
            sa.Column("details", sa.JSON(), nullable=True),
            sa.Column("message", sa.JSON(), nullable=False),
            sa.Column("channels", sa.JSON(), nullable=False),
            sa.Column("llm_model_id", sa.String(36), nullable=True),
            sa.Column("auto_send", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("approved_version", sa.Integer(), nullable=True),
            sa.Column("consecutive_expired", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("unsubscribed_emails", sa.JSON(), nullable=True),
            sa.Column("scheduled_prompt_id", sa.String(36), nullable=True),
        )
        op.create_index("ix_broadcasts_organization_id", "broadcasts", ["organization_id"])
        op.create_index("ix_broadcasts_report_id", "broadcasts", ["report_id"])
        op.create_index("ix_broadcasts_user_id", "broadcasts", ["user_id"])
        op.create_index("ix_broadcasts_scheduled_prompt_id", "broadcasts", ["scheduled_prompt_id"])

    if not _has_table("broadcast_runs"):
        op.create_table(
            "broadcast_runs",
            *_base(),
            sa.Column("broadcast_id", sa.String(36), sa.ForeignKey("broadcasts.id"), nullable=False),
            sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("trigger", sa.String(20), nullable=False, server_default="manual"),
            sa.Column("triggered_by_user_id", sa.String(36), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="sampled"),
            *[sa.Column(c, sa.Integer(), nullable=False, server_default="0") for c in
              ("total", "to_send", "written", "sent", "failed", "skipped", "unreachable")],
            sa.Column("approved_by_user_id", sa.String(36), nullable=True),
            sa.Column("approvals", sa.JSON(), nullable=True),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("send_at", sa.DateTime(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("data_at", sa.DateTime(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("columns", sa.JSON(), nullable=True),
            sa.Column("warnings", sa.JSON(), nullable=True),
        )
        op.create_index("ix_broadcast_runs_broadcast_id", "broadcast_runs", ["broadcast_id"])
        op.create_index("ix_broadcast_runs_organization_id", "broadcast_runs", ["organization_id"])

    if not _has_table("broadcast_deliveries"):
        op.create_table(
            "broadcast_deliveries",
            *_base(),
            sa.Column("run_id", sa.String(36), sa.ForeignKey("broadcast_runs.id"), nullable=False),
            sa.Column("broadcast_id", sa.String(36), sa.ForeignKey("broadcasts.id"), nullable=False),
            sa.Column("organization_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("recipient_key", sa.String(), nullable=True),
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("email", sa.String(), nullable=True),
            sa.Column("display_name", sa.String(), nullable=True),
            sa.Column("match_rule", sa.String(20), nullable=True),
            sa.Column("channel", sa.String(20), nullable=True),
            sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
            sa.Column("skip_reason", sa.Text(), nullable=True),
            sa.Column("is_sample", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("facts", sa.JSON(), nullable=True),
            sa.Column("detail_rows", sa.JSON(), nullable=True),
            sa.Column("subject", sa.Text(), nullable=True),
            sa.Column("body", sa.Text(), nullable=True),
            sa.Column("short_body", sa.Text(), nullable=True),
            sa.Column("generated_subject", sa.Text(), nullable=True),
            sa.Column("generated_body", sa.Text(), nullable=True),
            sa.Column("edited", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("edited_by_user_id", sa.String(36), nullable=True),
            sa.Column("checks", sa.JSON(), nullable=True),
            sa.Column("attachments", sa.JSON(), nullable=True),
            sa.Column("external_message_id", sa.String(), nullable=True),
            sa.Column("slack_ts", sa.String(), nullable=True),
            sa.Column("channel_results", sa.JSON(), nullable=True),
            sa.Column("notification_id", sa.String(36), nullable=True),
            sa.Column("sent_at", sa.DateTime(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
        )
        op.create_index("ix_broadcast_deliveries_run_id", "broadcast_deliveries", ["run_id"])
        op.create_index("ix_broadcast_deliveries_broadcast_id", "broadcast_deliveries", ["broadcast_id"])
        op.create_index("ix_broadcast_deliveries_external_message_id", "broadcast_deliveries", ["external_message_id"])
        op.create_index("ix_broadcast_deliveries_slack_ts", "broadcast_deliveries", ["slack_ts"])
        op.create_index("ix_bcast_delivery_run_status", "broadcast_deliveries", ["run_id", "status"])
        op.create_index("ix_bcast_delivery_user", "broadcast_deliveries", ["user_id", "organization_id"])

    if not _has_table("broadcast_shares"):
        op.create_table(
            "broadcast_shares",
            *_base(),
            sa.Column("broadcast_id", sa.String(36), sa.ForeignKey("broadcasts.id"), nullable=False),
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("group_id", sa.String(36), sa.ForeignKey("groups.id"), nullable=True),
            sa.Column("role", sa.String(10), nullable=False, server_default="edit"),
        )
        op.create_index("ix_broadcast_shares_broadcast_id", "broadcast_shares", ["broadcast_id"])
        op.create_index("ix_broadcast_shares_user_id", "broadcast_shares", ["user_id"])
        op.create_index("ix_broadcast_shares_group_id", "broadcast_shares", ["group_id"])

    if not _has_table("broadcast_delivery_reports"):
        op.create_table(
            "broadcast_delivery_reports",
            *_base(),
            sa.Column("delivery_id", sa.String(36), sa.ForeignKey("broadcast_deliveries.id"), nullable=False),
            sa.Column("report_id", sa.String(36), sa.ForeignKey("reports.id"), nullable=False),
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("channel", sa.String(20), nullable=True),
        )
        op.create_index("ix_broadcast_delivery_reports_delivery_id", "broadcast_delivery_reports", ["delivery_id"])
        op.create_index("ix_broadcast_delivery_reports_report_id", "broadcast_delivery_reports", ["report_id"])

    if not _has_column("scheduled_prompts", "target_type"):
        with op.batch_alter_table("scheduled_prompts") as batch:
            batch.add_column(sa.Column("target_type", sa.String(20), nullable=False, server_default="prompt"))
    if not _has_column("scheduled_prompts", "broadcast_id"):
        with op.batch_alter_table("scheduled_prompts") as batch:
            batch.add_column(sa.Column("broadcast_id", sa.String(36), nullable=True))
        op.create_index("ix_scheduled_prompts_broadcast_id", "scheduled_prompts", ["broadcast_id"])


def downgrade():
    # Native DROP COLUMN, not batch_alter_table: on SQLite batch mode rebuilds
    # scheduled_prompts, and completions.scheduled_prompt_id points into it.
    # Same as prerun01's and dashlist01's downgrades.
    if _has_column("scheduled_prompts", "broadcast_id"):
        op.drop_index("ix_scheduled_prompts_broadcast_id", table_name="scheduled_prompts")
        op.drop_column("scheduled_prompts", "broadcast_id")
    if _has_column("scheduled_prompts", "target_type"):
        op.drop_column("scheduled_prompts", "target_type")
    op.drop_table("broadcast_delivery_reports")
    op.drop_table("broadcast_shares")
    op.drop_table("broadcast_deliveries")
    op.drop_table("broadcast_runs")
    op.drop_table("broadcasts")
