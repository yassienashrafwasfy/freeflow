"""Garbage collection of upload sessions (``image_uploads``).

A presigned upload that was never completed leaves a pending row and maybe an object
in the bucket. After ``upload_ttl`` seconds :func:`cleanup_uploads` deletes such rows
and their objects. Rows that did finish (ready/duplicate/failed) are kept for the same
period so a retried ``complete`` still gets its recorded answer, then dropped; the
object of a ready row belongs to its image and is never touched.

The background worker runs this periodically; ``python -m freeflow.maintenance``
(``scripts/cleanup-uploads.sh``) runs it on demand.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, select

from freeflow.config import Settings
from freeflow.db import Database, ImageUpload
from freeflow.storage import S3Storage, Storage

log = logging.getLogger(__name__)
DEFAULT_BATCH = 200


@dataclass(slots=True)
class CleanupReport:
    sessions: int = 0  # rows removed
    objects: int = 0  # objects deleted from storage


async def cleanup_uploads(
    db: Database, storage: Storage, older_than: int, batch: int = DEFAULT_BATCH
) -> CleanupReport:
    """Remove upload sessions created more than ``older_than`` seconds ago."""
    report = CleanupReport()
    while True:
        async with db.sessions() as session:
            rows = (
                await session.execute(
                    select(ImageUpload.id, ImageUpload.storage_key, ImageUpload.state)
                    .where(
                        ImageUpload.created_at
                        < func.now() - timedelta(seconds=older_than)
                    )
                    .order_by(ImageUpload.created_at, ImageUpload.id)
                    .limit(batch)
                    # a concurrent ``complete`` keeps its rows until it commits
                    .with_for_update(skip_locked=True)
                )
            ).all()
            if not rows:
                return report
            orphans = [key for _, key, state in rows if state != "ready"]
            if orphans:
                await asyncio.to_thread(storage.delete, orphans)
            await session.execute(
                delete(ImageUpload).where(ImageUpload.id.in_([r[0] for r in rows]))
            )
            await session.commit()
            report.sessions += len(rows)
            report.objects += len(orphans)


def _parse(argv: list[str] | None) -> argparse.Namespace:  # pragma: no cover
    parser = argparse.ArgumentParser(
        description="Delete abandoned upload sessions and their objects."
    )
    parser.add_argument(
        "--older-than",
        type=int,
        help="age in seconds (default: FREEFLOW_UPLOAD_TTL); 0 also removes uploads"
        " that are still in flight",
    )
    return parser.parse_args(argv)


async def _run(older_than: int | None) -> CleanupReport:  # pragma: no cover
    s = Settings()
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
        ttl = s.upload_ttl if older_than is None else older_than
        return await cleanup_uploads(db, storage, ttl)
    finally:
        await db.dispose()


def main(argv: list[str] | None = None) -> None:  # pragma: no cover
    report = asyncio.run(_run(_parse(argv).older_than))
    print(f"done: removed {report.sessions} upload sessions, {report.objects} objects")


if __name__ == "__main__":  # pragma: no cover
    main()
