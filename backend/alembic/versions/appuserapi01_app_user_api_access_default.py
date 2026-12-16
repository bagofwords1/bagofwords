"""app users: `access_api` on by default in the built-in app_user role

`access_api` lets an app user use BOW through the API and MCP (an API key or
OAuth token) as a workspace member would; in the browser they remain an app
user (see core/workspace_access.py). It is on by default for app users: this
adds it to the global `app_user` system role, so every app user assigned the
built-in role -- on existing installations too -- holds it from this version.

An organization that already customized its app_user role (a per-org
override, see rbac_service._materialize_system_role_override) gets it too:
the permission did not exist when its admin edited the role, so leaving it
out was not a choice. Every other permission of the override stays as its
admin set it. An admin turns `access_api` off by editing the role.

The personal API keys app users already hold are revoked. They were made while
their owner was still a workspace member and have been refused since the
demotion; `access_api` must not bring them back to life without anyone asking
(an admin who demoted someone to cut them off). An app user who wants the API
makes a new key from the launcher's account menu. Not restored on downgrade.

Revision ID: appuserapi01
Revises: idxalert01
Create Date: 2026-12-16
"""
import json
from datetime import datetime
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "appuserapi01"
down_revision: Union[str, Sequence[str], None] = "idxalert01"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

API_ACCESS = "access_api"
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


def _app_user_roles(conn):
    """The global built-in app_user role and every organization's edited copy of it."""
    return conn.execute(sa.text(
        "SELECT id, permissions FROM roles WHERE deleted_at IS NULL AND ("
        "  (name = :name AND organization_id IS NULL AND is_system = :yes)"
        "  OR overrides_system_role = :name)"
    ), {"name": APP_USER_ROLE, "yes": True}).fetchall()


def upgrade() -> None:
    conn = op.get_bind()
    # Personal keys (not service accounts') of every app user, in the
    # organization where they are one. Their keys of other organizations,
    # where they are a member, are theirs to keep.
    conn.execute(sa.text(
        "UPDATE api_keys SET deleted_at = :now "
        "WHERE deleted_at IS NULL AND service_account_id IS NULL AND EXISTS ("
        "  SELECT 1 FROM memberships m WHERE m.user_id = api_keys.user_id"
        "  AND m.organization_id = api_keys.organization_id"
        "  AND m.role = :role AND m.deleted_at IS NULL)"
    ), {"now": datetime.utcnow(), "role": APP_USER_ROLE})

    for role_id, raw in _app_user_roles(conn):
        perms = _load(raw)
        if API_ACCESS in perms:
            continue
        conn.execute(sa.text("UPDATE roles SET permissions = :perms WHERE id = :id"),
                     {"perms": json.dumps(perms + [API_ACCESS]), "id": role_id})


def downgrade() -> None:
    conn = op.get_bind()
    for role_id, raw in _app_user_roles(conn):
        perms = _load(raw)
        if API_ACCESS not in perms:
            continue
        conn.execute(sa.text("UPDATE roles SET permissions = :perms WHERE id = :id"),
                     {"perms": json.dumps([p for p in perms if p != API_ACCESS]), "id": role_id})
