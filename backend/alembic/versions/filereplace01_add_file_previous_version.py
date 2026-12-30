"""add files.previous_version

What a file held before its content was last replaced, so it can be restored
(app/services/file_replace.py). NULL for files never replaced.

Revision ID: filereplace01
Revises: stepfiles01
Create Date: 2026-12-29 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'filereplace01'
down_revision: Union[str, None] = 'stepfiles01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return 'previous_version' in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('files')}


def upgrade() -> None:
    if not _has_column():
        op.add_column('files', sa.Column('previous_version', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        with op.batch_alter_table('files') as batch_op:
            batch_op.drop_column('previous_version')
