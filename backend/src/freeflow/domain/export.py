"""Pure exporters: COCO JSON, YOLO txt, Pascal VOC XML."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass

from freeflow.domain.geometry import Box


@dataclass(frozen=True, slots=True)
class Annotation:
    class_name: str
    box: Box


@dataclass(frozen=True, slots=True)
class AnnotatedImage:
    file_name: str
    width: int
    height: int
    annotations: Sequence[Annotation]


def stem(name: str) -> str:
    return name.rsplit(".", 1)[0]


def unique_names(names: Sequence[str]) -> list[str]:
    """Make every file stem unique so label/annotation files cannot collide.

    The first image keeps its name; later ones that share a stem with an
    earlier one become ``a-2.jpg``, ``a-3.jpg`` ... in input order (callers pass
    images ordered by id, which makes the result deterministic). Names that are
    already unique are never touched, even if they look like a generated suffix.
    """
    taken = {stem(n) for n in names}  # every original stem stays reserved
    claimed: set[str] = set()
    out: list[str] = []
    for name in names:
        if stem(name) not in claimed:
            claimed.add(stem(name))
            out.append(name)
            continue
        base, dot, ext = name.rpartition(".")
        if not dot:
            base, ext = name, ""
        n = 2
        while f"{base}-{n}" in taken | claimed:
            n += 1
        claimed.add(f"{base}-{n}")
        out.append(f"{base}-{n}{dot}{ext}")
    return out


def _num(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


def to_yolo_txt(image: AnnotatedImage, classes: Sequence[str]) -> str:
    lines = [
        f"{classes.index(a.class_name)} "
        f"{a.box.cx / image.width:.6f} {a.box.cy / image.height:.6f} "
        f"{a.box.w / image.width:.6f} {a.box.h / image.height:.6f}"
        for a in image.annotations
    ]
    return "\n".join(lines)


def to_coco(images: Sequence[AnnotatedImage], classes: Sequence[str]) -> str:
    cat_id = {name: i for i, name in enumerate(classes, start=1)}
    out_images: list[dict[str, object]] = []
    out_anns: list[dict[str, object]] = []
    for image_id, image in enumerate(images, start=1):
        out_images.append(
            {
                "id": image_id,
                "file_name": image.file_name,
                "width": image.width,
                "height": image.height,
            }
        )
        for a in image.annotations:
            out_anns.append(
                {
                    "id": len(out_anns) + 1,
                    "image_id": image_id,
                    "category_id": cat_id[a.class_name],
                    "bbox": [_num(v) for v in (a.box.x, a.box.y, a.box.w, a.box.h)],
                    "area": _num(a.box.w * a.box.h),
                    "iscrowd": 0,
                }
            )
    return json.dumps(
        {
            "images": out_images,
            "annotations": out_anns,
            "categories": [{"id": i, "name": n} for n, i in cat_id.items()],
        }
    )


def to_voc_xml(image: AnnotatedImage) -> str:
    root = ET.Element("annotation")
    ET.SubElement(root, "filename").text = image.file_name
    size = ET.SubElement(root, "size")
    ET.SubElement(size, "width").text = str(image.width)
    ET.SubElement(size, "height").text = str(image.height)
    ET.SubElement(size, "depth").text = "3"
    for a in image.annotations:
        obj = ET.SubElement(root, "object")
        ET.SubElement(obj, "name").text = a.class_name
        bnd = ET.SubElement(obj, "bndbox")
        for tag, v in (
            ("xmin", a.box.x),
            ("ymin", a.box.y),
            ("xmax", a.box.x2),
            ("ymax", a.box.y2),
        ):
            ET.SubElement(bnd, tag).text = str(round(v))
    return ET.tostring(root, encoding="unicode")
