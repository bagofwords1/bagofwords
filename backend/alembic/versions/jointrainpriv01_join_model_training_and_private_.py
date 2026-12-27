"""join model training and private conversations

Revision ID: jointrainpriv01
Revises: privcontent01, trainretain01
Create Date: 2026-12-27 09:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'jointrainpriv01'
down_revision: Union[str, None] = ('privcontent01', 'trainretain01')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
