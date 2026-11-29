"""Dataset versions: create (async build), inspect, delete.

Creating a version freezes the project in one REPEATABLE READ transaction: the
classes, every image with its boxes, and the final train/val/test assignment.
A worker then builds the outputs from that snapshot, so later edits to the live
project never change a version.
"""

from __future__ import annotations

import asyncio
import secrets
from collections import defaultdict
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import BigInteger, Integer, String, bindparam, cast, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow import schemas, version_jobs
from freeflow import version_schemas as vs
from freeflow.api import (
    _CurrentUser,
    _Id,
    _owned_project,
    _responses,
    _Session,
    _Store,
)
from freeflow.config import Settings
from freeflow.db import (
    DatasetVersion,
    ImageRow,
    LabelClass,
    Project,
    User,
    VersionAnnotation,
    VersionClass,
    VersionImage,
    VersionSource,
)
from freeflow.domain.export import (
    Annotation,
    stream_zip,
    version_entries,
)
from freeflow.domain.export import (
    VersionImage as ExportImage,
)
from freeflow.domain.geometry import Box
from freeflow.domain.splits import SplitItem, assign_splits
from freeflow.domain.version_config import SEED_MAX, VersionConfig

router = APIRouter()

_ACTIVE = ("pending", "running")
_ZIP = {"schema": {"type": "string", "format": "binary"}}


def _error(code: int, description: str) -> dict[int | str, dict[str, Any]]:
    return {code: {"model": schemas.ErrorOut, "description": description}}


_CONFIG_422: dict[int | str, dict[str, Any]] = {
    422: {
        "model": schemas.ValidationErrorOut | schemas.ErrorOut,
        "description": "Invalid config, or the project exceeds a configured limit",
    }
}

# Per image: its split, the position of its rarest class (the stratum) and its size.
_STRATA = text(
    "WITH class_counts AS ("
    " SELECT a.class_id, count(*) AS n FROM annotations a"
    " JOIN images i ON i.id = a.image_id WHERE i.project_id = :p"
    " GROUP BY a.class_id)"
    " SELECT i.id, i.split,"
    " (SELECT lc.position FROM annotations a"
    "  JOIN class_counts cc ON cc.class_id = a.class_id"
    "  JOIN label_classes lc ON lc.id = a.class_id"
    "  WHERE a.image_id = i.id ORDER BY cc.n, lc.position LIMIT 1) AS stratum,"
    " CAST(i.width AS bigint) * i.height AS pixels"
    " FROM images i WHERE i.project_id = :p ORDER BY i.id"
)
_FREEZE_SOURCES = text(
    "INSERT INTO version_sources (version_id, source_image_id, split, filename,"
    " storage_key, content_type, width, height, boxes)"
    " SELECT :vid, i.id, m.split, i.filename, i.storage_key, i.content_type,"
    " i.width, i.height,"
    " COALESCE((SELECT jsonb_agg(jsonb_build_array(lc.position, a.x, a.y, a.w, a.h)"
    "  ORDER BY a.id) FROM annotations a JOIN label_classes lc ON lc.id = a.class_id"
    "  WHERE a.image_id = i.id), CAST('[]' AS jsonb))"
    " FROM images i JOIN unnest(:ids, :splits) WITH ORDINALITY AS m(id, split, n)"
    " ON m.id = i.id WHERE i.project_id = :p ORDER BY i.id"
).bindparams(
    bindparam("ids", type_=ARRAY(Integer)), bindparam("splits", type_=ARRAY(String))
)


async def _owned_version(
    session: AsyncSession, user: User, version_id: int
) -> DatasetVersion:
    version = await session.scalar(
        select(DatasetVersion)
        .join(Project, Project.id == DatasetVersion.project_id)
        .where(DatasetVersion.id == version_id, Project.owner_id == user.id)
    )
    if version is None:
        raise HTTPException(404, "version not found")
    return version


def _check_resize(config: VersionConfig, settings: Settings) -> None:
    resize = config.preprocessing.resize
    limit = settings.version_max_target_side
    if resize is not None and max(resize.width, resize.height) > limit:
        raise HTTPException(422, f"resize width and height must be at most {limit}")


@router.post(
    "/projects/{project_id}/versions",
    status_code=202,
    response_model=vs.VersionOut,
    tags=["versions"],
    summary="Create a dataset version (built in the background)",
    description=(
        "Freezes the project's classes, images, boxes and train/val/test split "
        "(manual assignments are kept, the rest is filled by a seeded, "
        "class-stratified shuffle) and queues the build. Poll `GET /versions/{id}` "
        "until `status` is `ready`."
    ),
    operation_id="create_version",
    responses={
        **_responses(400, 401, 404),
        **_error(409, "Too many versions of this project are still being built"),
        **_CONFIG_422,
    },
)
async def create_version(
    project_id: _Id,
    body: VersionConfig,
    request: Request,
    user: _CurrentUser,
    session: _Session,
) -> DatasetVersion:
    settings: Settings = request.app.state.settings
    await _owned_project(session, user, project_id)
    _check_resize(body, settings)
    # Cheap checks on live data first, so a doomed request burns no version number.
    active, total, biggest = (
        await session.execute(
            select(
                select(func.count())
                .where(
                    DatasetVersion.project_id == project_id,
                    DatasetVersion.status.in_(_ACTIVE),
                )
                .scalar_subquery(),
                func.count(),
                func.coalesce(
                    func.max(cast(ImageRow.width, BigInteger) * ImageRow.height), 0
                ),
            ).where(ImageRow.project_id == project_id)
        )
    ).one()
    if active >= settings.version_max_active_per_project:
        raise HTTPException(
            409, "too many versions of this project are still being built"
        )
    if total == 0:
        raise HTTPException(422, "the project has no images")
    if biggest > settings.version_max_source_pixels:
        raise HTTPException(
            422, f"an image exceeds {settings.version_max_source_pixels} pixels"
        )
    # The number is taken in its own short transaction: inside the snapshot below
    # two concurrent creates would collide on this row (serialization failure).
    number: int = (
        await session.execute(
            text(
                "UPDATE projects SET version_seq = version_seq + 1"
                " WHERE id = :p RETURNING version_seq"
            ),
            {"p": project_id},
        )
    ).scalar_one()
    await session.commit()

    # REPEATABLE READ: every read below sees one consistent state of the project.
    await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    classes = (
        await session.execute(
            select(LabelClass.name, LabelClass.color, LabelClass.position)
            .where(LabelClass.project_id == project_id)
            .order_by(LabelClass.position)
        )
    ).all()
    images = (await session.execute(_STRATA, {"p": project_id})).all()
    # (Images added or removed since the checks above only matter to the output
    # limit below; the worker re-checks every source's pixels as a backstop.)
    seed = (
        body.splits.seed
        if body.splits.seed is not None
        else secrets.randbelow(SEED_MAX + 1)
    )
    split_of = assign_splits(
        [SplitItem(r.id, r.split, r.stratum) for r in images],
        (body.splits.train, body.splits.val, body.splits.test),
        seed,
    )
    copies = body.augmentation.copies_per_image if body.augmentation else 0
    train = sum(1 for s in split_of.values() if s == "train")
    outputs = len(images) + train * copies
    if outputs > settings.version_max_output_images:
        raise HTTPException(
            422,
            f"this would build up to {outputs} images; "
            f"the limit is {settings.version_max_output_images}",
        )

    config = body.model_dump(mode="json")
    config["splits"]["seed"] = seed
    version = DatasetVersion(
        project_id=project_id,
        number=number,
        name=body.name,
        status="pending",
        config=config,
        progress_done=0,
        progress_total=len(images),
    )
    session.add(version)
    await session.flush()
    if classes:
        session.add_all(
            VersionClass(version_id=version.id, name=n, color=c, position=p)
            for n, c, p in classes
        )
    ids = [r.id for r in images]
    await session.execute(
        _FREEZE_SOURCES,
        {
            "vid": version.id,
            "p": project_id,
            "ids": ids,
            "splits": [split_of[i] for i in ids],
        },
    )
    await version_jobs.enqueue(session, version.id, settings.job_max_attempts)
    await session.commit()
    return version


@router.get(
    "/projects/{project_id}/versions",
    response_model=list[vs.VersionOut],
    tags=["versions"],
    summary="List a project's dataset versions, newest first",
    operation_id="list_versions",
    responses=_responses(401, 404),
)
async def list_versions(
    project_id: _Id, user: _CurrentUser, session: _Session
) -> list[DatasetVersion]:
    await _owned_project(session, user, project_id)
    rows = await session.scalars(
        select(DatasetVersion)
        .where(DatasetVersion.project_id == project_id)
        .order_by(DatasetVersion.number.desc())
    )
    return list(rows)


@router.get(
    "/versions/{version_id}",
    response_model=vs.VersionOut,
    tags=["versions"],
    summary="Get a dataset version (status, progress, frozen config, stats)",
    operation_id="get_version",
    responses=_responses(401, 404),
)
async def get_version(
    version_id: _Id, user: _CurrentUser, session: _Session
) -> DatasetVersion:
    return await _owned_version(session, user, version_id)


@router.delete(
    "/versions/{version_id}",
    status_code=204,
    tags=["versions"],
    summary="Delete a version and its stored images",
    operation_id="delete_version",
    responses={
        **_responses(401, 404),
        **_error(409, "The version is being built right now"),
    },
)
async def delete_version(
    request: Request,
    version_id: _Id,
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
) -> None:
    settings: Settings = request.app.state.settings
    await _owned_version(session, user, version_id)
    # Lock the job row: a worker cannot claim it while we decide (it skips locked rows).
    job = (
        await session.execute(
            text(
                "SELECT status = 'running' AND heartbeat_at >"
                " now() - make_interval(secs => CAST(:vis AS double precision))"
                " AS alive FROM jobs WHERE version_id = :v FOR UPDATE"
            ),
            {"v": version_id, "vis": settings.job_visibility_seconds},
        )
    ).first()
    if job is not None and job.alive:
        raise HTTPException(409, "the version is being built; try again when it ends")
    await asyncio.to_thread(storage.delete_prefix, f"versions/{version_id}/")
    await session.execute(
        text("DELETE FROM dataset_versions WHERE id = :v"), {"v": version_id}
    )
    await session.commit()


_Limit = Annotated[int, Query(ge=1, le=1000)]
_Offset = Annotated[int, Query(ge=0, le=schemas.INT32_MAX)]


@router.get(
    "/versions/{version_id}/images",
    response_model=vs.VersionImagePageOut,
    tags=["versions"],
    summary="Page through a ready version's images",
    operation_id="list_version_images",
    responses={
        **_responses(401, 404),
        **_error(409, "The version is not ready"),
    },
)
async def list_version_images(
    version_id: _Id,
    user: _CurrentUser,
    session: _Session,
    limit: _Limit = 100,
    offset: _Offset = 0,
    split: schemas.Split | None = None,
) -> vs.VersionImagePageOut:
    version = await _owned_version(session, user, version_id)
    if version.status != "ready":
        raise HTTPException(409, f"the version is {version.status}, not ready")
    where = [VersionImage.version_id == version_id]
    if split is not None:
        where.append(VersionImage.split == split)
    total = await session.scalar(select(func.count()).where(*where)) or 0
    n_annotations = (
        select(func.count())
        .where(VersionAnnotation.version_image_id == VersionImage.id)
        .scalar_subquery()
    )
    rows = await session.execute(
        select(
            VersionImage.id,
            VersionSource.source_image_id,
            VersionImage.filename,
            VersionImage.split,
            VersionImage.origin,
            VersionImage.width,
            VersionImage.height,
            n_annotations,
        )
        .join(VersionSource, VersionSource.id == VersionImage.source_id)
        .where(*where)
        .order_by(VersionImage.id)
        .limit(limit)
        .offset(offset)
    )
    return vs.VersionImagePageOut(
        items=[
            vs.VersionImageOut(
                id=i,
                source_image_id=src,
                filename=name,
                split=sp,
                origin=origin,
                width=w,
                height=h,
                annotation_count=n,
            )
            for i, src, name, sp, origin, w, h, n in rows.all()
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/versions/{version_id}/export",
    tags=["export"],
    summary="Export a ready version as a COCO, YOLO or VOC zip (split folders)",
    description=(
        "Reproducible: a version never changes, so the same version always gives the "
        "same archive. Unlike `GET /projects/{id}/export`, which exports the live, "
        "still-changing project, this one is safe to cite in an experiment."
    ),
    operation_id="export_version",
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "Zip archive (streamed) with one folder per non-empty split",
            "content": {"application/zip": _ZIP},
            "headers": {
                "Content-Disposition": {
                    "description": "attachment; filename=version-<number>-<format>.zip",
                    "schema": {"type": "string"},
                }
            },
        },
        **_responses(401, 404),
        **_error(409, "The version is not ready"),
    },
)
async def export_version(
    version_id: _Id,
    format: Literal["coco", "yolo", "voc"],
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
) -> StreamingResponse:
    version = await _owned_version(session, user, version_id)
    if version.status != "ready":
        raise HTTPException(409, f"the version is {version.status}, not ready")
    classes = (
        await session.execute(
            select(VersionClass.name)
            .where(VersionClass.version_id == version_id)
            .order_by(VersionClass.position)
        )
    ).scalars()
    class_names = list(classes)
    # Metadata only (a few numbers per image and box); image bytes are streamed.
    by_image: defaultdict[int, list[Annotation]] = defaultdict(list)
    ann_rows = await session.execute(
        select(
            VersionAnnotation.version_image_id,
            VersionClass.name,
            VersionAnnotation.x,
            VersionAnnotation.y,
            VersionAnnotation.w,
            VersionAnnotation.h,
        )
        .join(VersionClass, VersionClass.id == VersionAnnotation.class_id)
        .join(VersionImage, VersionImage.id == VersionAnnotation.version_image_id)
        .where(VersionImage.version_id == version_id)
        .order_by(VersionAnnotation.version_image_id, VersionAnnotation.id)
    )
    for image_id, name, x, y, w, h in ann_rows:
        by_image[image_id].append(Annotation(name, Box(x, y, w, h)))
    rows = await session.execute(
        select(
            VersionImage.id,
            VersionImage.split,
            VersionImage.filename,
            VersionImage.storage_key,
            VersionImage.width,
            VersionImage.height,
        )
        .where(VersionImage.version_id == version_id)
        .order_by(VersionImage.id)
    )
    images = [
        ExportImage(split, name, key, w, h, by_image[id_])
        for id_, split, name, key, w, h in rows
    ]
    chunks = stream_zip(version_entries(format, images, class_names), storage.get)
    return StreamingResponse(
        chunks,
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="version-{version.number}-{format}.zip"'
            )
        },
    )
