"""Thumbnail generation: the work queue is the ``images`` table itself.

Every new image (multipart upload, presigned upload, dataset import) starts with
``thumbnail_status = 'pending'``. :func:`generate_batch` claims a few pending rows
(``FOR UPDATE SKIP LOCKED``, served by a partial index, so several app replicas or the
backfill script can run side by side), writes ``thumbnail_key(storage_key)`` to object
storage and records ``ready`` or ``failed``. A broken image never blocks the queue and
never fails an upload: it is marked ``failed`` and the UI falls back to the original.

``python -m freeflow.thumbnails`` (wrapped by ``scripts/backfill-thumbnails.sh``) drains
the queue once, which is how images that predate thumbnails are backfilled.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import func, select, update

from freeflow.config import Settings
from freeflow.db import Database, ImageRow
from freeflow.imaging import THUMBNAIL_CONTENT_TYPE, make_thumbnail, thumbnail_key
from freeflow.storage import S3Storage, Storage

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Report:
    ready: int = 0
    failed: int = 0
    failures: list[tuple[int, str, str]] = field(default_factory=list)


def _render(storage: Storage, key: str, edge: int, max_pixels: int) -> None:
    """Read the original, write its thumbnail (worker thread)."""
    data = storage.get(key)
    storage.put(
        thumbnail_key(key),
        make_thumbnail(data, edge, max_pixels),
        THUMBNAIL_CONTENT_TYPE,
    )


async def generate_batch(
    db: Database,
    storage: Storage,
    settings: Settings,
    report: Report | None = None,
) -> int:
    """Process up to ``thumbnail_batch`` pending images; returns how many."""
    report = report if report is not None else Report()
    gate = asyncio.Semaphore(settings.thumbnail_concurrency)

    async def one(image_id: int, key: str) -> dict[str, object]:
        async with gate:
            try:
                await asyncio.to_thread(
                    _render,
                    storage,
                    key,
                    settings.thumbnail_edge,
                    settings.image_max_pixels,
                )
            except (
                Exception
            ) as e:  # any decode/storage problem is a status, not a crash
                report.failed += 1
                report.failures.append((image_id, key, f"{type(e).__name__}: {e}"))
                log.warning("thumbnail failed for image %s (%s): %s", image_id, key, e)
                return {"id": image_id, "thumbnail_status": "failed"}
            report.ready += 1
            return {"id": image_id, "thumbnail_status": "ready"}

    async with db.sessions() as session:
        rows = (
            await session.execute(
                select(ImageRow.id, ImageRow.storage_key)
                .where(ImageRow.thumbnail_status == "pending")
                .order_by(ImageRow.id)
                .limit(settings.thumbnail_batch)
                .with_for_update(skip_locked=True)
            )
        ).all()
        if not rows:
            return 0
        updates = await asyncio.gather(*(one(i, k) for i, k in rows))
        await session.execute(update(ImageRow), updates)
        await session.commit()
    return len(rows)


async def backfill(
    db: Database,
    storage: Storage,
    settings: Settings,
    retry_failed: bool = False,
    progress: Callable[[str], None] = lambda _: None,
) -> Report:
    """Drain the queue. Safe to re-run, to interrupt and to run next to the app."""
    async with db.sessions() as session:
        if retry_failed:
            await session.execute(
                update(ImageRow)
                .where(ImageRow.thumbnail_status == "failed")
                .values(thumbnail_status="pending")
            )
            await session.commit()
        total = (
            await session.scalar(
                select(func.count()).where(ImageRow.thumbnail_status == "pending")
            )
            or 0
        )
    progress(f"{total} images without a thumbnail")
    report = Report()
    while await generate_batch(db, storage, settings, report):
        progress(
            f"{report.ready + report.failed}/{total} processed"
            f" ({report.ready} ready, {report.failed} failed)"
        )
    return report


def _parse(argv: list[str] | None) -> argparse.Namespace:  # pragma: no cover
    parser = argparse.ArgumentParser(
        description="Generate thumbnails for images that do not have one yet."
    )
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="also retry images whose earlier attempt failed",
    )
    parser.add_argument(
        "--batch", type=int, help="images per batch (default: FREEFLOW_THUMBNAIL_BATCH)"
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> Report:  # pragma: no cover - needs real S3
    s = Settings()
    if args.batch:
        s.thumbnail_batch = args.batch
    db = Database(s.database_url)
    try:
        storage = S3Storage(
            s.s3_endpoint,
            s.s3_access_key,
            s.s3_secret_key,
            s.s3_bucket,
            s.s3_public_endpoint,
            s.s3_region,
        )
        return await backfill(
            db, storage, s, args.retry_failed, lambda m: print(m, flush=True)
        )
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> None:  # pragma: no cover
    report = asyncio.run(_run(_parse(argv)))
    print(f"done: {report.ready} ready, {report.failed} failed")
    for image_id, key, why in report.failures:
        print(f"  failed image {image_id} ({key}): {why}")


if __name__ == "__main__":  # pragma: no cover
    main()
