from __future__ import annotations

import io
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import Engine, event

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.storage import MemoryStorage

TEST_DB = "postgresql+asyncpg://freeflow:freeflow@localhost:5433/freeflow"


@pytest.fixture
async def app() -> AsyncIterator[FastAPI]:
    settings = Settings(
        database_url=TEST_DB, jwt_secret="test-secret-test-secret-test-secret"
    )
    app = create_app(settings, MemoryStorage())
    async with app.router.lifespan_context(app):
        await app.state.db.reset()
        yield app


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


class QueryCounter:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self.statements: list[str] = []

    def _on(self, conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        self.statements.append(statement)

    def __enter__(self) -> QueryCounter:
        self.statements.clear()
        event.listen(self.engine, "before_cursor_execute", self._on)
        return self

    def __exit__(self, *exc: object) -> None:
        event.remove(self.engine, "before_cursor_execute", self._on)

    @property
    def count(self) -> int:
        return len(self.statements)


@pytest.fixture
def count_sql(app: FastAPI) -> Callable[[], QueryCounter]:
    return lambda: QueryCounter(app.state.db.engine.sync_engine)


@pytest.fixture
async def auth(client: httpx.AsyncClient) -> dict[str, str]:
    await client.post(
        "/api/auth/register", json={"email": "a@b.co", "password": "pw-12345678"}
    )
    r = await client.post(
        "/api/auth/login", json={"email": "a@b.co", "password": "pw-12345678"}
    )
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def png_bytes(width: int = 200, height: int = 100) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="PNG")
    return buf.getvalue()
