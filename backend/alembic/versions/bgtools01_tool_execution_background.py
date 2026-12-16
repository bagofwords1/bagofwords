"""tool_executions: background runs (detach, progress, stop, wake)

Revision ID: bgtools01
Revises: llmanswercache01
Create Date: 2026-12-14

A tool marked backgroundable may outlive the agent's wait: the row moves to
``status='background'`` and the work continues in-process, then finalizes and
wakes the agent (docs/design/background-tool-execution.md). These columns hold
that state so it survives the turn that started it and is visible to every
worker (detach and stop requests are stamped here, liveness is the heartbeat).

Additive only: nullable columns plus one index for the stale sweep. ``status``
is a free String, so the new values (background, stopped, interrupted) need no
enum change. Existing rows keep NULL / false and are unaffected.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "bgtools01"
down_revision: str | None = "llmanswercache01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "tool_executions"
_INDEX = "ix_tool_executions_status_heartbeat"

_COLUMNS = (
    ("backgroundable", lambda: sa.Column("backgroundable", sa.Boolean(), nullable=True, server_default=sa.false())),
    ("background_at", lambda: sa.Column("background_at", sa.DateTime(), nullable=True)),
    ("background_reason", lambda: sa.Column("background_reason", sa.String(length=16), nullable=True)),
    ("background_requested_at", lambda: sa.Column("background_requested_at", sa.DateTime(), nullable=True)),
    ("stop_requested_at", lambda: sa.Column("stop_requested_at", sa.DateTime(), nullable=True)),
    ("heartbeat_at", lambda: sa.Column("heartbeat_at", sa.DateTime(), nullable=True)),
    ("progress_json", lambda: sa.Column("progress_json", sa.JSON(), nullable=True)),
    ("wake_on_finish", lambda: sa.Column("wake_on_finish", sa.Boolean(), nullable=True, server_default=sa.false())),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE):
        return
    existing = {c["name"] for c in inspector.get_columns(_TABLE)}
    for name, make in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, make())
    indexes = {i["name"] for i in inspector.get_indexes(_TABLE)}
    if _INDEX not in indexes:
        op.create_index(_INDEX, _TABLE, ["status", "heartbeat_at"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE):
        return
    indexes = {i["name"] for i in inspector.get_indexes(_TABLE)}
    if _INDEX in indexes:
        op.drop_index(_INDEX, table_name=_TABLE)
    existing = {c["name"] for c in inspector.get_columns(_TABLE)}
    with op.batch_alter_table(_TABLE) as batch:
        for name, _ in reversed(_COLUMNS):
            if name in existing:
                batch.drop_column(name)
