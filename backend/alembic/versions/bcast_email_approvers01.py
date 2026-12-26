"""let a broadcast turn off the emails to its approvers

Revision ID: bcastmail01
Revises: convdata01
Create Date: 2026-12-23 00:00:00.000000

On for every existing row: approvers are emailed when a run waits for them,
unless the broadcast turns it off.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'bcastmail01'
down_revision: Union[str, None] = 'convdata01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns('broadcasts')
    return any(c['name'] == 'email_approvers' for c in columns)


def upgrade() -> None:
    if _has_column():
        return
    op.add_column('broadcasts', sa.Column(
        'email_approvers', sa.Boolean(), nullable=False, server_default=sa.true(),
    ))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table('broadcasts') as batch_op:
        batch_op.drop_column('email_approvers')
