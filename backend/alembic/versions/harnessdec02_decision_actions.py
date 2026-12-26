"""Custom decisions: actions that name a model or an agent, who answers, what shows

Three columns on `harness_decisions`: `action_target_id` (the model a
"use model" decision runs on, or the agent an "add agent" decision adds),
`answered_by_model_id` (the model that answers the decision; NULL = the run's
decision model) and `show_in_conversation` (NULL = the action's default).
`action` grows to hold the longer action names. Existing rows keep working
as they were.

Revision ID: harnessdec02
Revises: harnessdec01
Create Date: 2026-12-25
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "harnessdec02"
down_revision: str | None = "harnessdec01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW = (
    ("action_target_id", sa.String(length=36)),
    ("answered_by_model_id", sa.String(length=36)),
    ("show_in_conversation", sa.Boolean()),
)


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns("harness_decisions")}


def upgrade() -> None:
    have = _columns()
    for name, kind in _NEW:
        if name not in have:
            op.add_column("harness_decisions", sa.Column(name, kind, nullable=True))
    with op.batch_alter_table("harness_decisions") as batch:
        batch.alter_column("action", existing_type=sa.String(length=8), type_=sa.String(length=16),
                           existing_nullable=False, existing_server_default="record")


def downgrade() -> None:
    have = _columns()
    with op.batch_alter_table("harness_decisions") as batch:
        for name, _ in _NEW:
            if name in have:
                batch.drop_column(name)
        batch.alter_column("action", existing_type=sa.String(length=16), type_=sa.String(length=8),
                           existing_nullable=False, existing_server_default="record")
