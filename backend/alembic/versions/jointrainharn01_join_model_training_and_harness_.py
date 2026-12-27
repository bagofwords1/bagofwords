"""join model training and harness decisions

Revision ID: jointrainharn01
Revises: harnessdec03, jointraining01
Create Date: 2026-12-26 21:07:08.211052

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'jointrainharn01'
down_revision: Union[str, None] = ('harnessdec03', 'jointraining01')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
