"""Thumbnails (worker, backfill, failure status), download URLs and the job loop."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Awaitable, Callable

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import text

from freeflow.config import Settings
from freeflow.imaging import thumbnail_key
from freeflow.jobs import BackgroundJobs
from freeflow.main import create_app
from freeflow.storage import MemoryStorage
from freeflow.thumbnails import backfill, generate_batch
from tests.api.test_images_api import setup_project, upload
from tests.api.test_import_api import import_zip
from tests.conftest import (
    PASSWORD,
    TEST_SECRET,
    FakeS3,
    image_bytes,
    png_bytes,
    presigned_upload,
)
from tests.fixtures.datasets import LAYOUTS

Auth = dict[str, str]


async def statuses(app: FastAPI) -> dict[str, str]:
    async with app.state.db.sessions() as s:
        rows = await s.execute(text("SELECT filename, thumbnail_status FROM images"))
        return dict(rows.all())


async def keys(app: FastAPI) -> dict[str, str]:
    async with app.state.db.sessions() as s:
        rows = await s.execute(text("SELECT filename, storage_key FROM images"))
        return dict(rows.all())


async def drain(app: FastAPI) -> None:
    while await generate_batch(app.state.db, app.state.storage, app.state.settings):
        pass


# --- generation ----------------------------------------------------------------------


async def test_new_images_start_pending_and_get_a_bounded_webp_thumbnail(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await client.post(
        f"/api/projects/{pid}/images",
        files=[("files", ("big.png", png_bytes(1024, 512), "image/png"))],
        headers=auth,
    )
    assert r.json()[0]["thumbnail_status"] == "pending"
    assert r.json()[0]["thumbnail_url"] is None
    assert await statuses(app) == {"big.png": "pending"}

    assert (
        await generate_batch(app.state.db, app.state.storage, app.state.settings) == 1
    )
    assert await statuses(app) == {"big.png": "ready"}
    key = (await keys(app))["big.png"]
    thumb = Image.open(io.BytesIO(app.state.storage.get(thumbnail_key(key))))
    assert (thumb.format, thumb.size) == ("WEBP", (256, 128))
    head = app.state.storage.head(thumbnail_key(key))
    assert head is not None and head.content_type == "image/webp"
    # the original is untouched
    assert app.state.storage.get(key) == png_bytes(1024, 512)
    # nothing left to do
    assert (
        await generate_batch(app.state.db, app.state.storage, app.state.settings) == 0
    )


async def test_the_thumbnail_edge_is_configurable(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    app.state.settings.thumbnail_edge = 64
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 1)
    await drain(app)
    key = next(iter((await keys(app)).values()))
    thumb = Image.open(io.BytesIO(app.state.storage.get(thumbnail_key(key))))
    assert thumb.size == (64, 32)


async def test_a_batch_is_limited_and_the_rest_waits(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    app.state.settings.thumbnail_batch = 2
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 5)
    s = app.state
    assert await generate_batch(s.db, s.storage, s.settings) == 2
    assert sorted((await statuses(app)).values()) == ["pending"] * 3 + ["ready"] * 2
    assert await generate_batch(s.db, s.storage, s.settings) == 2
    assert await generate_batch(s.db, s.storage, s.settings) == 1
    assert set((await statuses(app)).values()) == {"ready"}


async def test_images_from_every_source_get_thumbnails(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 1)  # multipart
    await presigned_upload(
        client, fake_s3, auth, pid, [("direct.png", png_bytes(77, 55))]
    )
    layout = next(x for x in LAYOUTS if x.id == "yolo-exporter")
    imported = await import_zip(client, auth, pid, "yolo", layout.zip)
    assert imported.status_code == 201
    assert "pending" in (await statuses(app)).values()
    await drain(app)
    assert set((await statuses(app)).values()) == {"ready"}
    for key in (await keys(app)).values():
        assert app.state.storage.head(thumbnail_key(key)) is not None


# --- failure is a status, not an error -----------------------------------------------


async def test_unreadable_and_missing_originals_are_marked_failed_without_blocking(
    app: FastAPI,
    client: httpx.AsyncClient,
    auth: Auth,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pid, _ = await setup_project(client, auth)
    files = [
        ("files", (n, png_bytes(100 + i, 50), "image/png"))
        for i, n in enumerate(["good.png", "corrupt.png", "missing.png"])
    ]
    await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    k = await keys(app)
    app.state.storage.put(k["corrupt.png"], b"garbage", "image/png")
    app.state.storage.delete([k["missing.png"]])

    with caplog.at_level(logging.WARNING):
        await drain(app)

    assert await statuses(app) == {
        "good.png": "ready",
        "corrupt.png": "failed",
        "missing.png": "failed",
    }
    assert "thumbnail failed for image" in caplog.text
    # the labeler still lists them, with no thumbnail
    listed = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    by_name = {i["filename"]: i for i in listed}
    assert by_name["good.png"]["thumbnail_url"]
    assert by_name["corrupt.png"]["thumbnail_url"] is None
    assert by_name["corrupt.png"]["thumbnail_status"] == "failed"
    # and failed ones are not retried by themselves
    assert (
        await generate_batch(app.state.db, app.state.storage, app.state.settings) == 0
    )


async def test_decompression_bombs_fail_the_thumbnail_not_the_process(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 1)
    app.state.settings.image_max_pixels = 100  # the 200x100 image is now "too big"
    await drain(app)
    assert set((await statuses(app)).values()) == {"failed"}


# --- backfill ------------------------------------------------------------------------


async def test_backfill_drains_the_queue_reports_and_can_be_rerun(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    app.state.settings.thumbnail_batch = 2
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 5)
    k = await keys(app)
    app.state.storage.put(k["i3.png"], b"garbage", "image/png")
    messages: list[str] = []
    s = app.state
    report = await backfill(s.db, s.storage, s.settings, progress=messages.append)
    assert (report.ready, report.failed) == (4, 1)
    assert [f[1] for f in report.failures] == [k["i3.png"]]
    assert "Error" in report.failures[0][2] or "Invalid" in report.failures[0][2]
    assert messages[0] == "5 images without a thumbnail"
    assert messages[-1] == "5/5 processed (4 ready, 1 failed)"
    assert len(messages) == 1 + 3  # batches of 2, 2, 1
    again = await backfill(s.db, s.storage, s.settings)
    assert (again.ready, again.failed) == (0, 0)


async def test_backfill_retry_failed_requeues_failures(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 1)
    key = next(iter((await keys(app)).values()))
    good = app.state.storage.get(key)
    app.state.storage.put(key, b"garbage", "image/png")
    s = app.state
    assert (await backfill(s.db, s.storage, s.settings)).failed == 1
    assert (await backfill(s.db, s.storage, s.settings)).failed == 0  # not retried
    s.storage.put(key, good, "image/png")  # the file is fixed
    report = await backfill(s.db, s.storage, s.settings, retry_failed=True)
    assert (report.ready, report.failed) == (1, 0)
    assert set((await statuses(app)).values()) == {"ready"}


async def test_rows_that_predate_thumbnails_are_picked_up(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    """What the 0003 migration does to old rows: the column default is 'pending'."""
    pid, _ = await setup_project(client, auth)
    async with app.state.db.sessions() as s:
        await s.execute(
            text(
                "INSERT INTO images (project_id, filename, storage_key, content_type,"
                " width, height)"
                " VALUES (:p, 'old.png', 'old/key', 'image/png', 200, 100)"
            ),
            {"p": pid},
        )
        await s.commit()
    app.state.storage.put("old/key", png_bytes(), "image/png")
    assert await statuses(app) == {"old.png": "pending"}
    await drain(app)
    assert await statuses(app) == {"old.png": "ready"}


# --- download URLs -------------------------------------------------------------------


async def test_list_returns_working_thumbnail_urls(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    await presigned_upload(
        client,
        fake_s3,
        auth,
        pid,
        [("a.png", png_bytes(500, 300)), ("b.png", png_bytes(10, 10))],
    )
    before = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    assert [i["thumbnail_url"] for i in before] == [None, None]
    await drain(app)
    listed = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    assert [i["thumbnail_status"] for i in listed] == ["ready", "ready"]
    r = await fake_s3.get(listed[0]["thumbnail_url"])
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/webp"
    assert Image.open(io.BytesIO(r.content)).size == (256, 154)
    assert listed[0]["thumbnail_url"] != listed[1]["thumbnail_url"]


async def test_image_urls_give_original_and_thumbnail_with_expiry(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = image_bytes("JPEG", (640, 480))
    r = await presigned_upload(
        client, fake_s3, auth, pid, [("p.jpg", data)], "image/jpeg"
    )
    iid = r.json()["results"][0]["image"]["id"]
    url = f"/api/images/{iid}/url"

    pending = (await client.get(url, headers=auth)).json()
    assert pending["thumbnail_url"] is None
    assert pending["expires_in"] == app.state.settings.presign_get_ttl == 3600
    original = await fake_s3.get(pending["url"])
    assert (original.status_code, original.content) == (200, data)
    assert original.headers["content-type"] == "image/jpeg"

    await drain(app)
    ready = (await client.get(url, headers=auth)).json()
    thumb = await fake_s3.get(ready["thumbnail_url"])
    assert (thumb.status_code, thumb.headers["content-type"]) == (200, "image/webp")

    # the URLs stop working after the TTL
    now = app.state.storage.clock()
    app.state.storage.clock = lambda: now + ready["expires_in"] + 1
    assert (await fake_s3.get(ready["url"])).status_code == 403
    assert (await fake_s3.get(ready["thumbnail_url"])).status_code == 403


async def test_other_users_cannot_get_urls_and_ids_must_exist(
    client: httpx.AsyncClient, auth: Auth, other_auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    iid = (await upload(client, auth, pid, 1))[0]["id"]
    assert (
        await client.get(f"/api/images/{iid}/url", headers=other_auth)
    ).status_code == 404
    assert (await client.get("/api/images/99999/url", headers=auth)).status_code == 404
    assert (await client.get("/api/images/0/url", headers=auth)).status_code == 422


# --- the background worker -----------------------------------------------------------


async def _worker_app(db_url: str, **overrides: object) -> FastAPI:
    options: dict[str, object] = {"jobs_poll_seconds": 0.05, **overrides}
    settings = Settings(
        database_url=db_url,
        jwt_secret=TEST_SECRET,
        background_jobs=True,
        **options,  # type: ignore[arg-type]
    )
    return create_app(settings, MemoryStorage())


async def _eventually(check: Callable[[], Awaitable[bool]], limit: float = 10) -> None:
    async with asyncio.timeout(limit):
        while not await check():  # noqa: ASYNC110 - polling a DB, there is no event
            await asyncio.sleep(0.02)


async def test_the_worker_makes_thumbnails_by_itself_and_wakes_on_new_images(
    db_url: str,
) -> None:
    app = await _worker_app(db_url, jobs_poll_seconds=3600.0)  # only wake() can help
    async with app.router.lifespan_context(app):
        await app.state.db.reset()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c:
            creds = {"email": "w@b.co", "password": PASSWORD}
            await c.post("/api/auth/register", json=creds)
            token = (await c.post("/api/auth/login", json=creds)).json()["access_token"]
            h = {"Authorization": f"Bearer {token}"}
            pid = (await c.post("/api/projects", json={"name": "p"}, headers=h)).json()[
                "id"
            ]
            await asyncio.sleep(0.2)  # the loop is now idle, waiting for a wake-up
            await c.post(
                f"/api/projects/{pid}/images",
                files=[("files", ("a.png", png_bytes(), "image/png"))],
                headers=h,
            )

            async def ready() -> bool:
                return set((await statuses(app)).values()) == {"ready"}

            await _eventually(ready)
            listed = (await c.get(f"/api/projects/{pid}/images", headers=h)).json()
            assert listed[0]["thumbnail_url"]


async def test_the_worker_survives_errors_and_stops_cleanly(
    db_url: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls = {"n": 0}

    async def flaky(*a: object, **k: object) -> int:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database went away")
        return 0

    monkeypatch.setattr("freeflow.jobs.generate_batch", flaky)
    app = await _worker_app(db_url)
    with caplog.at_level(logging.ERROR):
        async with app.router.lifespan_context(app):

            async def retried() -> bool:
                return calls["n"] >= 2

            await _eventually(retried)
    assert "background job failed" in caplog.text
    assert app.state.jobs._task is None


async def test_the_worker_collects_abandoned_uploads(db_url: str) -> None:
    app = await _worker_app(db_url, upload_ttl=0, cleanup_interval_seconds=0.0)
    async with app.router.lifespan_context(app):
        await app.state.db.reset()
        async with app.state.db.sessions() as s:
            await s.execute(
                text("INSERT INTO users (email, password_hash) VALUES ('a@b.co','x')")
            )
            await s.execute(
                text("INSERT INTO projects (owner_id, name) VALUES (1, 'p')")
            )
            await s.execute(
                text(
                    "INSERT INTO image_uploads (project_id, filename, storage_key,"
                    " content_type, size)"
                    " VALUES (1, 'a.png', 'orphan/key', 'image/png', 3)"
                )
            )
            await s.commit()
        app.state.storage.put("orphan/key", b"abc", "image/png")

        async def gone() -> bool:
            async with app.state.db.sessions() as s:
                n = (
                    await s.execute(text("SELECT count(*) FROM image_uploads"))
                ).scalar_one()
            return bool(n == 0)

        await _eventually(gone)
        assert app.state.storage.head("orphan/key") is None


async def test_stop_before_start_is_a_noop_and_jobs_are_off_in_tests(
    app: FastAPI,
) -> None:
    assert app.state.jobs is None
    jobs = BackgroundJobs(app.state.db, app.state.storage, app.state.settings)
    await jobs.stop()
    jobs.wake()  # harmless without a running loop
