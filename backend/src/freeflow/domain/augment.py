"""Preprocessing and augmentation of one image and its boxes (Albumentations).

Everything geometric goes through a single bbox-aware ``Compose`` so the boxes
move with the pixels. Boxes are ``(class position, x, y, w, h)`` in pixels.

Determinism: preprocessing has no randomness; augmentation takes an explicit
integer seed (``Compose(seed=...)``), never the global RNGs.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict

# Albumentations phones home for a newer version on import; the worker has no route out.
os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")

from collections.abc import Callable, Hashable, Sequence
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


class _Pipeline:
    """A composed pipeline, reused across calls; the lock guards its random state."""

    __slots__ = ("compose", "dual", "lock")

    def __init__(self, ops: Sequence[Any], min_visibility: float) -> None:
        self.dual = any(isinstance(t, A.DualTransform) for t in ops)
        # Pixel-only ops (brightness, grayscale) cannot move boxes; Albumentations
        # would only warn that nothing processes them.
        self.compose = (
            A.Compose(list(ops), bbox_params=_bbox_params(min_visibility))
            if self.dual
            else A.Compose(list(ops))
        )
        self.lock = threading.Lock()


# Building a Compose validates every transform with pydantic and ``inspect``, which
# costs more than running it on a small image. Pipelines are therefore built once per
# distinct *spec* and reused; the seed is applied on every call (``set_random_seed``
# rebuilds all generators exactly like ``Compose(seed=...)`` does), never cached.
PIPELINE_CACHE_SIZE = 256  # distinct pipelines kept (LRU); 0 disables the cache
_pipelines: OrderedDict[tuple[Any, float], _Pipeline] = OrderedDict()
_pipelines_lock = threading.Lock()


def clear_pipeline_cache() -> None:
    with _pipelines_lock:
        _pipelines.clear()


def _pipeline(
    spec: Hashable, build: Callable[[], Sequence[Any]], min_visibility: float
) -> _Pipeline:
    key = (spec, min_visibility)
    with _pipelines_lock:
        found = _pipelines.get(key)
        if found is not None:
            _pipelines.move_to_end(key)
            return found
    built = _Pipeline(build(), min_visibility)  # outside the lock: slow, pure
    if PIPELINE_CACHE_SIZE > 0:
        with _pipelines_lock:
            # A racing thread may have built the same one: keep the first.
            built = _pipelines.setdefault(key, built)
            _pipelines.move_to_end(key)
            while len(_pipelines) > PIPELINE_CACHE_SIZE:
                _pipelines.popitem(last=False)
    return built


def _run(
    key: Hashable,
    build: Callable[[], Sequence[Any]],
    sample: Sample,
    min_visibility: float,
    seed: int | None = None,
    extra: dict[str, Any] | None = None,
) -> Sample:
    """Run the pipeline ``build()`` makes (cached under ``key``) on one sample."""
    pipe = _pipeline(key, build, min_visibility)
    with pipe.lock:
        if seed is not None:
            pipe.compose.set_random_seed(seed)
        if not pipe.dual:
            return Sample(pipe.compose(image=sample.pixels)["image"], sample.boxes)
        bboxes, labels = _split(sample.boxes)
        out = pipe.compose(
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


_ResizeConfig = StretchResize | FitPadResize | FitCropResize


def _resize_plan(resize: _ResizeConfig, height: int, width: int) -> tuple[int, int]:
    """Size ``(nh, nw)`` the image is scaled to before padding or cropping."""
    if isinstance(resize, StretchResize):
        return resize.height, resize.width
    pick = min if isinstance(resize, FitPadResize) else max
    scale = pick(resize.width / width, resize.height / height)
    return max(1, round(height * scale)), max(1, round(width * scale))


def resize_ops(resize: _ResizeConfig, height: int, width: int) -> list[Any]:
    """Transforms that bring a ``width`` x ``height`` image to the configured size."""
    tw, th = resize.width, resize.height
    nh, nw = _resize_plan(resize, height, width)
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
    return pre.resize is not None and _resize_changes(pre.resize, height, width)


def _resize_changes(resize: _ResizeConfig, height: int, width: int) -> bool:
    """True when ``resize_ops`` is not empty (decided without building transforms)."""
    plan = _resize_plan(resize, height, width)
    return plan != (height, width) or plan != (resize.height, resize.width)


def preprocess(
    sample: Sample, pre: Preprocessing, orientation: int, min_visibility: float
) -> Sample:
    height, width = sample.pixels.shape[:2]
    exif = orientation if pre.auto_orient and 2 <= orientation <= 8 else 0
    if exif in (5, 6, 7, 8):
        height, width = width, height
    resize = pre.resize
    if resize is not None and not _resize_changes(resize, height, width):
        resize = None
    if not (exif or resize or pre.grayscale):
        return sample
    # What the transforms depend on. For a stretch to a fixed size every source size
    # shares one pipeline; for fit modes the scaled size is part of the key.
    key = (
        "pre",
        exif,
        (
            None
            if resize is None
            else (
                resize.model_dump_json(),
                _resize_plan(resize, height, width) != (height, width),
                _resize_plan(resize, height, width),
            )
        ),
        pre.grayscale,
    )

    def build() -> list[Any]:
        ops = exif_ops(exif)
        if resize is not None:
            ops += resize_ops(resize, height, width)
        if pre.grayscale:
            ops.append(A.ToGray(num_output_channels=3, p=1))
        return ops

    return _run(key, build, sample, min_visibility)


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
    extra: dict[str, Any] = {}
    if partners:
        extra["mosaic_metadata"] = [
            {"image": p.pixels, "bboxes": bboxes, _LABELS: labels}
            for p in partners
            for bboxes, labels in [_split(p.boxes)]
        ]
    # Only the mosaic depends on the image size, so only it puts the size in the key.
    key = (
        "aug",
        tuple(s.model_dump_json() for s in steps),
        (height, width) if partners else None,
    )
    return _run(
        key,
        lambda: augmentation_ops(steps, bool(partners), height, width),
        sample,
        min_visibility,
        seed,
        extra,
    )


def same(a: Sample, b: Sample) -> bool:
    return a.pixels.shape == b.pixels.shape and bool(
        np.array_equal(a.pixels, b.pixels) and list(a.boxes) == list(b.boxes)
    )
