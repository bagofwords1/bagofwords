"""watches: a query checked on a schedule, that notifies or runs a prompt

watches holds each person's own watch (or their copy of a shared one),
watch_checks its history, and shared_watches the definitions admins share
(who with: automation_shares, type 'watch'). reports.watch_id marks a session
a watch started, like webhook_id and scheduled_prompt_id.

Revision ID: watches01
Revises: secrets01
Create Date: 2026-12-30
"""
import sqlalchemy as sa

from alembic import op

revision = "watches01"
down_revision = "secrets01"
branch_labels = None
depends_on = None


def _base():
    return [
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
    ]


def _definition():
    return [
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=True),
        sa.Column("applied_params", sa.JSON(), nullable=True),
        sa.Column("data_source_ids", sa.JSON(), nullable=False),
        sa.Column("source_step_id", sa.String(36), nullable=True),
        sa.Column("source_report_id", sa.String(36), nullable=True),
        sa.Column("source_entity_id", sa.String(36), nullable=True),
        sa.Column("rule", sa.JSON(), nullable=False),
        sa.Column("trip_after", sa.Integer(), nullable=False),
        sa.Column("cron_schedule", sa.String(), nullable=True),
        sa.Column("interval_minutes", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("prompt", sa.JSON(), nullable=True),
        sa.Column("agent_ids", sa.JSON(), nullable=True),
        sa.Column("agent_folder_ids", sa.JSON(), nullable=True),
        sa.Column("notify_on_normal", sa.Boolean(), nullable=False),
        sa.Column("remind_every_hours", sa.Integer(), nullable=True),
    ]


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    if "shared_watches" not in tables:
        op.create_table(
            "shared_watches", *_base(), *_definition(),
            sa.Column("organization_id", sa.String(36), nullable=False),
            sa.Column("created_by", sa.String(36), nullable=True),
            sa.Column("visibility", sa.String(20), nullable=False),
            sa.Column("revised_at", sa.DateTime(), nullable=True),
            sa.Column("revised_fields", sa.JSON(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_shared_watches"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_shared_watches_organization_id"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_shared_watches_created_by"),
        )
        op.create_index("ix_shared_watches_id", "shared_watches", ["id"], unique=True)
        op.create_index("ix_shared_watches_organization_id", "shared_watches", ["organization_id"])

    if "watches" not in tables:
        op.create_table(
            "watches", *_base(), *_definition(),
            sa.Column("organization_id", sa.String(36), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=False),
            sa.Column("is_draft", sa.Boolean(), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False),
            sa.Column("auto_run", sa.Boolean(), nullable=False),
            sa.Column("template_id", sa.String(36), nullable=True),
            sa.Column("personal_time", sa.String(5), nullable=True),
            sa.Column("template_seen_at", sa.DateTime(), nullable=True),
            sa.Column("next_check_at", sa.DateTime(), nullable=True),
            sa.Column("claimed_until", sa.DateTime(), nullable=True),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("match_streak", sa.Integer(), nullable=False),
            sa.Column("failure_streak", sa.Integer(), nullable=False),
            sa.Column("tripped_at", sa.DateTime(), nullable=True),
            sa.Column("last_notified_at", sa.DateTime(), nullable=True),
            sa.Column("last_checked_at", sa.DateTime(), nullable=True),
            sa.Column("last_value", sa.JSON(), nullable=True),
            sa.Column("error_code", sa.String(40), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("trip_check_id", sa.String(36), nullable=True),
            sa.Column("prompt_started_at", sa.DateTime(), nullable=True),
            sa.Column("prompt_report_id", sa.String(36), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_watches"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"], name="fk_watches_organization_id"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_watches_user_id"),
            sa.ForeignKeyConstraint(["template_id"], ["shared_watches.id"], name="fk_watches_template_id"),
        )
        op.create_index("ix_watches_id", "watches", ["id"], unique=True)
        op.create_index("ix_watches_organization_id", "watches", ["organization_id"])
        op.create_index("ix_watches_user_id", "watches", ["user_id"])
        op.create_index("ix_watches_template_id", "watches", ["template_id"])
        op.create_index("ix_watches_due", "watches", ["is_active", "next_check_at"])
        op.create_index(
            "uq_watches_template_user_live", "watches", ["template_id", "user_id"], unique=True,
            sqlite_where=sa.text("template_id IS NOT NULL AND deleted_at IS NULL"),
            postgresql_where=sa.text("template_id IS NOT NULL AND deleted_at IS NULL"),
        )

    if "watch_checks" not in tables:
        op.create_table(
            "watch_checks", *_base(),
            sa.Column("watch_id", sa.String(36), nullable=False),
            sa.Column("checked_at", sa.DateTime(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("value", sa.JSON(), nullable=True),
            sa.Column("matched", sa.Boolean(), nullable=True),
            sa.Column("tripped", sa.Boolean(), nullable=False),
            sa.Column("error_code", sa.String(40), nullable=True),
            sa.Column("report_id", sa.String(36), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_watch_checks"),
            sa.ForeignKeyConstraint(["watch_id"], ["watches.id"], ondelete="CASCADE", name="fk_watch_checks_watch_id"),
        )
        op.create_index("ix_watch_checks_id", "watch_checks", ["id"], unique=True)
        op.create_index("ix_watch_checks_watch_time", "watch_checks", ["watch_id", "checked_at"])

    if "watch_id" not in {c["name"] for c in inspector.get_columns("reports")}:
        op.add_column("reports", sa.Column("watch_id", sa.String(36), nullable=True))
        op.create_index("ix_reports_watch_id", "reports", ["watch_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "watch_id" in {c["name"] for c in inspector.get_columns("reports")}:
        op.drop_index("ix_reports_watch_id", table_name="reports")
        op.drop_column("reports", "watch_id")
    for table in ("watch_checks", "watches", "shared_watches"):
        if inspector.has_table(table):
            op.drop_table(table)
