"""Record the folders a delegated sub-agent was scoped to."""
import sqlalchemy as sa

from alembic import op

revision = 'subscope01'
down_revision = 'mrgheads15'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('sub_agent_runs', sa.Column('folder_ids_json', sa.JSON(), nullable=True))


def downgrade():
    op.drop_column('sub_agent_runs', 'folder_ids_json')
