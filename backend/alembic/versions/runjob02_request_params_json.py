"""Store a dashboard run job's filter values as JSON

`dashboard_run_jobs.request_params` was created as TEXT while the model reads
it as JSON. On PostgreSQL the driver decodes JSON by the column's type, so the
values came back as a string and every queued chart run that carried filter
values failed ("'str' object has no attribute 'get'"). SQLite stores JSON as
text and decodes it in SQLAlchemy, so there is nothing to change there.

Revision ID: runjob02
Revises: harness01
Create Date: 2026-12-21
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "runjob02"
down_revision: str | None = "harness01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _convert(existing: sa.types.TypeEngine, new: sa.types.TypeEngine, cast: str) -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not sa.inspect(bind).has_table("dashboard_run_jobs"):
        return
    op.alter_column("dashboard_run_jobs", "request_params", existing_type=existing, type_=new,
                    existing_nullable=True, postgresql_using=f"request_params::{cast}")


def upgrade() -> None:
    _convert(sa.Text(), sa.JSON(), "json")


def downgrade() -> None:
    _convert(sa.JSON(), sa.Text(), "text")
