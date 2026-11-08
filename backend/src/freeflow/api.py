from __future__ import annotations

import io
import zipfile
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from freeflow import schemas
from freeflow.db import AnnotationRow, ImageRow, LabelClass, Project, User
from freeflow.domain.export import (
    AnnotatedImage,
    Annotation,
    to_coco,
    to_voc_xml,
    to_yolo_txt,
)
from freeflow.domain.geometry import Box
from freeflow.security import hash_password, make_token, read_token, verify_password
from freeflow.storage import Storage

router = APIRouter()


def stem(name: str) -> str:
    return name.rsplit(".", 1)[0]


PALETTE = [
    "#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4",
    "#42d4f4", "#f032e6", "#bfef45", "#fabed4", "#469990",
]  # fmt: skip


async def get_session(request: Request) -> AsyncSession:  # type: ignore[misc]
    async with request.app.state.db.sessions() as s:
        yield s


Session = Annotated[AsyncSession, Depends(get_session)]


def get_storage(request: Request) -> Storage:
    storage: Storage = request.app.state.storage
    return storage


Store = Annotated[Storage, Depends(get_storage)]


async def current_user(request: Request, session: Session) -> User:
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
    settings = request.app.state.settings
    uid = read_token(token, settings.jwt_secret)
    user = await session.get(User, uid) if uid is not None else None
    if user is None:
        raise HTTPException(401, "invalid or missing token")
    return user


CurrentUser = Annotated[User, Depends(current_user)]


# --- auth -----------------------------------------------------------------


@router.post("/auth/register", status_code=201, response_model=schemas.UserOut)
async def register(body: schemas.Credentials, session: Session) -> User:
    user = User(email=body.email.lower(), password_hash=hash_password(body.password))
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        raise HTTPException(409, "email already registered") from None
    return user


@router.post("/auth/login", response_model=schemas.TokenOut)
async def login(
    body: schemas.Credentials, session: Session, request: Request
) -> schemas.TokenOut:
    user = await session.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "invalid credentials")
    s = request.app.state.settings
    return schemas.TokenOut(
        access_token=make_token(user.id, s.jwt_secret, s.jwt_expire_minutes)
    )


@router.get("/auth/me", response_model=schemas.UserOut)
async def me(user: CurrentUser) -> User:
    return user


# --- ownership helpers ------------------------------------------------------


async def owned_project(session: AsyncSession, user: User, project_id: int) -> Project:
    project = await session.scalar(
        select(Project).where(Project.id == project_id, Project.owner_id == user.id)
    )
    if project is None:
        raise HTTPException(404, "project not found")
    return project


async def owned_image(session: AsyncSession, user: User, image_id: int) -> ImageRow:
    image = await session.scalar(
        select(ImageRow)
        .join(Project, Project.id == ImageRow.project_id)
        .where(ImageRow.id == image_id, Project.owner_id == user.id)
        .options(selectinload(ImageRow.annotations))
    )
    if image is None:
        raise HTTPException(404, "image not found")
    return image


# --- projects & classes -------------------------------------------------------


@router.post("/projects", status_code=201, response_model=schemas.ProjectOut)
async def create_project(
    body: schemas.ProjectIn, user: CurrentUser, session: Session
) -> Project:
    project = Project(owner_id=user.id, name=body.name)
    session.add(project)
    await session.commit()
    return project


@router.get("/projects", response_model=list[schemas.ProjectOut])
async def list_projects(user: CurrentUser, session: Session) -> list[Project]:
    rows = await session.scalars(
        select(Project).where(Project.owner_id == user.id).order_by(Project.id)
    )
    return list(rows)


async def project_classes(session: AsyncSession, project_id: int) -> list[LabelClass]:
    rows = await session.scalars(
        select(LabelClass)
        .where(LabelClass.project_id == project_id)
        .order_by(LabelClass.position)
    )
    return list(rows)


@router.get("/projects/{project_id}/classes", response_model=list[schemas.ClassOut])
async def list_classes(
    project_id: int, user: CurrentUser, session: Session
) -> list[LabelClass]:
    await owned_project(session, user, project_id)
    return await project_classes(session, project_id)


@router.post(
    "/projects/{project_id}/classes", status_code=201, response_model=schemas.ClassOut
)
async def create_class(
    project_id: int, body: schemas.ClassIn, user: CurrentUser, session: Session
) -> LabelClass:
    await owned_project(session, user, project_id)
    existing = await project_classes(session, project_id)
    position = len(existing)
    cls = LabelClass(
        project_id=project_id,
        name=body.name,
        color=body.color or PALETTE[position % len(PALETTE)],
        position=position,
    )
    session.add(cls)
    try:
        await session.commit()
    except IntegrityError:
        raise HTTPException(409, "class already exists") from None
    return cls


@router.delete("/projects/{project_id}/classes/{class_id}", status_code=204)
async def delete_class(
    project_id: int, class_id: int, user: CurrentUser, session: Session
) -> Response:
    await owned_project(session, user, project_id)
    classes = await project_classes(session, project_id)
    target = next((c for c in classes if c.id == class_id), None)
    if target is None:
        raise HTTPException(404, "class not found")
    await session.delete(target)
    for i, c in enumerate(c for c in classes if c.id != class_id):
        c.position = i
    await session.commit()
    return Response(status_code=204)


# --- images ---------------------------------------------------------------------


@router.post(
    "/projects/{project_id}/images",
    status_code=201,
    response_model=list[schemas.ImageOut],
)
async def upload_images(
    project_id: int,
    files: list[UploadFile],
    user: CurrentUser,
    session: Session,
    storage: Store,
) -> list[schemas.ImageOut]:
    await owned_project(session, user, project_id)
    rows: list[tuple[ImageRow, bytes]] = []
    for f in files:
        data = await f.read()
        try:
            with Image.open(io.BytesIO(data)) as im:
                width, height = im.size
                fmt = (im.format or "").lower()
        except UnidentifiedImageError:
            raise HTTPException(400, f"{f.filename} is not a valid image") from None
        row = ImageRow(
            project_id=project_id,
            filename=f.filename or "image",
            storage_key="",
            content_type=f"image/{fmt}",
            width=width,
            height=height,
        )
        rows.append((row, data))
    session.add_all(r for r, _ in rows)
    await session.flush()
    for row, data in rows:
        row.storage_key = f"projects/{project_id}/images/{row.id}"
        storage.put(row.storage_key, data, row.content_type)
    await session.commit()
    return [
        schemas.ImageOut(id=r.id, filename=r.filename, width=r.width, height=r.height)
        for r, _ in rows
    ]


@router.get("/projects/{project_id}/images", response_model=list[schemas.ImageOut])
async def list_images(
    project_id: int, user: CurrentUser, session: Session
) -> list[schemas.ImageOut]:
    await owned_project(session, user, project_id)
    counts = (
        select(AnnotationRow.image_id, func.count().label("n"))
        .group_by(AnnotationRow.image_id)
        .subquery()
    )
    result = await session.execute(
        select(ImageRow, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.image_id == ImageRow.id)
        .where(ImageRow.project_id == project_id)
        .order_by(ImageRow.id)
    )
    return [
        schemas.ImageOut(
            id=i.id,
            filename=i.filename,
            width=i.width,
            height=i.height,
            annotation_count=n,
        )
        for i, n in result.all()
    ]


@router.get("/images/{image_id}/content")
async def image_content(
    image_id: int, user: CurrentUser, session: Session, storage: Store
) -> Response:
    image = await owned_image(session, user, image_id)
    return Response(
        storage.get(image.storage_key),
        media_type=image.content_type,
        headers={"Cache-Control": "private, max-age=86400"},
    )


# --- annotations ------------------------------------------------------------------


@router.get(
    "/images/{image_id}/annotations", response_model=list[schemas.AnnotationOut]
)
async def get_annotations(
    image_id: int, user: CurrentUser, session: Session
) -> list[AnnotationRow]:
    image = await owned_image(session, user, image_id)
    return list(image.annotations)


@router.put(
    "/images/{image_id}/annotations", response_model=list[schemas.AnnotationOut]
)
async def replace_annotations(
    image_id: int,
    body: list[schemas.AnnotationIn],
    user: CurrentUser,
    session: Session,
) -> list[AnnotationRow]:
    image = await owned_image(session, user, image_id)
    valid = {c.id for c in await project_classes(session, image.project_id)}
    new: list[AnnotationRow] = []
    for a in body:
        if a.class_id not in valid:
            raise HTTPException(422, f"unknown class_id {a.class_id}")
        try:
            box = Box(a.x, a.y, a.w, a.h).clamp(image.width, image.height)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        new.append(
            AnnotationRow(class_id=a.class_id, x=box.x, y=box.y, w=box.w, h=box.h)
        )
    image.annotations = new
    await session.commit()
    return new


# --- export -------------------------------------------------------------------------


@router.get("/projects/{project_id}/export")
async def export_project(
    project_id: int,
    format: Literal["coco", "yolo", "voc"],
    user: CurrentUser,
    session: Session,
    storage: Store,
) -> Response:
    await owned_project(session, user, project_id)
    classes = await project_classes(session, project_id)
    names = {c.id: c.name for c in classes}
    class_names = [c.name for c in classes]
    rows = (
        await session.scalars(
            select(ImageRow)
            .where(ImageRow.project_id == project_id)
            .order_by(ImageRow.id)
            .options(selectinload(ImageRow.annotations))
        )
    ).all()
    images = [
        AnnotatedImage(
            r.filename,
            r.width,
            r.height,
            [
                Annotation(names[a.class_id], Box(a.x, a.y, a.w, a.h))
                for a in r.annotations
            ],
        )
        for r in rows
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for r in rows:
            z.writestr(f"images/{r.filename}", storage.get(r.storage_key))
        if format == "coco":
            z.writestr("annotations.json", to_coco(images, class_names))
        elif format == "yolo":
            z.writestr("classes.txt", "".join(f"{n}\n" for n in class_names))
            for img in images:
                z.writestr(
                    f"labels/{stem(img.file_name)}.txt", to_yolo_txt(img, class_names)
                )
        else:
            for img in images:
                z.writestr(f"annotations/{stem(img.file_name)}.xml", to_voc_xml(img))
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="export-{format}.zip"'},
    )
