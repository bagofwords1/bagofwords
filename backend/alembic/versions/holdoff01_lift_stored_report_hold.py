"""Lift the saved-report hold that publishing access rules used to set.

Publishing live access rules set ``withhold_unverified_company_content`` with no
way to clear it, which blocked every saved report in the workspace for every
user. Access rules now apply to new runs only; nothing sets the flag any more.

Revision ID: holdoff01
Revises: mrgheads16
Create Date: 2026-11-30
"""
from alembic import op
import sqlalchemy as sa

revision = "holdoff01"
down_revision = "mrgheads16"
branch_labels = None
depends_on = None


def upgrade():
    op.get_bind().execute(sa.text(
        "UPDATE organizations SET withhold_unverified_company_content = FALSE "
        "WHERE withhold_unverified_company_content = TRUE"))


def downgrade():
    # The previous behaviour derived the hold from published rules.
    op.get_bind().execute(sa.text(
        "UPDATE organizations SET withhold_unverified_company_content = TRUE "
        "WHERE id IN (SELECT organization_id FROM connections WHERE active_company_policy IS NOT NULL)"))
