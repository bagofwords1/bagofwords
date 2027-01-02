"""The kind (instruction or skill) an instruction version was saved with.

Earlier versions never recorded it, so they get the kind their instruction has
now: restoring one leaves the kind alone, as it did before.
"""
from alembic import op
import sqlalchemy as sa

revision = "instrkind01"
down_revision = "instrver01"
branch_labels = depends_on = None


def _has_column():
    return "kind" in {c["name"] for c in sa.inspect(op.get_bind()).get_columns("instruction_versions")}


def upgrade():
    if not _has_column():
        op.add_column("instruction_versions", sa.Column("kind", sa.String(50), nullable=True))
    versions = sa.table("instruction_versions", sa.column("instruction_id"), sa.column("kind"))
    instructions = sa.table("instructions", sa.column("id"), sa.column("kind"))
    op.execute(versions.update().where(versions.c.kind.is_(None)).values(
        kind=sa.select(instructions.c.kind).where(instructions.c.id == versions.c.instruction_id).scalar_subquery()))


def downgrade():
    if _has_column():
        op.drop_column("instruction_versions", "kind")
