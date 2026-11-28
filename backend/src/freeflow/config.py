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
    # Dataset versions (see docs/architecture.md).
    version_max_output_images: int = 100_000  # originals + augmented copies
    version_max_source_pixels: int = 25_000_000  # width * height of one source
    version_max_target_side: int = 4096  # resize width/height
    version_max_active_per_project: int = 5  # pending or running at once
    # Worker (``python -m freeflow.worker``).
    worker_batch_size: int = 16  # source images per DB transaction
    worker_poll_seconds: float = 2.0
    worker_alive_file: str = (
        "/tmp/worker.alive"  # noqa: S108 - tmpfs, read by the healthcheck
    )
    job_visibility_seconds: int = 120  # a running job silent this long is retried
    job_heartbeat_seconds: float = 15.0
    job_max_attempts: int = 3
    job_retry_backoff_seconds: int = 10  # attempt n waits n * this
