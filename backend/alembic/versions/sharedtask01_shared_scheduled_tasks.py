"""shared scheduled tasks: an admin publishes, each person turns it on as themselves

shared_scheduled_tasks holds the definition, automation_shares who it is
shared with (one user or one group per row, like artifact_shares). The share
table is generic (automation_type + automation_id) so shared triggers can use
it too.
scheduled_prompts.template_id ties a person's own copy to its definition and
scheduled_prompts.personal_time holds the person's own time of day.

Revision ID: sharedtask01
Revises: entlink01
Create Date: 2026-12-03
"""
import sqlalchemy as sa

from alembic import op

revision = "sharedtask01"
down_revision = "entlink01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())

    if "shared_scheduled_tasks" not in tables:
        op.create_table(
            "shared_scheduled_tasks",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("organization_id", sa.String(36), nullable=False),
            sa.Column("created_by", sa.String(36), nullable=True),
            sa.Column("title", sa.String(), nullable=False),
            sa.Column("prompt", sa.JSON(), nullable=False),
            sa.Column("cron_schedule", sa.String(), nullable=False),
            sa.Column("data_source_ids", sa.JSON(), nullable=True),
            sa.Column("agent_folder_ids", sa.JSON(), nullable=True),
            sa.Column("visibility", sa.String(20), nullable=False, server_default="shared"),
            # When its title, prompt, schedule or agents last changed, and which:
            # the "Updated" badge on the copies of the people who have it.
            sa.Column("revised_at", sa.DateTime(), nullable=True),
            sa.Column("revised_fields", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_shared_scheduled_tasks"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                    name="fk_shared_scheduled_tasks_organization_id"),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"],
                                    name="fk_shared_scheduled_tasks_created_by"),
        )
        op.create_index("ix_shared_scheduled_tasks_id", "shared_scheduled_tasks", ["id"], unique=True)
        op.create_index("ix_shared_scheduled_tasks_organization_id", "shared_scheduled_tasks",
                        ["organization_id"])

    if "automation_shares" not in tables:
        # Generic on purpose: shared triggers will use the same table.
        op.create_table(
            "automation_shares",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("organization_id", sa.String(36), nullable=False),
            sa.Column("automation_type", sa.String(32), nullable=False),
            sa.Column("automation_id", sa.String(36), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=True),
            sa.Column("group_id", sa.String(36), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_automation_shares"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                    name="fk_automation_shares_organization_id"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE",
                                    name="fk_automation_shares_user_id"),
            sa.ForeignKeyConstraint(["group_id"], ["groups.id"], ondelete="CASCADE",
                                    name="fk_automation_shares_group_id"),
            sa.UniqueConstraint("automation_type", "automation_id", "user_id", name="uq_automation_share_user"),
            sa.UniqueConstraint("automation_type", "automation_id", "group_id", name="uq_automation_share_group"),
            sa.CheckConstraint(
                "(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
                name="ck_automation_shares_one_principal",
            ),
        )
        op.create_index("ix_automation_shares_id", "automation_shares", ["id"], unique=True)
        op.create_index("ix_automation_shares_organization_id", "automation_shares", ["organization_id"])
        op.create_index("ix_automation_shares_automation", "automation_shares",
                        ["automation_type", "automation_id"])
        op.create_index("ix_automation_shares_user_id", "automation_shares", ["user_id"])
        op.create_index("ix_automation_shares_group_id", "automation_shares", ["group_id"])

    columns = {c["name"] for c in inspector.get_columns("scheduled_prompts")}
    with op.batch_alter_table("scheduled_prompts") as batch_op:
        if "template_id" not in columns:
            batch_op.add_column(sa.Column("template_id", sa.String(36), nullable=True))
            batch_op.create_foreign_key("fk_scheduled_prompts_template_id", "shared_scheduled_tasks",
                                        ["template_id"], ["id"])
            batch_op.create_index("ix_scheduled_prompts_template_id", ["template_id"])
        if "personal_time" not in columns:
            batch_op.add_column(sa.Column("personal_time", sa.String(5), nullable=True))
        if "template_seen_at" not in columns:
            batch_op.add_column(sa.Column("template_seen_at", sa.DateTime(), nullable=True))
    indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("scheduled_prompts")}
    if "uq_scheduled_prompts_template_user_live" not in indexes:
        # One live copy of a shared task per person.
        op.create_index(
            "uq_scheduled_prompts_template_user_live", "scheduled_prompts", ["template_id", "user_id"],
            unique=True,
            sqlite_where=sa.text("template_id IS NOT NULL AND deleted_at IS NULL"),
            postgresql_where=sa.text("template_id IS NOT NULL AND deleted_at IS NULL"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "uq_scheduled_prompts_template_user_live" in {i["name"] for i in inspector.get_indexes("scheduled_prompts")}:
        op.drop_index("uq_scheduled_prompts_template_user_live", table_name="scheduled_prompts")
    columns = {c["name"] for c in inspector.get_columns("scheduled_prompts")}
    with op.batch_alter_table("scheduled_prompts") as batch_op:
        if "template_seen_at" in columns:
            batch_op.drop_column("template_seen_at")
        if "personal_time" in columns:
            batch_op.drop_column("personal_time")
        if "template_id" in columns:
            batch_op.drop_index("ix_scheduled_prompts_template_id")
            batch_op.drop_constraint("fk_scheduled_prompts_template_id", type_="foreignkey")
            batch_op.drop_column("template_id")
    tables = set(inspector.get_table_names())
    if "automation_shares" in tables:
        op.drop_table("automation_shares")
    if "shared_scheduled_tasks" in tables:
        op.drop_table("shared_scheduled_tasks")
