"""merge agentsbx01 and subscope01 heads

agentsbx01 (#1968) and subscope01 (#1973) each build on mrgheads15 and both
ship in release 0.0.641, leaving two heads. This no-op revision joins them
so the tree has a single head again.

Revision ID: mrgheads16
Revises: agentsbx01, subscope01
Create Date: 2026-11-29
"""


revision = "mrgheads16"
down_revision = ("agentsbx01", "subscope01")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
