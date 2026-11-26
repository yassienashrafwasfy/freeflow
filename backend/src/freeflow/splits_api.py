"""Train/val/test assignment of images (manual; ratios are applied per version)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import Integer, String, bindparam, func, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow import schemas
from freeflow import version_schemas as vs
from freeflow.api import (
    _CurrentUser,
    _Id,
    _owned_image,
    _owned_project,
    _responses,
    _Session,
)
from freeflow.db import ImageRow

router = APIRouter()

_ASSIGN = text(
    "UPDATE images SET split = m.split"
    " FROM unnest(:ids, :splits) AS m(id, split)"
    " WHERE images.id = m.id AND images.project_id = :project_id"
).bindparams(
    bindparam("ids", type_=ARRAY(Integer)),
    bindparam("splits", type_=ARRAY(String)),
)


async def split_counts(session: AsyncSession, project_id: int) -> vs.SplitCountsOut:
    rows = await session.execute(
        select(ImageRow.split, func.count())
        .where(ImageRow.project_id == project_id)
        .group_by(ImageRow.split)
    )
    counts = dict(rows.all())
    unassigned = counts.get(None, 0)
    train, val, test = (counts.get(s, 0) for s in ("train", "val", "test"))
    return vs.SplitCountsOut(
        train=train,
        val=val,
        test=test,
        unassigned=unassigned,
        total=train + val + test + unassigned,
    )


@router.put(
    "/images/{image_id}/split",
    response_model=vs.ImageSplitOut,
    tags=["splits"],
    summary="Assign an image to train, val or test (or clear it)",
    operation_id="set_image_split",
    responses=_responses(400, 401, 404),
)
async def set_image_split(
    image_id: _Id, body: vs.SplitIn, user: _CurrentUser, session: _Session
) -> vs.ImageSplitOut:
    image = await _owned_image(session, user, image_id)
    image.split = body.split
    await session.commit()
    return vs.ImageSplitOut(id=image.id, split=image.split)


@router.put(
    "/projects/{project_id}/splits",
    response_model=vs.SplitCountsOut,
    tags=["splits"],
    summary="Assign many images to splits in one request",
    operation_id="assign_splits",
    responses={
        **_responses(400, 401, 404),
        422: {
            "model": schemas.ValidationErrorOut | schemas.ErrorOut,
            "description": "Malformed body, or an image id listed more than once",
        },
    },
)
async def assign_splits(
    project_id: _Id,
    body: vs.SplitAssignmentIn,
    user: _CurrentUser,
    session: _Session,
) -> vs.SplitCountsOut:
    await _owned_project(session, user, project_id)
    ids: list[int] = []
    splits: list[str | None] = []
    for name in ("train", "val", "test", "unassigned"):
        group: list[int] = getattr(body, name)
        ids.extend(group)
        splits.extend([None if name == "unassigned" else name] * len(group))
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "an image id is listed more than once")
    if ids:
        result = await session.execute(
            _ASSIGN, {"ids": ids, "splits": splits, "project_id": project_id}
        )
        if result.rowcount != len(ids):  # type: ignore[attr-defined]
            await session.rollback()
            raise HTTPException(404, "image not found")
        await session.commit()
    return await split_counts(session, project_id)


@router.get(
    "/projects/{project_id}/splits",
    response_model=vs.SplitCountsOut,
    tags=["splits"],
    summary="Count a project's images per split",
    operation_id="get_split_counts",
    responses=_responses(401, 404),
)
async def get_split_counts(
    project_id: _Id, user: _CurrentUser, session: _Session
) -> vs.SplitCountsOut:
    await _owned_project(session, user, project_id)
    return await split_counts(session, project_id)
