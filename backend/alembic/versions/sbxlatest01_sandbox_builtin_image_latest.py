"""Point saved built-in sandbox environments at the `latest` image.

The built-in environment's image used to be saved with the BoW version of the
day it was created (`bagofwords/sandbox:0.0.641`), so it never moved on an
upgrade. The sandbox images are no longer tied to the BoW version: the name is
`bagofwords/sandbox:latest`. Rows that still hold the versioned default are
moved to it, and their recorded digest is cleared because it belongs to the old
image. An environment pointed at any other image is left alone. Data only.

Downgrade does nothing: the version a row was saved with is not kept.

Revision ID: sbxlatest01
Revises: holdoff01
Create Date: 2026-11-30
"""
import re

from alembic import op
import sqlalchemy as sa

revision = "sbxlatest01"
down_revision = "holdoff01"
branch_labels = None
depends_on = None

LATEST = "bagofwords/sandbox:latest"
# The old default and nothing else: the name with a release number as its tag.
VERSIONED_DEFAULT = re.compile(r"^bagofwords/sandbox:v?\d+(\.\d+)+$")


def upgrade():
    conn = op.get_bind()
    if "sandbox_environments" not in sa.inspect(conn).get_table_names():
        return
    rows = conn.execute(sa.text(
        "SELECT id, image FROM sandbox_environments WHERE image LIKE 'bagofwords/sandbox:%'")).fetchall()
    for row_id, image in rows:
        if VERSIONED_DEFAULT.match(image or ""):
            conn.execute(
                sa.text("UPDATE sandbox_environments SET image = :image, image_digest = NULL WHERE id = :id"),
                {"image": LATEST, "id": row_id},
            )


def downgrade():
    pass
