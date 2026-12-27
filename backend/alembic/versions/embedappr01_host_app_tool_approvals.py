"""add allow_tool_approvals to host applications

Per-application opt-in: viewers of an app embedded in this host application
may answer a tool's approval request (Allow / Deny, once) in the app's own
chat. Off by default, so an embedded run keeps refusing tools that would ask.

Revision ID: embedappr01
Revises: harnessdec03
Create Date: 2026-12-27
"""
from alembic import op
import sqlalchemy as sa


revision = "embedappr01"
down_revision = "harnessdec03"
branch_labels = None
depends_on = None

TABLE = "application_embedding_config"
COLUMN = "allow_tool_approvals"


def _has_column() -> bool:
    return any(c["name"] == COLUMN for c in sa.inspect(op.get_bind()).get_columns(TABLE))


def upgrade() -> None:
    if _has_column():
        return
    op.add_column(TABLE, sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default="0"))


def downgrade() -> None:
    if not _has_column():
        return
    op.drop_column(TABLE, COLUMN)
