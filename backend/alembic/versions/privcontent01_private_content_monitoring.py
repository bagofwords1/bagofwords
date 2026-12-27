"""private connections in monitoring: connections.monitoring_level, agent_executions.content_private

Revision ID: privcontent01
Revises: harnessdec03
Create Date: 2026-12-21 00:00:00.000000

Additive. ``connections.monitoring_level`` says what Monitoring shows other
people about runs that used the connection: "full" or "metadata". Existing
connections get the same default a new one gets: "metadata" for a personal
mailbox, chat or drive that every user signs in to themselves, "full" for
everything else. ``agent_executions.content_private`` is the per-run stamp,
written while a run executes; existing runs stay as they were (False).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'privcontent01'
down_revision: Union[str, None] = 'harnessdec03'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen copy of private_content.PRIVATE_BY_DEFAULT_TYPES at this revision.
_PRIVATE_BY_DEFAULT_TYPES = (
    "outlook_mail", "gmail_mail", "exchange_onprem",
    "teams_messages", "slack_messages",
    "onedrive", "google_drive", "onenote",
)


def _columns(table: str) -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set:
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    if 'monitoring_level' not in _columns('connections'):
        with op.batch_alter_table('connections', schema=None) as batch_op:
            batch_op.add_column(sa.Column(
                'monitoring_level', sa.String(length=16),
                nullable=False, server_default='full',
            ))
        connections = sa.table(
            'connections',
            sa.column('type', sa.String), sa.column('auth_policy', sa.String),
            sa.column('monitoring_level', sa.String),
        )
        op.execute(
            connections.update()
            .where(connections.c.auth_policy == 'user_required',
                   connections.c.type.in_(_PRIVATE_BY_DEFAULT_TYPES))
            .values(monitoring_level='metadata')
        )
    if 'content_private' not in _columns('agent_executions'):
        with op.batch_alter_table('agent_executions', schema=None) as batch_op:
            batch_op.add_column(sa.Column(
                'content_private', sa.Boolean(),
                nullable=False, server_default=sa.false(),
            ))
    if 'ix_agent_executions_content_private' not in _indexes('agent_executions'):
        op.create_index('ix_agent_executions_content_private', 'agent_executions', ['content_private'])


def downgrade() -> None:
    if 'ix_agent_executions_content_private' in _indexes('agent_executions'):
        op.drop_index('ix_agent_executions_content_private', table_name='agent_executions')
    if 'content_private' in _columns('agent_executions'):
        with op.batch_alter_table('agent_executions', schema=None) as batch_op:
            batch_op.drop_column('content_private')
    if 'monitoring_level' in _columns('connections'):
        with op.batch_alter_table('connections', schema=None) as batch_op:
            batch_op.drop_column('monitoring_level')
