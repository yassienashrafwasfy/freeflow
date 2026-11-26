"""Every supported archive layout imports to the same dataset (one fixture each)."""

from __future__ import annotations

import io

import httpx
import pytest

from freeflow.domain.archive import Archive, Limits
from freeflow.domain.importers import Problems, parse
from tests.api.test_import_api import import_zip, new_project
from tests.fixtures.datasets import CLASSES, EXPECTED, IMAGES, LAYOUTS, Layout

LIMITS = Limits(max_entries=1000, max_unpacked_bytes=10**8)
IDS = [layout.id for layout in LAYOUTS]


@pytest.mark.parametrize("layout", LAYOUTS, ids=IDS)
def test_parser_sees_classes_images_and_splits(layout: Layout) -> None:
    problems = Problems()
    parsed = parse(layout.fmt, Archive(io.BytesIO(layout.zip), LIMITS), problems)
    assert problems.items == []
    assert parsed.classes == CLASSES
    assert [i.path.rsplit("/", 1)[-1] for i in parsed.images] == [
        i.name for i in IMAGES
    ]
    assert {i.path.rsplit("/", 1)[-1]: i.split for i in parsed.images} == layout.splits


@pytest.mark.parametrize("layout", LAYOUTS, ids=IDS)
async def test_layout_imports_the_same_dataset(
    client: httpx.AsyncClient, auth: dict[str, str], layout: Layout
) -> None:
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, layout.fmt, layout.zip)
    assert r.status_code == 201, r.text
    assert r.json() == {
        "images_imported": 3,
        "annotations_imported": 3,
        "boxes_clamped": 0,
        "duplicates": [],
        "classes_created": CLASSES,
    }
    classes = (await client.get(f"/api/projects/{pid}/classes", headers=auth)).json()
    assert [(c["name"], c["position"]) for c in classes] == [("cat", 0), ("dog", 1)]
    name_of = {c["id"]: c["name"] for c in classes}
    images = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    assert [i["filename"] for i in images] == [i.name for i in IMAGES]
    for image in images:
        got = (
            await client.get(f"/api/images/{image['id']}/annotations", headers=auth)
        ).json()
        boxes = [(name_of[a["class_id"]], a["x"], a["y"], a["w"], a["h"]) for a in got]
        assert boxes == [
            (c, pytest.approx(x), pytest.approx(y), pytest.approx(w), pytest.approx(h))
            for c, x, y, w, h in EXPECTED[image["filename"]]
        ]
