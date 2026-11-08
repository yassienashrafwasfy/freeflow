from __future__ import annotations

import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from freeflow.api import router
from freeflow.config import Settings
from freeflow.db import Database
from freeflow.schemas import HealthOut
from freeflow.storage import S3Storage, Storage


def _json_safe(error: dict[str, Any]) -> dict[str, Any]:
    """Echoed NaN/inf input is not JSON-serialisable: report it as text."""
    value = error.get("input")
    if isinstance(value, float) and not math.isfinite(value):
        return {**error, "input": str(value)}
    return error


async def _validation_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse({"detail": [_json_safe(e) for e in exc.errors()]}, 422)


def create_app(
    settings: Settings | None = None, storage: Storage | None = None
) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = Database(
            settings.database_url,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_recycle=settings.db_pool_recycle,
        )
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
    app.add_exception_handler(RequestValidationError, _validation_handler)  # type: ignore[arg-type]
    app.include_router(router, prefix="/api")

    @app.get("/healthz", response_model=HealthOut, tags=["ops"])
    async def healthz() -> HealthOut:
        return HealthOut(status="ok")

    if settings.static_dir:
        app.mount("/", StaticFiles(directory=settings.static_dir, html=True))
    return app


def app_factory() -> FastAPI:  # pragma: no cover - uvicorn entrypoint
    return create_app()
