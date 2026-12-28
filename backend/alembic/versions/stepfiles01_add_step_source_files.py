"""add steps.source_files

The files a step's code was given, in order, so a rerun gives it the same
ones. Steps saved before this stay NULL and are resolved from the tool call
that made them (app/services/step_files.py).

Revision ID: stepfiles01
Revises: jointrainpriv01
Create Date: 2026-12-28 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'stepfiles01'
down_revision: Union[str, None] = 'jointrainpriv01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return 'source_files' in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('steps')}


def upgrade() -> None:
    if not _has_column():
        op.add_column('steps', sa.Column('source_files', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        with op.batch_alter_table('steps') as batch_op:
            batch_op.drop_column('source_files')
