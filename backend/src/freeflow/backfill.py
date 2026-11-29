"""Fill ``images.content_hash`` for rows that predate the column.

``python -m freeflow.backfill`` (wrapped by ``scripts/backfill-hashes.sh``) reads each
image's bytes from object storage and stores their SHA-256. It only touches rows whose
hash is NULL, in id order and in batches, so it is safe to re-run or to stop and resume.
Blobs that are missing or unreadable are skipped and reported, never fatal.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from hashlib import sha256

from sqlalchemy import func, select, update

from freeflow.config import Settings
from freeflow.db import Database, ImageRow
from freeflow.storage import S3Storage, Storage

DEFAULT_BATCH = 200


@dataclass(slots=True)
class Report:
    total: int = 0  # rows that needed a hash when the run started
    hashed: int = 0
    skipped: list[tuple[int, str, str]] = field(default_factory=list)  # id, key, why


def _fetch_hash(storage: Storage, key: str) -> str:
    return sha256(storage.get(key)).hexdigest()


async def backfill(
    db: Database,
    storage: Storage,
    batch: int = DEFAULT_BATCH,
    progress: Callable[[str], None] = lambda _: None,
) -> Report:
    report = Report()
    async with db.sessions() as session:
        report.total = (
            await session.scalar(
                select(func.count()).where(ImageRow.content_hash.is_(None))
            )
            or 0
        )
    progress(f"{report.total} images without a hash")
    last_id = 0  # cursor: a skipped row is not retried within this run
    while True:
        async with db.sessions() as session:
            rows = (
                await session.execute(
                    select(ImageRow.id, ImageRow.storage_key)
                    .where(ImageRow.content_hash.is_(None), ImageRow.id > last_id)
                    .order_by(ImageRow.id)
                    .limit(batch)
                )
            ).all()
            if not rows:
                break
            updates: list[dict[str, object]] = []
            for image_id, key in rows:
                try:
                    digest = await asyncio.to_thread(_fetch_hash, storage, key)
                except Exception as e:  # any storage failure is a skip, not a crash
                    report.skipped.append((image_id, key, f"{type(e).__name__}: {e}"))
                    continue
                updates.append({"id": image_id, "content_hash": digest})
            if updates:
                await session.execute(update(ImageRow), updates)
                await session.commit()
            report.hashed += len(updates)
            last_id = rows[-1][0]
        progress(
            f"{report.hashed + len(report.skipped)}/{report.total} processed"
            f" ({report.hashed} hashed, {len(report.skipped)} skipped)"
        )
    return report


def _parse(argv: list[str] | None) -> argparse.Namespace:  # pragma: no cover
    parser = argparse.ArgumentParser(
        description="Fill images.content_hash for rows that predate the column."
    )
    parser.add_argument(
        "--batch", type=int, default=DEFAULT_BATCH, help="rows per batch"
    )
    return parser.parse_args(argv)


async def _run(batch: int) -> Report:  # pragma: no cover - needs real S3
    s = Settings()
    db = Database(s.database_url)
    try:
        storage = S3Storage(
            s.s3_endpoint, s.s3_access_key, s.s3_secret_key, s.s3_bucket
        )
        return await backfill(db, storage, batch, lambda m: print(m, flush=True))
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> None:  # pragma: no cover
    args = _parse(argv)
    report = asyncio.run(_run(args.batch))
    print(f"done: {report.hashed} hashed, {len(report.skipped)} skipped")
    for image_id, key, why in report.skipped:
        print(f"  skipped image {image_id} ({key}): {why}")


if __name__ == "__main__":  # pragma: no cover
    main()
