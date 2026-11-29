"""Dataset versions: image splits, frozen version tables and the job queue

Revision ID: 0004
Revises: 0003

Adds ``images.split``, ``projects.version_seq`` and the tables ``dataset_versions``,
``version_classes``, ``version_sources``, ``version_images``, ``version_annotations``
and ``jobs``. Idempotent on purpose (like 0002 and 0003): a database created by ``create_all``
from a newer model already has everything when it is stamped and upgraded.
Existing images stay unassigned (``split`` NULL); no data is rewritten.
"""

# ruff: noqa: E501  (SQL strings)
from __future__ import annotations

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

_STATEMENTS = [
    "ALTER TABLE images ADD COLUMN IF NOT EXISTS split VARCHAR(5)",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_images_split') THEN
            ALTER TABLE images ADD CONSTRAINT ck_images_split
                CHECK (split IN ('train', 'val', 'test'));
        END IF;
    END $$
    """,
    "ALTER TABLE projects ADD COLUMN IF NOT EXISTS version_seq INTEGER NOT NULL DEFAULT 0",
    """
    CREATE TABLE IF NOT EXISTS dataset_versions (
        id SERIAL PRIMARY KEY,
        project_id INTEGER NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
        number INTEGER NOT NULL,
        name VARCHAR(200) NOT NULL,
        status VARCHAR(10) NOT NULL,
        config JSONB NOT NULL,
        stats JSONB,
        progress_done INTEGER NOT NULL,
        progress_total INTEGER NOT NULL,
        error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        started_at TIMESTAMPTZ,
        finished_at TIMESTAMPTZ,
        CONSTRAINT uq_dataset_versions_project_number UNIQUE (project_id, number),
        CONSTRAINT ck_dataset_versions_status
            CHECK (status IN ('pending', 'running', 'ready', 'failed'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS version_classes (
        id SERIAL PRIMARY KEY,
        version_id INTEGER NOT NULL REFERENCES dataset_versions (id) ON DELETE CASCADE,
        name VARCHAR(100) NOT NULL,
        color VARCHAR(7) NOT NULL,
        position INTEGER NOT NULL,
        UNIQUE (version_id, position)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS version_sources (
        id SERIAL PRIMARY KEY,
        version_id INTEGER NOT NULL REFERENCES dataset_versions (id) ON DELETE CASCADE,
        source_image_id INTEGER NOT NULL,
        split VARCHAR(5) NOT NULL,
        filename VARCHAR(255) NOT NULL,
        storage_key VARCHAR(255) NOT NULL,
        content_type VARCHAR(100) NOT NULL,
        width INTEGER NOT NULL,
        height INTEGER NOT NULL,
        boxes JSONB NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_version_sources_version_id_id"
    " ON version_sources (version_id, id)",
    """
    CREATE TABLE IF NOT EXISTS version_images (
        id SERIAL PRIMARY KEY,
        version_id INTEGER NOT NULL REFERENCES dataset_versions (id) ON DELETE CASCADE,
        source_id INTEGER NOT NULL REFERENCES version_sources (id) ON DELETE CASCADE,
        split VARCHAR(5) NOT NULL,
        origin VARCHAR(10) NOT NULL,
        filename VARCHAR(255) NOT NULL,
        storage_key VARCHAR(255) NOT NULL,
        content_type VARCHAR(100) NOT NULL,
        width INTEGER NOT NULL,
        height INTEGER NOT NULL,
        content_hash VARCHAR(64) NOT NULL,
        augmentation JSONB,
        CONSTRAINT ck_version_images_origin
            CHECK (origin IN ('original', 'augmented', 'mosaic'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_version_images_version_id_id"
    " ON version_images (version_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_version_images_source_id ON version_images (source_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_version_images_version_id_storage_key"
    " ON version_images (version_id, storage_key)",
    """
    CREATE TABLE IF NOT EXISTS version_annotations (
        id SERIAL PRIMARY KEY,
        version_image_id INTEGER NOT NULL REFERENCES version_images (id) ON DELETE CASCADE,
        class_id INTEGER NOT NULL REFERENCES version_classes (id) ON DELETE CASCADE,
        x DOUBLE PRECISION NOT NULL,
        y DOUBLE PRECISION NOT NULL,
        w DOUBLE PRECISION NOT NULL,
        h DOUBLE PRECISION NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_version_annotations_image_id_id"
    " ON version_annotations (version_image_id, id)",
    "CREATE INDEX IF NOT EXISTS ix_version_annotations_class_id"
    " ON version_annotations (class_id)",
    """
    CREATE TABLE IF NOT EXISTS jobs (
        id SERIAL PRIMARY KEY,
        kind VARCHAR(30) NOT NULL,
        version_id INTEGER NOT NULL REFERENCES dataset_versions (id) ON DELETE CASCADE,
        status VARCHAR(10) NOT NULL,
        attempts INTEGER NOT NULL,
        max_attempts INTEGER NOT NULL,
        run_after TIMESTAMPTZ NOT NULL DEFAULT now(),
        locked_by VARCHAR(100),
        heartbeat_at TIMESTAMPTZ,
        last_error TEXT,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        finished_at TIMESTAMPTZ,
        CONSTRAINT ck_jobs_status CHECK (status IN ('queued', 'running', 'done', 'failed'))
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_jobs_version_id ON jobs (version_id)",
    "CREATE INDEX IF NOT EXISTS ix_jobs_status_run_after ON jobs (status, run_after)",
]

_DOWNGRADE = [
    "DROP TABLE IF EXISTS jobs",
    "DROP TABLE IF EXISTS version_annotations",
    "DROP TABLE IF EXISTS version_images",
    "DROP TABLE IF EXISTS version_sources",
    "DROP TABLE IF EXISTS version_classes",
    "DROP TABLE IF EXISTS dataset_versions",
    "ALTER TABLE projects DROP COLUMN IF EXISTS version_seq",
    "ALTER TABLE images DROP CONSTRAINT IF EXISTS ck_images_split",
    "ALTER TABLE images DROP COLUMN IF EXISTS split",
]


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    for statement in _DOWNGRADE:
        op.execute(statement)
