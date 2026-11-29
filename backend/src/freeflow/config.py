from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FREEFLOW_")

    database_url: str = "postgresql+asyncpg://freeflow:freeflow@localhost:5433/freeflow"
    jwt_secret: str = "dev-secret-dev-secret-dev-secret-00"
    jwt_expire_minutes: int = 60 * 24
    s3_endpoint: str = "http://localhost:9000"
    s3_access_key: str = "freeflow"
    s3_secret_key: str = "freeflowsecret"
    s3_bucket: str = "freeflow"
    s3_region: str = "us-east-1"
    # Base URL the *browser* uses to reach S3/MinIO. Presigned URLs are signed for this
    # host (SigV4 signs the Host header), so it must be the address clients really
    # connect to. Defaults to ``s3_endpoint``, which only works when that is reachable
    # from the browser; compose sets it to http://127.0.0.1:9000.
    s3_public_endpoint: str | None = None
    static_dir: str | None = None
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_pool_recycle: int = 1800
    # Create missing tables on startup. The container sets this to false and
    # relies on ``python -m freeflow.migrate`` (Alembic) instead.
    create_schema: bool = True
    # Dataset import limits.
    import_max_zip_bytes: int = 1024 * 1024**2
    import_max_unpacked_bytes: int = 4096 * 1024**2
    import_max_entries: int = 100_000
    # Images written to object storage at once during an import (each put is a network
    # round trip; at most this many images are held in memory while they are sent).
    import_storage_concurrency: int = Field(default=8, ge=1, le=32)
    # Presigned URLs and direct uploads.
    presign_get_ttl: int = 3600  # seconds a download URL stays valid
    presign_put_ttl: int = 900  # seconds an upload URL stays valid
    upload_max_bytes: int = 25 * 1024**2  # per file
    upload_max_pending: int = 1000  # unfinished uploads per project
    upload_ttl: int = 24 * 3600  # seconds before an upload session is garbage collected
    # Image decoding limit (bounded memory: ~3 bytes per pixel while decoding).
    image_max_pixels: int = 64_000_000
    # Thumbnails, and the background worker that makes them and sweeps abandoned
    # uploads. Tests switch the worker off (FREEFLOW_BACKGROUND_JOBS=false).
    thumbnail_edge: int = 256
    thumbnail_batch: int = 16
    thumbnail_concurrency: int = 2
    background_jobs: bool = True
    jobs_poll_seconds: float = 30.0
    cleanup_interval_seconds: float = 600.0

    # Dataset versions (see docs/architecture.md).
    version_max_output_images: int = 100_000  # originals + augmented copies
    version_max_source_pixels: int = 25_000_000  # width * height of one source
    version_max_target_side: int = 4096  # resize width/height
    version_max_active_per_project: int = 5  # pending or running at once
    # Worker (``python -m freeflow.worker``).
    worker_batch_size: int = 16  # source images per DB transaction
    # Decoded mosaic partners kept per build (bytes of pixels); 0 turns it off. It
    # saves a DB read, an S3 get and a decode per hit, so it pays most when the train
    # set fits (~120 images at 416x416); it never changes the output bytes.
    version_partner_cache_bytes: int = 64 * 1024**2
    worker_poll_seconds: float = 2.0
    worker_alive_file: str = (
        "/tmp/worker.alive"  # noqa: S108 - tmpfs, read by the healthcheck
    )
    job_visibility_seconds: int = 120  # a running job silent this long is retried
    job_heartbeat_seconds: float = 15.0
    job_max_attempts: int = 3
    job_retry_backoff_seconds: int = 10  # attempt n waits n * this
