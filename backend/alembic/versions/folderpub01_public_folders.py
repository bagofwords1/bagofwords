"""folders: a folder can be public to every member of its organization

Revision ID: folderpub01
Revises: entlink01
Create Date: 2026-12-03
"""
import sqlalchemy as sa
from alembic import op

revision = "folderpub01"
down_revision = "entlink01"
branch_labels = None
depends_on = None


def upgrade():
    if "is_public" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("folders")}:
        return
    with op.batch_alter_table("folders") as batch:
        batch.add_column(sa.Column("is_public", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    with op.batch_alter_table("folders") as batch:
        batch.drop_column("is_public")
