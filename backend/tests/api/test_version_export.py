"""Version export: 409 until ready, split folders, importer round trip."""

from __future__ import annotations

import io
import zipfile
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from tests.api.versions_support import (
    Headers,
    build_all,
    create_version,
    make_dataset,
    textured_png,
    version_images,
)

pytestmark = pytest.mark.versions

CONFIG: dict[str, Any] = {
    "splits": {"seed": 11},
    "preprocessing": {"resize": {"mode": "fit_pad", "width": 40, "height": 40}},
    "augmentation": {
        "copies_per_image": 2,
        "steps": [
            {"type": "horizontal_flip", "probability": 0.8},
            {"type": "rotation", "max_degrees": 25, "probability": 0.8},
            {"type": "brightness", "limit": 0.3, "probability": 0.8},
        ],
    },
}
FOLDERS = {"train": "train", "val": "valid", "test": "test"}


async def export(client: httpx.AsyncClient, auth: Headers, vid: int, fmt: str) -> bytes:
    r = await client.get(f"/api/versions/{vid}/export?format={fmt}", headers=auth)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    return r.content


async def test_export_is_409_until_ready_and_validates_the_format(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"])
    r = await client.get(f"/api/versions/{v['id']}/export?format=coco", headers=auth)
    assert r.status_code == 409
    await build_all(app)
    for query in ("", "?format=zip"):
        r = await client.get(f"/api/versions/{v['id']}/export{query}", headers=auth)
        assert r.status_code == 422, query


async def test_every_format_has_split_folders_and_is_reproducible(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 10)
    v = await create_version(client, auth, ds["id"], **CONFIG)
    await build_all(app)
    imgs = await version_images(client, auth, v["id"])
    for fmt in ("coco", "yolo", "voc"):
        data = await export(client, auth, v["id"], fmt)
        names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        folders = {n.split("/")[0] for n in names if "/" in n}
        assert folders == {FOLDERS[s] for s in {i["split"] for i in imgs}}
        n_images = sum(n.endswith(".png") for n in names)
        assert n_images == len(imgs)
        assert await export(client, auth, v["id"], fmt) == data  # byte-identical
    yolo = zipfile.ZipFile(io.BytesIO(await export(client, auth, v["id"], "yolo")))
    assert "data.yaml" in yolo.namelist()


async def _live_boxes(
    client: httpx.AsyncClient, auth: Headers, pid: int
) -> dict[str, dict[str, Any]]:
    """filename -> {split, size, boxes[(class, x, y, w, h)], bytes} of a project."""
    classes = {
        c["id"]: c["name"]
        for c in (await client.get(f"/api/projects/{pid}/classes", headers=auth)).json()
    }
    out: dict[str, dict[str, Any]] = {}
    listing = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    for image in listing:
        iid = image["id"]
        anns = (await client.get(f"/api/images/{iid}/annotations", headers=auth)).json()
        content = await client.get(f"/api/images/{iid}/content", headers=auth)
        out[image["filename"]] = {
            "split": image["split"],
            "size": (image["width"], image["height"]),
            "boxes": sorted(
                (classes[a["class_id"]], a["x"], a["y"], a["w"], a["h"]) for a in anns
            ),
            "bytes": content.content,
        }
    return out


async def _version_content(app: FastAPI, vid: int) -> dict[str, dict[str, Any]]:
    async with app.state.db.engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT vi.id, vi.filename, vi.split, vi.width, vi.height,"
                    " vi.storage_key FROM version_images vi"
                    " WHERE vi.version_id = :v ORDER BY vi.id"
                ),
                {"v": vid},
            )
        ).all()
        boxes = (
            await conn.execute(
                text(
                    "SELECT a.version_image_id, c.name, a.x, a.y, a.w, a.h"
                    " FROM version_annotations a JOIN version_classes c"
                    " ON c.id = a.class_id JOIN version_images vi"
                    " ON vi.id = a.version_image_id WHERE vi.version_id = :v"
                ),
                {"v": vid},
            )
        ).all()
    by_image: dict[int, list[tuple[Any, ...]]] = {}
    for iid, name, x, y, w, h in boxes:
        by_image.setdefault(iid, []).append((name, x, y, w, h))
    return {
        f"{iid}:{fname}": {
            "split": split,
            "size": (w, h),
            "boxes": sorted(by_image.get(iid, [])),
            "bytes": app.state.storage.get(key),
        }
        for iid, fname, split, w, h, key in rows
    }


def _close(fmt: str, got: tuple[Any, ...], want: tuple[Any, ...]) -> bool:
    if got[0] != want[0]:
        return False
    if fmt == "coco":
        return got[1:] == want[1:]
    if fmt == "yolo":  # normalised with 6 decimals
        return all(abs(a - b) <= 1e-3 for a, b in zip(got[1:], want[1:], strict=True))
    # voc: integer corners
    gx1, gy1, gx2, gy2 = got[1], got[2], got[1] + got[3], got[2] + got[4]
    wx1, wy1, wx2, wy2 = want[1], want[2], want[1] + want[3], want[2] + want[4]
    return all(
        abs(a - b) <= 0.5 + 1e-9
        for a, b in zip((gx1, gy1, gx2, gy2), (wx1, wy1, wx2, wy2), strict=True)
    )


@pytest.mark.parametrize("fmt", ["coco", "yolo", "voc"])
async def test_export_then_import_reproduces_the_version(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, fmt: str
) -> None:
    ds = await make_dataset(client, auth, 12)
    v = await create_version(client, auth, ds["id"], **CONFIG)
    await build_all(app)
    data = await export(client, auth, v["id"], fmt)

    target = (
        await client.post("/api/projects", json={"name": "copy"}, headers=auth)
    ).json()["id"]
    r = await client.post(
        f"/api/projects/{target}/import",
        params={"format": fmt},
        files={"file": ("v.zip", data, "application/zip")},
        headers=auth,
    )
    assert r.status_code == 201, r.text
    want = await _version_content(app, v["id"])
    got = await _live_boxes(client, auth, target)
    assert r.json()["images_imported"] == len(want) and r.json()["duplicates"] == []
    # the importer sees exactly the names the archive carries (unique per version)
    assert len(got) == len(want)
    by_bytes = {w["bytes"]: w for w in want.values()}
    for theirs in got.values():
        ours = by_bytes[theirs["bytes"]]
        assert theirs["split"] == ours["split"]
        assert theirs["size"] == ours["size"]
        assert len(theirs["boxes"]) == len(ours["boxes"])
        for a, b in zip(theirs["boxes"], ours["boxes"], strict=True):
            assert _close(fmt, a, b), (fmt, a, b)
    # augmented images are really in the export
    assert any("-aug" in n for n in got)


@pytest.mark.parametrize("fmt", ["coco", "yolo", "voc"])
async def test_images_sharing_a_file_name_do_not_overwrite_each_other(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI, fmt: str
) -> None:
    pid = (
        await client.post("/api/projects", json={"name": "dups"}, headers=auth)
    ).json()["id"]
    cid = (
        await client.post(
            f"/api/projects/{pid}/classes", json={"name": "cat"}, headers=auth
        )
    ).json()["id"]
    files = [("files", ("a.png", textured_png(i), "image/png")) for i in range(3)]
    images = (
        await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    ).json()
    for n, image in enumerate(images):
        await client.put(
            f"/api/images/{image['id']}/annotations",
            json=[{"class_id": cid, "x": 4 + n, "y": 4, "w": 10, "h": 10}],
            headers=auth,
        )
    v = await create_version(
        client, auth, pid, splits={"train": 1, "val": 0, "test": 0, "seed": 1}
    )
    await build_all(app)
    data = await export(client, auth, v["id"], fmt)
    z = zipfile.ZipFile(io.BytesIO(data))
    pngs = sorted(n for n in z.namelist() if n.endswith(".png"))
    assert [p.rsplit("/", 1)[1] for p in pngs] == ["a-2.png", "a-3.png", "a.png"]
    labels = [n for n in z.namelist() if n.endswith((".txt", ".xml"))]
    if fmt != "coco":
        assert len(labels) == 3  # one label file per image, none overwritten
    target = (
        await client.post("/api/projects", json={"name": "t"}, headers=auth)
    ).json()["id"]
    r = await client.post(
        f"/api/projects/{target}/import",
        params={"format": fmt},
        files={"file": ("v.zip", data, "application/zip")},
        headers=auth,
    )
    assert r.status_code == 201 and r.json()["images_imported"] == 3
    got = await _live_boxes(client, auth, target)
    # Every label must land on its own image: pair by pixels, not by name, and check
    # the box x (4, 5 or 6) the version stored for that image, in every format.
    want = await _version_content(app, v["id"])
    by_bytes = {w["bytes"]: w for w in want.values()}
    assert len(by_bytes) == 3
    for theirs in got.values():
        ours = by_bytes[theirs["bytes"]]
        assert len(theirs["boxes"]) == 1
        assert _close(fmt, theirs["boxes"][0], ours["boxes"][0])
    assert sorted(round(b["boxes"][0][1]) for b in got.values()) == [4, 5, 6]


async def test_the_quick_project_export_is_still_available(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    ds = await make_dataset(client, auth, 3)
    r = await client.get(f"/api/projects/{ds['id']}/export?format=coco", headers=auth)
    assert r.status_code == 200
    assert "annotations.json" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()
