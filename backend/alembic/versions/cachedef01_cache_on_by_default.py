"""Cache (custom tables) on by default

`enable_custom_queries` now defaults to on. Organization settings store a
snapshot of each feature's value when created, and that stored value wins:
without this migration every existing organization keeps it off.

A stored False was the default everyone got, so it is treated as "never
changed" and moved to True; a locked entry is left alone. Same approach as
queryexec03. Idempotent;
downgrade turns it back off only where it is on.

Revision ID: cachedef01
Revises: appuserapi01
Create Date: 2026-12-16
"""
import json

import sqlalchemy as sa

from alembic import op

revision = "cachedef01"
down_revision = "appuserapi01"
branch_labels = None
depends_on = None

KEY = "enable_custom_queries"


def _rewrite(old: bool, new: bool) -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("organization_settings"):
        return
    table = sa.table("organization_settings", sa.column("id", sa.String), sa.column("config", sa.JSON))
    for row_id, config in bind.execute(sa.select(table.c.id, table.c.config)).all():
        if isinstance(config, str):
            try:
                config = json.loads(config)
            except ValueError:
                continue
        if not isinstance(config, dict):
            continue
        changed = False
        for holder in (config, config.get("ai_features")):
            entry = holder.get(KEY) if isinstance(holder, dict) else None
            if isinstance(entry, dict) and entry.get("state") == "locked":
                continue            # forced elsewhere (license, deployment): not ours to move
            if isinstance(entry, dict) and entry.get("value") is old:
                entry["value"] = new
                if entry.get("state") in ("enabled", "disabled"):
                    entry["state"] = "enabled" if new else "disabled"
                changed = True
            elif isinstance(holder, dict) and holder.get(KEY) is old:
                holder[KEY] = new
                changed = True
        if changed:
            bind.execute(sa.update(table).where(table.c.id == row_id).values(config=config))


def upgrade() -> None:
    _rewrite(False, True)


def downgrade() -> None:
    _rewrite(True, False)
