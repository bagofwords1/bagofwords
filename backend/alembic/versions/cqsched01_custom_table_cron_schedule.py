"""add refresh_cron to connection_tables (custom table schedules)

Revision ID: cqsched01
Revises: entformer01
Create Date: 2026-12-20 12:00:00.000000

A custom table refreshed every N minutes or daily at one time. It can now
refresh on any 5-field cron (`refresh_schedule_mode = 'cron'`, the same
picker dashboards and scheduled prompts use: weekdays, chosen days, monthly,
every N hours), or not on a schedule at all (`'none'`: loaded once, then
only on "Refresh now"). Existing rows keep their mode and are unchanged.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'cqsched01'
down_revision: Union[str, Sequence[str], None] = 'entformer01'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_refresh_cron() -> bool:
    columns = sa.inspect(op.get_bind()).get_columns('connection_tables')
    return any(c["name"] == 'refresh_cron' for c in columns)


def upgrade() -> None:
    # Idempotent: the dashboard test corpus applies it on its own, unstamped
    # (tests/fixtures/dashboard_corpus/alembic_at.py), before `upgrade head`.
    if not _has_refresh_cron():
        op.add_column('connection_tables', sa.Column('refresh_cron', sa.String(), nullable=True))


def downgrade() -> None:
    # Rows set to a cron or to no schedule fall back to the old default
    # (hourly) rather than to a mode the older code does not know.
    op.execute(
        "UPDATE connection_tables SET refresh_schedule_mode = 'interval', "
        "refresh_interval_minutes = COALESCE(refresh_interval_minutes, 60) "
        "WHERE refresh_schedule_mode IN ('cron', 'none')"
    )
    if _has_refresh_cron():
        op.drop_column('connection_tables', 'refresh_cron')
