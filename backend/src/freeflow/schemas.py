from pydantic import BaseModel, ConfigDict, Field


class Credentials(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    id: int
    email: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str


class ClassIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")


class ClassOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    color: str
    position: int


class ImageOut(BaseModel):
    id: int
    filename: str
    width: int
    height: int
    annotation_count: int = 0


class AnnotationIn(BaseModel):
    class_id: int
    x: float
    y: float
    w: float
    h: float


class AnnotationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    class_id: int
    x: float
    y: float
    w: float
    h: float
