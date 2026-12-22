"""let the owner choose whether a shared conversation carries code and data

Revision ID: convdata01
Revises: runjob02
Create Date: 2026-12-22 00:00:00.000000

Off for every existing row: a link shared before the choice existed must not
start showing more than it did.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'convdata01'
down_revision: Union[str, None] = 'runjob02'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set[str]:
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # Idempotent: the dashboards corpus runs schema-only revisions unstamped.
    if 'conversation_include_data' in _columns('reports'):
        return
    op.add_column('reports', sa.Column(
        'conversation_include_data', sa.Boolean(), nullable=False, server_default=sa.false(),
    ))


def downgrade() -> None:
    if 'conversation_include_data' not in _columns('reports'):
        return
    with op.batch_alter_table('reports') as batch_op:
        batch_op.drop_column('conversation_include_data')
