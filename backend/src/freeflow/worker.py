"""The version-building worker: ``python -m freeflow.worker``.

Builds one dataset version at a time from its frozen sources (see
``docs/architecture.md``). Memory stays flat: sources are processed one by one,
every blocking step (S3, decode, augment, encode) runs in a thread, and the
database is written once per batch of ``worker_batch_size`` sources with a fixed
number of statements (array ``unnest``), never row by row.

A build is resumable: a batch commits all outputs of its sources atomically, so
after a crash or a graceful stop the next attempt continues after the last
committed source. Object keys are deterministic (``versions/<id>/<source>-<copy>``)
and the outputs are deterministic, so re-uploading after a crash is harmless.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import socket
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import Float, Integer, String, bindparam, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow import version_jobs
from freeflow.config import Settings
from freeflow.db import (
    Database,
    DatasetVersion,
    VersionClass,
    VersionImage,
    VersionSource,
)
from freeflow.domain.imaging import ImageRejectedError
from freeflow.domain.version_config import VersionConfig
from freeflow.domain.versions import PartnerCache, SourceImage, build_outputs
from freeflow.storage import S3Storage, Storage
from freeflow.version_jobs import ClaimedJob, Outcome

log = logging.getLogger("freeflow.worker")


class LeaseLostError(Exception):
    """Another worker owns the job now (or the version was deleted): stop quietly."""


class _StopRequestedError(Exception):
    """A graceful shutdown was requested between two batches."""


class _RejectedError(Exception):
    """A source cannot be processed and never will: fail the version, no retry."""


@dataclass(frozen=True, slots=True)
class _Source:
    id: int
    image_id: int
    split: str
    filename: str
    storage_key: str
    content_type: str
    boxes: list[list[float]]


@dataclass(frozen=True, slots=True)
class _Output:
    """One stored output image (no pixels: those are already in S3)."""

    source_id: int
    split: str
    origin: str
    filename: str
    key: str
    content_type: str
    width: int
    height: int
    content_hash: str
    augmentation: dict[str, Any] | None
    boxes: list[tuple[int, float, float, float, float]]


_SOURCE_COLUMNS = (
    VersionSource.id,
    VersionSource.source_image_id,
    VersionSource.split,
    VersionSource.filename,
    VersionSource.storage_key,
    VersionSource.content_type,
    VersionSource.boxes,
)


def _as_source(row: Any) -> _Source:
    return _Source(*row)


def _key_extension(content_type: str) -> str:
    sub = content_type.partition("/")[2]
    if sub == "jpeg":
        return "jpg"
    return re.sub(r"[^a-z0-9]", "", sub.lower())[:10] or "bin"


# --- one source image -> stored outputs (runs in a worker thread) ---------------------


def _build_source(
    source: _Source,
    *,
    storage: Storage,
    config: VersionConfig,
    version_id: int,
    train_pool: Sequence[int],
    load: Any,
    max_pixels: int,
    partner_cache: PartnerCache,
) -> list[_Output]:
    seed = config.splits.seed or 0
    image = SourceImage(
        source.id,
        source.image_id,
        source.split,
        source.filename,
        source.content_type,
        [(int(b[0]), b[1], b[2], b[3], b[4]) for b in source.boxes],
        storage.get(source.storage_key),
    )
    outputs: list[_Output] = []
    for out in build_outputs(
        image, config, seed, train_pool, load, max_pixels, partner_cache
    ):
        key = (
            f"versions/{version_id}/{source.id}-{out.copy}"
            f".{_key_extension(out.content_type)}"
        )
        storage.put(key, out.data, out.content_type)
        outputs.append(
            _Output(
                source.id,
                source.split,
                out.origin,
                out.filename,
                key,
                out.content_type,
                out.width,
                out.height,
                out.sha256,
                out.augmentation,
                out.boxes,
            )
        )
    return outputs  # `out.data` is released with each iteration


# --- SQL -------------------------------------------------------------

_INSERT_IMAGES = text(
    "INSERT INTO version_images (version_id, source_id, split, origin, filename,"
    " storage_key, content_type, width, height, content_hash, augmentation)"
    " SELECT :vid, m.source_id, m.split, m.origin, m.filename, m.storage_key,"
    " m.content_type, m.width, m.height, m.content_hash, CAST(m.aug AS jsonb)"
    " FROM unnest(:source_ids, :splits, :origins, :filenames, :keys, :ctypes,"
    " :widths, :heights, :hashes, :augs) WITH ORDINALITY"
    " AS m(source_id, split, origin, filename, storage_key, content_type, width,"
    " height, content_hash, aug, n) ORDER BY m.n RETURNING id, storage_key"
).bindparams(
    bindparam("source_ids", type_=ARRAY(Integer)),
    bindparam("splits", type_=ARRAY(String)),
    bindparam("origins", type_=ARRAY(String)),
    bindparam("filenames", type_=ARRAY(String)),
    bindparam("keys", type_=ARRAY(String)),
    bindparam("ctypes", type_=ARRAY(String)),
    bindparam("widths", type_=ARRAY(Integer)),
    bindparam("heights", type_=ARRAY(Integer)),
    bindparam("hashes", type_=ARRAY(String)),
    bindparam("augs", type_=ARRAY(String)),
)
_INSERT_ANNOTATIONS = text(
    "INSERT INTO version_annotations (version_image_id, class_id, x, y, w, h)"
    " SELECT m.image_id, m.class_id, m.x, m.y, m.w, m.h"
    " FROM unnest(:image_ids, :class_ids, :xs, :ys, :ws, :hs) WITH ORDINALITY"
    " AS m(image_id, class_id, x, y, w, h, n) ORDER BY m.n"
).bindparams(
    bindparam("image_ids", type_=ARRAY(Integer)),
    bindparam("class_ids", type_=ARRAY(Integer)),
    bindparam("xs", type_=ARRAY(Float)),
    bindparam("ys", type_=ARRAY(Float)),
    bindparam("ws", type_=ARRAY(Float)),
    bindparam("hs", type_=ARRAY(Float)),
)


async def _write_batch(
    s: AsyncSession,
    job: ClaimedJob,
    class_ids: dict[int, int],
    outputs: list[_Output],
    progress_done: int,
) -> None:
    """Insert one batch's outputs and bump progress; fenced by the job lease."""
    if not await version_jobs.beat(s, job):
        raise LeaseLostError
    rows = (
        await s.execute(
            _INSERT_IMAGES,
            {
                "vid": job.version_id,
                "source_ids": [o.source_id for o in outputs],
                "splits": [o.split for o in outputs],
                "origins": [o.origin for o in outputs],
                "filenames": [o.filename for o in outputs],
                "keys": [o.key for o in outputs],
                "ctypes": [o.content_type for o in outputs],
                "widths": [o.width for o in outputs],
                "heights": [o.height for o in outputs],
                "hashes": [o.content_hash for o in outputs],
                "augs": [
                    json.dumps(o.augmentation) if o.augmentation else None
                    for o in outputs
                ],
            },
        )
    ).all()
    image_ids = {key: id_ for id_, key in rows}
    ann: dict[str, list[Any]] = defaultdict(list)
    for o in outputs:
        for pos, x, y, w, h in o.boxes:
            ann["image_ids"].append(image_ids[o.key])
            ann["class_ids"].append(class_ids[pos])
            ann["xs"].append(x)
            ann["ys"].append(y)
            ann["ws"].append(w)
            ann["hs"].append(h)
    if ann:
        await s.execute(_INSERT_ANNOTATIONS, dict(ann))
    await s.execute(
        text("UPDATE dataset_versions SET progress_done = :n WHERE id = :v"),
        {"n": progress_done, "v": job.version_id},
    )
    await s.commit()


async def _stats(s: AsyncSession, version_id: int) -> dict[str, Any]:
    """Counts shown in the API: per split, per origin and per class (3 queries)."""
    sources = dict(
        (
            await s.execute(
                select(VersionSource.split, func.count())
                .where(VersionSource.version_id == version_id)
                .group_by(VersionSource.split)
            )
        ).all()
    )
    outputs = (
        await s.execute(
            select(VersionImage.split, VersionImage.origin, func.count())
            .where(VersionImage.version_id == version_id)
            .group_by(VersionImage.split, VersionImage.origin)
        )
    ).all()
    classes = (
        await s.execute(
            text(
                "SELECT vc.name, count(va.id) FROM version_classes vc"
                " LEFT JOIN version_annotations va ON va.class_id = vc.id"
                " WHERE vc.version_id = :v GROUP BY vc.id, vc.name, vc.position"
                " ORDER BY vc.position"
            ),
            {"v": version_id},
        )
    ).all()
    by_split = {"train": 0, "val": 0, "test": 0}
    by_origin = {"original": 0, "augmented": 0, "mosaic": 0}
    for split, origin, n in outputs:
        by_split[split] += n
        by_origin[origin] += n
    return {
        "sources": {k: sources.get(k, 0) for k in by_split},
        "images": sum(by_split.values()),
        "by_split": by_split,
        "by_origin": by_origin,
        "annotations": sum(n for _, n in classes),
        "by_class": [{"name": name, "annotations": n} for name, n in classes],
    }


# --- the build -------------------------------------------------------


async def _heartbeat(
    db: Database, job: ClaimedJob, interval: float, lost: asyncio.Event
) -> None:
    """Keep the lease alive from its own connection while batches are busy."""
    while True:
        await asyncio.sleep(interval)
        try:
            async with db.sessions() as s:
                alive = await version_jobs.beat(s, job)
                await s.commit()
        except Exception:  # a database blip must not kill the build: try again
            log.warning("heartbeat for job %s failed", job.id, exc_info=True)
            continue
        if not alive:
            lost.set()
            return


async def _build(
    db: Database,
    storage: Storage,
    settings: Settings,
    job: ClaimedJob,
    stop: asyncio.Event,
    lost: asyncio.Event,
) -> None:
    loop = asyncio.get_running_loop()
    async with db.sessions() as s:
        version = await s.get(DatasetVersion, job.version_id)
        if version is None:
            raise LeaseLostError  # deleted while queued
        config = VersionConfig.model_validate(version.config)
        class_ids = {
            pos: id_
            for id_, pos in (
                await s.execute(
                    select(VersionClass.id, VersionClass.position).where(
                        VersionClass.version_id == job.version_id
                    )
                )
            ).all()
        }
        ids = (
            await s.execute(
                select(VersionSource.id, VersionSource.split)
                .where(VersionSource.version_id == job.version_id)
                .order_by(VersionSource.id)
            )
        ).all()
        # Batches commit in id order, so what is done is a prefix of the sources.
        last_done = (
            await s.scalar(
                select(func.max(VersionImage.source_id)).where(
                    VersionImage.version_id == job.version_id
                )
            )
            or 0
        )
        await s.commit()
        train_pool = [id_ for id_, split in ids if split == "train"]
        todo = [id_ for id_, _ in ids if id_ > last_done]
        done = len(ids) - len(todo)

        async def partner(source_id: int) -> _Source:
            async with db.sessions() as ps:
                row = (
                    await ps.execute(
                        select(*_SOURCE_COLUMNS).where(VersionSource.id == source_id)
                    )
                ).one()
            return _as_source(row)

        def load(source_id: int) -> SourceImage:
            """Mosaic partner (called from the build thread)."""
            src = asyncio.run_coroutine_threadsafe(partner(source_id), loop).result()
            return SourceImage(
                src.id,
                src.image_id,
                src.split,
                src.filename,
                src.content_type,
                [(int(b[0]), b[1], b[2], b[3], b[4]) for b in src.boxes],
                storage.get(src.storage_key),
            )

        partner_cache = PartnerCache(settings.version_partner_cache_bytes)
        step = settings.worker_batch_size
        for i in range(0, len(todo), step):
            if stop.is_set():
                raise _StopRequestedError
            rows = (
                await s.execute(
                    select(*_SOURCE_COLUMNS)
                    .where(VersionSource.id.in_(todo[i : i + step]))
                    .order_by(VersionSource.id)
                )
            ).all()
            await s.commit()  # no transaction held open while we crunch pixels
            outputs: list[_Output] = []
            for row in rows:
                if lost.is_set():  # do not burn a batch's work on a lost lease
                    raise LeaseLostError
                source = _as_source(row)
                try:
                    outputs += await asyncio.to_thread(
                        _build_source,
                        source,
                        storage=storage,
                        config=config,
                        version_id=job.version_id,
                        train_pool=train_pool,
                        load=load,
                        max_pixels=settings.version_max_source_pixels,
                        partner_cache=partner_cache,
                    )
                except ImageRejectedError as e:
                    raise _RejectedError(f"{source.filename}: {e}") from e
            done += len(rows)
            await _write_batch(s, job, class_ids, outputs, done)
        # Also reached with nothing left to do: a crash after the last batch.
        stats = await _stats(s, job.version_id)
        if not await version_jobs.finish(s, job, stats):
            raise LeaseLostError
        await s.commit()


async def discard_outputs(db: Database, storage: Storage, version_id: int) -> None:
    """Remove everything a failed build left behind (objects first, then rows)."""
    await asyncio.to_thread(storage.delete_prefix, f"versions/{version_id}/")
    async with db.sessions() as s:
        await s.execute(
            text("DELETE FROM version_images WHERE version_id = :v"), {"v": version_id}
        )
        await s.commit()


async def process(
    db: Database,
    storage: Storage,
    settings: Settings,
    job: ClaimedJob,
    stop: asyncio.Event | None = None,
) -> Outcome:
    """Run one claimed job to completion, retry, failure or graceful release."""
    stop = stop or asyncio.Event()
    lost = asyncio.Event()
    beater = asyncio.create_task(
        _heartbeat(db, job, settings.job_heartbeat_seconds, lost)
    )
    try:
        await _build(db, storage, settings, job, stop, lost)
        return "done"
    except LeaseLostError:
        log.warning("job %s: lease lost, abandoning", job.id)
        return "lost"
    except _StopRequestedError:
        return await version_jobs.release(db, job)
    except _RejectedError as e:
        message = str(e)
        outcome = await version_jobs.fail_or_retry(
            db, job, message, message, permanent=True, backoff=0
        )
    except Exception as e:
        log.exception("job %s failed (attempt %s)", job.id, job.attempts)
        outcome = await version_jobs.fail_or_retry(
            db,
            job,
            f"{type(e).__name__}: {e}",
            f"build failed after {job.attempts} attempt(s): {type(e).__name__}",
            permanent=False,
            backoff=settings.job_retry_backoff_seconds,
        )
    finally:
        beater.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beater
    if outcome == "failed":
        await discard_outputs(db, storage, job.version_id)
    return outcome


async def run_once(
    db: Database,
    storage: Storage,
    settings: Settings,
    worker_id: str,
    stop: asyncio.Event | None = None,
) -> Outcome | None:
    """Reap dead jobs, claim one and process it. ``None`` when there was nothing."""
    for version_id in await version_jobs.reap(db, settings.job_visibility_seconds):
        await discard_outputs(db, storage, version_id)
    job = await version_jobs.claim(db, worker_id, settings.job_visibility_seconds)
    if job is None:
        return None
    return await process(db, storage, settings, job, stop)


# --- entry point -----------------------------------------------------


async def _keep_alive_file(path: Path) -> None:  # pragma: no cover - process plumbing
    """Touch a file every few seconds: proof for the healthcheck the loop is alive."""
    while True:
        await asyncio.to_thread(path.touch)
        await asyncio.sleep(5)


async def run(settings: Settings) -> None:  # pragma: no cover - process plumbing
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    db = Database(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle,
    )
    storage = S3Storage(
        settings.s3_endpoint,
        settings.s3_access_key,
        settings.s3_secret_key,
        settings.s3_bucket,
        region=settings.s3_region,  # the worker signs no URLs, so no public endpoint
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    alive = asyncio.create_task(_keep_alive_file(Path(settings.worker_alive_file)))
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    log.info("worker %s started", worker_id)
    try:
        while not stop.is_set():
            try:
                outcome = await run_once(db, storage, settings, worker_id, stop)
            except Exception:  # the database is down, say: wait and look again
                log.exception("worker loop error")
                outcome = None
            if outcome is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), settings.worker_poll_seconds)
    finally:
        alive.cancel()
        await db.dispose()
        log.info("worker %s stopped", worker_id)


def main() -> None:  # pragma: no cover - process plumbing
    asyncio.run(run(Settings()))


if __name__ == "__main__":  # pragma: no cover
    main()
