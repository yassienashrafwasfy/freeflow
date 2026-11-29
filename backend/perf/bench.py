"""Repeatable in-process benchmark of FreeFlow hot paths.

Run (capped):  ../scripts/profile.sh uv run python -m perf.bench --out perf/results/baseline.json
Uses httpx.ASGITransport -> create_app, MemoryStorage, and a dedicated
Postgres database ``freeflow_perf`` (created on demand, reset on each run).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import os
import random
import resource
import statistics
import time
import uuid
import zipfile
from collections.abc import Awaitable
from pathlib import Path

import asyncpg
import httpx
from PIL import Image

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.storage import MemoryStorage

PG = "freeflow:freeflow@" + os.environ.get("FREEFLOW_TEST_PG_HOST", "localhost:5433")
PERF_DB = "freeflow_perf"
PASSWORD = "pw-12345678"


async def ensure_db() -> None:
    conn = await asyncpg.connect(f"postgresql://{PG}/freeflow")
    try:
        if not await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname=$1", PERF_DB
        ):
            await conn.execute(f'CREATE DATABASE "{PERF_DB}"')
    finally:
        await conn.close()


def make_images(n_variants: int = 6, side: int = 1000) -> list[tuple[bytes, str, str]]:
    """Distinct ~1MP images (JPEG + PNG), noisy enough to be realistic in size."""
    rng = random.Random(1)
    out = []
    for i in range(n_variants):
        base = Image.effect_noise((side // 4, side // 4), 40 + i).convert("RGB")
        im = base.resize((side, side), Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        if i % 2:
            im.save(buf, format="PNG")
            out.append((buf.getvalue(), "image/png", "png"))
        else:
            im.save(buf, format="JPEG", quality=85)
            out.append((buf.getvalue(), "image/jpeg", "jpg"))
    rng.shuffle(out)
    return out


def pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


class Bench:
    def __init__(self, n_images: int, n_boxes: int, n_ann_images: int) -> None:
        self.n_images, self.n_boxes, self.n_ann_images = n_images, n_boxes, n_ann_images
        self.times: dict[str, list[float]] = {}
        self.imgs = make_images()

    async def timed(
        self, name: str, coro: Awaitable[httpx.Response], ok: int = 200
    ) -> httpx.Response:
        t = time.perf_counter()
        r = await coro
        self.times.setdefault(name, []).append((time.perf_counter() - t) * 1000)
        assert r.status_code == ok, (name, r.status_code, r.text[:200])
        return r

    async def run(self, c: httpx.AsyncClient) -> None:
        run_id = uuid.uuid4().hex[:6]

        def cred(i: int) -> dict[str, str]:
            return {"email": f"u{run_id}{i}@b.co", "password": PASSWORD}

        for i in range(5):
            await self.timed(
                "register", c.post("/api/auth/register", json=cred(i)), 201
            )
        for i in range(5):
            r = await self.timed("login", c.post("/api/auth/login", json=cred(i)))
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        # event-loop stall: a ticker while 4 logins run concurrently
        lags: list[float] = []
        stop = False

        async def ticker() -> None:
            while not stop:
                t = time.perf_counter()
                await asyncio.sleep(0.005)
                lags.append((time.perf_counter() - t - 0.005) * 1000)

        tk = asyncio.create_task(ticker())
        t0 = time.perf_counter()
        await asyncio.gather(
            *(c.post("/api/auth/login", json=cred(4)) for _ in range(4))
        )
        self.times.setdefault("login_x4_concurrent", []).append(
            (time.perf_counter() - t0) * 1000
        )
        stop = True
        await tk
        self.times.setdefault("loop_lag_max_during_login", []).append(max(lags))

        # project + classes
        pid = 0
        for rep in range(3):
            pid = (
                await c.post("/api/projects", json={"name": f"p{rep}"}, headers=h)
            ).json()["id"]
            if rep == 0:
                class_ids = []
                for k in range(10):
                    class_ids.append(
                        (
                            await c.post(
                                f"/api/projects/{pid}/classes",
                                json={"name": f"c{k}"},
                                headers=h,
                            )
                        ).json()["id"]
                    )
            files = [
                (
                    "files",
                    (
                        f"img{k}.{self.imgs[k % len(self.imgs)][2]}",
                        self.imgs[k % len(self.imgs)][0],
                        self.imgs[k % len(self.imgs)][1],
                    ),
                )
                for k in range(self.n_images)
            ]
            r = await self.timed(
                f"upload_{self.n_images}_images",
                c.post(f"/api/projects/{pid}/images", files=files, headers=h),
                201,
            )
            if rep < 2:  # keep last project as the "main" one
                continue
            image_ids = [x["id"] for x in r.json()]
        # classes must belong to the main project
        class_ids = []
        for k in range(10):
            class_ids.append(
                (
                    await c.post(
                        f"/api/projects/{pid}/classes",
                        json={"name": f"c{k}"},
                        headers=h,
                    )
                ).json()["id"]
            )

        rng = random.Random(7)
        for _ in range(10):
            await self.timed(
                "list_images", c.get(f"/api/projects/{pid}/images", headers=h)
            )

        for rep in range(2):
            for iid in image_ids[: self.n_ann_images]:
                body = [
                    {
                        "class_id": rng.choice(class_ids),
                        "x": rng.uniform(0, 900),
                        "y": rng.uniform(0, 900),
                        "w": rng.uniform(5, 100),
                        "h": rng.uniform(5, 100),
                    }
                    for _ in range(self.n_boxes)
                ]
                await self.timed(
                    f"replace_annotations_{self.n_boxes}",
                    c.put(f"/api/images/{iid}/annotations", json=body, headers=h),
                )
        for iid in image_ids[: self.n_ann_images]:
            await self.timed(
                f"get_annotations_{self.n_boxes}",
                c.get(f"/api/images/{iid}/annotations", headers=h),
            )
        for iid in image_ids:
            await self.timed(
                "image_content", c.get(f"/api/images/{iid}/content", headers=h)
            )
        for fmt in ("coco", "yolo", "voc"):
            for _ in range(3):
                r = await self.timed(
                    f"export_{fmt}",
                    c.get(
                        f"/api/projects/{pid}/export", params={"format": fmt}, headers=h
                    ),
                )
            z = zipfile.ZipFile(io.BytesIO(r.content))
            assert (
                len([n for n in z.namelist() if n.startswith("images/")])
                == self.n_images
            )


def table(times: dict[str, list[float]]) -> dict[str, dict[str, float]]:
    return {
        k: {
            "n": len(v),
            "p50_ms": round(statistics.median(v), 2),
            "p95_ms": round(pct(v, 0.95), 2),
            "total_ms": round(sum(v), 1),
        }
        for k, v in times.items()
    }


async def main(args: argparse.Namespace) -> None:
    await ensure_db()
    settings = Settings(
        database_url=f"postgresql+asyncpg://{PG}/{PERF_DB}",
        jwt_secret="perf-secret-perf-secret-perf-secret",
    )
    app = create_app(settings, MemoryStorage())
    bench = Bench(args.images, args.boxes, args.ann_images)
    async with app.router.lifespan_context(app):
        await app.state.db.reset()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://perf", timeout=120
        ) as c:
            t = time.perf_counter()
            await bench.run(c)
            wall = time.perf_counter() - t
    res = table(bench.times)
    print(f"{'operation':34}{'n':>5}{'p50 ms':>10}{'p95 ms':>10}{'total ms':>11}")
    for k, v in res.items():
        print(f"{k:34}{v['n']:>5}{v['p50_ms']:>10}{v['p95_ms']:>10}{v['total_ms']:>11}")
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    print(f"total wall {wall:.1f}s, peak RSS {peak:.0f} MiB")
    if args.out:
        Path(args.out).write_text(
            json.dumps(
                {"wall_s": round(wall, 2), "peak_rss_mib": round(peak), "ops": res},
                indent=2,
            )
        )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", type=int, default=100)
    ap.add_argument("--boxes", type=int, default=200)
    ap.add_argument("--ann-images", type=int, default=50)
    ap.add_argument("--out")
    asyncio.run(main(ap.parse_args()))
