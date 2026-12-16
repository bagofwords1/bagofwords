"""Pin the connection for replayable protected entity definitions."""
import sqlalchemy as sa
from alembic import op

revision = "protected_entity01"
down_revision = "accessmerge01"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table, column in (("entities", "protected_read"), ("artifact_releases", "viewer_layout")):
        if column not in {field["name"] for field in inspector.get_columns(table)}:
            op.add_column(table, sa.Column(column, sa.JSON(), nullable=True))


def downgrade():
    # Idempotent like upgrade(): the dashboard corpus replays schema-only
    # revisions unstamped in both directions.
    inspector = sa.inspect(op.get_bind())
    for table, column in (("artifact_releases", "viewer_layout"), ("entities", "protected_read")):
        if column in {field["name"] for field in inspector.get_columns(table)}:
            op.drop_column(table, column)
