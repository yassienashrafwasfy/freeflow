import json
import xml.etree.ElementTree as ET

from freeflow.domain.export import (
    AnnotatedImage,
    Annotation,
    to_coco,
    to_voc_xml,
    to_yolo_txt,
    unique_names,
)
from freeflow.domain.geometry import Box

CLASSES = ["cat", "dog"]
IMG = AnnotatedImage(
    file_name="a.jpg",
    width=200,
    height=100,
    annotations=[
        Annotation(class_name="dog", box=Box(x=20, y=10, w=100, h=50)),
        Annotation(class_name="cat", box=Box(x=0, y=0, w=200, h=100)),
    ],
)


def test_yolo_lines_are_normalised_centre_format() -> None:
    lines = to_yolo_txt(IMG, CLASSES).splitlines()
    assert lines[0] == "1 0.350000 0.350000 0.500000 0.500000"
    assert lines[1] == "0 0.500000 0.500000 1.000000 1.000000"


def test_yolo_empty_image_is_empty_string() -> None:
    empty = AnnotatedImage(file_name="b.jpg", width=10, height=10, annotations=[])
    assert to_yolo_txt(empty, CLASSES) == ""


def test_coco_structure() -> None:
    coco = json.loads(to_coco([IMG], CLASSES))
    assert coco["categories"] == [
        {"id": 1, "name": "cat"},
        {"id": 2, "name": "dog"},
    ]
    assert coco["images"] == [
        {"id": 1, "file_name": "a.jpg", "width": 200, "height": 100}
    ]
    first, second = coco["annotations"]
    assert first == {
        "id": 1,
        "image_id": 1,
        "category_id": 2,
        "bbox": [20, 10, 100, 50],
        "area": 5000,
        "iscrowd": 0,
    }
    assert second["id"] == 2 and second["category_id"] == 1


def test_voc_xml() -> None:
    root = ET.fromstring(to_voc_xml(IMG))  # noqa: S314 - our own output
    assert root.findtext("filename") == "a.jpg"
    assert root.findtext("size/width") == "200"
    assert root.findtext("size/height") == "100"
    objs = root.findall("object")
    assert [o.findtext("name") for o in objs] == ["dog", "cat"]
    bnd = objs[0].find("bndbox")
    assert bnd is not None
    assert [bnd.findtext(k) for k in ("xmin", "ymin", "xmax", "ymax")] == [
        "20",
        "10",
        "120",
        "60",
    ]


def test_coco_keeps_fractional_values_and_integral_become_ints() -> None:
    img = AnnotatedImage(
        file_name="c.jpg",
        width=10,
        height=10,
        annotations=[Annotation("cat", Box(x=1.5, y=2.0, w=3.5, h=4.0))],
    )
    ann = json.loads(to_coco([img], CLASSES))["annotations"][0]
    assert ann["bbox"] == [1.5, 2, 3.5, 4]
    assert ann["area"] == 14
    assert isinstance(ann["bbox"][1], int)
    assert isinstance(ann["area"], int)


def test_coco_ids_are_sequential_across_images() -> None:
    b = AnnotatedImage("b.jpg", 10, 10, [Annotation("cat", Box(x=0, y=0, w=5, h=5))])
    coco = json.loads(to_coco([IMG, b], CLASSES))
    assert [i["id"] for i in coco["images"]] == [1, 2]
    assert [a["id"] for a in coco["annotations"]] == [1, 2, 3]
    assert coco["annotations"][2]["image_id"] == 2


def test_coco_non_integral_area() -> None:
    img = AnnotatedImage(
        "d.jpg", 10, 10, [Annotation("cat", Box(x=0, y=0, w=1.5, h=1.5))]
    )
    assert json.loads(to_coco([img], CLASSES))["annotations"][0]["area"] == 2.25


def test_voc_depth_rounding_and_empty() -> None:
    root = ET.fromstring(to_voc_xml(IMG))  # noqa: S314
    assert root.findtext("size/depth") == "3"
    assert root.tag == "annotation"
    img = AnnotatedImage(
        "e.jpg", 100, 100, [Annotation("cat", Box(x=0.4, y=0.6, w=10, h=10))]
    )
    bnd = ET.fromstring(to_voc_xml(img)).find("object/bndbox")  # noqa: S314
    assert bnd is not None
    assert [bnd.findtext(k) for k in ("xmin", "ymin", "xmax", "ymax")] == [
        "0",
        "1",
        "10",
        "11",
    ]
    empty = AnnotatedImage("f.jpg", 5, 5, [])
    assert ET.fromstring(to_voc_xml(empty)).findall("object") == []  # noqa: S314


def test_yolo_single_line_has_no_trailing_newline() -> None:
    one = AnnotatedImage(
        "g.jpg", 100, 100, [Annotation("cat", Box(x=0, y=0, w=50, h=50))]
    )
    assert to_yolo_txt(one, CLASSES) == "0 0.250000 0.250000 0.500000 0.500000"


def test_voc_returns_text_not_bytes() -> None:
    out = to_voc_xml(IMG)
    assert isinstance(out, str)
    assert out.startswith("<annotation>")


def test_unique_names_keeps_unique_input_untouched() -> None:
    assert unique_names(["a.jpg", "b.png", "a-2.jpg2"]) == [
        "a.jpg",
        "b.png",
        "a-2.jpg2",
    ]
    assert unique_names([]) == []


def test_unique_names_suffixes_later_duplicates_in_order() -> None:
    assert unique_names(["a.jpg", "a.jpg", "a.jpg"]) == ["a.jpg", "a-2.jpg", "a-3.jpg"]


def test_unique_names_treats_shared_stems_as_clashes() -> None:
    # labels/a.txt and annotations/a.xml are keyed by stem, so a.png clashes with a.jpg
    assert unique_names(["a.jpg", "a.png"]) == ["a.jpg", "a-2.png"]


def test_unique_names_never_steals_an_existing_name() -> None:
    assert unique_names(["a.jpg", "a.jpg", "a-2.jpg"]) == [
        "a.jpg",
        "a-3.jpg",
        "a-2.jpg",
    ]


def test_unique_names_without_extension() -> None:
    assert unique_names(["raw", "raw"]) == ["raw", "raw-2"]
