"""Request/response models for splits and dataset versions."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from freeflow.domain.version_config import VersionConfig
from freeflow.schemas import INT32_MAX, Split

_STRICT_IN = ConfigDict(extra="forbid")

# Same bound as the primary keys: larger ids can never exist (and overflow asyncpg).
ImageId = Annotated[int, Field(ge=1, le=INT32_MAX)]
MAX_IDS_PER_REQUEST = 100_000
ImageIds = Annotated[list[ImageId], Field(max_length=MAX_IDS_PER_REQUEST)]


class SplitIn(BaseModel):
    """``split`` null makes the image unassigned again."""

    model_config = _STRICT_IN
    split: Split | None


class ImageSplitOut(BaseModel):
    id: int
    split: Split | None


class SplitAssignmentIn(BaseModel):
    """Image ids per split; ``unassigned`` clears them. An id may appear only once."""

    model_config = _STRICT_IN
    train: ImageIds = []
    val: ImageIds = []
    test: ImageIds = []
    unassigned: ImageIds = []


class SplitCountsOut(BaseModel):
    """How many of a project's images are in each split."""

    train: int
    val: int
    test: int
    unassigned: int
    total: int


VersionStatus = Literal["pending", "running", "ready", "failed"]
ImageOrigin = Literal["original", "augmented", "mosaic"]


class SplitTotals(BaseModel):
    train: int
    val: int
    test: int


class OriginTotals(BaseModel):
    original: int
    augmented: int
    mosaic: int


class ClassTotal(BaseModel):
    name: str
    annotations: int


class VersionStatsOut(BaseModel):
    """What a finished version contains."""

    sources: SplitTotals = Field(description="Source images per split")
    images: int = Field(description="Output images (originals plus augmented copies)")
    by_split: SplitTotals
    by_origin: OriginTotals
    annotations: int
    by_class: list[ClassTotal]


class VersionOut(BaseModel):
    """A dataset version. ``config`` is the frozen request, seed included."""

    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    number: int = Field(description="Per-project, increasing, never reused")
    name: str
    status: VersionStatus
    config: VersionConfig
    stats: VersionStatsOut | None = Field(description="Set once the version is ready")
    progress_done: int = Field(description="Source images processed so far")
    progress_total: int = Field(description="Source images in the version")
    error: str | None = Field(description="Why a failed version failed")
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class VersionImageOut(BaseModel):
    id: int
    source_image_id: int = Field(description="The project image it was made from")
    filename: str
    split: Split
    origin: ImageOrigin
    width: int
    height: int
    annotation_count: int


class VersionImagePageOut(BaseModel):
    items: list[VersionImageOut]
    total: int
    limit: int
    offset: int
