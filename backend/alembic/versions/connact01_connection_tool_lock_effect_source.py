"""Connection tools: policy lock, effect and source.

- ``policy_locked``: the connection admin's policy can be made stricter by an
  agent or a user, never looser. Existing rows are unlocked (no behaviour change).
- ``effect``: read | modify | external | destructive (NULL = unknown).
- ``source``: mcp | custom_api | remote | native (NULL = unknown).

Downgrade drops the three columns.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'connact01'
down_revision: Union[str, None] = 'rel0629'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Idempotent: the dashboard test corpus applies it on its own, unstamped
    # (tests/fixtures/dashboard_corpus/alembic_at.py), before `upgrade head`.
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns('connection_tools')}
    columns = [
        sa.Column('policy_locked', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('effect', sa.String(), nullable=True),
        sa.Column('source', sa.String(), nullable=True),
    ]
    missing = [c for c in columns if c.name not in have]
    if not missing:
        return
    with op.batch_alter_table('connection_tools') as batch:
        for column in missing:
            batch.add_column(column)


def downgrade() -> None:
    with op.batch_alter_table('connection_tools') as batch:
        batch.drop_column('source')
        batch.drop_column('effect')
        batch.drop_column('policy_locked')
