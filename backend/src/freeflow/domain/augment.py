"""Preprocessing and augmentation of one image and its boxes (Albumentations).

Everything geometric goes through a single bbox-aware ``Compose`` so the boxes
move with the pixels. Boxes are ``(class position, x, y, w, h)`` in pixels.

Determinism: preprocessing has no randomness; augmentation takes an explicit
integer seed (``Compose(seed=...)``), never the global RNGs.
"""

from __future__ import annotations

import os

# Albumentations phones home for a newer version on import; the worker has no route out.
os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import albumentations as A  # noqa: N812
import cv2
import numpy as np

from freeflow.domain.imaging import Pixels
from freeflow.domain.version_config import (
    Brightness,
    FitCropResize,
    FitPadResize,
    HorizontalFlip,
    Preprocessing,
    Rotation,
    StretchResize,
    VerticalFlip,
)

cv2.setNumThreads(1)  # reproducible and friendly to the container's CPU limit

Box5 = tuple[int, float, float, float, float]  # class position, x, y, w, h
_LABELS = "labels"
_PRECISION = 3  # box coordinates are rounded to 0.001 px: float32 noise, not geometry
MOSAIC_PARTNERS = 3  # images combined with the primary one


@dataclass(frozen=True, slots=True)
class Sample:
    """An image with its boxes (the pixels are never mutated in place)."""

    pixels: Pixels
    boxes: Sequence[Box5]


def _bbox_params(min_visibility: float) -> A.BboxParams:
    return A.BboxParams(
        format="pascal_voc",
        label_fields=[_LABELS],
        min_visibility=min_visibility,
        clip=True,
        filter_invalid_bboxes=True,
    )


def _split(boxes: Sequence[Box5]) -> tuple[list[list[float]], list[int]]:
    return (
        [[x, y, x + w, y + h] for _, x, y, w, h in boxes],
        [c for c, *_ in boxes],
    )


def _join(
    bboxes: Sequence[Sequence[float]], labels: Sequence[Any], width: int, height: int
) -> list[Box5]:
    out: list[Box5] = []
    for (x1, y1, x2, y2), label in zip(bboxes, labels, strict=True):
        x1, y1 = max(round(x1, _PRECISION), 0.0), max(round(y1, _PRECISION), 0.0)
        x2, y2 = min(round(x2, _PRECISION), float(width)), min(
            round(y2, _PRECISION), float(height)
        )
        if x2 > x1 and y2 > y1:
            out.append(
                (
                    int(label),
                    x1,
                    y1,
                    round(x2 - x1, _PRECISION),
                    round(y2 - y1, _PRECISION),
                )
            )
    return out


def _run(
    transforms: Sequence[Any],
    sample: Sample,
    min_visibility: float,
    seed: int | None = None,
    extra: dict[str, Any] | None = None,
) -> Sample:
    if not any(isinstance(t, A.DualTransform) for t in transforms):
        # Pixel-only ops (brightness, grayscale) cannot move boxes; Albumentations
        # would only warn that nothing processes them.
        out_image = A.Compose(list(transforms), seed=seed)(image=sample.pixels)["image"]
        return Sample(out_image, sample.boxes)
    bboxes, labels = _split(sample.boxes)
    compose = A.Compose(
        list(transforms), bbox_params=_bbox_params(min_visibility), seed=seed
    )
    out = compose(
        image=sample.pixels, bboxes=bboxes, **{_LABELS: labels}, **(extra or {})
    )
    image: Pixels = out["image"]
    height, width = image.shape[:2]
    return Sample(image, _join(out["bboxes"], out[_LABELS], width, height))


# --- preprocessing -----------------------------------------------------------------


def exif_ops(orientation: int) -> list[Any]:
    """Transforms that do to pixels and boxes what ``ImageOps.exif_transpose`` does."""
    h, v, t = A.HorizontalFlip(p=1), A.VerticalFlip(p=1), A.Transpose(p=1)
    return {
        2: [h],
        3: [h, v],
        4: [v],
        5: [t],
        6: [t, h],
        7: [t, h, v],
        8: [t, v],
    }.get(orientation, [])


def _hex_rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def resize_ops(
    resize: StretchResize | FitPadResize | FitCropResize, height: int, width: int
) -> list[Any]:
    """Transforms that bring a ``width`` x ``height`` image to the configured size."""
    tw, th = resize.width, resize.height
    if isinstance(resize, StretchResize):
        nw, nh = tw, th
    else:
        pick = min if isinstance(resize, FitPadResize) else max
        scale = pick(tw / width, th / height)
        nw, nh = max(1, round(width * scale)), max(1, round(height * scale))
    ops: list[Any] = []
    if (nh, nw) != (height, width):
        ops.append(A.Resize(nh, nw, area_for_downscale="image"))
    if isinstance(resize, FitPadResize) and (nh, nw) != (th, tw):
        ops.append(
            A.PadIfNeeded(
                th,
                tw,
                position="center",
                border_mode=cv2.BORDER_CONSTANT,
                fill=_hex_rgb(resize.pad_color),
            )
        )
    if isinstance(resize, FitCropResize) and (nh, nw) != (th, tw):
        ops.append(A.CenterCrop(th, tw))
    return ops


def needs_pixels(pre: Preprocessing, orientation: int, height: int, width: int) -> bool:
    """False when preprocessing leaves the image untouched (bytes can be copied)."""
    if pre.grayscale or (pre.auto_orient and exif_ops(orientation)):
        return True
    return pre.resize is not None and bool(resize_ops(pre.resize, height, width))


def preprocess(
    sample: Sample, pre: Preprocessing, orientation: int, min_visibility: float
) -> Sample:
    ops: list[Any] = []
    height, width = sample.pixels.shape[:2]
    if pre.auto_orient:
        ops += exif_ops(orientation)
        if orientation in (5, 6, 7, 8):
            height, width = width, height
    if pre.resize is not None:
        ops += resize_ops(pre.resize, height, width)
    if pre.grayscale:
        ops.append(A.ToGray(num_output_channels=3, p=1))
    return _run(ops, sample, min_visibility) if ops else sample


# --- augmentation ------------------------------------------------------------------


def augmentation_ops(
    steps: Sequence[Any], with_mosaic: bool, height: int, width: int
) -> list[Any]:
    """The Compose for one copy: optional mosaic first, then the configured steps.

    Probabilities of the steps are honoured; the mosaic itself is decided by the
    caller (it needs three partner images), so it always applies here.
    """
    ops: list[Any] = []
    if with_mosaic:
        ops.append(
            A.Mosaic(
                grid_yx=(2, 2),
                target_size=(height, width),
                cell_shape=(height, width),
                center_range=(0.3, 0.7),
                fit_mode="contain",
                fill=0,
                p=1,
            )
        )
    for step in steps:
        if isinstance(step, HorizontalFlip):
            ops.append(A.HorizontalFlip(p=step.probability))
        elif isinstance(step, VerticalFlip):
            ops.append(A.VerticalFlip(p=step.probability))
        elif isinstance(step, Rotation):
            ops.append(
                A.Rotate(
                    limit=(-step.max_degrees, step.max_degrees),
                    border_mode=cv2.BORDER_CONSTANT,
                    fill=0,
                    p=step.probability,
                )
            )
        elif isinstance(step, Brightness):
            ops.append(
                A.RandomBrightnessContrast(
                    brightness_limit=(-step.limit, step.limit),
                    contrast_limit=(0, 0),
                    p=step.probability,
                )
            )
        # Mosaic is not a per-image op: the caller decides it via `partners`.
    return ops


def augment(
    sample: Sample,
    steps: Sequence[Any],
    min_visibility: float,
    seed: int,
    partners: Sequence[Sample] = (),
) -> Sample:
    """One augmented copy; ``partners`` (three samples) make it a mosaic."""
    height, width = sample.pixels.shape[:2]
    ops = augmentation_ops(steps, bool(partners), height, width)
    extra: dict[str, Any] = {}
    if partners:
        extra["mosaic_metadata"] = [
            {
                "image": p.pixels,
                "bboxes": _split(p.boxes)[0],
                _LABELS: _split(p.boxes)[1],
            }
            for p in partners
        ]
    return _run(ops, sample, min_visibility, seed, extra)


def same(a: Sample, b: Sample) -> bool:
    return a.pixels.shape == b.pixels.shape and bool(
        np.array_equal(a.pixels, b.pixels) and list(a.boxes) == list(b.boxes)
    )
