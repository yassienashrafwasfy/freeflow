"""Request/response models for splits and dataset versions."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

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
