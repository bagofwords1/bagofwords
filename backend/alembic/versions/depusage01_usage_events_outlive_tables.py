"""Table usage events outlive the catalog row; index a dashboard's rows

Revision ID: depusage01
Revises: llmxsec01
Create Date: 2026-12-02

A published dashboard now records, at Publish, one table_usage_events row per
table each of its steps read (report_id NULL: the step is the release's own
copy). When a schema refresh drops a table upstream, its datasource_tables row
is deleted; the usage rows must survive it so the dashboards that read the
table can still be found by name (table_fqn). So:

* table_usage_events.datasource_table_id becomes ON DELETE SET NULL (it had no
  rule). On Postgres the constraint is re-added NOT VALID and validated
  separately, so the long check does not hold a lock that blocks the writes
  every query makes. SQLite does not enforce foreign keys (the application
  clears the link itself) and rebuilding the table there would copy the whole
  history, so SQLite keeps its constraint as is.
* ix_usage_org_ds_table_release (org_id, data_source_id, table_fqn) WHERE
  report_id IS NULL: the lookup "which dashboards read agent X's table Y".
  Partial, so it stays small and costs conversation writes nothing; built
  CONCURRENTLY on Postgres, as dstblref01.

The downgrade restores the plain constraint and drops the index; no data
changes.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "depusage01"
down_revision: str | None = "llmxsec01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "table_usage_events"
_FK = "table_usage_events_datasource_table_id_fkey"
_INDEX = "ix_usage_org_ds_table_release"
_INDEX_COLUMNS = ("org_id", "data_source_id", "table_fqn")
_WHERE = "report_id IS NULL"


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _set_fk(ondelete: str | None) -> None:
    """Swap the constraint NOT VALID (brief lock, in the migration's
    transaction), then validate it after that commits: VALIDATE only takes a
    lock that lets writes go on."""
    rule = f" ON DELETE {ondelete}" if ondelete else ""
    op.execute(f'ALTER TABLE "{_TABLE}" DROP CONSTRAINT IF EXISTS "{_FK}"')
    op.execute(
        f'ALTER TABLE "{_TABLE}" ADD CONSTRAINT "{_FK}" FOREIGN KEY ("datasource_table_id") '
        f'REFERENCES "datasource_tables" ("id"){rule} NOT VALID'
    )
    with op.get_context().autocommit_block():
        op.execute(f'ALTER TABLE "{_TABLE}" VALIDATE CONSTRAINT "{_FK}"')


def upgrade() -> None:
    if not _is_postgres():
        op.create_index(_INDEX, _TABLE, list(_INDEX_COLUMNS), if_not_exists=True,
                        sqlite_where=sa.text(_WHERE))
        return

    _set_fk("SET NULL")
    with op.get_context().autocommit_block():
        invalid = op.get_bind().execute(sa.text(
            "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = :name AND NOT i.indisvalid"
        ), {"name": _INDEX}).first()
        if invalid:
            op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{_INDEX}"')
        columns = ", ".join(f'"{c}"' for c in _INDEX_COLUMNS)
        op.execute(f'CREATE INDEX CONCURRENTLY IF NOT EXISTS "{_INDEX}" ON "{_TABLE}" ({columns}) WHERE {_WHERE}')


def downgrade() -> None:
    if not _is_postgres():
        op.drop_index(_INDEX, table_name=_TABLE, if_exists=True)
        return

    with op.get_context().autocommit_block():
        op.execute(f'DROP INDEX CONCURRENTLY IF EXISTS "{_INDEX}"')
    _set_fk(None)
