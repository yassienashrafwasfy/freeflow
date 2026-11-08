from pathlib import Path

import httpx
import pytest

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.storage import MemoryStorage
from tests.conftest import TEST_DB


@pytest.fixture
async def static_client(tmp_path: Path) -> httpx.AsyncClient:  # type: ignore[misc]
    (tmp_path / "index.html").write_text("<h1>spa</h1>")
    settings = Settings(
        database_url=TEST_DB,
        jwt_secret="test-secret-test-secret-test-secret",
        static_dir=str(tmp_path),
    )
    app = create_app(settings, MemoryStorage())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            yield c


async def test_spa_served_at_root(static_client: httpx.AsyncClient) -> None:
    r = await static_client.get("/")
    assert r.status_code == 200
    assert "<h1>spa</h1>" in r.text


async def test_api_still_routed_when_static_enabled(
    static_client: httpx.AsyncClient,
) -> None:
    assert (await static_client.get("/api/projects")).status_code == 401


async def test_health_endpoint(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


async def test_no_static_dir_means_no_root_route(client: httpx.AsyncClient) -> None:
    assert (await client.get("/")).status_code == 404
