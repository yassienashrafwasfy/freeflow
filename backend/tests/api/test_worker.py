"""The job queue and the worker: claiming, leases, retries, resume, cleanup."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow import version_jobs
from freeflow.storage import MemoryStorage
from freeflow.worker import process, run_once
from tests.api.versions_support import (
    Headers,
    build_all,
    create_version,
    get_version,
    make_dataset,
    stored_keys,
    version_images,
)
from tests.conftest import QueryCounter

pytestmark = pytest.mark.versions


class FlakyStorage(MemoryStorage):
    """Memory storage whose puts and gets can be made to fail or stall."""

    def __init__(self) -> None:
        super().__init__()
        self.fail_put: Callable[[str], bool] = lambda key: False
        self.get_delay = 0.0

    def put(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_put(key):
            raise OSError("storage unavailable")
        super().put(key, data, content_type)

    def get(self, key: str) -> bytes:
        if self.get_delay:
            time.sleep(self.get_delay)
        return super().get(key)


@pytest.fixture
def flaky(app: FastAPI) -> FlakyStorage:
    storage = FlakyStorage()
    app.state.storage = storage
    app.state.settings.job_retry_backoff_seconds = 0
    return storage


async def _scalar(app: FastAPI, sql: str, **params: object) -> object:
    async with app.state.db.engine.connect() as conn:
        return await conn.scalar(text(sql), params)


async def _job(app: FastAPI, version_id: int) -> dict[str, object]:
    async with app.state.db.engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    text("SELECT * FROM jobs WHERE version_id = :v"), {"v": version_id}
                )
            )
            .mappings()
            .one()
        )
    return dict(row)


# --- claiming ------------------------------------------------------------------------


async def test_concurrent_workers_never_claim_the_same_job(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 2)
    versions = [await create_version(client, auth, ds["id"]) for _ in range(5)]
    got = await asyncio.gather(
        *(version_jobs.claim(app.state.db, f"w{i}", 60) for i in range(8))
    )
    claimed = [j for j in got if j is not None]
    assert len(claimed) == 5 and len({j.id for j in claimed}) == 5
    assert {j.version_id for j in claimed} == {v["id"] for v in versions}
    assert all(j.attempts == 1 for j in claimed)
    assert (await get_version(client, auth, versions[0]["id"]))["status"] == "running"


async def test_an_empty_queue_claims_nothing_and_backoff_is_respected(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    assert await version_jobs.claim(app.state.db, "w", 60) is None
    ds = await make_dataset(client, auth, 2)
    v = await create_version(client, auth, ds["id"])
    async with app.state.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE jobs SET run_after = now() + interval '1 hour'")
        )
    assert await version_jobs.claim(app.state.db, "w", 60) is None
    assert (
        await run_once(app.state.db, app.state.storage, app.state.settings, "w") is None
    )
    assert (await get_version(client, auth, v["id"]))["status"] == "pending"


async def test_a_dead_workers_job_is_reclaimed_after_the_visibility_timeout(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 3)
    v = await create_version(client, auth, ds["id"])
    first = await version_jobs.claim(app.state.db, "dead", 60)
    assert first is not None
    assert await version_jobs.claim(app.state.db, "w", 60) is None  # lease still fresh
    async with app.state.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE jobs SET heartbeat_at = now() - interval '5 min'")
        )
    second = await version_jobs.claim(app.state.db, "w", 60)
    assert second is not None and (second.id, second.attempts) == (first.id, 2)
    assert second.token != first.token
    # the first worker is fenced out
    async with app.state.db.sessions() as s:
        assert await version_jobs.beat(s, first) is False
        assert await version_jobs.beat(s, second) is True
    assert (
        await process(app.state.db, app.state.storage, app.state.settings, second)
        == "done"
    )
    assert (await get_version(client, auth, v["id"]))["status"] == "ready"


async def test_a_job_that_keeps_killing_its_worker_is_failed_not_looped(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 3)
    v = await create_version(client, auth, ds["id"])
    app.state.settings.job_visibility_seconds = 60
    for attempt in (1, 2, 3):  # every attempt: claim, then the worker dies
        job = await version_jobs.claim(app.state.db, "w", 60)
        assert job is not None and job.attempts == attempt
        async with app.state.db.engine.begin() as conn:
            await conn.execute(
                text("UPDATE jobs SET heartbeat_at = now() - interval '5 min'")
            )
    assert await version_jobs.claim(app.state.db, "w", 60) is None  # no attempts left
    assert (
        await run_once(app.state.db, app.state.storage, app.state.settings, "w") is None
    )
    got = await get_version(client, auth, v["id"])
    assert got["status"] == "failed" and "stopped responding" in got["error"]
    assert (await _job(app, v["id"]))["status"] == "failed"


# --- failures and retries -----------------------------------------------------------


async def test_a_transient_error_is_retried_and_then_succeeds(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"])
    calls = {"n": 0}

    def once(key: str) -> bool:
        calls["n"] += 1
        return calls["n"] == 2

    flaky.fail_put = once
    assert await build_all(app) == ["retry", "done"]
    got = await get_version(client, auth, v["id"])
    assert got["status"] == "ready" and got["error"] is None
    job = await _job(app, v["id"])
    assert (job["status"], job["attempts"]) == ("done", 2)
    assert "OSError" in str(job["last_error"])
    assert len(await version_images(client, auth, v["id"])) == 4


async def test_a_job_that_always_fails_ends_failed_and_leaves_nothing_behind(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(
        client,
        auth,
        ds["id"],
        augmentation={
            "copies_per_image": 1,
            "steps": [{"type": "horizontal_flip", "probability": 1}],
        },
    )
    n_puts = {"n": 0}

    def late(key: str) -> bool:  # the first two sources succeed, then it breaks
        n_puts["n"] += 1
        return n_puts["n"] > 3

    flaky.fail_put = late
    assert await build_all(app) == ["retry", "retry", "failed"]
    got = await get_version(client, auth, v["id"])
    assert got["status"] == "failed"
    assert got["error"] == "build failed after 3 attempt(s): OSError"
    assert "storage unavailable" in str((await _job(app, v["id"]))["last_error"])
    assert stored_keys(app) == []
    assert await _scalar(app, "SELECT count(*) FROM version_images") == 0
    r = await client.get(f"/api/versions/{v['id']}/images", headers=auth)
    assert r.status_code == 409
    # a failed version can be deleted, and the others are unaffected
    assert (
        await client.delete(f"/api/versions/{v['id']}", headers=auth)
    ).status_code == 204


async def test_an_undecodable_source_fails_at_once_naming_the_file(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 3)
    key = await _scalar(app, "SELECT storage_key FROM images ORDER BY id LIMIT 1")
    app.state.storage._blobs[key] = b"not an image"
    v = await create_version(client, auth, ds["id"])
    assert await build_all(app) == ["failed"]  # no retries for a permanent error
    got = await get_version(client, auth, v["id"])
    assert got["status"] == "failed"
    assert got["error"] == "img0.png: cannot decode image: UnidentifiedImageError"
    assert (await _job(app, v["id"]))["attempts"] == 1


async def test_the_pixel_limit_is_enforced_by_the_worker_too(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 2)
    v = await create_version(client, auth, ds["id"])
    app.state.settings.version_max_source_pixels = 10  # tightened after creation
    assert await build_all(app) == ["failed"]
    assert "pixel limit" in (await get_version(client, auth, v["id"]))["error"]


# --- resume, stop, lease ----------------------------------------------------


async def test_a_retry_resumes_after_the_last_committed_batch_with_identical_output(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 6)
    config: dict[str, Any] = {
        "splits": {"seed": 4},
        "augmentation": {
            "copies_per_image": 2,
            "steps": [{"type": "rotation", "max_degrees": 20, "probability": 1}],
        },
    }
    app.state.settings.worker_batch_size = 2
    clean = await create_version(client, auth, ds["id"], **config)
    assert await build_all(app) == ["done"]

    broken = await create_version(client, auth, ds["id"], **config)
    first_source = await _scalar(
        app, "SELECT min(id) FROM version_sources WHERE version_id = :v", v=broken["id"]
    )
    state = {"failed": False}

    def fail_once_on_source_five(key: str) -> bool:
        source = int(key.rsplit("/", 1)[1].split("-")[0])
        if source == int(str(first_source)) + 4 and not state["failed"]:
            state["failed"] = True
            return True
        return False

    flaky.fail_put = fail_once_on_source_five
    # first pass: sources 1-4 commit (two batches), the batch with source 5 fails
    outcome = await run_once(app.state.db, app.state.storage, app.state.settings, "w")
    assert outcome == "retry"
    mid = await get_version(client, auth, broken["id"])
    assert mid["status"] == "pending" and mid["progress_done"] == 4
    assert (
        await _scalar(
            app,
            "SELECT count(DISTINCT source_id) FROM version_images"
            " WHERE version_id = :v",
            v=broken["id"],
        )
        == 4
    )
    assert await build_all(app) == ["done"]
    done = await get_version(client, auth, broken["id"])
    assert done["status"] == "ready" and done["progress_done"] == 6

    async def hashes(vid: int) -> list[object]:
        async with app.state.db.engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT content_hash FROM version_images WHERE version_id = :v"
                    " ORDER BY id"
                ),
                {"v": vid},
            )
            return [r[0] for r in rows]

    assert await hashes(broken["id"]) == await hashes(clean["id"])
    assert done["stats"] == (await get_version(client, auth, clean["id"]))["stats"]


async def test_a_graceful_stop_releases_the_job_without_using_an_attempt(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"])
    stop = asyncio.Event()
    stop.set()
    outcome = await run_once(
        app.state.db, app.state.storage, app.state.settings, "w", stop
    )
    assert outcome == "released"
    job = await _job(app, v["id"])
    assert (job["status"], job["attempts"], job["locked_by"]) == ("queued", 0, None)
    assert (await get_version(client, auth, v["id"]))["status"] == "pending"
    assert await build_all(app) == ["done"]


async def test_a_worker_that_lost_its_lease_writes_nothing(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"])
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None
    async with app.state.db.engine.begin() as conn:  # another worker took over
        await conn.execute(text("UPDATE jobs SET locked_by = 'someone-else'"))
    outcome = await process(app.state.db, app.state.storage, app.state.settings, job)
    assert outcome == "lost"
    assert await _scalar(app, "SELECT count(*) FROM version_images") == 0
    assert (await get_version(client, auth, v["id"]))["status"] == "running"
    # nor can it fail or release the job it no longer owns
    assert await version_jobs.release(app.state.db, job) == "lost"
    outcome = await version_jobs.fail_or_retry(
        app.state.db, job, "x", "x", permanent=True, backoff=0
    )
    assert outcome == "lost"
    assert (await _job(app, v["id"]))["status"] == "running"


async def test_a_version_deleted_while_queued_is_abandoned_quietly(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 2)
    v = await create_version(client, auth, ds["id"])
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None
    async with app.state.db.engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM dataset_versions WHERE id = :v"), {"v": v["id"]}
        )
    assert (
        await process(app.state.db, app.state.storage, app.state.settings, job)
        == "lost"
    )


async def test_the_heartbeat_keeps_a_slow_build_alive(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 3)
    await create_version(client, auth, ds["id"])
    app.state.settings.job_heartbeat_seconds = 0.05
    flaky.get_delay = 0.15
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None
    claimed_at = (await _job(app, job.version_id))["heartbeat_at"]
    assert (
        await process(app.state.db, app.state.storage, app.state.settings, job)
        == "done"
    )
    assert (await _job(app, job.version_id))["heartbeat_at"] > claimed_at  # type: ignore[operator]


async def test_the_heartbeat_notices_a_stolen_lease(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 4)
    await create_version(client, auth, ds["id"])
    app.state.settings.job_heartbeat_seconds = 0.05
    app.state.settings.worker_batch_size = 1
    flaky.get_delay = 0.2
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None
    task = asyncio.create_task(
        process(app.state.db, app.state.storage, app.state.settings, job)
    )
    await asyncio.sleep(0.1)
    async with app.state.db.engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET locked_by = 'thief'"))
    assert await task == "lost"


# --- bounded work --------------------------------------------------------------------


async def test_database_statements_depend_on_batches_not_on_images(
    client: httpx.AsyncClient,
    auth: Headers,
    app: FastAPI,
    count_sql: Callable[[], QueryCounter],
) -> None:
    counts = []
    for n in (3, 16):
        ds = await make_dataset(client, auth, n, f"p{n}")
        await create_version(
            client,
            auth,
            ds["id"],
            augmentation={
                "copies_per_image": 2,
                "steps": [{"type": "horizontal_flip", "probability": 1}],
            },
        )
        with count_sql() as q:  # one batch each (batch size 16)
            await build_all(app)
        counts.append(q.count)
    assert counts[0] == counts[1], counts


async def test_progress_counts_sources_batch_by_batch(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 5)
    v = await create_version(client, auth, ds["id"])
    app.state.settings.worker_batch_size = 2
    seen: list[int] = []
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None

    async def poll() -> None:
        while True:
            seen.append((await get_version(client, auth, v["id"]))["progress_done"])
            await asyncio.sleep(0.01)

    flaky.get_delay = 0.05
    poller = asyncio.create_task(poll())
    await process(app.state.db, app.state.storage, app.state.settings, job)
    poller.cancel()
    assert seen[0] == 0 and seen == sorted(seen)
    assert 2 in seen or 4 in seen  # intermediate batches were visible
    assert (await get_version(client, auth, v["id"]))["progress_done"] == 5


async def test_the_build_stops_mid_batch_once_the_lease_is_known_lost(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 6)
    await create_version(client, auth, ds["id"])
    app.state.settings.job_heartbeat_seconds = 0.05
    app.state.settings.worker_batch_size = 6  # all six sources in one batch
    flaky.get_delay = 0.2
    gets = {"n": 0}
    real_get = flaky.get

    def counting_get(key: str) -> bytes:
        gets["n"] += 1
        return real_get(key)

    flaky.get = counting_get  # type: ignore[method-assign]
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None
    task = asyncio.create_task(
        process(app.state.db, app.state.storage, app.state.settings, job)
    )
    await asyncio.sleep(0.1)
    async with app.state.db.engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET locked_by = 'thief'"))
    assert await task == "lost"
    assert gets["n"] < 6  # it did not grind through the whole batch


async def test_a_database_blip_does_not_kill_the_heartbeat(
    client: httpx.AsyncClient,
    auth: Headers,
    app: FastAPI,
    flaky: FlakyStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ds = await make_dataset(client, auth, 3)
    await create_version(client, auth, ds["id"])
    app.state.settings.job_heartbeat_seconds = 0.05
    flaky.get_delay = 0.2
    real_beat = version_jobs.beat
    calls = {"n": 0}

    async def flaky_beat(session: AsyncSession, job: version_jobs.ClaimedJob) -> bool:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("connection reset")
        return await real_beat(session, job)

    monkeypatch.setattr(version_jobs, "beat", flaky_beat)
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None
    assert (
        await process(app.state.db, app.state.storage, app.state.settings, job)
        == "done"
    )
    assert calls["n"] > 2  # kept beating after the failure


async def test_losing_the_lease_just_before_the_end_leaves_the_version_unfinished(
    client: httpx.AsyncClient,
    auth: Headers,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ds = await make_dataset(client, auth, 2)
    v = await create_version(client, auth, ds["id"])

    async def refuse(
        session: AsyncSession, job: version_jobs.ClaimedJob, stats: object
    ) -> bool:
        return False

    monkeypatch.setattr(version_jobs, "finish", refuse)
    assert await build_all(app) == ["lost"]
    assert (await get_version(client, auth, v["id"]))["status"] == "running"


async def test_finish_is_fenced_by_the_claim_token(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 2)
    await create_version(client, auth, ds["id"])
    job = await version_jobs.claim(app.state.db, "w", 60)
    assert job is not None
    forged = version_jobs.ClaimedJob(job.id, job.version_id, "forged", 1, 3)
    async with app.state.db.sessions() as s:
        assert await version_jobs.finish(s, forged, {}) is False
        await s.rollback()
    assert (await _job(app, job.version_id))["status"] == "running"


async def test_projects_without_classes_and_odd_formats_build_fine(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    import io

    from PIL import Image

    pid = (await client.post("/api/projects", json={"name": "p"}, headers=auth)).json()[
        "id"
    ]
    files = []
    for name, fmt in (("a.jpg", "JPEG"), ("b.webp", "WEBP"), ("c.png", "PNG")):
        buf = io.BytesIO()
        Image.new("RGB", (30, 20), "red").save(buf, format=fmt)
        files.append(("files", (name, buf.getvalue(), "image/x")))
    r = await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    assert r.status_code == 201
    v = await create_version(client, auth, pid)
    assert await build_all(app) == ["done"]
    got = await get_version(client, auth, v["id"])
    assert got["stats"]["by_class"] == [] and got["stats"]["annotations"] == 0
    exts = sorted(k.rsplit(".", 1)[1] for k in stored_keys(app, f"versions/{v['id']}/"))
    assert exts == ["jpg", "png", "webp"]


async def test_the_partner_cache_saves_loads_and_never_changes_the_output(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, flaky: FlakyStorage
) -> None:
    ds = await make_dataset(client, auth, 8)
    config: dict[str, Any] = {
        "splits": {"train": 1, "val": 0, "test": 0, "seed": 3},
        "augmentation": {
            "copies_per_image": 3,
            "steps": [
                {"type": "horizontal_flip", "probability": 0.5},
                {"type": "mosaic", "probability": 1},
            ],
        },
    }
    gets: list[str] = []
    real_get = FlakyStorage.get

    def counting_get(self: FlakyStorage, key: str) -> bytes:
        gets.append(key)
        return real_get(self, key)

    flaky.get = counting_get.__get__(flaky)  # type: ignore[method-assign]

    async def build(cache_bytes: int) -> tuple[list[tuple[int, int, bytes]], int]:
        app.state.settings.version_partner_cache_bytes = cache_bytes
        gets.clear()
        version = await create_version(client, auth, ds["id"], **config)
        assert await build_all(app) == ["done"]
        images = await version_images(client, auth, version["id"])
        assert any(i["origin"] == "mosaic" for i in images)
        keys = stored_keys(app, f"versions/{version['id']}/")
        # Every output's bytes by (source position in the version, copy): the two
        # versions freeze the same images in the same order, only the row ids differ.
        named = [(k.rsplit("/", 1)[1].split(".")[0].split("-"), k) for k in keys]
        first = min(int(src) for (src, _), _ in named)
        digests = sorted(
            (int(src) - first, int(copy), flaky._blobs[k]) for (src, copy), k in named
        )
        return digests, len(gets)

    off_digests, off_gets = await build(0)
    on_digests, on_gets = await build(64 * 1024**2)
    assert on_digests == off_digests  # same bytes, key by key
    assert on_gets < off_gets  # partners were served from memory
