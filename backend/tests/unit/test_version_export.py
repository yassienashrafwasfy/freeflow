"""Version archive layout: split folders, unique names, streamed zip."""

from __future__ import annotations

import io
import json
import zipfile

import yaml

from freeflow.domain.export import (
    Annotation,
    TextEntry,
    VersionImage,
    stream_zip,
    version_entries,
)
from freeflow.domain.geometry import Box

CLASSES = ["cat", "dog"]


def img(split: str, name: str, key: str, *boxes: Annotation) -> VersionImage:
    return VersionImage(split, name, key, 100, 50, list(boxes))


IMAGES = [
    img("train", "a.png", "k1", Annotation("cat", Box(10, 5, 20, 10))),
    img("val", "a.png", "k2", Annotation("dog", Box(0, 0, 100, 50))),
    img("train", "a.png", "k3"),
    img("train", "b.png", "k4"),
]


def paths(fmt: str, images: list[VersionImage] = IMAGES) -> list[str]:
    return [e.path for e in version_entries(fmt, images, CLASSES)]  # type: ignore[arg-type]


def test_coco_layout_has_one_folder_per_nonempty_split() -> None:
    assert paths("coco") == [
        "train/_annotations.coco.json",
        "train/a.png",
        "train/a-3.png",  # unique across the whole version, not just per split
        "train/b.png",
        "valid/_annotations.coco.json",
        "valid/a-2.png",
    ]


def test_names_are_unique_over_the_whole_version() -> None:
    names = [p.rsplit("/", 1)[1] for p in paths("coco") if p.endswith(".png")]
    assert sorted(names) == ["a-2.png", "a-3.png", "a.png", "b.png"]


def test_yolo_has_data_yaml_images_and_labels() -> None:
    entries = list(version_entries("yolo", IMAGES, CLASSES))
    first = entries[0]
    assert isinstance(first, TextEntry) and first.path == "data.yaml"
    config = yaml.safe_load(first.text)
    assert config["names"] == CLASSES and config["nc"] == 2
    assert config["train"] == "train/images" and config["val"] == "valid/images"
    assert "test" not in config  # no test images, no test entry
    got = {e.path for e in entries[1:]}
    assert "train/images/a.png" in got and "train/labels/a.txt" in got
    assert "valid/labels/a-2.txt" in got and "train/labels/a-3.txt" in got
    assert not any(p.startswith("test/") for p in got)


def test_voc_has_an_xml_next_to_each_image() -> None:
    got = set(paths("voc"))
    for image in ("train/a.png", "train/b.png"):
        assert image in got and image.replace(".png", ".xml") in got


def test_coco_json_lists_every_class_in_each_split() -> None:
    entries = {e.path: e for e in version_entries("coco", IMAGES, CLASSES)}
    doc = json.loads(entries["valid/_annotations.coco.json"].text)  # type: ignore[union-attr]
    assert [c["name"] for c in doc["categories"]] == CLASSES
    assert len(doc["images"]) == 1 and doc["annotations"][0]["category_id"] == 2


def test_class_names_with_yaml_specials_survive() -> None:
    odd = ["a: b", "- c", "yes", "ünï"]
    entry = next(iter(version_entries("yolo", IMAGES, odd)))
    assert yaml.safe_load(entry.text)["names"] == odd  # type: ignore[union-attr]


def test_empty_version_gives_only_the_yaml() -> None:
    assert paths("yolo", []) == ["data.yaml"]
    assert paths("coco", []) == []


def test_stream_zip_is_valid_chunked_and_reproducible() -> None:
    blobs = {"k1": b"\x89PNG-one", "k2": b"two", "k3": b"three", "k4": b"four"}
    gets: list[str] = []

    def fetch(key: str) -> bytes:
        gets.append(key)
        return blobs[key]

    chunks = list(stream_zip(version_entries("voc", IMAGES, CLASSES), fetch))
    assert len(chunks) > 3  # produced incrementally, not as one blob
    data = b"".join(chunks)
    z = zipfile.ZipFile(io.BytesIO(data))
    assert z.testzip() is None
    assert z.read("train/a.png") == blobs["k1"]
    assert z.getinfo("train/a.png").compress_type == zipfile.ZIP_STORED
    assert z.getinfo("train/a.xml").compress_type == zipfile.ZIP_DEFLATED
    again = b"".join(stream_zip(version_entries("voc", IMAGES, CLASSES), fetch))
    assert again == data  # fixed timestamps: byte-identical
