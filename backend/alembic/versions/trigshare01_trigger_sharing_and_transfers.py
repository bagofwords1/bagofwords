"""shared triggers and ownership transfers

webhooks.visibility opens a trigger to people beyond its owner (who it is
shared with lives in automation_shares, type 'trigger'); trigger_enrollments
records each person who turned it on for themselves. webhooks.revised_at /
revised_fields drive the "Updated" badge. automation_transfers holds requests
to hand a trigger or a shared scheduled task to a new owner, which change
nothing until the new owner accepts.

Revision ID: trigshare01
Revises: sharedtask01
Create Date: 2026-12-03
"""
import sqlalchemy as sa

from alembic import op

revision = "trigshare01"
down_revision = "sharedtask01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    webhook_cols = {c["name"] for c in inspector.get_columns("webhooks")}

    with op.batch_alter_table("webhooks") as batch:
        if "visibility" not in webhook_cols:
            batch.add_column(sa.Column("visibility", sa.String(16), nullable=False, server_default="private"))
        if "revised_at" not in webhook_cols:
            batch.add_column(sa.Column("revised_at", sa.DateTime(), nullable=True))
        if "revised_fields" not in webhook_cols:
            batch.add_column(sa.Column("revised_fields", sa.JSON(), nullable=True))

    if "trigger_enrollments" not in tables:
        op.create_table(
            "trigger_enrollments",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("organization_id", sa.String(36), nullable=False),
            sa.Column("webhook_id", sa.String(36), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=False),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("seen_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_trigger_enrollments"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                    name="fk_trigger_enrollments_organization_id"),
            sa.ForeignKeyConstraint(["webhook_id"], ["webhooks.id"],
                                    name="fk_trigger_enrollments_webhook_id", ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                    name="fk_trigger_enrollments_user_id", ondelete="CASCADE"),
            sa.UniqueConstraint("webhook_id", "user_id", name="uq_trigger_enrollment_user"),
        )
        op.create_index("ix_trigger_enrollments_id", "trigger_enrollments", ["id"], unique=True)
        op.create_index("ix_trigger_enrollments_organization_id", "trigger_enrollments", ["organization_id"])
        op.create_index("ix_trigger_enrollments_webhook_id", "trigger_enrollments", ["webhook_id"])
        op.create_index("ix_trigger_enrollments_user_id", "trigger_enrollments", ["user_id"])

    if "automation_transfers" not in tables:
        op.create_table(
            "automation_transfers",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("organization_id", sa.String(36), nullable=False),
            sa.Column("automation_type", sa.String(32), nullable=False),
            sa.Column("automation_id", sa.String(36), nullable=False),
            sa.Column("from_user_id", sa.String(36), nullable=True),
            sa.Column("to_user_id", sa.String(36), nullable=False),
            sa.Column("requested_by", sa.String(36), nullable=True),
            sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
            sa.Column("rotate_secret", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("decided_at", sa.DateTime(), nullable=True),
            sa.Column("dropped", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_automation_transfers"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                    name="fk_automation_transfers_organization_id"),
            sa.ForeignKeyConstraint(["from_user_id"], ["users.id"],
                                    name="fk_automation_transfers_from_user_id", ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["to_user_id"], ["users.id"],
                                    name="fk_automation_transfers_to_user_id", ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["requested_by"], ["users.id"],
                                    name="fk_automation_transfers_requested_by", ondelete="SET NULL"),
        )
        op.create_index("ix_automation_transfers_id", "automation_transfers", ["id"], unique=True)
        op.create_index("ix_automation_transfers_organization_id", "automation_transfers", ["organization_id"])
        op.create_index("ix_automation_transfers_automation_id", "automation_transfers", ["automation_id"])
        op.create_index("ix_automation_transfers_to_user_id", "automation_transfers", ["to_user_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "automation_transfers" in tables:
        op.drop_table("automation_transfers")
    if "trigger_enrollments" in tables:
        op.drop_table("trigger_enrollments")
    op.execute("DELETE FROM automation_shares WHERE automation_type = 'trigger'")
    webhook_cols = {c["name"] for c in inspector.get_columns("webhooks")}
    with op.batch_alter_table("webhooks") as batch:
        for col in ("revised_fields", "revised_at", "visibility"):
            if col in webhook_cols:
                batch.drop_column(col)
