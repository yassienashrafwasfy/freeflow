"""Writing imported images to object storage: overlapped puts, still all or nothing."""

from __future__ import annotations

import io
import logging
import threading
import time
import zipfile
from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow.api import _store_archive_images
from freeflow.domain.archive import Archive, Limits
from freeflow.storage import MemoryStorage
from tests.api.test_import_api import import_zip, new_project, project_state
from tests.conftest import png_bytes
from tests.fixtures.datasets import zip_bytes

LATENCY = 0.01  # seconds per put: a small network round trip


class SlowStorage(MemoryStorage):
    """Memory storage whose puts take time, and which records how many overlap."""

    def __init__(self, latency: float = LATENCY) -> None:
        super().__init__()
        self.latency = latency
        self.fail_on: Any = None  # callable(key) -> bool
        self.fail_delete = False
        self.running = 0
        self.max_running = 0
        self.puts = 0
        self._lock = threading.Lock()

    def put(self, key: str, data: bytes, content_type: str) -> None:
        with self._lock:
            self.running += 1
            self.max_running = max(self.max_running, self.running)
            self.puts += 1
            nth = self.puts
        try:
            time.sleep(self.latency)
            if self.fail_on is not None and self.fail_on(nth):
                raise OSError("storage unavailable")
            super().put(key, data, content_type)
        finally:
            with self._lock:
                self.running -= 1

    def delete(self, keys: Sequence[str]) -> None:
        if self.fail_delete:
            raise OSError("delete refused")
        super().delete(keys)


def dataset(n: int) -> bytes:
    files: dict[str, bytes] = {"classes.txt": b"a\nb\n"}
    for i in range(n):
        files[f"images/{i:03d}.png"] = png_bytes(20 + i, 20)
        files[f"labels/{i:03d}.txt"] = f"{i % 2} 0.5 0.5 0.2 0.2\n".encode()
    return zip_bytes(files)


@pytest.fixture
def slow(app: FastAPI) -> SlowStorage:
    storage = SlowStorage()
    app.state.storage = storage
    return storage


def stored(storage: MemoryStorage) -> list[str]:
    return [k for k in storage.keys() if k.startswith("projects/")]  # noqa: SIM118


async def test_puts_overlap_up_to_the_configured_concurrency_and_are_faster(
    client: httpx.AsyncClient, auth: dict[str, str], app: FastAPI, slow: SlowStorage
) -> None:
    n = 40
    app.state.settings.import_storage_concurrency = 1
    pid = await new_project(client, auth)
    t = time.perf_counter()
    r = await import_zip(client, auth, pid, "yolo", dataset(n))
    sequential = time.perf_counter() - t
    assert r.status_code == 201 and r.json()["images_imported"] == n
    assert slow.max_running == 1 and sequential >= n * LATENCY

    app.state.settings.import_storage_concurrency = 8
    slow.max_running = 0
    pid = await new_project(client, auth)
    t = time.perf_counter()
    r = await import_zip(client, auth, pid, "yolo", dataset(n))
    overlapped = time.perf_counter() - t
    assert r.status_code == 201 and r.json()["images_imported"] == n
    assert 2 <= slow.max_running <= 8
    # the overlap itself is proved by max_running; this only guards against a slowdown
    assert overlapped < sequential, (overlapped, sequential)
    assert len(stored(slow)) == 2 * n


async def test_rows_and_content_match_the_zip_order_whatever_order_puts_finish(
    client: httpx.AsyncClient, auth: dict[str, str], app: FastAPI
) -> None:
    class Jittery(SlowStorage):
        def put(self, key: str, data: bytes, content_type: str) -> None:
            # earlier images are slower, so puts finish in reverse order
            self.latency = max(0.0, 0.03 - self.puts * 0.002)
            super().put(key, data, content_type)

    app.state.storage = Jittery()
    app.state.settings.import_storage_concurrency = 6
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", dataset(12))
    assert r.json()["images_imported"] == 12
    images, _ = await project_state(client, auth, pid)
    assert [i["filename"] for i in images] == [f"{i:03d}.png" for i in range(12)]
    assert [i["id"] for i in images] == sorted(i["id"] for i in images)
    for i, image in enumerate(images):
        got = await client.get(f"/api/images/{image['id']}/content", headers=auth)
        assert got.content == png_bytes(20 + i, 20)  # row i holds image i's bytes


@pytest.mark.parametrize("concurrency", [1, 4])
async def test_a_failed_put_removes_every_object_written_and_every_row(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    app: FastAPI,
    slow: SlowStorage,
    concurrency: int,
) -> None:
    app.state.settings.import_storage_concurrency = concurrency
    slow.fail_on = lambda nth: nth == 9
    pid = await new_project(client, auth)
    with pytest.raises(OSError, match="storage unavailable"):
        await import_zip(client, auth, pid, "yolo", dataset(20))
    assert stored(slow) == []  # nothing is left behind, not even the earlier puts
    assert slow.puts < 20 + concurrency  # and it stopped soon after the failure
    assert await project_state(client, auth, pid) == ([], [])  # no rows, no classes
    slow.fail_on = None
    ok = await import_zip(client, auth, pid, "yolo", dataset(20))
    assert ok.json()["images_imported"] == 20  # the project is usable afterwards


async def test_a_failed_commit_removes_the_objects(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    app: FastAPI,
    slow: SlowStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_commit = AsyncSession.commit

    async def commit(self: AsyncSession) -> None:
        if stored(slow):  # only the import's commit comes after objects were written
            raise OSError("commit failed")
        await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", commit)
    pid = await new_project(client, auth)
    with pytest.raises(OSError, match="commit failed"):
        await import_zip(client, auth, pid, "yolo", dataset(6))
    assert stored(slow) == []
    monkeypatch.undo()
    assert await project_state(client, auth, pid) == ([], [])


async def test_a_failing_cleanup_does_not_hide_the_original_error(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    app: FastAPI,
    slow: SlowStorage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    slow.fail_on = lambda nth: nth == 3
    slow.fail_delete = True
    pid = await new_project(client, auth)
    with (
        caplog.at_level(logging.WARNING, logger="freeflow.api"),
        pytest.raises(OSError, match="storage unavailable"),
    ):
        await import_zip(client, auth, pid, "yolo", dataset(6))
    assert "could not remove" in caplog.text


# --- the copy loop on its own ------------------------------------------------------


class CountingArchive(Archive):
    def __init__(self, data: bytes) -> None:
        super().__init__(io.BytesIO(data), Limits(1000, 10**9))
        self.reads = 0

    def read(self, path: str, max_bytes: int | None = None) -> bytes:
        self.reads += 1
        return super().read(path, max_bytes)


def archive_of(n: int) -> tuple[CountingArchive, list[tuple[str, str, str]]]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(n):
            z.writestr(f"images/{i}.png", png_bytes(10 + i, 10))
    items = [(f"images/{i}.png", f"k/{i}", "image/png") for i in range(n)]
    return CountingArchive(buf.getvalue()), items


def test_the_reader_never_runs_more_than_the_concurrency_ahead_of_the_puts() -> None:
    archive, items = archive_of(20)
    gate = threading.Event()

    class Blocked(MemoryStorage):
        def put(self, key: str, data: bytes, content_type: str) -> None:
            gate.wait(5)
            super().put(key, data, content_type)

    storage = Blocked()
    worker = threading.Thread(
        target=_store_archive_images, args=(archive, storage, items, 3)
    )
    worker.start()
    deadline = time.monotonic() + 5
    while archive.reads < 3 and time.monotonic() < deadline:
        time.sleep(0.01)  # the reader fills its three slots, however slow the start
    time.sleep(0.2)  # all puts are blocked: it must not read a fourth image
    assert archive.reads == 3  # three images in memory, no further read-ahead
    gate.set()
    worker.join(5)
    assert not worker.is_alive()
    assert len(storage.keys()) == 20 and archive.reads == 20


def test_a_corrupt_entry_stops_the_copy_after_the_started_puts_finish() -> None:
    archive, items = archive_of(6)
    items[3] = ("images/missing.png", "k/x", "image/png")
    storage = SlowStorage()
    with pytest.raises(KeyError):
        _store_archive_images(archive, storage, items, 2)
    assert storage.running == 0  # nothing still writing when the error surfaces
