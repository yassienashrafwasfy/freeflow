import io
from collections.abc import AsyncIterator

import httpx
import pytest
from PIL import Image

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.storage import MemoryStorage

TEST_DB = "postgresql+asyncpg://freeflow:freeflow@localhost:5433/freeflow"


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    settings = Settings(
        database_url=TEST_DB, jwt_secret="test-secret-test-secret-test-secret"
    )
    app = create_app(settings, MemoryStorage())
    async with app.router.lifespan_context(app):
        await app.state.db.reset()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c
    await app.state.db.dispose()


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
