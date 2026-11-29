from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from freeflow.api import router
from freeflow.config import Settings
from freeflow.db import Database
from freeflow.jobs import BackgroundJobs
from freeflow.schemas import HealthOut
from freeflow.splits_api import router as splits_router
from freeflow.storage import S3Storage, Storage
from freeflow.versions_api import router as versions_router


def _dumpable(value: object) -> bool:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return True


def _as_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _json_safe(error: dict[str, Any]) -> dict[str, Any]:
    """Echoed input/ctx (NaN, bytes, exceptions...) must not break serialisation."""
    out = dict(error)
    if "input" in out and not _dumpable(out["input"]):
        out["input"] = _as_text(out["input"])
    ctx = out.get("ctx")
    if ctx is not None and not _dumpable(ctx):
        out["ctx"] = {k: v if _dumpable(v) else _as_text(v) for k, v in ctx.items()}
    return out


async def _validation_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    return JSONResponse({"detail": [_json_safe(e) for e in exc.errors()]}, 422)


_DESCRIPTION = (
    "Computer-vision dataset platform: fast manual labeling for object detection. "
    "Authenticate with `POST /api/auth/login` and send the token as "
    '`Authorization: Bearer <token>`. Every error body is `{"detail": ...}`.'
)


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
        if settings.create_schema:
            await app.state.db.create_all()
        app.state.settings = settings
        app.state.storage = storage or S3Storage(
            settings.s3_endpoint,
            settings.s3_access_key,
            settings.s3_secret_key,
            settings.s3_bucket,
            settings.s3_public_endpoint,
            settings.s3_region,
        )
        app.state.jobs = None
        if settings.background_jobs:
            app.state.jobs = BackgroundJobs(app.state.db, app.state.storage, settings)
            app.state.jobs.start()
        yield
        if app.state.jobs is not None:
            await app.state.jobs.stop()
        await app.state.db.dispose()

    app = FastAPI(
        title="freeflow",
        version=version("freeflow"),
        description=_DESCRIPTION,
        lifespan=lifespan,
    )
    app.add_exception_handler(RequestValidationError, _validation_handler)  # type: ignore[arg-type]
    app.include_router(router, prefix="/api")
    app.include_router(splits_router, prefix="/api")
    app.include_router(versions_router, prefix="/api")

    @app.get(
        "/healthz",
        response_model=HealthOut,
        tags=["ops"],
        summary="Liveness probe",
        operation_id="healthz",
    )
    async def healthz() -> HealthOut:
        return HealthOut(status="ok")

    if settings.static_dir:
        app.mount("/", StaticFiles(directory=settings.static_dir, html=True))
    return app


def app_factory() -> FastAPI:  # pragma: no cover - uvicorn entrypoint
    return create_app()
