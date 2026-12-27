"""dashboards: a release's inherited monitoring marker gates readers only where a chart may read monitoring

Publishing copied the conversation's monitoring marker (bow_source_access)
onto the release, whatever the dashboard's charts read. A conversation is
marked once any of its runs read run history, so a dashboard of ordinary
data made from it was refused to every reader without monitoring scope,
even one its sharing named, and its count still showed it.

For each live release that carries a marker, the marker is flagged
`text_only` when the release has at least one chart, no chart recorded
reading run history, and no chart's code may hold monitoring rows: none
reads the BOW client, reaches the data-source clients other than by literal
keys, loads another step or saved query, or has no code
(bow_source_access.inherited_marker_applies, the rule publishing now
applies). The marker itself stays, so the release still never goes public
or gets a thumbnail; only who may read it follows its sharing. Conversations
are untouched. Downgrade removes the flag.

Revision ID: relmark01
Revises: harnessdec03
Create Date: 2026-12-27
"""
import json

import sqlalchemy as sa

from alembic import op

revision = "relmark01"
down_revision = "harnessdec03"
branch_labels = None
depends_on = None


def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


TEXT_ONLY = "text_only"  # bow_source_access.TEXT_ONLY, spelled here so the downgrade never imports the app


def _write(conn, release_id, access):
    conn.execute(sa.text("UPDATE artifact_releases SET bow_source_access = :a WHERE id = :id")
                 .bindparams(sa.bindparam("a", type_=sa.JSON)), {"a": access, "id": release_id})


def upgrade() -> None:
    from app.services.bow_source_access import inherited_marker_applies

    conn = op.get_bind()
    marked = {str(rid): _json(access) for rid, access in conn.execute(sa.text(
        "SELECT id, bow_source_access FROM artifact_releases "
        "WHERE bow_source_access IS NOT NULL AND deleted_at IS NULL"))}
    if not marked:
        return
    codes: dict = {rid: [] for rid in marked}
    for rid, code in conn.execute(sa.text(
            "SELECT q.artifact_release_id, s.code FROM queries q LEFT JOIN steps s ON s.id = q.default_step_id "
            "WHERE q.artifact_release_id IS NOT NULL")):
        if str(rid) in codes:
            codes[str(rid)].append(code)
    for rid, access in marked.items():
        if not access or access.get(TEXT_ONLY) or inherited_marker_applies(access, codes[rid]):
            continue
        _write(conn, rid, {**access, TEXT_ONLY: True})


def downgrade() -> None:
    conn = op.get_bind()
    for rid, access in conn.execute(sa.text(
            "SELECT id, bow_source_access FROM artifact_releases WHERE bow_source_access IS NOT NULL")):
        access = _json(access)
        if access and access.get(TEXT_ONLY):
            _write(conn, str(rid), {k: v for k, v in access.items() if k != TEXT_ONLY})
