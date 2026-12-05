"""merge dashboard folders, schema-change usage, public folders, indexing trigger, trigger sharing and dashboard pre-run heads

Revision ID: umbr1204
Revises: dashfold01, depusage01, folderpub01, idxtrigger01, trigshare01, prerun01, bcast01
Create Date: 2026-12-04 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'umbr1204'
down_revision: Union[str, None] = ('dashfold01', 'depusage01', 'folderpub01', 'idxtrigger01', 'trigshare01', 'prerun01', 'bcast01')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
