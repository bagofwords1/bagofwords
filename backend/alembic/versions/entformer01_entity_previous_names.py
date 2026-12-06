"""add previous_names to entities (saved queries)

Revision ID: entformer01
Revises: prerundays01
Create Date: 2026-12-06 12:00:00.000000

Code reaches a saved query by name: `load_entity("<title or slug>")`, in
conversations and in the steps a published dashboard copies. Renaming a saved
query stranded that code: the next refresh no longer found it, or found
another one by a partial match. A saved query now keeps the titles and slugs
it used to have, as agents and connections keep theirs (formernames01), and
`load_entity` tries them before any partial match.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'entformer01'
down_revision: Union[str, Sequence[str], None] = 'prerundays01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column() -> bool:
    return any(c['name'] == 'previous_names' for c in sa.inspect(op.get_bind()).get_columns('entities'))


def upgrade() -> None:
    # Idempotent: the dashboards corpus runs schema-only revisions unstamped,
    # so a later `upgrade head` runs this again.
    if not _has_column():
        op.add_column('entities', sa.Column('previous_names', sa.JSON(), nullable=True))


def downgrade() -> None:
    if _has_column():
        with op.batch_alter_table('entities') as batch:
            batch.drop_column('previous_names')
