"""backfill share_to_organization onto every existing role

Revision ID: shareorg01
Revises: bcastmail01
Create Date: 2026-12-24

`share_to_organization` is a new *withholdable* org permission: sharing a
dashboard with the whole organization ('internal') or by public link. Until
now that was part of `publish_reports`, which is baseline (every member holds
it and no role can take it away), so an admin could not stop a member from
sharing org-wide.

A new non-baseline permission defaults to NOT granted, so without this
backfill every existing role would lose org-wide sharing on upgrade. As in
codeperm01, the string is appended to EVERY role row (system, custom, and
per-org overrides of system roles), so nothing changes for anyone until an
admin takes it off a role.

Left out:
- roles holding `full_admin_access`: the wildcard already grants it;
- the `app_user` role and its per-org copies: an app user has no workspace
  and does not share dashboards (DEFAULT_APP_USER_PERMISSIONS).

Idempotent: a role that already holds it is left as is.
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "shareorg01"
down_revision: Union[str, Sequence[str], None] = "bcastmail01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PERMISSION = "share_to_organization"
FULL_ADMIN = "full_admin_access"
APP_USER_ROLE = "app_user"


def _load(raw):
    """Roles store permissions as JSON; SQLite hands back a string."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return list(raw)
    try:
        parsed = json.loads(raw)
        return list(parsed) if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def upgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text(
        "SELECT id, permissions FROM roles WHERE NOT ("
        "  (name = :app AND organization_id IS NULL AND is_system = :yes)"
        "  OR (overrides_system_role IS NOT NULL AND overrides_system_role = :app))"
    ), {"app": APP_USER_ROLE, "yes": True}).fetchall()

    for role_id, raw in rows:
        perms = _load(raw)
        if FULL_ADMIN in perms or PERMISSION in perms:
            continue
        conn.execute(
            sa.text("UPDATE roles SET permissions = :perms WHERE id = :id"),
            {"perms": json.dumps(perms + [PERMISSION]), "id": role_id},
        )


def downgrade() -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, permissions FROM roles")).fetchall()

    for role_id, raw in rows:
        perms = _load(raw)
        if PERMISSION not in perms:
            continue
        conn.execute(
            sa.text("UPDATE roles SET permissions = :perms WHERE id = :id"),
            {"perms": json.dumps([p for p in perms if p != PERMISSION]), "id": role_id},
        )
