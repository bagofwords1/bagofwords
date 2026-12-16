"""merge mrgheads14 and protected_entity01 heads

protected_entity01 (#1948) builds on accessmerge01, which mrgheads14 already
joined with the rest of release 0.0.639, leaving two heads. This no-op
revision joins them so the tree has a single head again.

Revision ID: mrgheads15
Revises: mrgheads14, protected_entity01
Create Date: 2026-11-28
"""


revision = "mrgheads15"
down_revision = ("mrgheads14", "protected_entity01")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
