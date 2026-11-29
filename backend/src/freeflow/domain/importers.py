"""Pure importers: YOLO txt, COCO JSON and Pascal VOC XML archives -> raw boxes.

The parsers only read text files and decide which image each box belongs to.
Pixel geometry, clamping and image decoding live in ``freeflow.domain.dataset``.
Every problem found is collected (with file and location) instead of stopping at
the first one, so a caller can report them all at once.
"""

from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Literal

import yaml
from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException

from freeflow.domain import native
from freeflow.domain.archive import SPLITS, Archive, Entry, split_of

MAX_TEXT_BYTES = 64 * 1024**2
MAX_YAML_BYTES = 1024**2
MAX_CLASS_NAME = 100
MAX_PROBLEMS = 1000

Format = Literal["coco", "yolo", "voc"]


@dataclass(frozen=True, slots=True)
class Problem:
    file: str
    location: str  # "line 3", "annotations[17]", "object[2]" or ""
    message: str


class Problems:
    """Collects problems, keeping at most ``MAX_PROBLEMS`` but counting them all."""

    def __init__(self) -> None:
        self.items: list[Problem] = []
        self.total = 0

    def add(self, file: str, location: str, message: str) -> None:
        self.total += 1
        if len(self.items) < MAX_PROBLEMS:
            self.items.append(Problem(file, location, message))

    def __bool__(self) -> bool:
        return self.total > 0


@dataclass(frozen=True, slots=True)
class RawBox:
    """A box as written in the dataset: top-left and size, in pixels or [0, 1] units."""

    class_name: str
    x: float
    y: float
    w: float
    h: float
    normalized: bool
    file: str
    location: str


@dataclass(slots=True)
class ParsedImage:
    path: str
    split: str | None
    boxes: list[RawBox] = field(default_factory=list)
    declared_size: tuple[int, int] | None = None
    source: str = ""  # annotation file that labelled the image ("" if none)


@dataclass(slots=True)
class ParsedDataset:
    classes: list[str]  # every declared class, in dataset order
    images: list[ParsedImage]  # in archive order


# --- helpers ---------------------------------------------------------------------


def _clean_class_name(
    raw: object, problems: Problems, file: str, loc: str
) -> str | None:
    name = (
        raw.strip()
        if isinstance(raw, str)
        else str(raw).strip() if raw is not None else ""
    )
    if not name or len(name) > MAX_CLASS_NAME or "\x00" in name:
        problems.add(
            file, loc, f"class name must be 1-{MAX_CLASS_NAME} characters without NUL"
        )
        return None
    return name


def _decode(data: bytes, path: str, problems: Problems) -> str | None:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        problems.add(path, "", "file is not valid UTF-8 text")
        return None


def _text(
    archive: Archive, path: str, problems: Problems, limit: int | None = None
) -> str | None:
    data = archive.read(path, MAX_TEXT_BYTES if limit is None else limit)
    return _decode(data, path, problems)


def _finite(*values: float) -> bool:
    return all(math.isfinite(v) for v in values)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _hint(path: str) -> str | None:
    """Split named by a directory or by the file stem (``instances_train2017.json``)."""
    parts = path.split("/")
    if (found := split_of(parts)) is not None:
        return found
    stem = parts[-1].lower()
    for word in sorted(SPLITS, key=len, reverse=True):
        at = stem.find(word)
        while at != -1:
            before = stem[at - 1] if at else ""
            after = stem[at + len(word)] if at + len(word) < len(stem) else ""
            if not before.isalpha() and not after.isalpha():
                return SPLITS[word]
            at = stem.find(word, at + 1)
    return None


_MARKERS = frozenset({"images", "labels", "jpegimages", "annotations"})


def pair_key(entry: Entry) -> tuple[str | None, tuple[str, ...], str]:
    """(split, directories, stem) with ``images/labels/...`` and split folders removed.

    ``images/train/a.jpg``, ``train/images/a.jpg`` and ``labels/train/a.txt`` all map
    to ``("train", (), "a")``, which is how labels find their image.
    """
    kept: list[str] = []
    marker = split = False
    for part in entry.parts[:-1]:
        low = part.lower()
        if not marker and low in _MARKERS:
            marker = True
        elif not split and low in SPLITS:
            split = True
        else:
            kept.append(part)
    dot = entry.name.rfind(".")
    stem = entry.name[:dot] if dot > 0 else entry.name
    return split_of(entry.parts), tuple(kept), stem


class _Images:
    """Finds the image a COCO/VOC file refers to by its ``file_name``."""

    def __init__(self, archive: Archive) -> None:
        self.by_path = {e.path: e for e in archive.files if e.is_image}
        self.by_name: defaultdict[str, list[Entry]] = defaultdict(list)
        for e in self.by_path.values():
            self.by_name[e.name].append(e)

    def find(self, file_name: str, near: str, hint: str | None) -> list[Entry]:
        name = file_name.replace("\\", "/").removeprefix("./").lstrip("/")
        parent = near.rpartition("/")[0]
        for base in dict.fromkeys((near, parent, "")):
            for sub in ("", "images", "JPEGImages"):
                path = "/".join(p for p in (base, sub, name) if p)
                if path in self.by_path:
                    return [self.by_path[path]]
        candidates = self.by_name.get(name.rsplit("/", 1)[-1], [])
        exact = [c for c in candidates if c.path.endswith("/" + name) or c.path == name]
        candidates = exact or candidates
        if len(candidates) > 1 and hint is not None:
            candidates = [
                c for c in candidates if split_of(c.parts) == hint
            ] or candidates
        return candidates


def _finish(
    archive: Archive, parsed: dict[str, ParsedImage], classes: list[str]
) -> ParsedDataset:
    """Every image in the archive is imported, labelled or not, in archive order."""
    images = [
        parsed.get(e.path) or ParsedImage(e.path, split_of(e.parts))
        for e in archive.files
        if e.is_image
    ]
    return ParsedDataset(classes, images)


def _merge_classes(known: list[str], seen: set[str], name: str) -> None:
    if name not in seen:
        seen.add(name)
        known.append(name)


# --- YOLO ------------------------------------------------------------------------


def _yaml_names(archive: Archive, path: str, problems: Problems) -> list[str] | None:
    text = _text(archive, path, problems, MAX_YAML_BYTES)
    if text is None:
        return None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        problems.add(path, "", "file is not valid YAML")
        return None
    raw = data.get("names") if isinstance(data, dict) else None
    if raw is None:
        return None
    if isinstance(raw, dict):
        try:
            ordered = sorted((int(k), v) for k, v in raw.items())
        except (TypeError, ValueError):
            problems.add(path, "names", "class ids must be integers")
            return []
        if [k for k, _ in ordered] != list(range(len(ordered))):
            problems.add(path, "names", "class ids must be 0..n-1 without gaps")
            return []
        raw = [v for _, v in ordered]
    if not isinstance(raw, list):
        problems.add(path, "names", "names must be a list or a mapping")
        return []
    return _checked_names(raw, path, problems)


def _checked_names(raw: list[Any], path: str, problems: Problems) -> list[str]:
    names: list[str] = []
    for i, item in enumerate(raw):
        name = _clean_class_name(item, problems, path, f"names[{i}]")
        if name is not None and name in names:
            problems.add(path, f"names[{i}]", f"duplicate class name {name!r}")
        elif name is not None:
            names.append(name)
    return names


def _yolo_names(archive: Archive, problems: Problems) -> list[str] | None:
    by_path = {e.path.lower(): e.path for e in archive.files}
    for candidate in ("data.yaml", "data.yml"):
        if candidate in by_path:
            names = _yaml_names(archive, by_path[candidate], problems)
            if names is not None:
                return names
            if problems:  # unreadable or malformed: already reported
                return None
    if "classes.txt" in by_path:
        path = by_path["classes.txt"]
        text = _text(archive, path, problems)
        if text is None:
            return None
        lines = text.splitlines()
        while lines and not lines[-1].strip():
            lines.pop()
        for i, line in enumerate(lines, start=1):
            if not line.strip():
                problems.add(path, f"line {i}", "blank class name")
        # blanks are reported above; validate the rest without reporting them twice
        return _checked_names([x for x in lines if x.strip()], path, problems)
    problems.add(
        "", "", "YOLO archives need classes.txt or data.yaml with the class names"
    )
    return None


def _yolo_boxes(
    archive: Archive, label: Entry, names: list[str], problems: Problems
) -> list[RawBox]:
    data = archive.read(label.path, MAX_TEXT_BYTES)
    if (fast := native.yolo_read(data, len(names))) is not None:
        return [
            RawBox(names[index], x, y, w, h, True, label.path, f"line {n}")
            for n, index, x, y, w, h in fast
        ]
    text = _decode(data, label.path, problems)
    boxes: list[RawBox] = []
    for n, raw in enumerate(text.splitlines() if text else [], start=1):
        line, loc = raw.strip(), f"line {n}"
        if not line:
            continue
        tokens = line.split()
        if len(tokens) != 5:
            problems.add(
                label.path,
                loc,
                f"expected 'class cx cy w h' but found {len(tokens)} values"
                " (segmentation polygons are not supported)",
            )
            continue
        try:
            index = int(tokens[0])
            cx, cy, w, h = (float(t) for t in tokens[1:])
        except ValueError:
            problems.add(
                label.path, loc, "class must be an integer and the rest numbers"
            )
            continue
        if not _finite(cx, cy, w, h):
            problems.add(label.path, loc, "box values must be finite numbers")
        elif not 0 <= index < len(names):
            problems.add(
                label.path,
                loc,
                f"class index {index} is not defined ({len(names)} classes)",
            )
        elif w <= 0 or h <= 0:
            problems.add(label.path, loc, "box width and height must be positive")
        else:
            boxes.append(
                RawBox(
                    names[index],
                    cx - w / 2,
                    cy - h / 2,
                    w,
                    h,
                    True,
                    label.path,
                    loc,
                )
            )
    return boxes


def parse_yolo(archive: Archive, problems: Problems) -> ParsedDataset:
    names = _yolo_names(archive, problems)
    by_key: defaultdict[tuple[str | None, tuple[str, ...], str], list[Entry]] = (
        defaultdict(list)
    )
    for e in archive.files:
        if e.is_image:
            by_key[pair_key(e)].append(e)
    txts = [e for e in archive.files if e.ext == ".txt"]
    in_labels = [e for e in txts if "labels" in (p.lower() for p in e.parts[:-1])]
    # With a labels/ folder every .txt in it must have an image; without one
    # (flat layout) only .txt files that sit next to an image count.
    strict = bool(in_labels)
    candidates = (
        in_labels if strict else [e for e in txts if e.path.lower() != "classes.txt"]
    )
    parsed: dict[str, ParsedImage] = {}
    for label in candidates:
        matches = by_key.get(pair_key(label), [])
        if not matches:
            if strict:
                problems.add(label.path, "", "label file has no matching image")
        elif len(matches) > 1:
            problems.add(label.path, "", "ambiguous: several images share this name")
        elif names is not None:
            img = matches[0]
            parsed[img.path] = ParsedImage(
                img.path,
                split_of(img.parts),
                _yolo_boxes(archive, label, names, problems),
                None,
                label.path,
            )
    return _finish(archive, parsed, names or [])


# --- COCO ------------------------------------------------------------------------


def _bbox(value: object) -> tuple[float, float, float, float] | None:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or not all(map(_is_number, value))
    ):
        return None
    x, y, w, h = (float(v) for v in value)
    return (x, y, w, h) if _finite(x, y, w, h) else None


def _size(width: object, height: object) -> tuple[int, int] | None:
    if (
        isinstance(width, int)
        and isinstance(height, int)
        and not isinstance(width, bool)
        and not isinstance(height, bool)
        and width > 0
        and height > 0
    ):
        return width, height
    return None


def _is_id(value: object) -> bool:
    return isinstance(value, int | str) and not isinstance(value, bool)


def _coco_categories(
    data: dict[str, Any], path: str, problems: Problems
) -> dict[Any, str]:
    raw = data.get("categories", [])
    out: dict[Any, str] = {}
    entries: list[tuple[Any, str]] = []
    for i, cat in enumerate(raw if isinstance(raw, list) else []):
        loc = f"categories[{i}]"
        if not isinstance(cat, dict) or not _is_id(cat.get("id")):
            problems.add(path, loc, "category needs an integer or string id")
            continue
        name = _clean_class_name(cat.get("name"), problems, path, loc)
        if name is not None:
            entries.append((cat["id"], name))
    if all(isinstance(cid, int) for cid, _ in entries):
        entries.sort(key=lambda e: e[0])  # category id order, as the exporter writes it
    for cid, name in entries:
        out[cid] = name
    return out


def _coco_file(
    archive: Archive,
    entry: Entry,
    data: dict[str, Any],
    finder: _Images,
    parsed: dict[str, ParsedImage],
    owner: dict[str, str],
    problems: Problems,
) -> dict[Any, str]:
    path = entry.path
    cats = _coco_categories(data, path, problems)
    hint = _hint(path)
    near = path.rpartition("/")[0]
    by_id: dict[Any, ParsedImage | None] = {}
    raw_images = data.get("images", [])
    for i, item in enumerate(raw_images if isinstance(raw_images, list) else []):
        loc = f"images[{i}]"
        if not isinstance(item, dict) or not _is_id(item.get("id")):
            problems.add(path, loc, "image needs an integer or string id")
            continue
        file_name = item.get("file_name")
        if not isinstance(file_name, str) or not file_name:
            problems.add(path, loc, "image needs a file_name")
            by_id[item["id"]] = None
            continue
        found = finder.find(file_name, near, hint)
        if not found:
            problems.add(path, loc, f"image {file_name!r} is not in the archive")
        elif len(found) > 1:
            problems.add(path, loc, f"image {file_name!r} is ambiguous in the archive")
        elif found[0].path in owner and owner[found[0].path] != path:
            problems.add(
                path,
                loc,
                f"image {file_name!r} is also described by {owner[found[0].path]}",
            )
        else:
            img = found[0]
            owner[img.path] = path
            parsed[img.path] = ParsedImage(
                img.path,
                split_of(img.parts) or hint,
                [],
                _size(item.get("width"), item.get("height")),
                path,
            )
            by_id[item["id"]] = parsed[img.path]
            continue
        by_id[item["id"]] = None  # known id; its annotations are not reported twice
    raw_anns = data.get("annotations", [])
    for i, ann in enumerate(raw_anns if isinstance(raw_anns, list) else []):
        loc = f"annotations[{i}]"
        if not isinstance(ann, dict):
            problems.add(path, loc, "annotation must be an object")
            continue
        image_id = ann.get("image_id")
        if not _is_id(image_id) or image_id not in by_id:
            problems.add(
                path, loc, f"image_id {image_id!r} is not in this file's images"
            )
            continue
        category = ann.get("category_id")
        if not _is_id(category) or category not in cats:
            problems.add(path, loc, f"category_id {category!r} is not in categories")
            continue
        box = _bbox(ann.get("bbox"))
        if box is None:
            problems.add(
                path, loc, "bbox must be [x, y, width, height] of finite numbers"
            )
            continue
        x, y, w, h = box
        if w <= 0 or h <= 0:
            problems.add(path, loc, "box width and height must be positive")
            continue
        target = by_id[image_id]
        if target is not None:
            target.boxes.append(RawBox(cats[category], x, y, w, h, False, path, loc))
    return cats


def parse_coco(archive: Archive, problems: Problems) -> ParsedDataset:
    finder = _Images(archive)
    parsed: dict[str, ParsedImage] = {}
    owner: dict[str, str] = {}
    classes: list[str] = []
    seen: set[str] = set()
    found_any = False
    for entry in archive.files:
        if entry.ext != ".json":
            continue
        text = _text(archive, entry.path, problems)
        if text is None:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            problems.add(entry.path, "", "file is not valid JSON")
            continue
        if not isinstance(data, dict) or not (
            "images" in data or "annotations" in data
        ):
            continue  # some other JSON file; not an annotation file
        found_any = True
        cats = _coco_file(archive, entry, data, finder, parsed, owner, problems)
        for name in cats.values():
            _merge_classes(classes, seen, name)
    if not found_any and not problems:
        problems.add("", "", "no COCO annotation .json file found in the archive")
    return _finish(archive, parsed, classes)


# --- Pascal VOC ------------------------------------------------------------------


def _voc_size(root: ET.Element) -> tuple[int, int] | None:
    try:
        return _size(
            int(root.findtext("size/width") or ""),
            int(root.findtext("size/height") or ""),
        )
    except ValueError:
        return None


def _voc_boxes(root: ET.Element, path: str, problems: Problems) -> list[RawBox]:
    boxes: list[RawBox] = []
    for i, obj in enumerate(root.findall("object")):
        loc = f"object[{i}]"
        name = _clean_class_name(obj.findtext("name"), problems, path, loc)
        bnd = obj.find("bndbox")
        if name is None:
            continue
        if bnd is None:
            problems.add(path, loc, "object has no bndbox")
            continue
        try:
            x1, y1, x2, y2 = (
                float((bnd.findtext(t) or "").strip())
                for t in ("xmin", "ymin", "xmax", "ymax")
            )
        except ValueError:
            problems.add(path, loc, "bndbox needs numeric xmin, ymin, xmax and ymax")
            continue
        if not _finite(x1, y1, x2, y2):
            problems.add(path, loc, "bndbox values must be finite numbers")
        elif x2 <= x1 or y2 <= y1:
            problems.add(path, loc, "box width and height must be positive")
        else:
            boxes.append(RawBox(name, x1, y1, x2 - x1, y2 - y1, False, path, loc))
    return boxes


class _VocDoc:
    """What ``parse_voc`` needs from one annotation file, however it was read.

    The native reader hands over everything at once (and only for files without a
    single problem); the Python reader keeps the XML tree and validates lazily, so
    problems are still reported in the original order.
    """

    def __init__(
        self,
        path: str,
        named: str,
        size: tuple[int, int] | None,
        root: ET.Element | None,
        boxes: list[tuple[str, float, float, float, float]] | None,
    ) -> None:
        self.path, self.named, self._size, self._root, self._boxes = (
            path,
            named,
            size,
            root,
            boxes,
        )

    @classmethod
    def from_tree(cls, path: str, root: ET.Element) -> _VocDoc:
        named = (root.findtext("filename") or "").strip()
        return cls(path, named, _voc_size(root), root, None)

    def size(self) -> tuple[int, int] | None:
        return self._size

    def boxes(self, problems: Problems) -> list[RawBox]:
        if self._root is not None:
            return _voc_boxes(self._root, self.path, problems)
        return [
            RawBox(name, x, y, w, h, False, self.path, f"object[{i}]")
            for i, (name, x, y, w, h) in enumerate(self._boxes or [])
        ]


def _voc_document(path: str, data: bytes, problems: Problems) -> _VocDoc | None:
    """The annotation in ``data``; ``None`` for other XML files and for broken ones
    (reported in ``problems``). Tries the native reader first; it declines anything
    that is not plain, valid VOC, and the Python code below then decides."""
    if (fast := native.voc_read(data)) is not None:
        is_annotation, named, size, boxes = fast
        if not is_annotation:
            return None  # some other XML file
        return _VocDoc(path, named, _size(*size) if size else None, None, boxes)
    text = _decode(data, path, problems)
    if text is None:
        return None
    try:
        root = SafeET.fromstring(text)
    except ET.ParseError as e:
        line = e.position[0] if isinstance(e.position, tuple) else 0
        problems.add(path, f"line {line}", "file is not well-formed XML")
        return None
    except DefusedXmlException:
        problems.add(path, "", "XML entities and external references are not allowed")
        return None
    if root.tag != "annotation":
        return None  # some other XML file
    return _VocDoc.from_tree(path, root)


def _voc_image(
    entry: Entry,
    named: str,
    by_key: dict[tuple[str | None, tuple[str, ...], str], list[Entry]],
    finder: _Images,
) -> list[Entry]:
    """Pair by file stem first (``<filename>`` is often stale), then by it."""
    matches = by_key.get(pair_key(entry), [])
    if len(matches) > 1 and named:
        matches = [m for m in matches if m.name == named.rsplit("/", 1)[-1]] or matches
    if not matches and named:
        matches = finder.find(named, entry.path.rpartition("/")[0], _hint(entry.path))
    return matches


def parse_voc(archive: Archive, problems: Problems) -> ParsedDataset:
    finder = _Images(archive)
    by_key: defaultdict[tuple[str | None, tuple[str, ...], str], list[Entry]] = (
        defaultdict(list)
    )
    for e in finder.by_path.values():
        by_key[pair_key(e)].append(e)
    parsed: dict[str, ParsedImage] = {}
    classes: list[str] = []
    seen: set[str] = set()
    for entry in archive.files:
        if entry.ext != ".xml":
            continue
        data = archive.read(entry.path, MAX_TEXT_BYTES)
        doc = _voc_document(entry.path, data, problems)
        if doc is None:
            continue
        matches = _voc_image(entry, doc.named, by_key, finder)
        if not matches:
            problems.add(entry.path, "", "annotation has no matching image")
            continue
        if len(matches) > 1:
            problems.add(
                entry.path, "", "ambiguous: several images match this annotation"
            )
            continue
        img = matches[0]
        if img.path in parsed:
            problems.add(
                entry.path,
                "",
                f"image {img.path} is also described by {parsed[img.path].source}",
            )
            continue
        boxes = doc.boxes(problems)
        for box in boxes:
            _merge_classes(classes, seen, box.class_name)
        parsed[img.path] = ParsedImage(
            img.path, split_of(img.parts), boxes, doc.size(), entry.path
        )
    return _finish(archive, parsed, classes)


def parse(fmt: Format, archive: Archive, problems: Problems) -> ParsedDataset:
    if fmt == "yolo":
        return parse_yolo(archive, problems)
    if fmt == "coco":
        return parse_coco(archive, problems)
    return parse_voc(archive, problems)
