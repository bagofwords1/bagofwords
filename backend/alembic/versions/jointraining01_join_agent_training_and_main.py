"""join agent training and main

Revision ID: jointraining01
Revises: cachedef01, lora03
Create Date: 2026-12-16 23:02:43.358956

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'jointraining01'
down_revision: Union[str, None] = ('cachedef01', 'lora03')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
