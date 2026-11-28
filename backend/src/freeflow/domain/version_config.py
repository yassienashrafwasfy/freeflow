"""The validated, frozen description of how a dataset version is built.

Every model forbids unknown fields. The same JSON that a client POSTs is stored
on the version (with the split seed filled in) and returned by the API, so a
version always says exactly how its images were made.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SEED_MAX = 2**31 - 1
MAX_SIDE = 16_384  # schema bound; the runtime limit is Settings.version_max_target_side
MAX_COPIES = 10

_STRICT = ConfigDict(extra="forbid")
Probability = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Side = Annotated[int, Field(ge=1, le=MAX_SIDE)]
Seed = Annotated[int, Field(ge=0, le=SEED_MAX)]


class SplitRatios(BaseModel):
    """Share of *all* the project's images that ends up in each split (sum to 1).

    Images already assigned by hand keep their split and count towards these
    shares; only the unassigned ones are shuffled (stratified by their rarest
    class) to fill what is missing. ``seed`` makes the shuffle reproducible; the
    server picks one when it is omitted and always records it in the config.
    """

    model_config = _STRICT
    train: Probability = 0.7
    val: Probability = 0.2
    test: Probability = 0.1
    seed: Seed | None = None

    @model_validator(mode="after")
    def _sums_to_one(self) -> SplitRatios:
        if not math.isclose(self.train + self.val + self.test, 1.0, abs_tol=1e-6):
            raise ValueError("train + val + test must add up to 1")
        return self


# --- preprocessing --------------------------------------------------------------


class StretchResize(BaseModel):
    """Resize to exactly width x height, ignoring the aspect ratio."""

    model_config = _STRICT
    mode: Literal["stretch"]
    width: Side
    height: Side


class FitPadResize(BaseModel):
    """Scale to fit inside width x height, then pad the rest with ``pad_color``."""

    model_config = _STRICT
    mode: Literal["fit_pad"]
    width: Side
    height: Side
    pad_color: str = Field(default="#000000", pattern=r"^#[0-9a-fA-F]{6}$")


class FitCropResize(BaseModel):
    """Scale to cover width x height, then crop the overflow around the centre."""

    model_config = _STRICT
    mode: Literal["fit_crop"]
    width: Side
    height: Side


Resize = Annotated[
    StretchResize | FitPadResize | FitCropResize, Field(discriminator="mode")
]


class Preprocessing(BaseModel):
    """Applied to every split, in this order: auto-orient, resize, grayscale."""

    model_config = _STRICT
    auto_orient: bool = False
    resize: Resize | None = None
    grayscale: bool = False


# --- augmentation ---------------------------------------------------------------


class HorizontalFlip(BaseModel):
    model_config = _STRICT
    type: Literal["horizontal_flip"]
    probability: Probability = 0.5


class VerticalFlip(BaseModel):
    model_config = _STRICT
    type: Literal["vertical_flip"]
    probability: Probability = 0.5


class Rotation(BaseModel):
    """Rotate by a random angle in [-max_degrees, +max_degrees]; boxes are re-fitted."""

    model_config = _STRICT
    type: Literal["rotation"]
    max_degrees: Annotated[float, Field(gt=0, le=180, allow_inf_nan=False)] = 15
    probability: Probability = 0.5


class Brightness(BaseModel):
    """Scale brightness by a random factor in [1 - limit, 1 + limit]."""

    model_config = _STRICT
    type: Literal["brightness"]
    limit: Annotated[float, Field(gt=0, le=0.9, allow_inf_nan=False)] = 0.2
    probability: Probability = 0.5


class Mosaic(BaseModel):
    """With this probability an augmented copy is a 2x2 mosaic of train images."""

    model_config = _STRICT
    type: Literal["mosaic"]
    probability: Probability = 0.5


AugmentationStep = Annotated[
    HorizontalFlip | VerticalFlip | Rotation | Brightness | Mosaic,
    Field(discriminator="type"),
]


class Augmentation(BaseModel):
    """Train images only: ``copies_per_image`` extra images each; originals are kept."""

    model_config = _STRICT
    copies_per_image: Annotated[int, Field(ge=1, le=MAX_COPIES)] = 1
    steps: Annotated[list[AugmentationStep], Field(min_length=1, max_length=5)]

    @field_validator("steps")
    @classmethod
    def _each_type_once(cls, steps: list[AugmentationStep]) -> list[AugmentationStep]:
        kinds = [s.type for s in steps]
        if len(set(kinds)) != len(kinds):
            raise ValueError("each augmentation type may be listed only once")
        return steps


class VersionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=200, pattern=r"^[^\x00]*$")
    splits: SplitRatios = Field(default_factory=SplitRatios)
    preprocessing: Preprocessing = Field(default_factory=Preprocessing)
    augmentation: Augmentation | None = None
    # Boxes losing more than this share of their area (crop, rotation, mosaic)
    # are dropped instead of kept as slivers.
    min_box_visibility: Probability = 0.3
