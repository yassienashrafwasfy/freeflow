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
