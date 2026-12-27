"""private connections in monitoring: connections.monitoring_level, agent_executions.content_private

Revision ID: privcontent01
Revises: harnessdec03
Create Date: 2026-12-21 00:00:00.000000

Additive. ``connections.monitoring_level`` says what Monitoring shows other
people about runs that used the connection: "full" or "metadata". Existing
connections get the same default a new one gets: "metadata" for a personal
connector (a mailbox, chat, drive or MCP preset that every person signs in to
themselves), "full" for everything else, databases and BI models with per-user
sign-in included. ``agent_executions.content_private`` is the per-run stamp,
written while a run executes. Runs from before the upgrade that named one of
those connectors in a tool call are stamped here, with the runs that delegated
them and every later run of the same report, as they would be today.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'privcontent01'
down_revision: Union[str, None] = 'harnessdec03'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Frozen copy of data_source_kind.connector_types() at this revision.
_PRIVATE_BY_DEFAULT_TYPES = (
    "exchange_onprem", "gitlab", "gmail_mail", "google_drive", "mcp",
    "onedrive", "outlook_mail", "slack_messages", "teams_messages",
)
# Tools that describe a connection without reading through it.
_DESCRIBING_TOOLS = ("get_connection", "list_connections")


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
    _stamp_past_runs()


def _stamp_past_runs() -> None:
    """Past runs that named a now-private connection in a tool call."""
    bind = op.get_bind()
    tables = set(sa.inspect(bind).get_table_names())
    if not {'tool_executions', 'agent_executions', 'connections'} <= tables:
        return
    private = [str(r[0]) for r in bind.execute(sa.text(
        "SELECT id FROM connections WHERE monitoring_level = 'metadata'")).fetchall()]
    if not private:
        return
    needles = set(private)
    if 'domain_connection' in tables:
        # An agent made of private connections only: a call naming it read one.
        by_agent = {}
        for agent_id, connection_id in bind.execute(sa.text(
                "SELECT data_source_id, connection_id FROM domain_connection")).fetchall():
            by_agent.setdefault(str(agent_id), set()).add(str(connection_id))
        needles |= {a for a, conns in by_agent.items() if conns <= set(private)}
    seeds = set()
    for needle in sorted(needles):
        seeds.update(str(r[0]) for r in bind.execute(sa.text(
            "SELECT DISTINCT agent_execution_id FROM tool_executions "
            "WHERE tool_name NOT IN :describing AND CAST(arguments_json AS TEXT) LIKE :needle"
        ).bindparams(sa.bindparam('describing', expanding=True)),
            {"describing": list(_DESCRIBING_TOOLS), "needle": f"%{needle}%"}).fetchall())
    if not seeds:
        return
    runs = sa.table('agent_executions', sa.column('id', sa.String), sa.column('content_private', sa.Boolean),
                    sa.column('parent_agent_execution_id', sa.String), sa.column('report_id', sa.String),
                    sa.column('created_at', sa.DateTime))
    stamp, frontier = set(seeds), set(seeds)
    for _ in range(16):  # the runs that delegated them
        parents = set()
        ids = sorted(frontier)
        for start in range(0, len(ids), 500):
            parents.update(str(r[0]) for r in bind.execute(
                sa.select(runs.c.parent_agent_execution_id).where(
                    runs.c.id.in_(ids[start:start + 500]), runs.c.parent_agent_execution_id.is_not(None))).fetchall())
        parents -= stamp
        if not parents:
            break
        stamp |= parents
        frontier = parents
    ids = sorted(stamp)
    for start in range(0, len(ids), 500):
        bind.execute(runs.update().where(runs.c.id.in_(ids[start:start + 500])).values(content_private=True))
    # Every later run of the same report: its context carries what was read.
    for report_id, first_at in bind.execute(
            sa.select(runs.c.report_id, sa.func.min(runs.c.created_at))
            .where(runs.c.content_private.is_(True), runs.c.report_id.is_not(None))
            .group_by(runs.c.report_id)).fetchall():
        bind.execute(runs.update().where(
            runs.c.report_id == report_id, runs.c.created_at >= first_at).values(content_private=True))


def downgrade() -> None:
    if 'ix_agent_executions_content_private' in _indexes('agent_executions'):
        op.drop_index('ix_agent_executions_content_private', table_name='agent_executions')
    if 'content_private' in _columns('agent_executions'):
        with op.batch_alter_table('agent_executions', schema=None) as batch_op:
            batch_op.drop_column('content_private')
    if 'monitoring_level' in _columns('connections'):
        with op.batch_alter_table('connections', schema=None) as batch_op:
            batch_op.drop_column('monitoring_level')
