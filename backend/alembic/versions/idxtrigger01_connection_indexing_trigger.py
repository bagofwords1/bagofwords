"""record why an indexing run exists and who asked for it

Revision ID: idxtrigger01
Revises: entlink01
Create Date: 2026-12-04

The run history of a connection (the "Indexing" tab) shows what started each
run: a person pressing Reindex, the automatic reindex schedule, the connection
being created or edited, or a user signing in to their own account.
`trigger_source` holds which, `triggered_by_user_id` the person when there is
one. Both are NULL on runs recorded before this revision; the history shows
those without a trigger.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'idxtrigger01'
down_revision: Union[str, None] = 'entlink01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('connection_indexings', schema=None) as batch_op:
        batch_op.add_column(sa.Column('trigger_source', sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column('triggered_by_user_id', sa.String(length=36), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('connection_indexings', schema=None) as batch_op:
        batch_op.drop_column('triggered_by_user_id')
        batch_op.drop_column('trigger_source')
