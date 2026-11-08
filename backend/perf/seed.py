"""Seed the ``freeflow_perf`` database with a skewed, realistic dataset.

Run (capped):  ../scripts/profile.sh uv run python -m perf.seed [--force]
20 users, 50 projects, 20k images, 500k annotations; project 1-3 are huge
(8000/4000/2000 images). Idempotent: skips when already seeded. Bulk COPY.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import time
from collections.abc import Iterator

import asyncpg

from freeflow.db import Base, Database
from freeflow.security import hash_password

PG = "freeflow:freeflow@localhost:5433"
PERF_DB = "freeflow_perf"
PERF_URL = f"postgresql+asyncpg://{PG}/{PERF_DB}"
N_USERS, N_PROJECTS, N_IMAGES, N_ANNOTATIONS = 20, 50, 20_000, 500_000
BIG = (8000, 4000, 2000)  # images in projects 1..3; the rest share the remainder


async def ensure_db() -> None:
    conn = await asyncpg.connect(f"postgresql://{PG}/freeflow")
    try:
        if not await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname=$1", PERF_DB
        ):
            await conn.execute(f'CREATE DATABASE "{PERF_DB}"')
    finally:
        await conn.close()


def _images_per_project() -> list[int]:
    rest = N_IMAGES - sum(BIG)
    small = N_PROJECTS - len(BIG)
    return [*BIG, *(rest // small + (i < rest % small) for i in range(small))]


def _rows(rng: random.Random) -> tuple[list[tuple[object, ...]], ...]:
    pw = hash_password("pw-12345678")
    users = [(u, f"user{u}@perf.com", pw) for u in range(1, N_USERS + 1)]
    projects = [
        (p, (p - 1) % N_USERS + 1, f"project {p}") for p in range(1, N_PROJECTS + 1)
    ]
    classes: list[tuple[object, ...]] = []
    project_classes: dict[int, list[int]] = {}
    cid = 0
    for p, *_ in projects:
        ids = []
        for pos in range(rng.randint(5, 12)):
            cid += 1
            ids.append(cid)
            classes.append((cid, p, f"class{pos}", "#e6194b", pos))
        project_classes[p] = ids
    images: list[tuple[object, ...]] = []
    image_project: list[int] = []
    iid = 0
    for p, n in enumerate(_images_per_project(), 1):
        for k in range(n):
            iid += 1
            images.append(
                (iid, p, f"img{k}.jpg", f"k/{iid}.jpg", "image/jpeg", 1000, 800)
            )
            image_project.append(p)
    # Heavy-tailed boxes per image (Pareto), rescaled to exactly N_ANNOTATIONS.
    weights = [rng.paretovariate(1.5) for _ in images]
    scale = N_ANNOTATIONS / sum(weights)
    counts = [int(w * scale) for w in weights]
    for i in range(N_ANNOTATIONS - sum(counts)):
        counts[i % len(counts)] += 1
    anns = list(_annotations(rng, counts, image_project, project_classes))
    return users, projects, classes, images, anns  # type: ignore[return-value]


def _annotations(
    rng: random.Random,
    counts: list[int],
    image_project: list[int],
    project_classes: dict[int, list[int]],
) -> Iterator[tuple[object, ...]]:
    aid = 0
    for idx, n in enumerate(counts):
        choices = project_classes[image_project[idx]]
        for _ in range(n):
            aid += 1
            yield (
                aid,
                idx + 1,
                rng.choice(choices),
                rng.uniform(0, 900),
                rng.uniform(0, 700),
                rng.uniform(5, 100),
                rng.uniform(5, 100),
            )


async def seed(force: bool = False) -> bool:
    await ensure_db()
    db = Database(PERF_URL)
    try:
        if force:
            await db.reset()
        else:
            await db.create_all()
    finally:
        await db.dispose()
    conn = await asyncpg.connect(f"postgresql://{PG}/{PERF_DB}")
    try:
        if await conn.fetchval("SELECT count(*) FROM annotations") >= N_ANNOTATIONS:
            return False
        for t in reversed(Base.metadata.sorted_tables):
            await conn.execute(f'TRUNCATE "{t.name}" RESTART IDENTITY CASCADE')
        data = _rows(random.Random(42))
        spec = (
            ("users", ("id", "email", "password_hash")),
            ("projects", ("id", "owner_id", "name")),
            ("label_classes", ("id", "project_id", "name", "color", "position")),
            (
                "images",
                ("id", "project_id", "filename", "storage_key", "content_type")
                + ("width", "height"),
            ),
            ("annotations", ("id", "image_id", "class_id", "x", "y", "w", "h")),
        )
        async with conn.transaction():
            for (table, cols), rows in zip(spec, data, strict=True):
                await conn.copy_records_to_table(table, records=rows, columns=cols)
                await conn.execute(
                    f"SELECT setval(pg_get_serial_sequence('{table}','id'),"
                    f" (SELECT max(id) FROM {table}))"
                )
        await conn.execute("VACUUM ANALYZE")
        return True
    finally:
        await conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="drop and reseed")
    t0 = time.perf_counter()
    done = asyncio.run(seed(ap.parse_args().force))
    print(("seeded" if done else "already seeded"), f"in {time.perf_counter()-t0:.1f}s")


if __name__ == "__main__":
    main()
