from __future__ import annotations

import asyncio
import io
import logging
import uuid
import zipfile
from collections import defaultdict
from collections.abc import Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Annotated, Any, Literal, cast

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
from sqlalchemy import String, any_, bindparam, delete, func, insert, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from freeflow import schemas
from freeflow.db import (
    AnnotationRow,
    ImageRow,
    ImageUpload,
    LabelClass,
    Project,
    User,
)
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
from freeflow.imaging import (
    CANONICAL_FORMATS,
    THUMBNAIL_CONTENT_TYPE,
    ImageInfo,
    InvalidImageError,
    probe_image,
    thumbnail_key,
)
from freeflow.security import hash_password, make_token, read_token, verify_password
from freeflow.storage import Storage

log = logging.getLogger(__name__)
router = APIRouter()

# Primary keys are int32: larger path ids can never exist (and overflow asyncpg).
_Id = Annotated[int, Path(ge=1, le=schemas.INT32_MAX)]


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


def _wake_jobs(request: Request) -> None:
    """Tell the background worker that new images await thumbnails."""
    jobs = getattr(request.app.state, "jobs", None)
    if jobs is not None:
        jobs.wake()


async def _image_outs(
    session: AsyncSession,
    storage: Storage,
    settings: Any,
    project_id: int,
    ids: Sequence[int] | None = None,
) -> list[schemas.ImageOut]:
    """A project's images (or just ``ids``) with annotation counts and thumbnail URLs.

    One query however many images; the URLs are signed offline in a worker thread
    (about 0.1 ms each), so the event loop stays free for large projects.
    """
    # A correlated count per image touches only this project's annotations via
    # the (image_id, id) index; a global GROUP BY scanned the whole table.
    n_annotations = (
        select(func.count())
        .where(AnnotationRow.image_id == ImageRow.id)
        .scalar_subquery()
    )
    stmt = (
        select(
            ImageRow.id,
            ImageRow.filename,
            ImageRow.width,
            ImageRow.height,
            ImageRow.storage_key,
            ImageRow.thumbnail_status,
            ImageRow.split,
            n_annotations,
        )
        .where(ImageRow.project_id == project_id)
        .order_by(ImageRow.id)
    )
    if ids is not None:
        stmt = stmt.where(ImageRow.id.in_(ids))
    rows = (await session.execute(stmt)).all()

    def build() -> list[schemas.ImageOut]:
        return [
            schemas.ImageOut(
                id=id_,
                filename=name,
                width=w,
                height=h,
                annotation_count=n,
                split=split,
                thumbnail_status=status,
                thumbnail_url=(
                    storage.presign_get(
                        thumbnail_key(key),
                        settings.presign_get_ttl,
                        THUMBNAIL_CONTENT_TYPE,
                    )
                    if status == "ready"
                    else None
                ),
            )
            for id_, name, w, h, key, status, split, n in rows
        ]

    return await asyncio.to_thread(build)


@router.post(
    "/projects/{project_id}/images",
    status_code=201,
    response_model=list[schemas.ImageOut],
    tags=["images"],
    summary="Upload images (multipart)",
    description=(
        "Simple upload through the API, for a few small files and scripts. For many or"
        " large files use `POST /projects/{project_id}/uploads` (presigned, straight"
        " to object storage)."
    ),
    operation_id="upload_images",
    responses=_responses(400, 401, 404),
)
async def upload_images(
    project_id: _Id,
    files: Annotated[list[UploadFile], File(min_length=1)],
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
    request: Request,
) -> list[schemas.ImageOut]:
    await _owned_project(session, user, project_id)
    max_pixels = request.app.state.settings.image_max_pixels
    rows: list[tuple[ImageRow, bytes]] = []
    for f in files:
        data = await f.read()
        try:
            info = await asyncio.to_thread(probe_image, data, max_pixels)
        except InvalidImageError:
            raise HTTPException(400, f"{f.filename} is not a valid image") from None
        row = ImageRow(
            project_id=project_id,
            filename=f.filename or "image",
            storage_key=f"projects/{project_id}/images/{uuid.uuid4().hex}",
            content_type=info.content_type,
            width=info.width,
            height=info.height,
            content_hash=info.sha256,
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
    _wake_jobs(request)
    return [
        schemas.ImageOut(id=r.id, filename=r.filename, width=r.width, height=r.height)
        for r, _ in rows
    ]


@router.get(
    "/projects/{project_id}/images",
    response_model=list[schemas.ImageOut],
    tags=["images"],
    summary="List a project's images",
    description=(
        "Each image carries a presigned `thumbnail_url` (null until its thumbnail is"
        " `ready`). The URL expires after `FREEFLOW_PRESIGN_GET_TTL` seconds (default"
        " 3600): list again, or ask `GET /images/{image_id}/url`, to renew it."
    ),
    operation_id="list_images",
    responses=_responses(401, 404),
)
async def list_images(
    project_id: _Id, user: _CurrentUser, session: _Session, request: Request
) -> list[schemas.ImageOut]:
    await _owned_project(session, user, project_id)
    return await _image_outs(
        session, request.app.state.storage, request.app.state.settings, project_id
    )


@router.get(
    "/images/{image_id}/url",
    response_model=schemas.ImageUrlsOut,
    tags=["images"],
    summary="Get short-lived download URLs of an image and its thumbnail",
    description=(
        "Presigned GET URLs the browser can use directly against object storage (no"
        " Authorization header, no bytes through this API). They expire after"
        " `expires_in` seconds."
    ),
    operation_id="get_image_urls",
    responses=_responses(401, 404),
)
async def image_urls(
    image_id: _Id, user: _CurrentUser, session: _Session, request: Request
) -> schemas.ImageUrlsOut:
    image = await _owned_image(session, user, image_id)
    storage: Storage = request.app.state.storage
    ttl: int = request.app.state.settings.presign_get_ttl
    return schemas.ImageUrlsOut(
        url=storage.presign_get(image.storage_key, ttl, image.content_type),
        thumbnail_url=(
            storage.presign_get(
                thumbnail_key(image.storage_key), ttl, THUMBNAIL_CONTENT_TYPE
            )
            if image.thumbnail_status == "ready"
            else None
        ),
        expires_in=ttl,
    )


@router.get(
    "/images/{image_id}/content",
    tags=["images"],
    summary="Download the original image bytes (fallback)",
    description=(
        "Streams the bytes through the API. Kept for non-browser clients and as a"
        " fallback; the web UI uses presigned URLs (`GET /images/{image_id}/url`),"
        " which do not load this process."
    ),
    deprecated=True,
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


# --- presigned (direct-to-storage) uploads -------------------------------------------


@router.post(
    "/projects/{project_id}/uploads",
    status_code=201,
    response_model=schemas.UploadsOut,
    tags=["images"],
    summary="Get presigned URLs to upload images straight to object storage",
    description=(
        "Declare up to 100 files (name, type, exact size) and receive one presigned PUT"
        " URL per file. `PUT` each file's bytes to its `url` with the returned headers"
        " (the length and type are signed, storage refuses anything else), then call"
        " `POST /projects/{project_id}/uploads/complete`. Nothing is an image of the"
        " project until `complete` has verified it; unfinished uploads are removed"
        " after `FREEFLOW_UPLOAD_TTL` seconds."
    ),
    operation_id="create_uploads",
    responses=_responses(400, 401, 404, 409, 413),
)
async def create_uploads(
    project_id: _Id,
    body: schemas.UploadsIn,
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
    request: Request,
) -> schemas.UploadsOut:
    await _owned_project(session, user, project_id)
    settings = request.app.state.settings
    for f in body.files:
        if f.size > settings.upload_max_bytes:
            raise HTTPException(
                413, f"{f.filename} is larger than {settings.upload_max_bytes} bytes"
            )
    pending = await session.scalar(
        select(func.count()).where(
            ImageUpload.project_id == project_id, ImageUpload.state == "pending"
        )
    )
    if (pending or 0) + len(body.files) > settings.upload_max_pending:
        raise HTTPException(
            409,
            f"more than {settings.upload_max_pending} unfinished uploads in this"
            " project; complete or wait for them to expire",
        )
    rows = [
        ImageUpload(
            project_id=project_id,
            filename=f.filename,
            storage_key=f"projects/{project_id}/images/{uuid.uuid4().hex}",
            content_type=f.content_type,
            size=f.size,
        )
        for f in body.files
    ]
    session.add_all(rows)
    await session.flush()  # single batched INSERT ... RETURNING
    await session.commit()
    ttl: int = settings.presign_put_ttl

    def sign() -> list[schemas.PresignedUploadOut]:
        out = []
        for r in rows:
            put = storage.presign_put(r.storage_key, r.content_type, r.size, ttl)
            out.append(
                schemas.PresignedUploadOut(
                    upload_id=r.id,
                    filename=r.filename,
                    url=put.url,
                    headers=put.headers,
                    expires_in=ttl,
                )
            )
        return out

    return schemas.UploadsOut(uploads=await asyncio.to_thread(sign))


_VERIFY_CONCURRENCY = 4  # objects downloaded and decoded at once (bounds memory)


@dataclass(frozen=True, slots=True)
class _Verdict:
    kind: Literal["verified", "failed", "pending"]
    error: str | None = None
    info: ImageInfo | None = None


def _verify_upload(
    storage: Storage, key: str, declared: int, max_bytes: int, max_pixels: int
) -> _Verdict:
    """Is the object at ``key`` the image that was announced? (worker thread)"""
    try:
        head = storage.head(key)
        if head is None:
            return _Verdict("pending", "object not uploaded yet")
        if head.size != declared:
            return _Verdict(
                "failed",
                f"size mismatch: declared {declared} bytes, stored {head.size}",
            )
        if head.size > max_bytes:
            return _Verdict("failed", f"larger than {max_bytes} bytes")
        data = storage.get(key)
    except Exception as e:  # storage hiccup: let the client retry, do not condemn
        log.warning("verifying %s failed: %s", key, e)
        return _Verdict("pending", f"storage unavailable ({type(e).__name__}); retry")
    try:
        info = probe_image(data, max_pixels)
    except InvalidImageError as e:
        return _Verdict("failed", f"not a valid image: {e}"[:500])
    if info.format not in CANONICAL_FORMATS:
        return _Verdict("failed", f"unsupported image format {info.format}")
    return _Verdict("verified", info=info)


@router.post(
    "/projects/{project_id}/uploads/complete",
    response_model=schemas.CompleteOut,
    tags=["images"],
    summary="Verify finished direct uploads and turn them into images",
    description=(
        "For each upload id: the object must exist with the declared size and decode as"
        " an image. Verified files become images (thumbnails are generated in the"
        " background); a file whose SHA-256 is already in the project is skipped and"
        " reported as `duplicate`. The answer is a per-file report, so one bad file"
        " does not fail the others. Calling again with the same ids is safe: finished"
        " uploads"
        " return their recorded result, `pending` ones are checked again."
    ),
    operation_id="complete_uploads",
    responses=_responses(400, 401, 404),
)
async def complete_uploads(
    project_id: _Id,
    body: schemas.CompleteIn,
    user: _CurrentUser,
    session: _Session,
    storage: _Store,
    request: Request,
) -> schemas.CompleteOut:
    await _owned_project(session, user, project_id)
    settings = request.app.state.settings
    order = list(dict.fromkeys(body.upload_ids))  # de-duplicated, request order
    # Row locks: a concurrent retry of the same ids waits, then sees the outcome.
    uploads = {
        u.id: u
        for u in await session.scalars(
            select(ImageUpload)
            .where(ImageUpload.project_id == project_id, ImageUpload.id.in_(order))
            .order_by(ImageUpload.id)
            .with_for_update()
        )
    }
    todo = [u for u in uploads.values() if u.state == "pending"]
    gate = asyncio.Semaphore(_VERIFY_CONCURRENCY)

    async def check(u: ImageUpload) -> _Verdict:
        async with gate:
            return await asyncio.to_thread(
                _verify_upload,
                storage,
                u.storage_key,
                u.size,
                settings.upload_max_bytes,
                settings.image_max_pixels,
            )

    verdicts = dict(
        zip(
            (u.id for u in todo),
            await asyncio.gather(*(check(u) for u in todo)),
            strict=True,
        )
    )

    # Outcome per upload id: (state, error, image_id) for everything that changes.
    outcome: dict[int, tuple[str, str | None, int | None]] = {}
    verified = [
        (u, verdicts[u.id].info) for u in todo if verdicts[u.id].kind == "verified"
    ]
    for u in todo:
        v = verdicts[u.id]
        if v.kind == "failed":
            outcome[u.id] = ("failed", v.error, None)
    new_rows: dict[str, ImageRow] = {}  # sha256 -> the image this batch creates for it
    creator: dict[str, int] = {}  # sha256 -> id of the upload that creates it
    later_dupes: list[tuple[int, str]] = []
    if verified:
        hashes = sorted({i.sha256 for _, i in verified if i is not None})
        known = {
            h: id_
            for id_, h in (
                await session.execute(
                    select(ImageRow.id, ImageRow.content_hash).where(
                        ImageRow.project_id == project_id,
                        ImageRow.content_hash
                        == any_(bindparam("hashes", hashes, type_=ARRAY(String))),
                    )
                )
            ).all()
        }
        for u, info in verified:
            assert info is not None  # noqa: S101 - narrowing for mypy
            if info.sha256 in known:
                outcome[u.id] = ("duplicate", None, known[info.sha256])
            elif info.sha256 in new_rows:
                later_dupes.append((u.id, info.sha256))
            else:
                new_rows[info.sha256] = ImageRow(
                    project_id=project_id,
                    filename=u.filename,
                    storage_key=u.storage_key,  # the uploaded object *is* the image
                    content_type=info.content_type,
                    width=info.width,
                    height=info.height,
                    content_hash=info.sha256,
                )
                creator[info.sha256] = u.id
        session.add_all(new_rows.values())
        await session.flush()  # single batched INSERT ... RETURNING
        for digest, upload_id in creator.items():
            outcome[upload_id] = ("ready", None, new_rows[digest].id)
        for upload_id, digest in later_dupes:
            outcome[upload_id] = ("duplicate", None, new_rows[digest].id)
    if outcome:
        await session.execute(
            update(ImageUpload),
            [
                {"id": i, "state": s, "error": e, "image_id": img}
                for i, (s, e, img) in outcome.items()
            ],
        )
    await session.commit()

    discarded = [
        uploads[i].storage_key for i, (s, _, _) in outcome.items() if s != "ready"
    ]
    if discarded:  # best effort: the cleanup job removes what this misses
        try:
            await asyncio.to_thread(storage.delete, discarded)
        except Exception as e:
            log.warning("could not delete %d rejected objects: %s", len(discarded), e)
    if new_rows:
        _wake_jobs(request)

    final = {
        i: outcome.get(i) or (u.state, u.error, u.image_id) for i, u in uploads.items()
    }
    ready_ids = [img for s, _, img in final.values() if s == "ready" and img]
    images = (
        {
            im.id: im
            for im in await _image_outs(
                session, storage, settings, project_id, ready_ids
            )
        }
        if ready_ids
        else {}
    )
    results = []
    for i in order:
        if i not in uploads:
            results.append(
                schemas.UploadResultOut(
                    upload_id=i, status="failed", error="unknown upload"
                )
            )
            continue
        state, error, image_id = final[i]
        if i in verdicts and verdicts[i].kind == "pending":
            state, error = "pending", verdicts[i].error
        results.append(
            schemas.UploadResultOut(
                upload_id=i,
                filename=uploads[i].filename,
                status=cast(Any, state),
                image=images.get(image_id) if state == "ready" and image_id else None,
                duplicate_of=image_id if state == "duplicate" else None,
                error=error,
            )
        )
    return schemas.CompleteOut(results=results)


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
    archive: Archive,
    storage: Storage,
    items: Sequence[tuple[str, str, str]],
    concurrency: int = 1,
) -> None:
    """Copy images from the zip to object storage (runs in a worker thread).

    The zip is read by this thread, in order; the puts, which are network round
    trips, overlap on up to ``concurrency`` threads. At most ``concurrency`` images
    are in memory at once (the reader waits for a free slot before the next one).
    Every started put has finished when this returns or raises; the caller removes
    the objects when anything failed.
    """
    inflight: set[Future[None]] = set()
    with ThreadPoolExecutor(concurrency, thread_name_prefix="import-put") as pool:
        try:
            for path, key, content_type in items:
                data = archive.read(path)
                inflight.add(pool.submit(storage.put, key, data, content_type))
                del data  # the pending put now owns the only reference
                if len(inflight) >= concurrency:
                    done, inflight = wait(inflight, return_when=FIRST_COMPLETED)
                    for future in done:
                        future.result()
        finally:
            # An error (a failed put or a corrupt entry) must not leave puts running.
            wait(inflight)
    for future in inflight:
        future.result()  # a put that failed while we were waiting for the others


async def _discard_objects(storage: Storage, keys: Sequence[str]) -> None:
    """Best effort: a failed cleanup must not hide the error that caused it."""
    try:
        await asyncio.to_thread(storage.delete, keys)
    except Exception:
        log.warning(
            "could not remove %d objects of a failed import", len(keys), exc_info=True
        )


async def _persist_import(
    session: AsyncSession,
    storage: Storage,
    archive: Archive,
    project_id: int,
    plan: ImportPlan,
    concurrency: int,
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
    try:
        await asyncio.to_thread(
            _store_archive_images,
            archive,
            storage,
            [
                (i.path, r.storage_key, r.content_type)
                for r, i in zip(rows, fresh, strict=True)
            ],
            concurrency,
        )
        await session.commit()
    except Exception:
        # All or nothing: the rows roll back with the session, so the objects go too.
        await _discard_objects(storage, [r.storage_key for r in rows])
        raise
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
        imported = await _persist_import(
            session,
            storage,
            archive,
            project_id,
            plan,
            settings.import_storage_concurrency,
        )
        if imported.images_imported:
            _wake_jobs(request)
        return imported
    except ArchiveError as e:
        raise HTTPException(400, str(e)) from None
    except ArchiveTooLargeError as e:
        raise HTTPException(413, str(e)) from None
    except ImportRejected as e:
        raise HTTPException(422, _problem_items(e.problems)) from None
    finally:
        if archive is not None:
            archive.close()
