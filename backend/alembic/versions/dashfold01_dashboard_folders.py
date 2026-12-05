"""dashboard folders: a tree to organize and share dashboards

Two tables and two columns, no data moved: every existing dashboard starts at
its owner's root (folder_id NULL).

- dashboard_folders: the tree (owner, parent, name, description,
  inherits_access -- off = limited access -- and org_access: 'view' opens
  it to every member of the organization);
- dashboard_folder_shares: a role (view / edit / manage) on a folder for one
  person or one group;
- artifacts.folder_id / folder_added_at: the dashboard's folder, and when it
  was put there.

Revision ID: dashfold01
Revises: entlink01
Create Date: 2026-12-03
"""
import sqlalchemy as sa

from alembic import op

revision = "dashfold01"
down_revision = "entlink01"
branch_labels = None
depends_on = None


def _inspector():
    return sa.inspect(op.get_bind())


def _artifact_columns() -> set:
    return {c["name"] for c in _inspector().get_columns("artifacts")}


def upgrade() -> None:
    # Idempotent: the dashboard test corpus applies this unstamped.
    inspector = _inspector()
    if not inspector.has_table("dashboard_folders"):
        op.create_table(
            "dashboard_folders",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("organization_id", sa.String(36),
                      sa.ForeignKey("organizations.id", name="fk_dashboard_folders_organization_id"),
                      nullable=False),
            sa.Column("parent_id", sa.String(36),
                      sa.ForeignKey("dashboard_folders.id", name="fk_dashboard_folders_parent_id"), nullable=True),
            sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id", name="fk_dashboard_folders_owner_id"),
                      nullable=False),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("inherits_access", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("org_access", sa.String(10), nullable=False, server_default="none"),
            sa.Column("created_at", sa.DateTime()),
            sa.Column("updated_at", sa.DateTime()),
            sa.Column("deleted_at", sa.DateTime()),
        )
        op.create_index("ix_dashboard_folders_id", "dashboard_folders", ["id"], unique=True)
        op.create_index("ix_dashboard_folders_organization_id", "dashboard_folders", ["organization_id"])
        op.create_index("ix_dashboard_folders_parent_id", "dashboard_folders", ["parent_id"])
        op.create_index("ix_dashboard_folders_owner_id", "dashboard_folders", ["owner_id"])
        op.create_index(
            "uq_dashboard_folder_sibling",
            "dashboard_folders",
            ["organization_id", sa.text("coalesce(parent_id, owner_id)"), sa.text("lower(name)")],
            unique=True,
            sqlite_where=sa.text("deleted_at IS NULL"),
            postgresql_where=sa.text("deleted_at IS NULL"),
        )

    if not inspector.has_table("dashboard_folder_shares"):
        op.create_table(
            "dashboard_folder_shares",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("folder_id", sa.String(36),
                      sa.ForeignKey("dashboard_folders.id", name="fk_dashboard_folder_shares_folder_id",
                                    ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.String(36),
                      sa.ForeignKey("users.id", name="fk_dashboard_folder_shares_user_id", ondelete="CASCADE"),
                      nullable=True),
            sa.Column("group_id", sa.String(36),
                      sa.ForeignKey("groups.id", name="fk_dashboard_folder_shares_group_id", ondelete="CASCADE"),
                      nullable=True),
            sa.Column("role", sa.String(10), nullable=False, server_default="view"),
            sa.Column("created_at", sa.DateTime()),
            sa.Column("updated_at", sa.DateTime()),
            sa.Column("deleted_at", sa.DateTime()),
            sa.UniqueConstraint("folder_id", "user_id", name="uq_dashboard_folder_share_user"),
            sa.UniqueConstraint("folder_id", "group_id", name="uq_dashboard_folder_share_group"),
            sa.CheckConstraint(
                "(user_id IS NOT NULL AND group_id IS NULL) OR (user_id IS NULL AND group_id IS NOT NULL)",
                name="ck_dashboard_folder_shares_one_principal",
            ),
            sa.CheckConstraint("role IN ('view', 'edit', 'manage')", name="ck_dashboard_folder_shares_role"),
        )
        op.create_index("ix_dashboard_folder_shares_id", "dashboard_folder_shares", ["id"], unique=True)
        op.create_index("ix_dashboard_folder_shares_folder_id", "dashboard_folder_shares", ["folder_id"])
        op.create_index("ix_dashboard_folder_shares_user_id", "dashboard_folder_shares", ["user_id"])
        op.create_index("ix_dashboard_folder_shares_group_id", "dashboard_folder_shares", ["group_id"])

    columns = _artifact_columns()
    if "folder_id" not in columns:
        # Never a batch (copy-and-swap) of `artifacts` on SQLite: with
        # foreign keys on, dropping the old table cascades into every table
        # that references it (artifact_host_applications, ...). A plain ADD
        # COLUMN keeps every row where it is; SQLite gets no constraint for it
        # (it could then never drop the column again, and folders are only
        # ever soft-deleted -- delete_folder clears folder_id itself).
        if op.get_bind().dialect.name == "sqlite":
            op.add_column("artifacts", sa.Column("folder_id", sa.String(36), nullable=True))
        else:
            op.add_column("artifacts", sa.Column("folder_id", sa.String(36), nullable=True))
            op.create_foreign_key("fk_artifacts_folder_id", "artifacts", "dashboard_folders", ["folder_id"], ["id"],
                                  ondelete="SET NULL")
        op.add_column("artifacts", sa.Column("folder_added_at", sa.DateTime(), nullable=True))
        op.create_index("ix_artifacts_folder_id", "artifacts", ["folder_id"])


def downgrade() -> None:
    if "folder_id" in _artifact_columns():
        op.drop_index("ix_artifacts_folder_id", table_name="artifacts")
        if op.get_bind().dialect.name == "sqlite":
            # In place (SQLite 3.35+), never a copy of the table (see upgrade).
            op.execute("ALTER TABLE artifacts DROP COLUMN folder_added_at")
            op.execute("ALTER TABLE artifacts DROP COLUMN folder_id")
        else:
            op.drop_constraint("fk_artifacts_folder_id", "artifacts", type_="foreignkey")
            op.drop_column("artifacts", "folder_added_at")
            op.drop_column("artifacts", "folder_id")
    inspector = _inspector()
    if inspector.has_table("dashboard_folder_shares"):
        op.drop_table("dashboard_folder_shares")
    if inspector.has_table("dashboard_folders"):
        op.drop_table("dashboard_folders")
