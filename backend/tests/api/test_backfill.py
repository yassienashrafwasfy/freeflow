"""scripts/backfill-hashes.sh: batched, resumable, tolerant of missing blobs."""

from __future__ import annotations

from hashlib import sha256

import httpx
from fastapi import FastAPI
from sqlalchemy import text

from freeflow.backfill import backfill
from tests.api.test_import_api import new_project
from tests.conftest import png_bytes


async def _hashes(app: FastAPI) -> dict[str, str | None]:
    async with app.state.db.sessions() as s:
        rows = await s.execute(text("SELECT filename, content_hash FROM images"))
        return dict(rows.all())


async def _seed(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str], n: int
) -> dict[str, bytes]:
    """n uploaded images, then their hashes wiped (as if uploaded before the column)."""
    pid = await new_project(client, auth)
    blobs = {f"{i}.png": png_bytes(10 + i, 10) for i in range(n)}
    files = [("files", (name, data, "image/png")) for name, data in blobs.items()]
    await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    async with app.state.db.sessions() as s:
        await s.execute(text("UPDATE images SET content_hash = NULL"))
        await s.commit()
    return blobs


async def test_backfill_fills_only_null_hashes_in_batches(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    blobs = await _seed(app, client, auth, 5)
    async with app.state.db.sessions() as s:  # one row already has a (stale) hash
        await s.execute(
            text("UPDATE images SET content_hash = 'keep' WHERE filename = '0.png'")
        )
        await s.commit()
    messages: list[str] = []
    report = await backfill(
        app.state.db, app.state.storage, batch=2, progress=messages.append
    )
    assert (report.total, report.hashed, report.skipped) == (4, 4, [])
    got = await _hashes(app)
    assert got["0.png"] == "keep"
    assert {k: v for k, v in got.items() if k != "0.png"} == {
        k: sha256(v).hexdigest() for k, v in blobs.items() if k != "0.png"
    }
    assert messages[0] == "4 images without a hash"
    assert messages[-1] == "4/4 processed (4 hashed, 0 skipped)"
    assert len(messages) == 1 + 2  # two batches of two


async def test_backfill_can_be_rerun_and_resumed(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    await _seed(app, client, auth, 3)
    first = await backfill(app.state.db, app.state.storage, batch=1)
    again = await backfill(app.state.db, app.state.storage, batch=1)
    assert (first.hashed, again.total, again.hashed) == (3, 0, 0)


async def test_missing_blobs_are_skipped_and_reported(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    await _seed(app, client, auth, 3)
    async with app.state.db.sessions() as s:
        await s.execute(
            text("UPDATE images SET storage_key = 'gone' WHERE filename = '1.png'")
        )
        await s.commit()
    report = await backfill(app.state.db, app.state.storage, batch=10)
    assert (report.total, report.hashed) == (3, 2)
    assert [(i, k) for i, k, _ in report.skipped] == [(2, "gone")]
    assert "KeyError" in report.skipped[0][2]
    assert (await _hashes(app))["1.png"] is None  # left NULL, retried next run


async def test_backfill_with_nothing_to_do(app: FastAPI) -> None:
    report = await backfill(app.state.db, app.state.storage)
    assert (report.total, report.hashed, report.skipped) == (0, 0, [])
