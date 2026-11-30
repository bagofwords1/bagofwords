"""connection_indexing_units: durable progress for indexing runs

A run's discovery used to exist only in memory until its single publish
commit, so a failure, timeout, worker restart or stop threw away every table /
model / file read so far. Finished units are now staged here per run, and a
later run of the same crawl (same connection, scope and fingerprint) continues
from them. The live catalog is still published only by the run's final commit.

Revision ID: idxunits01
Revises: sbxlatest01
Create Date: 2026-11-30
"""
import sqlalchemy as sa

from alembic import op

revision = "idxunits01"
down_revision = "sbxlatest01"
branch_labels = None
depends_on = None


def _columns(inspector, table):
    return {c["name"] for c in inspector.get_columns(table)}


def upgrade() -> None:
    # Idempotent: the dashboard test corpus replays schema-only revisions
    # unstamped, and a later `upgrade head` runs this again.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("connection_indexing_units"):
        op.create_table(
            "connection_indexing_units",
            sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
            sa.Column(
                "indexing_id",
                sa.String(length=36),
                sa.ForeignKey("connection_indexings.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("connection_id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=True),
            sa.Column("unit_key", sa.String(length=1024), nullable=False),
            sa.Column("unit_version", sa.String(length=255), nullable=True),
            sa.Column("payload", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("indexing_id", "unit_key", name="uq_connection_indexing_unit_key"),
        )
        op.create_index("ix_connection_indexing_units_id", "connection_indexing_units", ["id"], unique=True)
        op.create_index(
            "ix_connection_indexing_units_indexing_id", "connection_indexing_units", ["indexing_id"]
        )
        op.create_index(
            "ix_connection_indexing_units_connection_id", "connection_indexing_units", ["connection_id"]
        )

    # Plain nullable columns (no FK for resumed_from_id): SQLite cannot ALTER a
    # constraint in, and the column is only read by id.
    existing = _columns(inspector, "connection_indexings")
    if "fingerprint" not in existing:
        op.add_column("connection_indexings", sa.Column("fingerprint", sa.String(length=64), nullable=True))
    if "resumed_from_id" not in existing:
        op.add_column("connection_indexings", sa.Column("resumed_from_id", sa.String(length=36), nullable=True))
    if "attempt" not in existing:
        op.add_column(
            "connection_indexings",
            sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        )


def downgrade() -> None:
    # Idempotent like upgrade().
    inspector = sa.inspect(op.get_bind())
    existing = _columns(inspector, "connection_indexings")
    for column in ("attempt", "resumed_from_id", "fingerprint"):
        if column in existing:
            op.drop_column("connection_indexings", column)
    if inspector.has_table("connection_indexing_units"):
        op.drop_index("ix_connection_indexing_units_connection_id", "connection_indexing_units")
        op.drop_index("ix_connection_indexing_units_indexing_id", "connection_indexing_units")
        op.drop_index("ix_connection_indexing_units_id", "connection_indexing_units")
        op.drop_table("connection_indexing_units")
