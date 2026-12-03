"""entities: a saved query is linked to the agents its code queries

A saved query used to be linked to every agent of the conversation it was
saved from, whatever its code read. Readers need access to every linked
agent, so a query reading one agent was hidden from that agent's readers
whenever the conversation also had another agent attached.

For each live saved query whose code reaches the data-source clients only by
literal keys (`ds_clients["<agent>:<connection>"]`), where every key names an
existing agent and those agents are a strict subset of its current links,
the links to agents the code never queries are removed. Nothing is ever
added: a query only becomes visible to readers of the agents its rows come
from, and its other rules (catalog tier, ownership) are unchanged. Queries
with no links, with code reaching the clients any other way, or naming an
agent that no longer exists are left as they are. Not reversible: the
removed links carried no meaning (the code never read those agents).

Revision ID: entlink01
Revises: entpub01
Create Date: 2026-12-02
"""
import json

import sqlalchemy as sa

from alembic import op

revision = "entlink01"
down_revision = "entpub01"
branch_labels = None
depends_on = None


def _former(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value


def upgrade() -> None:
    from app.services.client_keys import client_reach, sources_for_client_keys

    conn = op.get_bind()
    sources: dict = {}
    for ds_id, org_id, name, previous in conn.execute(sa.text(
            "SELECT id, organization_id, name, previous_names FROM data_sources WHERE deleted_at IS NULL")):
        sources.setdefault(str(org_id), []).append((str(ds_id), name, _former(previous)))

    links: dict = {}
    for entity_id, ds_id in conn.execute(sa.text(
            "SELECT entity_id, data_source_id FROM entity_data_source_association")):
        links.setdefault(str(entity_id), set()).add(str(ds_id))

    for entity_id, org_id, code in conn.execute(sa.text(
            "SELECT id, organization_id, code FROM entities WHERE deleted_at IS NULL AND code IS NOT NULL")):
        current = links.get(str(entity_id))
        if not current or len(current) < 2:
            continue
        try:
            reach = client_reach(code)
        except Exception:
            continue
        if not reach.keys or reach.other:
            continue
        queried, unmatched = sources_for_client_keys(sources.get(str(org_id), []), reach.keys)
        queried = set(queried)
        if unmatched or not queried or not queried < current:
            continue
        for ds_id in current - queried:
            conn.execute(sa.text(
                "DELETE FROM entity_data_source_association WHERE entity_id = :e AND data_source_id = :d"),
                {"e": str(entity_id), "d": ds_id})


def downgrade() -> None:
    pass
