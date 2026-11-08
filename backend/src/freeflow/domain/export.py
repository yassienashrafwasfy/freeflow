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
