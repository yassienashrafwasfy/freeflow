from __future__ import annotations

import asyncio
import io
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import Engine, event

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.storage import MemoryStorage

# The thumbnail/cleanup worker would race with assertions (and query counters): tests
# drive it explicitly. ``Settings(background_jobs=True)`` turns it on where wanted.
os.environ["FREEFLOW_BACKGROUND_JOBS"] = "false"


# Override to use a private Postgres (e.g. a second checkout on localhost:5434).
PG_HOST = os.environ.get("FREEFLOW_TEST_PG_HOST", "localhost:5433")
ADMIN_DB = "freeflow"
TEST_DB = f"postgresql+asyncpg://freeflow:freeflow@{PG_HOST}/{ADMIN_DB}"
TEST_SECRET = "test-secret-test-secret-test-secret"
PASSWORD = "pw-12345678"


async def _ensure_database(name: str) -> None:
    conn = await asyncpg.connect(f"postgresql://freeflow:freeflow@{PG_HOST}/{ADMIN_DB}")
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname=$1", name)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{name}"')
    finally:
        await conn.close()


def worker_db_url() -> str:
    """Database URL private to this xdist worker.

    Without xdist (``master``) the shared default database is used, so mutmut
    and plain ``pytest`` keep working. Workers (``gw0``...) get their own
    ``freeflow_test_<worker>`` database, created on demand.
    """
    # Same signal the xdist ``worker_id`` fixture reads, but it also works when
    # the plugin is disabled (``-p no:xdist``, as under mutmut).
    worker_id = os.environ.get("PYTEST_XDIST_WORKER", "master")
    if worker_id == "master":
        return TEST_DB
    name = f"freeflow_test_{worker_id}"
    asyncio.run(_ensure_database(name))
    return TEST_DB.rsplit("/", 1)[0] + "/" + name


@pytest.fixture(scope="session")
def db_url() -> str:
    return worker_db_url()


@pytest.fixture
async def app(db_url: str) -> AsyncIterator[FastAPI]:
    settings = Settings(database_url=db_url, jwt_secret=TEST_SECRET)
    app = create_app(settings, MemoryStorage())
    async with app.router.lifespan_context(app):
        await app.state.db.reset()
        yield app


class FakeS3:
    """What the browser would talk to: S3 for URLs presigned by ``MemoryStorage``."""

    def __init__(self, storage: MemoryStorage) -> None:
        self.storage = storage
        self.http = httpx.AsyncClient(
            transport=httpx.MockTransport(self._handle), timeout=5
        )

    def _handle(self, request: httpx.Request) -> httpx.Response:
        r = self.storage.serve(
            request.method, str(request.url), dict(request.headers), request.content
        )
        return httpx.Response(r.status, headers=r.headers, content=r.body)

    async def put(self, url: str, data: bytes, headers: dict[str, str]) -> int:
        return (await self.http.put(url, content=data, headers=headers)).status_code

    async def get(self, url: str) -> httpx.Response:
        return await self.http.get(url)


@pytest.fixture
async def fake_s3(app: FastAPI) -> AsyncIterator[FakeS3]:
    s3 = FakeS3(app.state.storage)
    yield s3
    await s3.http.aclose()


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


MakeUser = Callable[[str], Awaitable[dict[str, str]]]


@pytest.fixture
def make_user(client: httpx.AsyncClient) -> MakeUser:
    """Register + log in ``email``; return its Authorization headers."""

    async def _make(email: str = "a@b.co") -> dict[str, str]:
        await client.post(
            "/api/auth/register", json={"email": email, "password": PASSWORD}
        )
        r = await client.post(
            "/api/auth/login", json={"email": email, "password": PASSWORD}
        )
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    return _make


@pytest.fixture
async def auth(make_user: MakeUser) -> dict[str, str]:
    return await make_user("a@b.co")


@pytest.fixture
async def other_auth(make_user: MakeUser) -> dict[str, str]:
    return await make_user("o@t.co")


def png_bytes(width: int = 200, height: int = 100, color: str = "white") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def image_bytes(
    fmt: str = "PNG",
    size: tuple[int, int] = (200, 100),
    mode: str = "RGB",
    color: object = "white",
    **save: Any,
) -> bytes:
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, format=fmt, **save)  # type: ignore[arg-type]
    return buf.getvalue()


async def presigned_upload(
    client: httpx.AsyncClient,
    s3: FakeS3,
    auth: dict[str, str],
    pid: int,
    files: list[tuple[str, bytes]],
    content_type: str = "image/png",
) -> httpx.Response:
    """The whole browser flow: presign, PUT every file to fake S3, complete."""
    r = await client.post(
        f"/api/projects/{pid}/uploads",
        json={
            "files": [
                {"filename": n, "content_type": content_type, "size": len(d)}
                for n, d in files
            ]
        },
        headers=auth,
    )
    assert r.status_code == 201, r.text
    uploads = r.json()["uploads"]
    for u, (_, data) in zip(uploads, files, strict=True):
        assert await s3.put(u["url"], data, u["headers"]) == 200
    return await client.post(
        f"/api/projects/{pid}/uploads/complete",
        json={"upload_ids": [u["upload_id"] for u in uploads]},
        headers=auth,
    )


pytest_plugins = [
    "tests.bdd.steps",
    "tests.bdd.steps_uploads",
    "tests.bdd.steps_native",
]
