"""add steps.run_queries

The statements a published dashboard's query ran at Publish, shown to admins
beside the tables it read (app/services/dashboard_sources.py). NULL: the query
has not run at a Publish since this column exists. JSON, as the other result
columns: the model's encryption wraps the value, not the column.

Revision ID: stepstmts01
Revises: secrets01
Create Date: 2026-12-31 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = 'stepstmts01'
down_revision: Union[str, None] = 'secrets01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return 'run_queries' in {c['name'] for c in sa.inspect(op.get_bind()).get_columns('steps')}


def upgrade() -> None:
    if not _has_column():
        op.add_column('steps', sa.Column('run_queries', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        with op.batch_alter_table('steps') as batch_op:
            batch_op.drop_column('run_queries')
