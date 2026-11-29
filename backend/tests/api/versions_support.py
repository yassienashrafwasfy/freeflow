"""Shared helpers for the dataset-version tests (API and worker)."""

from __future__ import annotations

import io
from typing import Any

import httpx
import numpy as np
from fastapi import FastAPI
from PIL import Image

from freeflow.storage import MemoryStorage
from freeflow.version_jobs import Outcome
from freeflow.worker import run_once

Headers = dict[str, str]

# (class index, x, y, w, h) per image index; every box fits a 64x48 image.
BOXES: dict[int, list[tuple[int, float, float, float, float]]] = {
    0: [(0, 8.0, 6.0, 20.0, 16.0), (1, 30.5, 20.25, 20.0, 18.0)],
    1: [(1, 4.0, 4.0, 40.0, 30.0)],
    2: [(0, 10.0, 10.0, 30.0, 20.0)],
    3: [],  # a background image
}


def textured_png(seed: int, width: int = 64, height: int = 48) -> bytes:
    pixels = np.random.default_rng(seed).integers(0, 255, (height, width, 3), np.uint8)
    buf = io.BytesIO()
    Image.fromarray(pixels).save(buf, format="PNG")
    return buf.getvalue()


async def make_dataset(
    client: httpx.AsyncClient, auth: Headers, n: int = 8, name: str = "ds"
) -> dict[str, Any]:
    """A project with classes cat/dog and ``n`` textured images carrying BOXES."""
    pid = (
        await client.post("/api/projects", json={"name": name}, headers=auth)
    ).json()["id"]
    class_ids = []
    for cname in ("cat", "dog"):
        r = await client.post(
            f"/api/projects/{pid}/classes", json={"name": cname}, headers=auth
        )
        class_ids.append(r.json()["id"])
    files = [("files", (f"img{i}.png", textured_png(i), "image/png")) for i in range(n)]
    images = (
        await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    ).json()
    for i, image in enumerate(images):
        body = [
            {"class_id": class_ids[c], "x": x, "y": y, "w": w, "h": h}
            for c, x, y, w, h in BOXES[i % len(BOXES)]
        ]
        if body:
            await client.put(
                f"/api/images/{image['id']}/annotations", json=body, headers=auth
            )
    return {"id": pid, "class_ids": class_ids, "images": images}


async def create_version(
    client: httpx.AsyncClient,
    auth: Headers,
    pid: int,
    expect: int = 202,
    **config: Any,
) -> dict[str, Any]:
    body = {"name": "v", **config}
    r = await client.post(f"/api/projects/{pid}/versions", json=body, headers=auth)
    assert r.status_code == expect, r.text
    return dict(r.json())


async def build_all(app: FastAPI) -> list[Outcome]:
    """Run the worker until the queue is empty; return what each pass did."""
    app.state.settings.job_retry_backoff_seconds = 0
    outcomes: list[Outcome] = []
    while (
        outcome := await run_once(
            app.state.db, app.state.storage, app.state.settings, "test"
        )
    ) is not None:
        outcomes.append(outcome)
    return outcomes


async def get_version(
    client: httpx.AsyncClient, auth: Headers, version_id: int
) -> dict[str, Any]:
    r = await client.get(f"/api/versions/{version_id}", headers=auth)
    assert r.status_code == 200
    return dict(r.json())


async def version_images(
    client: httpx.AsyncClient, auth: Headers, version_id: int
) -> list[dict[str, Any]]:
    r = await client.get(
        f"/api/versions/{version_id}/images", params={"limit": 1000}, headers=auth
    )
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def stored_keys(app: FastAPI, prefix: str = "versions/") -> list[str]:
    storage = app.state.storage
    assert isinstance(storage, MemoryStorage)
    return sorted(k for k in storage._blobs if k.startswith(prefix))
