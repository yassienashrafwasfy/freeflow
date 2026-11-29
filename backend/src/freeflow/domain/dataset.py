"""Turn a parsed dataset into a validated, write-ready import plan.

Runs entirely in memory (and in a worker thread): decode and hash every image,
convert boxes to pixels, clamp them, and collect *every* problem. Only a plan
without problems is ever written to the database.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from hashlib import sha256

from PIL import Image, UnidentifiedImageError

from freeflow.domain.archive import Archive
from freeflow.domain.export import Annotation
from freeflow.domain.geometry import Box
from freeflow.domain.importers import (
    Format,
    ParsedDataset,
    Problems,
    RawBox,
    parse,
)

# Boxes this close to the border (in pixels) are snapped silently, not counted as
# clamped: normalised YOLO coordinates carry ~1e-6 of rounding.
CLAMP_TOLERANCE = 1e-3
MAX_FILENAME = 255


class ImportRejected(Exception):  # noqa: N818 - reads better than ImportRejectedError
    def __init__(self, problems: Problems) -> None:
        super().__init__(f"{problems.total} problems")
        self.problems = problems


@dataclass(slots=True)
class PlannedImage:
    path: str
    filename: str
    split: str | None
    width: int
    height: int
    content_type: str
    sha256: str
    boxes: list[Annotation]
    clamped: int


@dataclass(slots=True)
class ImportPlan:
    classes: list[str]
    images: list[PlannedImage]


def _probe(data: bytes) -> tuple[int, int, str]:
    with Image.open(io.BytesIO(data)) as im:
        im.verify()
        return im.size[0], im.size[1], (im.format or "").lower()


def _plan_box(raw: RawBox, width: int, height: int) -> tuple[Box, bool] | None:
    """The pixel box, and whether it had to be clamped; None if fully outside."""
    sx, sy = (width, height) if raw.normalized else (1, 1)
    try:
        box = Box(raw.x * sx, raw.y * sy, raw.w * sx, raw.h * sy)
    except ValueError:  # empty box (the parsers already reject these)
        return None
    if box.x >= 0 and box.y >= 0 and box.x2 <= width and box.y2 <= height:
        return box, False  # untouched: no float drift from re-deriving the size
    try:
        clamped = box.clamp(width, height)
    except ValueError:
        return None
    moved = max(
        abs(clamped.x - box.x),
        abs(clamped.y - box.y),
        abs(clamped.x2 - box.x2),
        abs(clamped.y2 - box.y2),
    )
    return clamped, moved > CLAMP_TOLERANCE


def build_plan(
    archive: Archive, parsed: ParsedDataset, problems: Problems, max_boxes: int
) -> ImportPlan:
    if not parsed.images:
        problems.add("", "", "no images found in the archive")
    planned: list[PlannedImage] = []
    for img in parsed.images:
        filename = img.path.rsplit("/", 1)[-1]
        if len(filename) > MAX_FILENAME:
            problems.add(
                img.path, "", f"file name is longer than {MAX_FILENAME} characters"
            )
            continue
        data = archive.read(img.path)
        try:
            width, height, fmt = _probe(data)
        except (
            UnidentifiedImageError,
            Image.DecompressionBombError,
            OSError,
            SyntaxError,
            ValueError,
        ):
            problems.add(img.path, "", "not a readable image")
            continue
        if img.declared_size is not None and img.declared_size != (width, height):
            dw, dh = img.declared_size
            problems.add(
                img.source,
                "",
                f"{img.path} is {width}x{height} but the annotations say {dw}x{dh}",
            )
            continue
        if len(img.boxes) > max_boxes:
            problems.add(img.source, "", f"{img.path} has more than {max_boxes} boxes")
            continue
        boxes: list[Annotation] = []
        clamped = 0
        for raw in img.boxes:
            result = _plan_box(raw, width, height)
            if result is None:
                problems.add(
                    raw.file,
                    raw.location,
                    f"box lies outside the {width}x{height} image {img.path}",
                )
                continue
            boxes.append(Annotation(raw.class_name, result[0]))
            clamped += result[1]
        planned.append(
            PlannedImage(
                img.path,
                filename,
                img.split,
                width,
                height,
                f"image/{fmt}",
                sha256(data).hexdigest(),
                boxes,
                clamped,
            )
        )
    return ImportPlan(parsed.classes, planned)


def plan_import(archive: Archive, fmt: Format, max_boxes: int) -> ImportPlan:
    """Parse and validate; raises :class:`ImportRejected` listing every problem."""
    problems = Problems()
    plan = build_plan(archive, parse(fmt, archive, problems), problems, max_boxes)
    if problems:
        raise ImportRejected(problems)
    return plan
