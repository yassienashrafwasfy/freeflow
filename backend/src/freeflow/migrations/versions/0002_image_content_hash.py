"""images.content_hash (+ index) for duplicate detection on import

Revision ID: 0002
Revises: 0001

Idempotent on purpose: a database created by ``create_all`` from a newer model
already has the column and index when it is stamped 0001 and upgraded.
Existing rows keep NULL; ``scripts/backfill-hashes.sh`` fills them in.
"""

from __future__ import annotations

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE images ADD COLUMN IF NOT EXISTS content_hash VARCHAR(64)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_images_project_id_content_hash"
        " ON images (project_id, content_hash)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_images_project_id_content_hash")
    op.execute("ALTER TABLE images DROP COLUMN IF EXISTS content_hash")
