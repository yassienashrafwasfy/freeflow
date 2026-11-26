"""thumbnails (images.thumbnail_status) and presigned uploads (image_uploads)

Revision ID: 0003
Revises: 0002

Idempotent on purpose, like 0002: a database created by ``create_all`` from a newer
model already has these objects when it is stamped and upgraded.
Existing images get ``thumbnail_status = 'pending'`` (the column default), so the
background worker (or ``scripts/backfill-thumbnails.sh``) generates their thumbnails.
"""

from __future__ import annotations

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE images ADD COLUMN IF NOT EXISTS thumbnail_status"
        " VARCHAR(10) NOT NULL DEFAULT 'pending'"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_images_thumbnail_pending"
        " ON images (id) WHERE thumbnail_status = 'pending'"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS image_uploads ("
        " id SERIAL NOT NULL,"
        " project_id INTEGER NOT NULL,"
        " filename VARCHAR(255) NOT NULL,"
        " storage_key VARCHAR(255) NOT NULL,"
        " content_type VARCHAR(100) NOT NULL,"
        " size BIGINT NOT NULL,"
        " state VARCHAR(10) NOT NULL DEFAULT 'pending',"
        " error VARCHAR(500),"
        " image_id INTEGER,"
        " created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),"
        " PRIMARY KEY (id),"
        " FOREIGN KEY(project_id) REFERENCES projects (id) ON DELETE CASCADE,"
        " FOREIGN KEY(image_id) REFERENCES images (id) ON DELETE SET NULL)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_image_uploads_project_id_state"
        " ON image_uploads (project_id, state)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_image_uploads_created_at_id"
        " ON image_uploads (created_at, id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_image_uploads_image_id"
        " ON image_uploads (image_id)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS image_uploads")
    op.execute("DROP INDEX IF EXISTS ix_images_thumbnail_pending")
    op.execute("ALTER TABLE images DROP COLUMN IF EXISTS thumbnail_status")
