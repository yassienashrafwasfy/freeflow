"""Pure exporters: COCO JSON, YOLO txt, Pascal VOC XML."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

import yaml

from freeflow.domain import native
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
    if (fast := native.yolo_text(image, classes)) is not None:
        return fast
    lines = [
        f"{classes.index(a.class_name)} "
        f"{a.box.cx / image.width:.6f} {a.box.cy / image.height:.6f} "
        f"{a.box.w / image.width:.6f} {a.box.h / image.height:.6f}"
        for a in image.annotations
    ]
    return "\n".join(lines)


def to_coco(images: Sequence[AnnotatedImage], classes: Sequence[str]) -> str:
    if (fast := native.coco_json(images, classes)) is not None:
        return fast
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
    if (fast := native.voc_write(image)) is not None:
        return fast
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


# --- dataset-version export (split folders, streamed zip) -----------------------

SPLIT_FOLDERS = {"train": "train", "val": "valid", "test": "test"}  # Roboflow naming
Format = Literal["coco", "yolo", "voc"]


@dataclass(frozen=True, slots=True)
class VersionImage:
    """One output image of a version with its (still non-unique) file name."""

    split: str
    file_name: str
    storage_key: str
    width: int
    height: int
    annotations: Sequence[Annotation]


@dataclass(frozen=True, slots=True)
class TextEntry:
    path: str
    text: str


@dataclass(frozen=True, slots=True)
class BlobEntry:
    path: str
    storage_key: str


def version_entries(
    fmt: Format, images: Sequence[VersionImage], class_names: Sequence[str]
) -> Iterator[TextEntry | BlobEntry]:
    """Archive entries of a version: ``train/``, ``valid/`` and ``test/`` folders.

    File names are made unique across the *whole* version (``a.png``, ``a-2.png``)
    so no label or annotation file can overwrite another, whatever its split.
    Splits without images get no folder. Layouts are the ones Roboflow writes and
    this app's importer reads back: COCO ``<split>/_annotations.coco.json`` next
    to the images, YOLO ``data.yaml`` plus ``<split>/images`` and ``<split>/labels``,
    VOC ``<split>/<name>`` next to ``<name>.xml``.
    """
    names = unique_names([i.file_name for i in images])
    by_split: dict[str, list[tuple[str, VersionImage]]] = {s: [] for s in SPLIT_FOLDERS}
    for name, image in zip(names, images, strict=True):
        by_split[image.split].append((name, image))
    present = {s: rows for s, rows in by_split.items() if rows}

    if fmt == "yolo":
        config: dict[str, object] = {"path": "."}
        config.update({s: f"{SPLIT_FOLDERS[s]}/images" for s in present})
        config.update({"nc": len(class_names), "names": list(class_names)})
        yield TextEntry(
            "data.yaml", yaml.safe_dump(config, sort_keys=False, allow_unicode=True)
        )
    for split, rows in present.items():
        folder = SPLIT_FOLDERS[split]
        annotated = [
            AnnotatedImage(n, i.width, i.height, i.annotations) for n, i in rows
        ]
        if fmt == "coco":
            yield TextEntry(
                f"{folder}/_annotations.coco.json", to_coco(annotated, class_names)
            )
        for (name, image), item in zip(rows, annotated, strict=True):
            if fmt == "yolo":
                yield BlobEntry(f"{folder}/images/{name}", image.storage_key)
                yield TextEntry(
                    f"{folder}/labels/{stem(name)}.txt", to_yolo_txt(item, class_names)
                )
            else:
                yield BlobEntry(f"{folder}/{name}", image.storage_key)
                if fmt == "voc":
                    yield TextEntry(f"{folder}/{stem(name)}.xml", to_voc_xml(item))


class _Sink:
    """Unseekable write target: collects what the zip writer emits."""

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._pos = 0

    def write(self, data: bytes) -> int:
        self._parts.append(bytes(data))
        self._pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self._pos

    def flush(self) -> None:
        pass

    def drain(self) -> Iterator[bytes]:
        parts, self._parts = self._parts, []
        yield from (p for p in parts if p)


_EPOCH = (1980, 1, 1, 0, 0, 0)  # fixed timestamp: the same version gives the same zip


def stream_zip(
    entries: Iterator[TextEntry | BlobEntry], fetch: Callable[[str], bytes]
) -> Iterator[bytes]:
    """Zip bytes, produced entry by entry (one image in memory at a time).

    Images are already compressed, so they are STOREd; text is DEFLATEd.
    """
    sink = _Sink()
    with zipfile.ZipFile(sink, "w", zipfile.ZIP_DEFLATED) as z:  # type: ignore[call-overload]
        for entry in entries:
            info = zipfile.ZipInfo(entry.path, _EPOCH)
            info.external_attr = 0o644 << 16
            if isinstance(entry, BlobEntry):
                info.compress_type = zipfile.ZIP_STORED
                z.writestr(info, fetch(entry.storage_key))
            else:
                info.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(info, entry.text)
            yield from sink.drain()
    yield from sink.drain()  # the central directory
