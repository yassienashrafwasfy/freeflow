"""Sync-to-async bridge for pytest-bdd steps.

pytest-bdd step functions are synchronous, so every scenario owns a private
``asyncio.Runner``; the app lifespan, DB pool and HTTP client all live on that
loop and steps drive them through :meth:`World.call`.
"""

from __future__ import annotations

import asyncio
import io
import zipfile
from contextlib import AsyncExitStack
from typing import Any

import httpx

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.storage import MemoryStorage
from tests.api.versions_support import build_all
from tests.conftest import PASSWORD, TEST_SECRET


class World:
    def __init__(self, db_url: str) -> None:
        self.runner = asyncio.Runner()
        self._stack = AsyncExitStack()
        self.resp: httpx.Response
        self.tokens: dict[str, str] = {}
        self.me = ""
        self.project_id = 0
        self.class_ids: dict[str, int] = {}
        self.image_ids: dict[str, int] = {}
        self.last_image = 0
        self.exports: tuple[bytes, bytes] = (b"", b"")
        self.files: dict[str, bytes] = {}  # prepared for a direct upload
        self.presigned: dict[str, dict[str, Any]] = {}  # filename -> presign entry
        self.report: dict[str, dict[str, Any]] = {}  # filename -> last complete result
        self.urls: dict[str, Any] = {}  # last "download URLs" answer
        self.versions: list[int] = []
        self.failure: BaseException | None = None  # an error that reached the client
        self.runner.run(self._start(db_url))

    async def _start(self, db_url: str) -> None:
        self.storage = MemoryStorage()
        app = self.app = create_app(
            Settings(database_url=db_url, jwt_secret=TEST_SECRET), self.storage
        )
        self.app = app
        await self._stack.enter_async_context(app.router.lifespan_context(app))
        await app.state.db.reset()
        self.client = await self._stack.enter_async_context(
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            )
        )

    def build_versions(self) -> list[str]:
        """Run the worker until the job queue is empty."""
        return list(self.runner.run(build_all(self.app)))

    def close(self) -> None:
        self.runner.run(self._stack.aclose())
        self.runner.close()

    # -- helpers ----------------------------------------------------------
    def headers(self, who: str | None = None) -> dict[str, str]:
        token = self.tokens.get(who or self.me)
        return {"Authorization": f"Bearer {token}"} if token else {}

    def call(
        self, method: str, url: str, *, who: str | None = None, **kw: Any
    ) -> httpx.Response:
        self.resp = self.runner.run(
            self.client.request(method, url, headers=self.headers(who), **kw)
        )
        return self.resp

    def register(self, email: str, password: str = PASSWORD) -> httpx.Response:
        creds = {"email": email, "password": password}
        return self.call("POST", "/api/auth/register", json=creds)

    def login(self, email: str, password: str = PASSWORD) -> httpx.Response:
        r = self.call(
            "POST", "/api/auth/login", json={"email": email, "password": password}
        )
        if r.status_code == 200:
            self.tokens[email] = r.json()["access_token"]
            self.me = email
        return r

    def zip(self) -> zipfile.ZipFile:
        return zipfile.ZipFile(io.BytesIO(self.resp.content))
