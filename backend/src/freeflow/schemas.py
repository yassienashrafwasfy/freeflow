from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
)

MAX_BOXES_PER_IMAGE = 5000
MAX_UPLOAD_BATCH = 100  # files per presign / complete call
INT32_MAX = 2**31 - 1

_STRICT_IN = ConfigDict(extra="forbid")
_STRICT_NAME_IN = ConfigDict(extra="forbid", str_strip_whitespace=True)


# PostgreSQL text cannot hold NUL: reject it as 422 (and say so in the spec)
# instead of failing the INSERT with a 500.
_NO_NUL = r"^[^\x00]*$"

# EmailStr strips whitespace and lowercases only the domain; we lowercase it all.
Email = Annotated[EmailStr, AfterValidator(str.lower)]


class ErrorOut(BaseModel):
    """Body of every ``HTTPException`` the API raises."""

    detail: str


class ValidationErrorItem(BaseModel):
    loc: list[str | int]
    msg: str
    type: str
    input: Any = None
    ctx: dict[str, Any] | None = None


class ValidationErrorOut(BaseModel):
    """Body of FastAPI's request-validation 422."""

    detail: list[ValidationErrorItem]


class HealthOut(BaseModel):
    status: Literal["ok"]


class Credentials(BaseModel):
    model_config = _STRICT_IN
    email: Email
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    id: int
    email: Email


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class ProjectIn(BaseModel):
    model_config = _STRICT_NAME_IN
    name: str = Field(min_length=1, max_length=200, pattern=_NO_NUL)


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str


class ClassIn(BaseModel):
    model_config = _STRICT_NAME_IN
    name: str = Field(min_length=1, max_length=100, pattern=_NO_NUL)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")


class ClassOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    color: str
    position: int


ThumbnailStatus = Literal["pending", "ready", "failed"]
# What the browser can draw; the stored type is re-derived from the decoded bytes.
UploadContentType = Literal[
    "image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/tiff"
]
# No path separators or control characters (and "." / ".." are rejected separately).
_FILENAME = r"^[^\x00-\x1f\x7f/\\]+$"
Split = Literal["train", "val", "test"]


class ImageOut(BaseModel):
    id: int
    filename: str
    width: int
    height: int
    annotation_count: int = 0
    split: Split | None = None
    thumbnail_status: ThumbnailStatus = "pending"
    thumbnail_url: str | None = Field(
        default=None,
        description=(
            "Presigned GET URL of the thumbnail (valid `expires_in` seconds of the"
            " issuing call); null until `thumbnail_status` is `ready`."
        ),
    )


class ImageUrlsOut(BaseModel):
    url: str = Field(description="Presigned GET URL of the original image.")
    thumbnail_url: str | None = Field(
        default=None, description="Presigned GET URL of the thumbnail, if it exists."
    )
    expires_in: int = Field(description="Seconds the URLs stay valid.")


class UploadFileIn(BaseModel):
    model_config = _STRICT_IN
    filename: str = Field(min_length=1, max_length=255, pattern=_FILENAME)
    content_type: UploadContentType
    size: int = Field(ge=1, le=2**40, description="Exact length of the body in bytes.")

    @field_validator("filename")
    @classmethod
    def _not_a_dot_name(cls, v: str) -> str:
        if v in (".", ".."):
            raise ValueError("not a valid file name")
        return v


class UploadsIn(BaseModel):
    model_config = _STRICT_IN
    files: list[UploadFileIn] = Field(min_length=1, max_length=MAX_UPLOAD_BATCH)


class PresignedUploadOut(BaseModel):
    upload_id: int
    filename: str
    method: Literal["PUT"] = "PUT"
    url: str
    headers: dict[str, str] = Field(
        description="Send these headers with the PUT, plus exactly `size` bytes."
    )
    expires_in: int


class UploadsOut(BaseModel):
    uploads: list[PresignedUploadOut]


class CompleteIn(BaseModel):
    model_config = _STRICT_IN
    upload_ids: list[Annotated[int, Field(ge=1, le=INT32_MAX)]] = Field(
        min_length=1, max_length=MAX_UPLOAD_BATCH
    )


class UploadResultOut(BaseModel):
    upload_id: int
    filename: str | None = None
    status: Literal["ready", "duplicate", "failed", "pending"] = Field(
        description=(
            "`ready`: the image exists. `duplicate`: its SHA-256 is already in the"
            " project (see `duplicate_of`), the object was discarded. `failed`:"
            " rejected for good (see `error`); request a new URL. `pending`: no"
            " object yet (or storage hiccup); upload and complete again."
        )
    )
    image: ImageOut | None = None
    duplicate_of: int | None = None
    error: str | None = None


class CompleteOut(BaseModel):
    results: list[UploadResultOut]


class ImportProblemOut(BaseModel):
    file: str
    location: str
    message: str


class ImportErrorOut(BaseModel):
    """422 body when a dataset is rejected: every problem, nothing was imported."""

    detail: list[ImportProblemOut]


class ImportOut(BaseModel):
    images_imported: int
    annotations_imported: int
    boxes_clamped: int
    duplicates: list[str]
    classes_created: list[str]


class AnnotationIn(BaseModel):
    model_config = _STRICT_IN
    class_id: int = Field(ge=0, le=INT32_MAX)
    x: float = Field(allow_inf_nan=False)
    y: float = Field(allow_inf_nan=False)
    w: float = Field(gt=0, allow_inf_nan=False)
    h: float = Field(gt=0, allow_inf_nan=False)


AnnotationsIn = Annotated[list[AnnotationIn], Field(max_length=MAX_BOXES_PER_IMAGE)]


class AnnotationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    class_id: int
    x: float
    y: float
    w: float
    h: float
