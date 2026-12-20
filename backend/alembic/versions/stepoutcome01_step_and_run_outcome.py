"""add outcome to tool_executions and agent_executions

Revision ID: stepoutcome01
Revises: entformer01
Create Date: 2026-12-20 12:00:00.000000

A tool call's status says only whether the call itself failed. A call that
returned an error body, or no rows, was recorded as a success, so monitoring
counted those failures as successes. ``tool_executions.outcome`` (ok | empty |
error) records what the call actually returned; ``agent_executions.outcome``
(answered | partial | unanswered) whether the run answered the request, with
step_error_count / step_empty_count beside it. ``tool_executions.agent_ids``
attributes each call to the agents it worked on, failed calls included. status/success are unchanged.

Schema only. Old rows stay NULL; ``scripts/backfill_step_outcomes.py`` fills
the recent ones (outcome_source = 'backfill').
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'stepoutcome01'
down_revision: Union[str, Sequence[str], None] = 'entformer01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TOOL = ('outcome', 'outcome_source', 'agent_ids', 'returned_rows')
_RUN = ('outcome', 'outcome_source', 'step_error_count', 'step_empty_count')


def _columns(table: str) -> set:
    return {c['name'] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set:
    return {i['name'] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    # Idempotent: the dashboards corpus runs schema-only revisions unstamped.
    have = _columns('tool_executions')
    if 'outcome' not in have:
        op.add_column('tool_executions', sa.Column('outcome', sa.String(16), nullable=True))
    if 'outcome_source' not in have:
        op.add_column('tool_executions', sa.Column('outcome_source', sa.String(16), nullable=True))
    if 'agent_ids' not in have:
        op.add_column('tool_executions', sa.Column('agent_ids', sa.JSON(), nullable=True))
    if 'returned_rows' not in have:
        op.add_column('tool_executions', sa.Column('returned_rows', sa.Integer(), nullable=True))
    if 'ix_tool_executions_outcome' not in _indexes('tool_executions'):
        op.create_index('ix_tool_executions_outcome', 'tool_executions', ['outcome'])

    have = _columns('agent_executions')
    for name, kind in (('outcome', sa.String(16)), ('outcome_source', sa.String(16)),
                       ('step_error_count', sa.Integer()), ('step_empty_count', sa.Integer())):
        if name not in have:
            op.add_column('agent_executions', sa.Column(name, kind, nullable=True))
    if 'ix_agent_executions_outcome' not in _indexes('agent_executions'):
        op.create_index('ix_agent_executions_outcome', 'agent_executions', ['outcome'])


def downgrade() -> None:
    for table, cols in (('agent_executions', _RUN), ('tool_executions', _TOOL)):
        index = f'ix_{table}_outcome'
        if index in _indexes(table):
            op.drop_index(index, table_name=table)
        present = [c for c in cols if c in _columns(table)]
        if present:
            with op.batch_alter_table(table) as batch:
                for col in present:
                    batch.drop_column(col)
