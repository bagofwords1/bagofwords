"""file_index_files.doc_date: the date a search can be limited to

Revision ID: fileindex02
Revises: queryrun01
Create Date: 2026-12-13

The full-text index now also holds mailboxes (one entry per message). A mail
search is usually bounded in time ("invoices from last month"), and a bound
applied after ranking would drop matches that ranked below the cut. The
entry's own date (a message's received time) is stored so the bound is part
of the query.

Additive only: a nullable column and an index. Existing entries keep NULL and
are unaffected; file connections do not set it.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "fileindex02"
down_revision: str | None = "queryrun01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("file_index_files"):
        return
    columns = {c["name"] for c in inspector.get_columns("file_index_files")}
    if "doc_date" not in columns:
        op.add_column("file_index_files", sa.Column("doc_date", sa.DateTime(), nullable=True))
    indexes = {i["name"] for i in inspector.get_indexes("file_index_files")}
    if "ix_file_index_files_conn_doc_date" not in indexes:
        op.create_index(
            "ix_file_index_files_conn_doc_date", "file_index_files", ["connection_id", "doc_date"],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("file_index_files"):
        return
    indexes = {i["name"] for i in inspector.get_indexes("file_index_files")}
    if "ix_file_index_files_conn_doc_date" in indexes:
        op.drop_index("ix_file_index_files_conn_doc_date", table_name="file_index_files")
    columns = {c["name"] for c in inspector.get_columns("file_index_files")}
    if "doc_date" in columns:
        op.drop_column("file_index_files", "doc_date")
