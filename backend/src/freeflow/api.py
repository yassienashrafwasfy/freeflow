from __future__ import annotations

import asyncio
import io
import uuid
import zipfile
from collections import defaultdict
from collections.abc import Sequence
from hashlib import sha256
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Path,
    Request,
    Response,
    Security,
    UploadFile,
)
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from PIL import Image, UnidentifiedImageError
from sqlalchemy import String, any_, bindparam, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow import schemas
from freeflow.db import AnnotationRow, ImageRow, LabelClass, Project, User
from freeflow.domain.archive import Archive, ArchiveError, ArchiveTooLargeError, Limits
from freeflow.domain.dataset import (
    ImportPlan,
    ImportRejected,
    PlannedImage,
    plan_import,
)
from freeflow.domain.export import (
    AnnotatedImage,
    Annotation,
    stem,
    to_coco,
    to_voc_xml,
    to_yolo_txt,
    unique_names,
)
from freeflow.domain.geometry import Box
from freeflow.domain.importers import Problems
from freeflow.security import hash_password, make_token, read_token, verify_password
from freeflow.storage import Storage

router = APIRouter()

# Primary keys are int32: larger path ids can never exist (and overflow asyncpg).
_Id = Annotated[int, Path(ge=1, le=schemas.INT32_MAX)]


def _probe_image(data: bytes) -> tuple[int, int, str, str]:
    """Width, height, lowercase format and hex SHA-256 (runs in a worker thread)."""
    with Image.open(io.BytesIO(data)) as im:
        return (
            im.size[0],
            im.size[1],
            (im.format or "").lower(),
            sha256(data).hexdigest(),
        )


_PALETTE = [
    "#e6194b", "#3cb44b", "#4363d8", "#f58231", "#911eb4",
    "#42d4f4", "#f032e6", "#bfef45", "#fabed4", "#469990",
]  # fmt: skip


async def _get_session(request: Request) -> AsyncSession:  # type: ignore[misc]
    async with request.app.state.db.sessions() as s:
        yield s


_Session = Annotated[AsyncSession, Depends(_get_session)]


def _get_storage(request: Request) -> Storage:
    storage: Storage = request.app.state.storage
    return storage


_Store = Annotated[Storage, Depends(_get_storage)]


# auto_error=False: a missing/malformed header must yield our own 401 body.
_bearer = HTTPBearer(
    scheme_name="BearerAuth",
    bearerFormat="JWT",
    description="Access token from `POST /api/auth/login`.",
    auto_error=False,
)


def _responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI ``responses`` entries for the given error status codes."""
    return {c: {"model": schemas.ErrorOut, "description": _ERRORS[c]} for c in codes}


_ERRORS = {
    400: "Undecodable request body, or the upload is not a valid image or zip",
    401: "Missing, invalid or expired bearer token (or bad credentials)",
    404: "Resource does not exist or belongs to another user",
    409: "Conflicts with an existing resource",
    413: "Upload exceeds a configured size or entry limit",
}
_AUTHED = _responses(401)
_BINARY = {"schema": {"type": "string", "format": "binary"}}


async def current_user(
    request: Request,
    session: _Session,
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Security(_bearer)],
) -> User:
    # ``_bearer`` only feeds OpenAPI (Authorize lock); parsing stays strict:
    # exactly "Bearer <token>", case-sensitive, single space.
    header = request.headers.get("authorization", "")
    token = header.removeprefix("Bearer ") if header.startswith("Bearer ") else ""
    settings = request.app.state.settings
    uid = read_token(token, settings.jwt_secret)
    user = await session.get(User, uid) if uid is not None else None
    if user is None:
        raise HTTPException(401, "invalid or missing token")
    return user


_CurrentUser = Annotated[User, Depends(current_user)]


# --- auth -----------------------------------------------------------------


@router.post(
    "/auth/register",
    status_code=201,
    response_model=schemas.UserOut,
    tags=["auth"],
    summary="Register a new user",
    operation_id="register_user",
    responses=_responses(400, 409),
)
async def register(body: schemas.Credentials, session: _Session) -> User:
    # argon2 is deliberately slow (~100 ms): keep it off the event loop.
    hashed = await asyncio.to_thread(hash_password, body.password)
    user = User(email=body.email.lower(), password_hash=hashed)
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        raise HTTPException(409, "email already registered") from None
    return user


@router.post(
    "/auth/login",
    response_model=schemas.TokenOut,
    tags=["auth"],
    summary="Log in and obtain an access token",
    operation_id="login",
    responses=_responses(400, 401),
)
async def login(
    body: schemas.Credentials, session: _Session, request: Request
) -> schemas.TokenOut:
    user = await session.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not await asyncio.to_thread(
        verify_password, body.password, user.password_hash
    ):
        raise HTTPException(401, "invalid credentials")
    s = request.app.state.settings
    return schemas.TokenOut(
        access_token=make_token(user.id, s.jwt_secret, s.jwt_expire_minutes)
    )


@router.get(
    "/auth/me",
    response_model=schemas.UserOut,
    tags=["auth"],
    summary="Get the current user",
    operation_id="get_current_user",
    responses=_AUTHED,
)
async def me(user: _CurrentUser) -> User:
    return user


# --- ownership helpers ------------------------------------------------------


async def _owned_project(session: AsyncSession, user: User, project_id: int) -> Project:
    project = await session.scalar(
        select(Project).where(Project.id == project_id, Project.owner_id == user.id)
    )
    if project is None:
        raise HTTPException(404, "project not found")
    return project


async def _owned_image(session: AsyncSession, user: User, image_id: int) -> ImageRow:
    stmt = (
        select(ImageRow)
        .join(Project, Project.id == ImageRow.project_id)
        .where(ImageRow.id == image_id, Project.owner_id == user.id)
    )
    image = await session.scalar(stmt)
    if image is None:
        raise HTTPException(404, "image not found")
    return image


# --- projects & classes -------------------------------------------------------


@router.post(
    "/projects",
    status_code=201,
    response_model=schemas.ProjectOut,
    tags=["projects"],
    summary="Create a project",
    operation_id="create_project",
    responses=_responses(400, 401),
)
async def create_project(
    body: schemas.ProjectIn, user: _CurrentUser, session: _Session
) -> Project:
    project = Project(owner_id=user.id, name=body.name)
    session.add(project)
    await session.commit()
    return project


@router.get(
    "/projects",
    response_model=list[schemas.ProjectOut],
    tags=["projects"],
    summary="List the current user's projects",
    operation_id="list_projects",
    responses=_AUTHED,
)
async def list_projects(user: _CurrentUser, session: _Session) -> list[Project]:
    rows = await session.scalars(
        select(Project).where(Project.owner_id == user.id).order_by(Project.id)
    )
    return list(rows)


async def _project_classes(session: AsyncSession, project_id: int) -> list[LabelClass]:
    rows = await session.scalars(
        select(LabelClass)
        .where(LabelClass.project_id == project_id)
        .order_by(LabelClass.position)
    )
    return list(rows)


@router.get(
    "/projects/{project_id}/classes",
    response_model=list[schemas.ClassOut],
    tags=["classes"],
    summary="List a project's label classes",
    operation_id="list_classes",
    responses=_responses(401, 404),
)
async def list_classes(
    project_id: _Id, user: _CurrentUser, session: _Session
) -> list[LabelClass]:
    await _owned_project(session, user, project_id)
    return await _project_classes(session, project_id)


@router.post(
    "/projects/{project_id}/classes",
    status_code=201,
    response_model=schemas.ClassOut,
    tags=["classes"],
    summary="Create a label class",
    operation_id="create_class",
    responses=_responses(400, 401, 404, 409),
)
async def create_class(
    project_id: _Id, body: schemas.ClassIn, user: _CurrentUser, session: _Session
) -> LabelClass:
    await _owned_project(session, user, project_id)
    last = await session.scalar(
        select(func.max(LabelClass.position)).where(LabelClass.project_id == project_id)
    )
    position = 0 if last is None else last + 1
    cls = LabelClass(
        project_id=project_id,
        name=body.name,
        color=body.color or _PALETTE[position % len(_PALETTE)],
        position=position,
    )
    session.add(cls)
    try:
        await session.commit()
    except IntegrityError:
        raise HTTPException(409, "class already exists") from None
    return cls


@router.delete(
    "/projects/{project_id}/classes/{class_id}",
    status_code=204,
    tags=["classes"],
    summary="Delete a label class",
    operation_id="delete_class",
    responses=_responses(401, 404),
)
async def delete_class(
    project_id: _Id, class_id: _Id, user: _CurrentUser, session: _Session
) -> Response:
    await _owned_project(session, user, project_id)
    position = await session.scalar(
        delete(LabelClass)
        .where(LabelClass.id == class_id, LabelClass.project_id == project_id)
        .returning(LabelClass.position)
    )
    if position is None:
        raise HTTPException(404, "class not found")
    await session.execute(
        update(LabelClass)
        .where(LabelClass.project_id == project_id, LabelClass.position > position)
        .values(position=LabelClass.position - 1)
    )
    await session.commit()
    return Response(status_code=204)


# --- images ---------------------------------------------------------------------


@router.post(
    "/projects/{project_id}/images",
    status_code=201,
    response_model=list[schemas.ImageOut],
    tags=["images"],
    summary="Upload images (multipart)",
    operation_id="upload_images",
    responses=_responses(400, 401, 404),
)
async def upload_images(
    project_id: _Id,
    files: Annotated[list[UploadFile], File(min_length=1)],
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
) -> list[schemas.ImageOut]:
    await _owned_project(session, user, project_id)
    rows: list[tuple[ImageRow, bytes]] = []
    for f in files:
        data = await f.read()
        try:
            width, height, fmt, digest = await asyncio.to_thread(_probe_image, data)
        except UnidentifiedImageError:
            raise HTTPException(400, f"{f.filename} is not a valid image") from None
        row = ImageRow(
            project_id=project_id,
            filename=f.filename or "image",
            storage_key=f"projects/{project_id}/images/{uuid.uuid4().hex}",
            content_type=f"image/{fmt}",
            width=width,
            height=height,
            content_hash=digest,
        )
        rows.append((row, data))
    session.add_all(r for r, _ in rows)
    await session.flush()  # single batched INSERT ... RETURNING
    await asyncio.gather(
        *(
            asyncio.to_thread(storage.put, r.storage_key, d, r.content_type)
            for r, d in rows
        )
    )
    await session.commit()
    return [
        schemas.ImageOut(id=r.id, filename=r.filename, width=r.width, height=r.height)
        for r, _ in rows
    ]


@router.get(
    "/projects/{project_id}/images",
    response_model=list[schemas.ImageOut],
    tags=["images"],
    summary="List a project's images",
    operation_id="list_images",
    responses=_responses(401, 404),
)
async def list_images(
    project_id: _Id, user: _CurrentUser, session: _Session
) -> list[schemas.ImageOut]:
    await _owned_project(session, user, project_id)
    # A correlated count per image touches only this project's annotations via
    # the (image_id, id) index; a global GROUP BY scanned the whole table.
    n_annotations = (
        select(func.count())
        .where(AnnotationRow.image_id == ImageRow.id)
        .scalar_subquery()
    )
    result = await session.execute(
        select(
            ImageRow.id,
            ImageRow.filename,
            ImageRow.width,
            ImageRow.height,
            n_annotations,
            ImageRow.split,
        )
        .where(ImageRow.project_id == project_id)
        .order_by(ImageRow.id)
    )
    return [
        schemas.ImageOut(
            id=id_, filename=name, width=w, height=h, annotation_count=n, split=split
        )
        for id_, name, w, h, n, split in result.all()
    ]


@router.get(
    "/images/{image_id}/content",
    tags=["images"],
    summary="Download the original image bytes",
    operation_id="get_image_content",
    response_class=Response,
    responses={
        200: {
            "description": "The stored image",
            "content": {"image/*": _BINARY},
        },
        **_responses(401, 404),
    },
)
async def image_content(
    image_id: _Id, user: _CurrentUser, session: _Session, storage: _Store
) -> Response:
    image = await _owned_image(session, user, image_id)
    return Response(
        await asyncio.to_thread(storage.get, image.storage_key),
        media_type=image.content_type,
        headers={"Cache-Control": "private, max-age=86400"},
    )


# --- annotations ------------------------------------------------------------------


@router.get(
    "/images/{image_id}/annotations",
    response_model=list[schemas.AnnotationOut],
    tags=["annotations"],
    summary="List an image's annotations",
    operation_id="get_annotations",
    responses=_responses(401, 404),
)
async def get_annotations(
    image_id: _Id, user: _CurrentUser, session: _Session
) -> Sequence[Any]:
    await _owned_image(session, user, image_id)
    # Column rows instead of ORM entities: no per-row identity/state overhead.
    rows = await session.execute(
        select(
            AnnotationRow.id,
            AnnotationRow.class_id,
            AnnotationRow.x,
            AnnotationRow.y,
            AnnotationRow.w,
            AnnotationRow.h,
        )
        .where(AnnotationRow.image_id == image_id)
        .order_by(AnnotationRow.id)
    )
    return rows.all()


@router.put(
    "/images/{image_id}/annotations",
    response_model=list[schemas.AnnotationOut],
    tags=["annotations"],
    summary="Replace an image's annotations",
    operation_id="replace_annotations",
    responses={
        **_responses(400, 401, 404),
        422: {
            "model": schemas.ValidationErrorOut | schemas.ErrorOut,
            "description": "Malformed body (list) or semantically invalid box/class",
        },
    },
)
async def replace_annotations(
    image_id: _Id,
    body: schemas.AnnotationsIn,
    user: _CurrentUser,
    session: _Session,
) -> Sequence[Any]:
    image = await _owned_image(session, user, image_id)
    wanted = {a.class_id for a in body}
    valid = set(
        await session.scalars(
            select(LabelClass.id).where(
                LabelClass.project_id == image.project_id, LabelClass.id.in_(wanted)
            )
        )
    )
    new: list[dict[str, Any]] = []
    for a in body:
        if a.class_id not in valid:
            raise HTTPException(422, f"unknown class_id {a.class_id}")
        try:
            box = Box(a.x, a.y, a.w, a.h).clamp(image.width, image.height)
        except ValueError as e:
            raise HTTPException(422, str(e)) from None
        new.append(
            {
                "image_id": image_id,
                "class_id": a.class_id,
                "x": box.x,
                "y": box.y,
                "w": box.w,
                "h": box.h,
            }
        )
    await session.execute(
        delete(AnnotationRow).where(AnnotationRow.image_id == image_id)
    )
    created: Sequence[Any] = []
    if new:
        # One batched INSERT ... RETURNING, bypassing the ORM unit of work.
        result = await session.execute(
            insert(AnnotationRow).returning(
                AnnotationRow.id,
                AnnotationRow.class_id,
                AnnotationRow.x,
                AnnotationRow.y,
                AnnotationRow.w,
                AnnotationRow.h,
                sort_by_parameter_order=True,
            ),
            new,
        )
        created = result.all()
    await session.commit()
    return created


def _build_zip(
    fmt: str,
    filenames: Sequence[str],
    blobs: Sequence[bytes],
    images: Sequence[AnnotatedImage],
    class_names: Sequence[str],
) -> bytes:
    """Build the export archive (runs in a worker thread).

    Images are already compressed (PNG/JPEG), so they are STOREd; only the
    small text files are DEFLATEd.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, blob in zip(filenames, blobs, strict=True):
            z.writestr(f"images/{name}", blob, compress_type=zipfile.ZIP_STORED)
        if fmt == "coco":
            z.writestr("annotations.json", to_coco(images, class_names))
        elif fmt == "yolo":
            z.writestr("classes.txt", "".join(f"{n}\n" for n in class_names))
            for img in images:
                z.writestr(
                    f"labels/{stem(img.file_name)}.txt", to_yolo_txt(img, class_names)
                )
        else:
            for img in images:
                z.writestr(f"annotations/{stem(img.file_name)}.xml", to_voc_xml(img))
    return buf.getvalue()


# --- export -------------------------------------------------------------------------


@router.get(
    "/projects/{project_id}/export",
    tags=["export"],
    summary="Export a project as a COCO, YOLO or VOC zip",
    operation_id="export_project",
    response_class=Response,
    responses={
        200: {
            "description": "Zip archive with images and annotations",
            "content": {"application/zip": _BINARY},
            "headers": {
                "Content-Disposition": {
                    "description": "attachment; filename=export-<format>.zip",
                    "schema": {"type": "string"},
                }
            },
        },
        **_responses(401, 404),
    },
)
async def export_project(
    project_id: _Id,
    format: Literal["coco", "yolo", "voc"],
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
) -> Response:
    await _owned_project(session, user, project_id)
    classes = await _project_classes(session, project_id)
    names = {c.id: c.name for c in classes}
    class_names = [c.name for c in classes]
    rows = (
        await session.scalars(
            select(ImageRow)
            .where(ImageRow.project_id == project_id)
            .order_by(ImageRow.id)
        )
    ).all()
    # Column tuples, not ORM entities: ~100k annotations stay cheap.
    by_image: defaultdict[int, list[Annotation]] = defaultdict(list)
    ann_rows = await session.execute(
        select(
            AnnotationRow.image_id,
            AnnotationRow.class_id,
            AnnotationRow.x,
            AnnotationRow.y,
            AnnotationRow.w,
            AnnotationRow.h,
        )
        .join(ImageRow, ImageRow.id == AnnotationRow.image_id)
        .where(ImageRow.project_id == project_id)
        .order_by(AnnotationRow.id)
    )
    for image_id, class_id, x, y, w, h in ann_rows:
        by_image[image_id].append(Annotation(names[class_id], Box(x, y, w, h)))
    # Two images may share a filename (or stem); the archive must not overwrite one.
    file_names = unique_names([r.filename for r in rows])
    images = [
        AnnotatedImage(name, r.width, r.height, by_image[r.id])
        for name, r in zip(file_names, rows, strict=True)
    ]
    blobs = await asyncio.gather(
        *(asyncio.to_thread(storage.get, r.storage_key) for r in rows)
    )
    payload = await asyncio.to_thread(
        _build_zip, format, file_names, blobs, images, class_names
    )
    return Response(
        payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="export-{format}.zip"'},
    )


# --- import ---------------------------------------------------------------------------


def _problem_items(problems: Problems) -> list[dict[str, str]]:
    items = [
        {"file": p.file, "location": p.location, "message": p.message}
        for p in problems.items
    ]
    hidden = problems.total - len(problems.items)
    if hidden:
        items.append(
            {"file": "", "location": "", "message": f"... and {hidden} more problems"}
        )
    return items


def _store_archive_images(
    archive: Archive, storage: Storage, items: Sequence[tuple[str, str, str]]
) -> None:
    """Copy images from the zip to object storage, one at a time (worker thread)."""
    for path, key, content_type in items:
        storage.put(key, archive.read(path), content_type)


async def _persist_import(
    session: AsyncSession,
    storage: Storage,
    archive: Archive,
    project_id: int,
    plan: ImportPlan,
) -> schemas.ImportOut:
    classes = await _project_classes(session, project_id)
    class_ids = {c.name: c.id for c in classes}
    new_names = [n for n in plan.classes if n not in class_ids]
    # One array parameter (not IN (...)) keeps big datasets under asyncpg's bind limit.
    hashes = sorted({i.sha256 for i in plan.images})
    known = set(
        await session.scalars(
            select(ImageRow.content_hash).where(
                ImageRow.project_id == project_id,
                ImageRow.content_hash
                == any_(bindparam("hashes", hashes, type_=ARRAY(String))),
            )
        )
    )
    fresh: list[PlannedImage] = []
    duplicates: list[str] = []
    for image in plan.images:
        if image.sha256 in known:
            duplicates.append(image.path)
        else:
            known.add(image.sha256)
            fresh.append(image)
    try:
        if new_names:
            first = max((c.position for c in classes), default=-1) + 1
            created = await session.execute(
                insert(LabelClass).returning(
                    LabelClass.id, LabelClass.name, sort_by_parameter_order=True
                ),
                [
                    {
                        "project_id": project_id,
                        "name": name,
                        "color": _PALETTE[(first + i) % len(_PALETTE)],
                        "position": first + i,
                    }
                    for i, name in enumerate(new_names)
                ],
            )
            class_ids.update({name: id_ for id_, name in created.all()})
        rows = [
            ImageRow(
                project_id=project_id,
                filename=i.filename,
                storage_key=f"projects/{project_id}/images/{uuid.uuid4().hex}",
                content_type=i.content_type,
                width=i.width,
                height=i.height,
                content_hash=i.sha256,
                split=i.split,  # from the train/val/test folder the image was in
            )
            for i in fresh
        ]
        session.add_all(rows)
        await session.flush()  # batched INSERT ... RETURNING
        boxes = [
            {
                "image_id": row.id,
                "class_id": class_ids[a.class_name],
                "x": a.box.x,
                "y": a.box.y,
                "w": a.box.w,
                "h": a.box.h,
            }
            for row, image in zip(rows, fresh, strict=True)
            for a in image.boxes
        ]
        if boxes:
            await session.execute(insert(AnnotationRow), boxes)
    except IntegrityError:
        raise HTTPException(
            409, "classes changed concurrently; retry the import"
        ) from None
    await asyncio.to_thread(
        _store_archive_images,
        archive,
        storage,
        [
            (i.path, r.storage_key, r.content_type)
            for r, i in zip(rows, fresh, strict=True)
        ],
    )
    await session.commit()
    return schemas.ImportOut(
        images_imported=len(rows),
        annotations_imported=len(boxes),
        boxes_clamped=sum(i.clamped for i in fresh),
        duplicates=duplicates,
        classes_created=new_names,
    )


@router.post(
    "/projects/{project_id}/import",
    status_code=201,
    response_model=schemas.ImportOut,
    tags=["import"],
    summary="Import a COCO, YOLO or VOC zip",
    operation_id="import_project",
    responses={
        **_responses(400, 401, 404, 413),
        422: {
            "model": schemas.ImportErrorOut | schemas.ValidationErrorOut,
            "description": (
                "Invalid query/body, or the dataset has problems: the body lists"
                " every one (file, location, message) and nothing was imported"
            ),
        },
    },
)
async def import_project(
    project_id: _Id,
    format: Literal["coco", "yolo", "voc"],
    file: Annotated[UploadFile, File(description="Dataset zip (images + annotations)")],
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
    request: Request,
) -> schemas.ImportOut:
    await _owned_project(session, user, project_id)
    settings = request.app.state.settings
    if file.size is not None and file.size > settings.import_max_zip_bytes:
        raise HTTPException(
            413, f"zip is larger than {settings.import_max_zip_bytes} bytes"
        )
    limits = Limits(settings.import_max_entries, settings.import_max_unpacked_bytes)
    archive: Archive | None = None
    try:
        archive = await asyncio.to_thread(Archive, file.file, limits)
        plan = await asyncio.to_thread(
            plan_import, archive, format, schemas.MAX_BOXES_PER_IMAGE
        )
        return await _persist_import(session, storage, archive, project_id, plan)
    except ArchiveError as e:
        raise HTTPException(400, str(e)) from None
    except ArchiveTooLargeError as e:
        raise HTTPException(413, str(e)) from None
    except ImportRejected as e:
        raise HTTPException(422, _problem_items(e.problems)) from None
    finally:
        if archive is not None:
            archive.close()
