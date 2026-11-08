from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from freeflow.api import router
from freeflow.config import Settings
from freeflow.db import Database
from freeflow.storage import S3Storage, Storage


def create_app(
    settings: Settings | None = None, storage: Storage | None = None
) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = Database(settings.database_url)
        await app.state.db.create_all()
        app.state.settings = settings
        app.state.storage = storage or S3Storage(
            settings.s3_endpoint,
            settings.s3_access_key,
            settings.s3_secret_key,
            settings.s3_bucket,
        )
        yield
        await app.state.db.dispose()

    app = FastAPI(title="freeflow", lifespan=lifespan)
    app.include_router(router, prefix="/api")
    return app


def app_factory() -> FastAPI:  # pragma: no cover - uvicorn entrypoint
    return create_app()
