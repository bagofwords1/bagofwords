"""entities: published by a reviewer means the catalog tier

An admin or agent manager who set a saved query's status to "published"
through the editor (PUT /entities/{id}) changed only `status`, leaving the
dual-status fields of a suggestion or private draft in place. The editor then
showed Published while every reader (the /agents list, the planner) treated
the row as someone's pending work, so "can query" users never saw it.

Rows with that exact signature (published, a reviewer recorded, and still
carrying a suggestion's or private draft's dual status) become what the
reviewer chose: catalog rows. Nothing else changes; a rejected suggestion
(archived) and any row without a reviewer are left alone. Not reversible:
the previous values carried no meaning the reviewer intended.

Revision ID: entpub01
Revises: llmxsec01
Create Date: 2026-12-02
"""
import sqlalchemy as sa

from alembic import op

revision = "entpub01"
down_revision = "llmxsec01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text(
        """
        UPDATE entities
           SET private_status = NULL,
               global_status = 'approved',
               published_at = COALESCE(published_at, updated_at, created_at)
         WHERE status = 'published'
           AND reviewed_by_user_id IS NOT NULL
           AND (private_status IS NOT NULL OR global_status = 'suggested')
           AND (global_status IS NULL OR global_status <> 'rejected')
        """
    ))


def downgrade() -> None:
    pass
