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
