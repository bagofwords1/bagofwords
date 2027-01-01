"""watches: what a check found and nobody was told yet

Saved with the check itself, so a worker that dies before telling the owner
leaves a note for the next one.

Revision ID: watches02
Revises: watches01
Create Date: 2026-12-31
"""
import sqlalchemy as sa

from alembic import op

revision = "watches02"
down_revision = "watches01"
branch_labels = None
depends_on = None

COLUMNS = (("pending_event", sa.String(16)), ("pending_since", sa.DateTime()))


def _present():
    inspector = sa.inspect(op.get_bind())
    return {c["name"] for c in inspector.get_columns("watches")} if inspector.has_table("watches") else None


def upgrade() -> None:
    present = _present()
    for name, type_ in COLUMNS:
        if present is not None and name not in present:
            op.add_column("watches", sa.Column(name, type_, nullable=True))


def downgrade() -> None:
    present = _present() or set()
    for name, _ in COLUMNS:
        if name in present:
            op.drop_column("watches", name)
