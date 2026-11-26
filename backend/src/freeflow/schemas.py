from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field

MAX_BOXES_PER_IMAGE = 5000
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


Split = Literal["train", "val", "test"]


class ImageOut(BaseModel):
    id: int
    filename: str
    width: int
    height: int
    annotation_count: int = 0
    split: Split | None = None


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
