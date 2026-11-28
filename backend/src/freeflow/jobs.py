"""Postgres-backed job queue.

A worker claims one row with ``FOR UPDATE SKIP LOCKED`` (so concurrent workers
never take the same job and never block each other), marks it running under a
fresh *claim token* and keeps a lease alive by heartbeating. A job that is
``running`` but has not heartbeated for ``visibility`` seconds is presumed dead
and is claimed again; ``attempts`` is raised at claim time, so a worker that is
killed outright (OOM) still counts and the job cannot loop forever.

Every write a worker makes on behalf of a job is *fenced*: it first re-checks
``locked_by = <token>`` in the same transaction (see :func:`beat`), so a worker
that lost its lease cannot commit anything after another worker took over.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import Integer, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow.db import Database

KIND_BUILD = "build_version"

Outcome = Literal["done", "failed", "retry", "lost", "released"]


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    id: int
    version_id: int
    token: str  # unique per claim; fences every write
    attempts: int  # including this one
    max_attempts: int


_REAP = text(
    "UPDATE jobs SET status = 'failed', finished_at = now(), last_error = :msg"
    " WHERE kind = :kind AND status = 'running'"
    " AND heartbeat_at < now() - make_interval(secs => CAST(:vis AS double precision))"
    " AND attempts >= max_attempts"
    " RETURNING version_id"
)
_FAIL_VERSIONS = text(
    "UPDATE dataset_versions SET status = 'failed', error = :msg, finished_at = now()"
    " WHERE id = ANY(:ids) AND status <> 'ready'"
).bindparams(bindparam("ids", type_=ARRAY(Integer)))
_CLAIM = text(
    "WITH next AS ("
    " SELECT id FROM jobs WHERE kind = :kind AND attempts < max_attempts AND ("
    "  (status = 'queued' AND run_after <= now())"
    "  OR (status = 'running' AND heartbeat_at <"
    "      now() - make_interval(secs => CAST(:vis AS double precision))))"
    " ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)"
    " UPDATE jobs SET status = 'running', attempts = attempts + 1,"
    " locked_by = :token, heartbeat_at = now(), run_after = now()"
    " FROM next WHERE jobs.id = next.id"
    " RETURNING jobs.id, jobs.version_id, jobs.attempts, jobs.max_attempts"
)
_BEAT = text(
    "UPDATE jobs SET heartbeat_at = now()"
    " WHERE id = :id AND locked_by = :token AND status = 'running' RETURNING 1"
)
_LOCK_OWN = text(
    "SELECT attempts, max_attempts FROM jobs"
    " WHERE id = :id AND locked_by = :token AND status = 'running' FOR UPDATE"
)


def _msg(text_: str) -> str:
    return text_[:2000]


async def enqueue(
    session: AsyncSession, version_id: int, max_attempts: int, kind: str = KIND_BUILD
) -> None:
    await session.execute(
        text(
            "INSERT INTO jobs (kind, version_id, status, attempts, max_attempts)"
            " VALUES (:kind, :v, 'queued', 0, :max)"
        ),
        {"kind": kind, "v": version_id, "max": max_attempts},
    )


async def reap(db: Database, visibility: float) -> list[int]:
    """Fail jobs whose lease expired with no attempts left; returns their versions."""
    message = "worker stopped responding and no retries were left"
    async with db.sessions() as s:
        result = await s.execute(
            _REAP, {"kind": KIND_BUILD, "vis": visibility, "msg": message}
        )
        version_ids = [r[0] for r in result.all()]
        if version_ids:
            await s.execute(_FAIL_VERSIONS, {"ids": version_ids, "msg": message})
        await s.commit()
    return version_ids


async def claim(db: Database, worker_id: str, visibility: float) -> ClaimedJob | None:
    token = f"{worker_id}:{secrets.token_hex(6)}"
    async with db.sessions() as s:
        row = (
            await s.execute(
                _CLAIM, {"kind": KIND_BUILD, "vis": visibility, "token": token}
            )
        ).first()
        if row is None:
            await s.rollback()
            return None
        await s.execute(
            text(
                "UPDATE dataset_versions SET status = 'running', error = NULL,"
                " started_at = COALESCE(started_at, now()) WHERE id = :v"
            ),
            {"v": row.version_id},
        )
        await s.commit()
    return ClaimedJob(row.id, row.version_id, token, row.attempts, row.max_attempts)


async def beat(session: AsyncSession, job: ClaimedJob) -> bool:
    """Extend the lease. False when this worker no longer holds the job (fencing)."""
    result = await session.execute(_BEAT, {"id": job.id, "token": job.token})
    return result.first() is not None


async def finish(session: AsyncSession, job: ClaimedJob, stats: dict[str, Any]) -> bool:
    """Mark job done and version ready (same transaction as the last batch)."""
    if not await beat(session, job):
        return False
    await session.execute(
        text("UPDATE jobs SET status = 'done', finished_at = now() WHERE id = :id"),
        {"id": job.id},
    )
    await session.execute(
        text(
            "UPDATE dataset_versions SET status = 'ready', error = NULL,"
            " stats = CAST(:stats AS jsonb), progress_done = progress_total,"
            " finished_at = now() WHERE id = :v"
        ),
        {"stats": json.dumps(stats), "v": job.version_id},
    )
    return True


async def fail_or_retry(
    db: Database,
    job: ClaimedJob,
    error: str,
    public: str,
    *,
    permanent: bool,
    backoff: float,
) -> Outcome:
    """After an error: queue a retry with backoff, or fail the job and its version.

    ``error`` (full detail) goes to the job row, ``public`` to the version, which
    its owner can read. Returns ``"lost"`` when this worker no longer owns the job.
    """
    async with db.sessions() as s:
        row = (await s.execute(_LOCK_OWN, {"id": job.id, "token": job.token})).first()
        if row is None:
            await s.rollback()
            return "lost"
        final = permanent or row.attempts >= row.max_attempts
        if final:
            await s.execute(
                text(
                    "UPDATE jobs SET status = 'failed', finished_at = now(),"
                    " last_error = :err WHERE id = :id"
                ),
                {"id": job.id, "err": _msg(error)},
            )
            await s.execute(
                _FAIL_VERSIONS, {"ids": [job.version_id], "msg": _msg(public)}
            )
        else:
            await s.execute(
                text(
                    "UPDATE jobs SET status = 'queued', locked_by = NULL,"
                    " heartbeat_at = NULL, last_error = :err,"
                    " run_after = now() + make_interval(secs =>"
                    "   CAST(:delay AS double precision)) WHERE id = :id"
                ),
                {"id": job.id, "err": _msg(error), "delay": backoff * row.attempts},
            )
            await s.execute(
                text("UPDATE dataset_versions SET status = 'pending' WHERE id = :v"),
                {"v": job.version_id},
            )
        await s.commit()
    return "failed" if final else "retry"


async def release(db: Database, job: ClaimedJob) -> Outcome:
    """Give the job back untouched (graceful shutdown): the attempt does not count."""
    async with db.sessions() as s:
        result = await s.execute(
            text(
                "UPDATE jobs SET status = 'queued', attempts = attempts - 1,"
                " locked_by = NULL, heartbeat_at = NULL, run_after = now()"
                " WHERE id = :id AND locked_by = :token AND status = 'running'"
                " RETURNING 1"
            ),
            {"id": job.id, "token": job.token},
        )
        if result.first() is None:
            await s.rollback()
            return "lost"
        await s.execute(
            text("UPDATE dataset_versions SET status = 'pending' WHERE id = :v"),
            {"v": job.version_id},
        )
        await s.commit()
    return "released"
