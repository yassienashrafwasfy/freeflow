"""Parsers: what each format yields, and every way a file can be wrong."""

from __future__ import annotations

import io
import json

import pytest

from freeflow.domain.archive import Archive, Limits
from freeflow.domain.importers import (
    MAX_CLASS_NAME,
    MAX_PROBLEMS,
    Format,
    ParsedDataset,
    Problems,
    _hint,
    parse,
)
from tests.fixtures.datasets import zip_bytes

LIMITS = Limits(max_entries=10_000, max_unpacked_bytes=10**8)
IMG = b"not decoded by the parsers"


def run(fmt: Format, files: dict[str, str | bytes]) -> tuple[ParsedDataset, Problems]:
    data = {k: v.encode() if isinstance(v, str) else v for k, v in files.items()}
    problems = Problems()
    parsed = parse(fmt, Archive(io.BytesIO(zip_bytes(data)), LIMITS), problems)
    return parsed, problems


def found(problems: Problems) -> list[tuple[str, str, str]]:
    return [(p.file, p.location, p.message) for p in problems.items]


def only(problems: Problems) -> tuple[str, str, str]:
    assert problems.total == 1, found(problems)
    return found(problems)[0]


# --- helpers -----------------------------------------------------------------------


def test_problems_keep_a_cap_but_count_everything() -> None:
    problems = Problems()
    assert not problems
    for i in range(MAX_PROBLEMS + 7):
        problems.add("f", "", str(i))
    assert problems
    assert (len(problems.items), problems.total) == (MAX_PROBLEMS, MAX_PROBLEMS + 7)


@pytest.mark.parametrize(
    ("path", "split"),
    [
        ("annotations/instances_train2017.json", "train"),
        ("valid/_annotations.coco.json", "val"),
        ("x/val.json", "val"),
        ("x/validation.json", "val"),
        ("instances_test_2017.json", "test"),
        ("annotations.json", None),
        ("latest.json", None),  # "test" inside a word is not a split
        ("trainer.json", None),
    ],
)
def test_split_hint_from_directory_or_file_stem(path: str, split: str | None) -> None:
    assert _hint(path) == split


# --- YOLO ----------------------------------------------------------------------------


def yolo(
    label: str, classes: str | bytes = "cat\ndog\n", **extra: str | bytes
) -> dict[str, str | bytes]:
    files: dict[str, str | bytes] = {
        "classes.txt": classes,
        "images/a.jpg": IMG,
        "labels/a.txt": label,
    }
    files.update({k.replace("__", "/"): v for k, v in extra.items()})
    return files


def test_yolo_converts_normalised_centre_boxes_to_top_left_size() -> None:
    parsed, problems = run(
        "yolo", yolo("1 0.5 0.5 0.2 0.4\n\n  \n0 0.25 0.75 0.5 0.5\n")
    )
    assert not problems
    boxes = parsed.images[0].boxes
    assert [b.class_name for b in boxes] == ["dog", "cat"]
    assert (boxes[0].x, boxes[0].y, boxes[0].w, boxes[0].h) == pytest.approx(
        (0.4, 0.3, 0.2, 0.4)
    )
    assert boxes[0].normalized and boxes[0].location == "line 1"
    assert boxes[1].location == "line 4"


def test_yolo_accepts_a_utf8_bom_and_no_trailing_newline() -> None:
    parsed, problems = run("yolo", yolo("﻿0 0.5 0.5 0.1 0.1", classes="﻿cat\n"))
    assert not problems and parsed.classes == ["cat"]
    assert len(parsed.images[0].boxes) == 1


def test_yolo_image_without_label_is_imported_unlabelled() -> None:
    parsed, problems = run("yolo", {"classes.txt": "cat", "images/x.png": IMG})
    assert not problems
    assert [(i.path, i.boxes, i.source) for i in parsed.images] == [
        ("images/x.png", [], "")
    ]


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("0 0.5 0.5 0.2", "found 4 values"),
        ("0 0.5 0.5 0.2 0.2 0.1 0.1", "found 7 values"),
        ("a 0.5 0.5 0.2 0.2", "class must be an integer"),
        ("0 0.5 x 0.2 0.2", "class must be an integer and the rest numbers"),
        ("0.5 0.5 0.5 0.2 0.2", "class must be an integer"),
        ("0 nan 0.5 0.2 0.2", "finite"),
        ("0 0.5 0.5 inf 0.2", "finite"),
        ("-1 0.5 0.5 0.2 0.2", "class index -1 is not defined (2 classes)"),
        ("2 0.5 0.5 0.2 0.2", "class index 2 is not defined (2 classes)"),
        ("0 0.5 0.5 0 0.2", "positive"),
        ("0 0.5 0.5 0.2 -0.1", "positive"),
    ],
)
def test_yolo_label_line_problems(line: str, message: str) -> None:
    _, problems = run("yolo", yolo("0 0.5 0.5 0.1 0.1\n" + line))
    file, location, text = only(problems)
    assert (file, location) == ("labels/a.txt", "line 2")
    assert message in text


def test_yolo_polygon_lines_are_called_out() -> None:
    _, problems = run("yolo", yolo("0 0.1 0.1 0.2 0.1 0.2 0.2"))
    assert "segmentation polygons are not supported" in only(problems)[2]


def test_yolo_needs_a_class_list() -> None:
    _, problems = run("yolo", {"images/a.jpg": IMG, "labels/a.txt": "0 .5 .5 .1 .1"})
    assert only(problems) == (
        "",
        "",
        "YOLO archives need classes.txt or data.yaml with the class names",
    )


def test_yolo_label_without_image_is_a_problem_under_labels_folder() -> None:
    _, problems = run("yolo", yolo("", **{"labels__ghost.txt": "0 .5 .5 .1 .1"}))
    assert only(problems) == (
        "labels/ghost.txt",
        "",
        "label file has no matching image",
    )


def test_yolo_flat_layout_ignores_text_files_that_pair_with_nothing() -> None:
    parsed, problems = run(
        "yolo",
        {
            "classes.txt": "cat",
            "notes.txt": "hi",
            "a.jpg": IMG,
            "a.txt": "0 .5 .5 .1 .1",
        },
    )
    assert not problems
    assert len(parsed.images[0].boxes) == 1


def test_yolo_ambiguous_image_names_are_reported() -> None:
    _, problems = run("yolo", yolo("", **{"images__a.png": IMG}))
    assert only(problems) == (
        "labels/a.txt",
        "",
        "ambiguous: several images share this name",
    )


def test_yolo_label_file_must_be_text() -> None:
    _, problems = run("yolo", yolo("", **{"labels__a.txt": b"\xff\xfe\x00bad"}))
    assert only(problems) == ("labels/a.txt", "", "file is not valid UTF-8 text")


def test_yolo_classes_txt_rules() -> None:
    parsed, problems = run("yolo", yolo("", classes="cat\n\ndog\n\n\n"))
    assert parsed.classes == ["cat", "dog"]
    assert only(problems) == ("classes.txt", "line 2", "blank class name")
    _, problems = run("yolo", yolo("", classes="cat\ncat\n"))
    assert only(problems) == ("classes.txt", "names[1]", "duplicate class name 'cat'")
    _, problems = run("yolo", yolo("", classes="x" * (MAX_CLASS_NAME + 1)))
    assert "class name must be 1-100 characters" in only(problems)[2]
    _, problems = run("yolo", yolo("", classes="bad\x00name"))
    assert "without NUL" in only(problems)[2]


def test_yolo_classes_txt_not_utf8() -> None:
    _, problems = run("yolo", yolo("", classes=b"\xff\xfe"))
    assert only(problems) == ("classes.txt", "", "file is not valid UTF-8 text")


@pytest.mark.parametrize(
    ("yaml_text", "expected"),
    [
        ("names: [cat, dog]", ["cat", "dog"]),
        ("names:\n  1: dog\n  0: cat\n", ["cat", "dog"]),
        ("names:\n  '0': cat\n  '1': dog\n", ["cat", "dog"]),
        ("names: [1, 2]", ["1", "2"]),  # numeric names are still names
    ],
)
def test_yolo_data_yaml_names(yaml_text: str, expected: list[str]) -> None:
    parsed, problems = run(
        "yolo",
        yolo("", data__yaml=yaml_text, classes="x\ny\n") | {"data.yaml": yaml_text},
    )
    assert not problems
    assert parsed.classes == expected  # data.yaml wins over classes.txt


@pytest.mark.parametrize(
    ("yaml_text", "message"),
    [
        ("names: [a, b\n", "not valid YAML"),
        ("names:\n  0: a\n  2: b\n", "class ids must be 0..n-1 without gaps"),
        ("names:\n  zero: a\n", "class ids must be integers"),
        ("names: cat\n", "names must be a list or a mapping"),
    ],
)
def test_yolo_data_yaml_problems(yaml_text: str, message: str) -> None:
    _, problems = run("yolo", yolo("") | {"data.yaml": yaml_text})
    assert message in found(problems)[0][2]
    assert found(problems)[0][0] == "data.yaml"


def test_yolo_data_yaml_without_names_falls_back_to_classes_txt() -> None:
    parsed, problems = run("yolo", yolo("") | {"data.yaml": "path: .\ntrain: images\n"})
    assert not problems and parsed.classes == ["cat", "dog"]
    parsed, problems = run("yolo", yolo("") | {"data.yml": "- not a mapping\n"})
    assert not problems and parsed.classes == ["cat", "dog"]


def test_yolo_data_yaml_not_utf8() -> None:
    _, problems = run("yolo", yolo("") | {"data.yaml": b"\xff\xfe"})
    assert found(problems)[0] == ("data.yaml", "", "file is not valid UTF-8 text")


# --- COCO ----------------------------------------------------------------------------


def coco_json(**over: object) -> str:
    base: dict[str, object] = {
        "images": [{"id": 1, "file_name": "a.jpg", "width": 10, "height": 10}],
        "annotations": [
            {"id": 1, "image_id": 1, "category_id": 1, "bbox": [1, 2, 3, 4]}
        ],
        "categories": [{"id": 1, "name": "cat"}],
    }
    base.update(over)
    return json.dumps(base)


def coco(text: str | None = None, **extra: str | bytes) -> dict[str, str | bytes]:
    files: dict[str, str | bytes] = {
        "annotations.json": text if text is not None else coco_json(),
        "images/a.jpg": IMG,
    }
    files.update({k.replace("__", "/"): v for k, v in extra.items()})
    return files


def test_coco_reads_boxes_declared_size_and_classes() -> None:
    parsed, problems = run("coco", coco())
    assert not problems and parsed.classes == ["cat"]
    image = parsed.images[0]
    assert (image.declared_size, image.source) == ((10, 10), "annotations.json")
    box = image.boxes[0]
    assert (box.x, box.y, box.w, box.h, box.normalized) == (1, 2, 3, 4, False)
    assert (box.file, box.location) == ("annotations.json", "annotations[0]")


def test_coco_classes_follow_category_id_order_and_merge_by_name() -> None:
    cats = [{"id": 5, "name": "dog"}, {"id": 2, "name": "cat"}]
    parsed, _ = run("coco", coco(coco_json(categories=cats, annotations=[])))
    assert parsed.classes == ["cat", "dog"]
    cats = [
        {"id": "b", "name": "dog"},
        {"id": "a", "name": "cat"},
    ]  # string ids: file order
    parsed, _ = run("coco", coco(coco_json(categories=cats, annotations=[])))
    assert parsed.classes == ["dog", "cat"]


def test_coco_unannotated_archive_images_are_still_imported() -> None:
    parsed, problems = run("coco", coco() | {"images/extra.jpg": IMG})
    assert not problems
    assert [(i.path, len(i.boxes)) for i in parsed.images] == [
        ("images/a.jpg", 1),
        ("images/extra.jpg", 0),
    ]


def test_coco_without_any_annotation_file() -> None:
    _, problems = run(
        "coco", {"images/a.jpg": IMG, "meta.json": '{"hello": 1}', "list.json": "[1]"}
    )
    assert only(problems) == (
        "",
        "",
        "no COCO annotation .json file found in the archive",
    )


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("{not json", "file is not valid JSON"),
    ],
)
def test_coco_invalid_json(text: str, message: str) -> None:
    _, problems = run("coco", coco(text))
    assert only(problems) == ("annotations.json", "", message)


def test_coco_json_must_be_utf8() -> None:
    _, problems = run("coco", coco(b"\xff\xfe\x00"))  # type: ignore[arg-type]
    assert only(problems) == ("annotations.json", "", "file is not valid UTF-8 text")


@pytest.mark.parametrize(
    ("over", "location", "message"),
    [
        (
            {"images": [{"file_name": "a.jpg"}]},
            "images[0]",
            "needs an integer or string id",
        ),
        ({"images": ["a.jpg"]}, "images[0]", "needs an integer or string id"),
        ({"images": [{"id": 1}]}, "images[0]", "needs a file_name"),
        ({"images": [{"id": 1, "file_name": ""}]}, "images[0]", "needs a file_name"),
        (
            {"images": [{"id": 1, "file_name": "zzz.jpg"}]},
            "images[0]",
            "'zzz.jpg' is not in the archive",
        ),
        (
            {"categories": [{"name": "cat"}]},
            "categories[0]",
            "category needs an integer or string id",
        ),
        ({"categories": [{"id": 1}]}, "categories[0]", "class name must be"),
        (
            {"categories": [{"id": True, "name": "x"}]},
            "categories[0]",
            "category needs",
        ),
        ({"annotations": [5]}, "annotations[0]", "annotation must be an object"),
        (
            {"annotations": [{"image_id": 9, "category_id": 1, "bbox": [1, 1, 1, 1]}]},
            "annotations[0]",
            "image_id 9 is not in this file's images",
        ),
        (
            {"annotations": [{"image_id": 1, "category_id": 9, "bbox": [1, 1, 1, 1]}]},
            "annotations[0]",
            "category_id 9 is not in categories",
        ),
        (
            {"annotations": [{"image_id": 1, "category_id": 1}]},
            "annotations[0]",
            "bbox must be [x, y, width, height]",
        ),
        (
            {"annotations": [{"image_id": 1, "category_id": 1, "bbox": [1, 2, 3]}]},
            "annotations[0]",
            "bbox must be",
        ),
        (
            {
                "annotations": [
                    {"image_id": 1, "category_id": 1, "bbox": ["1", 2, 3, 4]}
                ]
            },
            "annotations[0]",
            "bbox must be",
        ),
        (
            {
                "annotations": [
                    {"image_id": 1, "category_id": 1, "bbox": [True, 2, 3, 4]}
                ]
            },
            "annotations[0]",
            "bbox must be",
        ),
        (
            {"annotations": [{"image_id": 1, "category_id": 1, "bbox": [1, 2, 0, 4]}]},
            "annotations[0]",
            "positive",
        ),
        (
            {"annotations": [{"image_id": 1, "category_id": 1, "bbox": [1, 2, 3, -4]}]},
            "annotations[0]",
            "positive",
        ),
    ],
)
def test_coco_problems(over: dict[str, object], location: str, message: str) -> None:
    _, problems = run("coco", coco(coco_json(**over)))
    first = found(problems)[0]
    assert (first[0], first[1]) == ("annotations.json", location)
    assert message in first[2]


def test_coco_non_finite_bbox_values() -> None:
    text = coco_json().replace("[1, 2, 3, 4]", "[NaN, 2, 3, 4]")
    _, problems = run("coco", coco(text))
    assert "bbox must be" in only(problems)[2]


def test_coco_sections_that_are_not_lists_count_as_empty() -> None:
    parsed, problems = run(
        "coco", coco(coco_json(images="x", annotations={}, categories=3))
    )
    assert not problems and parsed.classes == [] and parsed.images[0].boxes == []


def test_coco_declared_size_ignores_nonsense() -> None:
    images = [{"id": 1, "file_name": "a.jpg", "width": "10", "height": True}]
    parsed, _ = run("coco", coco(coco_json(images=images)))
    assert parsed.images[0].declared_size is None
    images = [{"id": 1, "file_name": "a.jpg", "width": 0, "height": 5}]
    parsed, _ = run("coco", coco(coco_json(images=images)))
    assert parsed.images[0].declared_size is None


def test_coco_image_found_next_to_json_beside_it_or_by_unique_name() -> None:
    for files in (
        {"d/ann.json": coco_json(), "d/a.jpg": IMG},
        {"d/ann.json": coco_json(), "d/images/a.jpg": IMG},
        {"ann/ann.json": coco_json(), "JPEGImages/a.jpg": IMG},
        {"ann.json": coco_json(), "somewhere/deep/a.jpg": IMG},
    ):
        parsed, problems = run("coco", files)  # type: ignore[arg-type]
        assert not problems, files.keys()
        assert len(parsed.images[0].boxes) == 1


def test_coco_file_name_with_folders_matches_by_suffix() -> None:
    images = [{"id": 1, "file_name": "train2017/a.jpg"}]
    files = {
        "ann.json": coco_json(images=images),
        "x/train2017/a.jpg": IMG,
        "y/val2017/a.jpg": IMG,
        "dir\\win.jpg": IMG,
    }
    parsed, problems = run("coco", files)  # type: ignore[arg-type]
    assert not problems
    assert parsed.images[0].boxes[0].class_name == "cat"


def test_coco_ambiguous_names_are_resolved_by_split_or_reported() -> None:
    cats: dict[str, object] = {"annotations": [], "categories": []}
    ambiguous = {"ann.json": coco_json(**cats), "train/a.jpg": IMG, "val/a.jpg": IMG}
    _, problems = run("coco", ambiguous)  # type: ignore[arg-type]
    assert "ambiguous in the archive" in only(problems)[2]
    by_hint = {"train.json": coco_json(**cats), "train/a.jpg": IMG, "val/a.jpg": IMG}
    parsed, problems = run("coco", by_hint)  # type: ignore[arg-type]
    assert not problems
    assert [(i.path, i.split) for i in parsed.images] == [
        ("train/a.jpg", "train"),
        ("val/a.jpg", "val"),
    ]


def test_coco_an_image_described_by_two_files_is_a_problem() -> None:
    files = {"a.json": coco_json(), "b.json": coco_json(), "images/a.jpg": IMG}
    _, problems = run("coco", files)  # type: ignore[arg-type]
    file, location, message = only(problems)
    assert (file, location) == ("b.json", "images[0]")
    assert "also described by a.json" in message


def test_coco_json_may_describe_the_same_image_twice_in_one_file() -> None:
    images = [
        {"id": 1, "file_name": "a.jpg"},
        {"id": 2, "file_name": "a.jpg"},
    ]
    parsed, problems = run("coco", coco(coco_json(images=images)))
    assert not problems  # same file repeated: same ParsedImage, boxes not doubled
    assert len(parsed.images) == 1


# --- Pascal VOC ----------------------------------------------------------------------


def voc_xml(
    objects: str = "",
    filename: str | None = "a.jpg",
    size: str = "<size><width>10</width><height>10</height></size>",
) -> str:
    name = f"<filename>{filename}</filename>" if filename is not None else ""
    return f"<annotation>{name}{size}{objects}</annotation>"


def obj(
    name: str = "cat",
    box: str = "<xmin>1</xmin><ymin>2</ymin><xmax>4</xmax><ymax>6</ymax>",
) -> str:
    return f"<object><name>{name}</name><bndbox>{box}</bndbox></object>"


def voc(xml: str | bytes | None = None, **extra: str | bytes) -> dict[str, str | bytes]:
    files: dict[str, str | bytes] = {
        "annotations/a.xml": xml if xml is not None else voc_xml(obj()),
        "images/a.jpg": IMG,
    }
    files.update({k.replace("__", "/"): v for k, v in extra.items()})
    return files


def test_voc_reads_corners_as_top_left_and_size() -> None:
    parsed, problems = run(
        "voc",
        voc(
            voc_xml(
                obj("cat")
                + obj(
                    "dog",
                    "<xmin>0.5</xmin><ymin>1</ymin><xmax>2.5</xmax><ymax>3</ymax>",
                )
            )
        ),
    )
    assert not problems and parsed.classes == ["cat", "dog"]
    image = parsed.images[0]
    assert (image.declared_size, image.source) == ((10, 10), "annotations/a.xml")
    first, second = image.boxes
    assert (first.x, first.y, first.w, first.h, first.normalized) == (1, 2, 3, 4, False)
    assert (second.x, second.w) == (0.5, 2.0)
    assert (first.file, first.location) == ("annotations/a.xml", "object[0]")


def test_voc_pairs_by_stem_even_when_filename_is_stale() -> None:
    parsed, problems = run("voc", voc(voc_xml(obj(), filename="stale.jpg")))
    assert not problems and len(parsed.images[0].boxes) == 1


def test_voc_falls_back_to_filename_when_stems_differ() -> None:
    files = voc(voc_xml(obj(), filename="a.jpg")) | {
        "annotations/other-name.xml": voc_xml(obj())
    }
    del files["annotations/a.xml"]
    parsed, problems = run("voc", files)
    assert not problems and len(parsed.images[0].boxes) == 1


def test_voc_filename_breaks_a_stem_tie() -> None:
    files = voc(voc_xml(obj(), filename="a.png")) | {"images/a.png": IMG}
    parsed, problems = run("voc", files)
    assert not problems
    labelled = {i.path: len(i.boxes) for i in parsed.images}
    assert labelled == {"images/a.jpg": 0, "images/a.png": 1}


def test_voc_unresolvable_stem_tie_is_ambiguous() -> None:
    files = voc(voc_xml(obj(), filename="nope.gif")) | {"images/a.png": IMG}
    _, problems = run("voc", files)
    assert only(problems) == (
        "annotations/a.xml",
        "",
        "ambiguous: several images match this annotation",
    )


def test_voc_annotation_without_image() -> None:
    _, problems = run("voc", {"annotations/a.xml": voc_xml(obj(), filename=None)})
    assert only(problems) == (
        "annotations/a.xml",
        "",
        "annotation has no matching image",
    )


def test_voc_two_annotations_for_one_image() -> None:
    files = voc() | {"other/a.xml": voc_xml(obj())}
    _, problems = run("voc", files)
    assert "also described by annotations/a.xml" in only(problems)[2]


def test_voc_ignores_xml_that_is_not_an_annotation() -> None:
    parsed, problems = run("voc", voc() | {"notes.xml": "<notes/>"})
    assert not problems and len(parsed.images[0].boxes) == 1


def test_voc_malformed_xml_reports_the_line() -> None:
    _, problems = run(
        "voc", voc("<annotation>\n<filename>a.jpg</filename>\n<oops>\n</annotation>")
    )
    file, location, message = only(problems)
    assert (file, location, message) == (
        "annotations/a.xml",
        "line 4",
        "file is not well-formed XML",
    )


def test_voc_entities_and_dtds_are_refused() -> None:
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "boom">]>'
        "<annotation>&x;</annotation>"
    )
    _, problems = run("voc", voc(bomb))
    assert "entities and external references are not allowed" in only(problems)[2]


def test_voc_xml_must_be_utf8() -> None:
    _, problems = run("voc", voc(b"\xff\xfe"))
    assert only(problems) == ("annotations/a.xml", "", "file is not valid UTF-8 text")


@pytest.mark.parametrize(
    ("objects", "location", "message"),
    [
        (
            "<object><bndbox><xmin>1</xmin></bndbox></object>",
            "object[0]",
            "class name must be",
        ),
        ("<object><name>cat</name></object>", "object[0]", "object has no bndbox"),
        (
            obj(box="<xmin>1</xmin><ymin>2</ymin><xmax>x</xmax><ymax>6</ymax>"),
            "object[0]",
            "numeric xmin",
        ),
        (
            obj(box="<xmin>1</xmin><ymin>2</ymin><xmax>4</xmax>"),
            "object[0]",
            "numeric xmin",
        ),
        (
            obj(box="<xmin>nan</xmin><ymin>2</ymin><xmax>4</xmax><ymax>6</ymax>"),
            "object[0]",
            "finite",
        ),
        (
            obj(box="<xmin>4</xmin><ymin>2</ymin><xmax>4</xmax><ymax>6</ymax>"),
            "object[0]",
            "positive",
        ),
        (
            obj(box="<xmin>1</xmin><ymin>6</ymin><xmax>4</xmax><ymax>2</ymax>"),
            "object[0]",
            "positive",
        ),
    ],
)
def test_voc_object_problems(objects: str, location: str, message: str) -> None:
    _, problems = run("voc", voc(voc_xml(obj() + objects)))
    file, loc, text = only(problems) if problems.total == 1 else found(problems)[0]
    assert (file, loc) == ("annotations/a.xml", "object[1]")
    assert message in text


def test_voc_size_is_optional_and_garbage_size_is_ignored() -> None:
    parsed, _ = run("voc", voc(voc_xml(obj(), size="")))
    assert parsed.images[0].declared_size is None
    parsed, _ = run(
        "voc",
        voc(voc_xml(obj(), size="<size><width>x</width><height>5</height></size>")),
    )
    assert parsed.images[0].declared_size is None


def test_voc_class_order_is_first_seen_across_files() -> None:
    files: dict[str, str | bytes] = {
        "annotations/a.xml": voc_xml(obj("dog")),
        "annotations/b.xml": voc_xml(obj("cat") + obj("dog"), filename="b.jpg"),
        "images/a.jpg": IMG,
        "images/b.jpg": IMG,
    }
    parsed, problems = run("voc", files)
    assert not problems and parsed.classes == ["dog", "cat"]
