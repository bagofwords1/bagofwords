"""connection indexing alert bookkeeping: connections.indexing_alert_state

Revision ID: idxalert01
Revises: ratelimit01
Create Date: 2026-12-15 00:00:00.000000

Additive only. Records the indexing outcome last announced for a shared
connection (NULL / "failed" / "failed_emailed"), so a run of failed indexings
is announced once and the next successful run announces the recovery. Existing
rows keep NULL = nothing outstanding: no alert fires on deploy, only when a run
finishes.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'idxalert01'
down_revision: Union[str, None] = 'ratelimit01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if 'indexing_alert_state' not in _columns('connections'):
        with op.batch_alter_table('connections', schema=None) as batch_op:
            batch_op.add_column(sa.Column('indexing_alert_state', sa.String(length=16), nullable=True))


def downgrade() -> None:
    if 'indexing_alert_state' in _columns('connections'):
        with op.batch_alter_table('connections', schema=None) as batch_op:
            batch_op.drop_column('indexing_alert_state')
