"""One version row per instruction and number.

Two edits saved at the same moment could store the same version number. Rows
that share one are renumbered first, in the order they were saved: 1, 2, 3, 4,
4 becomes 1, 2, 3, 4, 5. Only the number changes; builds and instructions
point at versions by id.
"""
from alembic import op
import sqlalchemy as sa

revision = "instrver01"
down_revision = "tracefocus01"
branch_labels = depends_on = None

INDEX = "ix_instruction_versions_instruction_version"
versions = sa.table(
    "instruction_versions", sa.column("id", sa.String), sa.column("instruction_id", sa.String),
    sa.column("version_number", sa.Integer), sa.column("created_at", sa.DateTime),
)


def _index():
    return next((i for i in sa.inspect(op.get_bind()).get_indexes("instruction_versions") if i["name"] == INDEX), None)


def _renumber_shared_numbers(bind):
    v = versions.c
    shared = sa.select(v.instruction_id).group_by(v.instruction_id, v.version_number).having(sa.func.count() > 1)
    for instruction_id in bind.execute(shared.distinct()).scalars().all():
        last = 0
        for row_id, number in bind.execute(
            sa.select(v.id, v.version_number).where(v.instruction_id == instruction_id)
            .order_by(v.version_number, v.created_at, v.id)
        ).all():
            last = max(last + 1, number)
            if last != number:
                bind.execute(versions.update().where(v.id == row_id).values(version_number=last))


def upgrade():
    index = _index()
    if index and index["unique"]:
        return
    if index:
        op.drop_index(INDEX, table_name="instruction_versions")
    _renumber_shared_numbers(op.get_bind())
    op.create_index(INDEX, "instruction_versions", ["instruction_id", "version_number"], unique=True)


def downgrade():
    index = _index()
    if not index or not index["unique"]:
        return
    op.drop_index(INDEX, table_name="instruction_versions")
    op.create_index(INDEX, "instruction_versions", ["instruction_id", "version_number"])
