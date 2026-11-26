"""The same tiny dataset written in every archive layout the importers accept.

Archives are built in memory (no binary fixtures in git). Text files are written
here by hand, deliberately *not* with the exporters under test.
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass
from typing import Literal

from tests.conftest import png_bytes

Fmt = Literal["coco", "yolo", "voc"]
Box = tuple[str, float, float, float, float]  # class, x, y, w, h (pixels)


@dataclass(frozen=True)
class Img:
    name: str
    w: int
    h: int
    color: str
    split: str | None  # split the layout puts it in (None: layout has no splits)
    boxes: tuple[Box, ...]

    @property
    def stem(self) -> str:
        return self.name.rsplit(".", 1)[0]

    @property
    def png(self) -> bytes:
        return png_bytes(self.w, self.h, self.color)


CLASSES = ["cat", "dog"]
CAT = Img(
    "cat.png",
    200,
    100,
    "red",
    "train",
    (("cat", 20, 10, 100, 50), ("dog", 0, 0, 200, 100)),
)
DOG = Img("dog.png", 100, 80, "blue", "val", (("dog", 10, 20, 30, 40),))
BARE = Img("bare.png", 50, 50, "green", "test", ())
IMAGES = (CAT, DOG, BARE)

EXPECTED: dict[str, list[Box]] = {i.name: list(i.boxes) for i in IMAGES}


@dataclass(frozen=True)
class Layout:
    id: str
    fmt: Fmt
    files: dict[str, bytes]
    splits: dict[str, str | None]  # image file name -> split the importer should see

    @property
    def zip(self) -> bytes:
        return zip_bytes(self.files)


def zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


# --- text writers (independent of freeflow.domain.export) --------------------------


def _yolo(img: Img) -> bytes:
    lines = [
        f"{CLASSES.index(c)} {(x + w / 2) / img.w:.6f} {(y + h / 2) / img.h:.6f}"
        f" {w / img.w:.6f} {h / img.h:.6f}"
        for c, x, y, w, h in img.boxes
    ]
    return "\n".join(lines).encode()


def _coco(imgs: tuple[Img, ...], category_ids: dict[str, int] | None = None) -> bytes:
    ids = category_ids or {c: i for i, c in enumerate(CLASSES, start=1)}
    anns = [
        {
            "id": 0,
            "image_id": n,
            "category_id": ids[c],
            "bbox": [x, y, w, h],
            "iscrowd": 0,
        }
        for n, img in enumerate(imgs, start=1)
        for c, x, y, w, h in img.boxes
    ]
    for i, a in enumerate(anns, start=1):
        a["id"] = i
    return json.dumps(
        {
            "images": [
                {"id": n, "file_name": i.name, "width": i.w, "height": i.h}
                for n, i in enumerate(imgs, start=1)
            ],
            "annotations": anns,
            "categories": [{"id": v, "name": k} for k, v in ids.items()],
        }
    ).encode()


def _voc(img: Img, filename: str | None = None) -> bytes:
    objects = "".join(
        f"<object><name>{c}</name><bndbox><xmin>{x:g}</xmin><ymin>{y:g}</ymin>"
        f"<xmax>{x + w:g}</xmax><ymax>{y + h:g}</ymax></bndbox></object>"
        for c, x, y, w, h in img.boxes
    )
    return (
        f"<annotation><filename>{filename or img.name}</filename>"
        f"<size><width>{img.w}</width><height>{img.h}</height><depth>3</depth></size>"
        f"{objects}</annotation>"
    ).encode()


_NAMES_YAML = b"path: .\ntrain: images/train\nnames:\n  - cat\n  - dog\n"
_NAMES_DICT_YAML = b"nc: 2\nnames:\n  0: cat\n  1: dog\n"


# --- layouts -----------------------------------------------------------------------


def _yolo_exporter() -> Layout:
    files: dict[str, bytes] = {"classes.txt": b"cat\ndog\n"}
    for i in IMAGES:
        files[f"images/{i.name}"] = i.png
        files[f"labels/{i.stem}.txt"] = _yolo(i)
    return Layout("yolo-exporter", "yolo", files, {i.name: None for i in IMAGES})


def _yolo_type_first() -> Layout:
    files: dict[str, bytes] = {"data.yaml": _NAMES_YAML}
    for i in IMAGES:
        files[f"images/{i.split}/{i.name}"] = i.png
        files[f"labels/{i.split}/{i.stem}.txt"] = _yolo(i)
    return Layout("yolo-images-train", "yolo", files, {i.name: i.split for i in IMAGES})


def _yolo_split_first() -> Layout:
    files: dict[str, bytes] = {"data.yaml": _NAMES_DICT_YAML}
    folder = {"train": "train", "val": "valid", "test": "test"}  # Roboflow says "valid"
    for i in IMAGES:
        assert i.split is not None
        files[f"{folder[i.split]}/images/{i.name}"] = i.png
        files[f"{folder[i.split]}/labels/{i.stem}.txt"] = _yolo(i)
    return Layout("yolo-train-images", "yolo", files, {i.name: i.split for i in IMAGES})


def _yolo_wrapped() -> Layout:
    files: dict[str, bytes] = {
        "my-dataset-v1/classes.txt": b"cat\ndog\n",
        "__MACOSX/my-dataset-v1/._classes.txt": b"junk",
        "my-dataset-v1/.DS_Store": b"junk",
    }
    for i in IMAGES:
        files[f"my-dataset-v1/images/{i.name}"] = i.png
        files[f"my-dataset-v1/labels/{i.stem}.txt"] = _yolo(i)
    return Layout("yolo-wrapped", "yolo", files, {i.name: None for i in IMAGES})


def _yolo_flat() -> Layout:
    files: dict[str, bytes] = {"classes.txt": b"cat\ndog\n"}
    for i in IMAGES:
        files[i.name] = i.png
        files[f"{i.stem}.txt"] = _yolo(i)
    return Layout("yolo-flat", "yolo", files, {i.name: None for i in IMAGES})


def _coco_exporter() -> Layout:
    files: dict[str, bytes] = {"annotations.json": _coco(IMAGES)}
    for i in IMAGES:
        files[f"images/{i.name}"] = i.png
    return Layout("coco-exporter", "coco", files, {i.name: None for i in IMAGES})


def _coco_split_jsons() -> Layout:
    """One json per split, annotations/ next to images/<split>/, own category ids."""
    files: dict[str, bytes] = {
        "annotations/train.json": _coco((CAT,)),
        "annotations/val.json": _coco((DOG,), {"dog": 7}),
        "annotations/test.json": _coco((BARE,), {"cat": 1}),
    }
    for i in IMAGES:
        files[f"images/{i.split}/{i.name}"] = i.png
    return Layout("coco-split-jsons", "coco", files, {i.name: i.split for i in IMAGES})


def _coco_roboflow() -> Layout:
    files: dict[str, bytes] = {}
    folder = {"train": "train", "val": "valid", "test": "test"}
    for i in IMAGES:
        assert i.split is not None
        files[f"{folder[i.split]}/_annotations.coco.json"] = _coco((i,))
        files[f"{folder[i.split]}/{i.name}"] = i.png
    return Layout("coco-roboflow", "coco", files, {i.name: i.split for i in IMAGES})


def _coco_2017() -> Layout:
    """COCO-2017 naming: split only in the json file name and the image folder."""
    files: dict[str, bytes] = {
        "annotations/instances_train2017.json": _coco((CAT, BARE)),
        "annotations/instances_val2017.json": _coco((DOG,)),
        "train2017/cat.png": CAT.png,
        "val2017/dog.png": DOG.png,
        "train2017/bare.png": BARE.png,
    }
    return Layout(
        "coco-2017",
        "coco",
        files,
        {"cat.png": "train", "bare.png": "train", "dog.png": "val"},
    )


def _voc_exporter() -> Layout:
    files: dict[str, bytes] = {}
    for i in IMAGES:
        files[f"images/{i.name}"] = i.png
        files[f"annotations/{i.stem}.xml"] = _voc(i)
    return Layout("voc-exporter", "voc", files, {i.name: None for i in IMAGES})


def _voc_standard() -> Layout:
    """VOC2007 tree under one wrapper; <filename> is stale, stems must win."""
    files: dict[str, bytes] = {"VOC2007/ImageSets/Main/train.txt": b"cat\ndog\nbare\n"}
    for i in IMAGES:
        files[f"VOC2007/JPEGImages/{i.name}"] = i.png
        files[f"VOC2007/Annotations/{i.stem}.xml"] = _voc(i, filename="stale-name.jpg")
    return Layout("voc-standard", "voc", files, {i.name: None for i in IMAGES})


def _voc_split_dirs() -> Layout:
    files: dict[str, bytes] = {}
    for i in IMAGES:
        files[f"{i.split}/JPEGImages/{i.name}"] = i.png
        files[f"{i.split}/Annotations/{i.stem}.xml"] = _voc(i)
    return Layout("voc-train-dirs", "voc", files, {i.name: i.split for i in IMAGES})


LAYOUTS: list[Layout] = [
    _yolo_exporter(),
    _yolo_type_first(),
    _yolo_split_first(),
    _yolo_wrapped(),
    _yolo_flat(),
    _coco_exporter(),
    _coco_split_jsons(),
    _coco_roboflow(),
    _coco_2017(),
    _voc_exporter(),
    _voc_standard(),
    _voc_split_dirs(),
]
