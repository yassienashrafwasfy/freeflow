"""In-process background worker: thumbnails and abandoned-upload cleanup.

Started by the app's lifespan. It is a plain loop over database state (see
``thumbnails.py``), so nothing is lost when the process restarts and no broker is
needed. Endpoints call :meth:`BackgroundJobs.wake` after committing new images so
thumbnails appear within moments; otherwise the loop polls every
``jobs_poll_seconds``. Several replicas can run it concurrently (``SKIP LOCKED``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time

from freeflow.config import Settings
from freeflow.db import Database
from freeflow.maintenance import cleanup_uploads
from freeflow.storage import Storage
from freeflow.thumbnails import generate_batch

log = logging.getLogger(__name__)


class BackgroundJobs:
    def __init__(self, db: Database, storage: Storage, settings: Settings) -> None:
        self._db = db
        self._storage = storage
        self._settings = settings
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="freeflow-jobs")

    def wake(self) -> None:
        self._wake.set()

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        s = self._settings
        last_cleanup = float("-inf")
        while True:
            self._wake.clear()  # a wake() during the work below is not lost
            claimed = 0
            try:
                claimed = await generate_batch(self._db, self._storage, s)
                if time.monotonic() - last_cleanup >= s.cleanup_interval_seconds:
                    last_cleanup = time.monotonic()
                    await cleanup_uploads(self._db, self._storage, s.upload_ttl)
            except Exception:  # keep the loop alive; the next poll retries
                log.exception("background job failed")
            if not claimed:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), s.jobs_poll_seconds)
