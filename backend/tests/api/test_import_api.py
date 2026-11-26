"""POST /api/projects/{id}/import: contract, safety limits and all-or-nothing writes."""

from __future__ import annotations

import io
import json
import warnings
import zipfile
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from tests.api.test_images_api import upload
from tests.conftest import png_bytes
from tests.fixtures.datasets import CAT, DOG, LAYOUTS, zip_bytes

YOLO = next(layout for layout in LAYOUTS if layout.id == "yolo-exporter")
COCO = next(layout for layout in LAYOUTS if layout.id == "coco-exporter")


async def new_project(
    client: httpx.AsyncClient, auth: dict[str, str], name: str = "p"
) -> int:
    r = await client.post("/api/projects", json={"name": name}, headers=auth)
    return int(r.json()["id"])


async def import_zip(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    pid: int,
    fmt: str,
    data: bytes,
) -> httpx.Response:
    return await client.post(
        f"/api/projects/{pid}/import?format={fmt}",
        files={"file": ("dataset.zip", data, "application/zip")},
        headers=auth,
    )


async def project_state(
    client: httpx.AsyncClient, auth: dict[str, str], pid: int
) -> tuple[list[Any], list[Any]]:
    images = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    classes = (await client.get(f"/api/projects/{pid}/classes", headers=auth)).json()
    return images, classes


def yolo_with(label: str) -> bytes:
    """One 200x100 image whose label file holds ``label``."""
    return zip_bytes(
        {
            "classes.txt": b"cat\ndog\n",
            "images/a.png": png_bytes(200, 100),
            "labels/a.txt": label.encode(),
        }
    )


# --- access ---


async def test_import_requires_a_token(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/projects/1/import?format=yolo",
        files={"file": ("d.zip", YOLO.zip, "application/zip")},
    )
    assert r.status_code == 401


async def test_other_users_project_is_404(
    client: httpx.AsyncClient, auth: dict[str, str], other_auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    r = await import_zip(client, other_auth, pid, "yolo", YOLO.zip)
    assert (r.status_code, r.json()) == (404, {"detail": "project not found"})
    assert await project_state(client, auth, pid) == ([], [])


async def test_unknown_format_and_missing_file_are_422(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "bogus", YOLO.zip)
    assert r.status_code == 422
    r = await client.post(f"/api/projects/{pid}/import?format=yolo", headers=auth)
    assert r.status_code == 422


# --- bad archives ---


def _crafted(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buf, "w") as z:
        warnings.simplefilter("ignore")  # duplicate names warn
        for name, data in entries:
            z.writestr(zipfile.ZipInfo(name), data)
    return buf.getvalue()


def _encrypted() -> bytes:
    data = bytearray(zip_bytes({"a.txt": b"x"}))
    data[data.index(b"PK\x01\x02") + 8] |= 1  # general purpose flag: encrypted
    return bytes(data)


def _lying_size() -> bytes:
    """Central directory claims 1 byte; the stream holds more (CRC cannot match)."""
    data = bytearray(zip_bytes({"a.json": b"[" * 100}))
    at = data.index(b"PK\x01\x02") + 24  # uncompressed size field
    data[at : at + 4] = (1).to_bytes(4, "little")
    return bytes(data)


@pytest.mark.parametrize(
    ("fmt", "data", "message"),
    [
        ("yolo", b"", "not a valid zip"),
        ("yolo", b"this is not a zip", "not a valid zip"),
        ("yolo", _crafted([("../evil.txt", b"x")]), "unsafe path"),
        ("yolo", _crafted([("/abs.txt", b"x")]), "unsafe path"),
        ("yolo", _crafted([("a.txt", b"1"), ("a.txt", b"2")]), "duplicate entry"),
        ("yolo", _encrypted(), "encrypted"),
        ("coco", _lying_size(), "corrupt"),
    ],
    ids=["empty", "garbage", "dotdot", "absolute", "duplicate", "encrypted", "lying"],
)
async def test_unusable_archives_are_400(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    fmt: str,
    data: bytes,
    message: str,
) -> None:
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, fmt, data)
    assert r.status_code == 400, r.text
    assert message in r.json()["detail"]
    assert await project_state(client, auth, pid) == ([], [])


# --- limits ---


async def test_too_many_entries_is_413(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    app.state.settings.import_max_entries = 3
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)  # 7 entries
    assert r.status_code == 413
    assert "more than 3 files" in r.json()["detail"]


async def test_zip_bomb_is_413(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    app.state.settings.import_max_unpacked_bytes = 1_000_000
    bomb = zip_bytes({"labels/a.txt": b"0" * 5_000_000})
    assert len(bomb) < 100_000  # tiny on the wire
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", bomb)
    assert r.status_code == 413
    assert "unpacks to more than" in r.json()["detail"]


async def test_oversized_upload_is_413(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    app.state.settings.import_max_zip_bytes = 100
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)
    assert r.status_code == 413
    assert "zip is larger than 100 bytes" in r.json()["detail"]


async def test_oversized_text_file_is_413(
    client: httpx.AsyncClient, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("freeflow.domain.importers.MAX_TEXT_BYTES", 10)
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)
    assert r.status_code == 413
    assert "larger than 10 bytes" in r.json()["detail"]


# --- all-or-nothing, every problem reported ---


async def problems_of(
    client: httpx.AsyncClient, auth: dict[str, str], pid: int, fmt: str, data: bytes
) -> list[dict[str, str]]:
    r = await import_zip(client, auth, pid, fmt, data)
    assert r.status_code == 422, r.text
    assert list(r.json()) == ["detail"]
    items: list[dict[str, str]] = r.json()["detail"]
    assert all(set(i) == {"file", "location", "message"} for i in items)
    assert await project_state(client, auth, pid) == ([], []), "nothing may be written"
    return items


async def test_every_problem_is_listed_with_file_and_line(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    label = "\n".join(
        [
            "0 0.5 0.5 0.2 0.2",  # fine
            "7 0.5 0.5 0.2 0.2",  # unknown class index
            "0 0.5 0.5 0 0.2",  # zero width
            "0 0.5 0.5 0.2",  # too few values
            "0 3 3 0.1 0.1",  # fully outside the image
            "x 0.5 0.5 0.2 0.2",  # not a class index
        ]
    )
    data = zip_bytes(
        {
            "classes.txt": b"cat\ndog\n",
            "images/a.png": png_bytes(200, 100),
            "labels/a.txt": label.encode(),
            "labels/ghost.txt": b"0 0.5 0.5 0.2 0.2",
        }
    )
    pid = await new_project(client, auth)
    items = await problems_of(client, auth, pid, "yolo", data)
    found = {(i["file"], i["location"]): i["message"] for i in items}
    assert "class index 7" in found["labels/a.txt", "line 2"]
    assert "positive" in found["labels/a.txt", "line 3"]
    assert "found 4 values" in found["labels/a.txt", "line 4"]
    assert "outside" in found["labels/a.txt", "line 5"]
    assert "integer" in found["labels/a.txt", "line 6"]
    assert "no matching image" in found["labels/ghost.txt", ""]
    assert len(items) == 6  # line 1 was fine


async def test_problem_list_is_capped_but_counts_the_rest(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    items = await problems_of(
        client, auth, pid, "yolo", yolo_with("9 0.5 0.5 0.1 0.1\n" * 1005)
    )
    assert len(items) == 1001
    assert items[-1]["message"] == "... and 5 more problems"


async def test_corrupt_image_and_missing_images_fail_the_import(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    data = zip_bytes(
        {
            "classes.txt": b"cat\n",
            "images/broken.png": b"\x89PNG\r\n\x1a\nnot really",
            "images/fine.png": png_bytes(10, 10),
        }
    )
    pid = await new_project(client, auth)
    items = await problems_of(client, auth, pid, "yolo", data)
    assert [(i["file"], i["message"]) for i in items] == [
        ("images/broken.png", "not a readable image")
    ]
    empty = await problems_of(
        client, auth, pid, "yolo", zip_bytes({"classes.txt": b"cat\n"})
    )
    assert empty[0]["message"] == "no images found in the archive"


async def test_declared_size_mismatch_fails_the_import(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    coco = json.dumps(
        {
            "images": [{"id": 1, "file_name": "a.png", "width": 999, "height": 100}],
            "annotations": [],
            "categories": [],
        }
    ).encode()
    data = zip_bytes({"annotations.json": coco, "images/a.png": png_bytes(200, 100)})
    pid = await new_project(client, auth)
    items = await problems_of(client, auth, pid, "coco", data)
    assert items[0]["file"] == "annotations.json"
    assert "is 200x100 but the annotations say 999x100" in items[0]["message"]


async def test_too_many_boxes_on_one_image(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    items = await problems_of(
        client, auth, pid, "yolo", yolo_with("0 0.5 0.5 0.1 0.1\n" * 5001)
    )
    assert "more than 5000 boxes" in items[0]["message"]


async def test_overlong_file_name_is_a_problem(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    name = "n" * 252 + ".png"
    data = zip_bytes({"classes.txt": b"cat\n", f"images/{name}": png_bytes(5, 5)})
    pid = await new_project(client, auth)
    items = await problems_of(client, auth, pid, "yolo", data)
    assert "longer than 255" in items[0]["message"]


# --- clamping ---


async def test_partly_outside_boxes_are_clamped_and_counted(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    # 200x100 image; box 1 spills 20px left and 10px top, box 2 fills the image
    # exactly, box 3 spills right by 2e-8 px (float noise: snapped, not counted).
    label = "\n".join(
        [
            "0 0.05 0.05 0.3 0.3",
            "1 0.5 0.5 1.0 1.0",
            "1 0.9500000001 0.5 0.1 0.2",
        ]
    )
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", yolo_with(label))
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["annotations_imported"], body["boxes_clamped"]) == (3, 1)
    image = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()[0]
    boxes = (
        await client.get(f"/api/images/{image['id']}/annotations", headers=auth)
    ).json()
    first = boxes[0]
    assert (first["x"], first["y"]) == (0, 0)
    assert first["w"] == pytest.approx(40)  # x -20..40 clamped to 0..40
    assert first["h"] == pytest.approx(20)  # y -10..20 clamped to 0..20
    assert all(b["x"] >= 0 and b["x"] + b["w"] <= 200 for b in boxes)


# --- classes ---


async def test_existing_classes_are_reused_and_new_ones_appended(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    dog = (
        await client.post(
            f"/api/projects/{pid}/classes",
            json={"name": "dog", "color": "#123456"},
            headers=auth,
        )
    ).json()
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)
    assert r.json()["classes_created"] == ["cat"]
    classes = (await client.get(f"/api/projects/{pid}/classes", headers=auth)).json()
    assert [(c["name"], c["position"]) for c in classes] == [("dog", 0), ("cat", 1)]
    assert classes[0]["id"] == dog["id"] and classes[0]["color"] == "#123456"
    assert classes[1]["color"] != "#123456"
    image = next(
        i
        for i in (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
        if i["filename"] == "cat.png"
    )
    anns = (
        await client.get(f"/api/images/{image['id']}/annotations", headers=auth)
    ).json()
    assert [a["class_id"] for a in anns] == [classes[1]["id"], dog["id"]]


async def test_declared_but_unused_classes_are_still_created(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    data = zip_bytes({"classes.txt": b"a\nb\nc\n", "images/x.png": png_bytes(5, 5)})
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", data)
    assert r.json()["classes_created"] == ["a", "b", "c"]


async def test_class_created_concurrently_is_409_and_nothing_is_kept(
    client: httpx.AsyncClient, auth: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = await new_project(client, auth)
    await client.post(
        f"/api/projects/{pid}/classes", json={"name": "cat"}, headers=auth
    )

    async def stale(*_: object) -> list[Any]:
        return []  # the importer believes the project has no classes yet

    monkeypatch.setattr("freeflow.api._project_classes", stale)
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)
    assert r.status_code == 409
    monkeypatch.undo()
    images, classes = await project_state(client, auth, pid)
    assert images == [] and [c["name"] for c in classes] == ["cat"]


# --- duplicates ---


async def test_reimporting_skips_every_image_as_a_duplicate(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    assert (await import_zip(client, auth, pid, "yolo", YOLO.zip)).status_code == 201
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)
    assert r.json() == {
        "images_imported": 0,
        "annotations_imported": 0,
        "boxes_clamped": 0,
        "duplicates": ["images/cat.png", "images/dog.png", "images/bare.png"],
        "classes_created": [],
    }
    images, _ = await project_state(client, auth, pid)
    assert len(images) == 3


async def test_same_bytes_under_two_names_in_one_zip_import_once(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    data = zip_bytes(
        {
            "classes.txt": b"cat\n",
            "images/train/a.png": CAT.png,
            "images/val/a.png": CAT.png,  # same file in train/ and val/
            "labels/train/a.txt": b"0 0.5 0.5 0.2 0.2",
            "labels/val/a.txt": b"0 0.1 0.1 0.1 0.1",
            "images/b.png": DOG.png,
        }
    )
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, "yolo", data)
    assert r.json()["images_imported"] == 2
    assert r.json()["duplicates"] == ["images/val/a.png"]
    assert r.json()["annotations_imported"] == 1  # the duplicate's labels are dropped


async def test_uploaded_images_count_for_duplicates_but_null_hashes_do_not(
    client: httpx.AsyncClient, auth: dict[str, str], app: FastAPI
) -> None:
    pid = await new_project(client, auth)
    files = [("files", ("cat.png", CAT.png, "image/png"))]
    await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)
    assert r.json()["duplicates"] == ["images/cat.png"]
    assert r.json()["images_imported"] == 2

    from sqlalchemy import text

    async with app.state.db.sessions() as s:
        await s.execute(text("UPDATE images SET content_hash = NULL"))
        await s.commit()
    r = await import_zip(client, auth, pid, "yolo", YOLO.zip)
    assert r.json()["duplicates"] == []  # pre-backfill rows are never matched
    assert r.json()["images_imported"] == 3


async def test_hash_is_the_sha256_of_the_bytes(
    client: httpx.AsyncClient, auth: dict[str, str], app: FastAPI
) -> None:
    from hashlib import sha256

    from sqlalchemy import text

    pid = await new_project(client, auth)
    await import_zip(client, auth, pid, "yolo", YOLO.zip)
    await upload(client, auth, pid, 1)
    async with app.state.db.sessions() as s:
        rows = (
            await s.execute(
                text("SELECT filename, content_hash FROM images ORDER BY id")
            )
        ).all()
    hashes = dict(rows)
    assert hashes["cat.png"] == sha256(CAT.png).hexdigest()
    assert hashes["dog.png"] == sha256(DOG.png).hexdigest()
    assert hashes["i0.png"] == sha256(png_bytes(200, 100)).hexdigest()  # via upload


# --- storage and queries ---


async def test_imported_image_bytes_are_served_back(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    await import_zip(client, auth, pid, "coco", COCO.zip)
    image = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()[0]
    r = await client.get(f"/api/images/{image['id']}/content", headers=auth)
    assert r.content == CAT.png
    assert r.headers["content-type"] == "image/png"


async def test_import_uses_a_constant_number_of_queries(
    client: httpx.AsyncClient, auth: dict[str, str], count_sql: Any
) -> None:
    def dataset(n: int) -> bytes:
        files: dict[str, bytes] = {"classes.txt": b"a\nb\n"}
        for i in range(n):
            files[f"images/{i}.png"] = png_bytes(20 + i, 20)
            files[f"labels/{i}.txt"] = b"0 0.5 0.5 0.2 0.2\n1 0.3 0.3 0.1 0.1"
        return zip_bytes(files)

    counts = []
    for n in (2, 12):
        pid = await new_project(client, auth)
        with count_sql() as q:
            r = await import_zip(client, auth, pid, "yolo", dataset(n))
        assert r.json()["images_imported"] == n
        counts.append(q.count)
    assert counts[0] == counts[1], counts


# --- exporter collision fix survives a round trip ---


async def test_images_sharing_a_filename_both_survive_export_then_import(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await new_project(client, auth)
    cid = (
        await client.post(
            f"/api/projects/{pid}/classes", json={"name": "cat"}, headers=auth
        )
    ).json()["id"]
    files = [
        ("files", ("a.png", png_bytes(200, 100, "red"), "image/png")),
        ("files", ("a.png", png_bytes(200, 100, "blue"), "image/png")),
    ]
    imgs = (
        await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    ).json()
    for n, img in enumerate(imgs):
        await client.put(
            f"/api/images/{img['id']}/annotations",
            json=[{"class_id": cid, "x": 10 * (n + 1), "y": 5, "w": 20, "h": 10}],
            headers=auth,
        )
    for fmt in ("coco", "yolo", "voc"):
        exported = (
            await client.get(f"/api/projects/{pid}/export?format={fmt}", headers=auth)
        ).content
        copy = await new_project(client, auth, f"copy-{fmt}")
        r = await import_zip(client, auth, copy, fmt, exported)
        assert r.json()["images_imported"] == 2, fmt
        listed, _ = await project_state(client, auth, copy)
        assert [i["filename"] for i in listed] == ["a.png", "a-2.png"], fmt
        xs = []
        for image in listed:
            anns = (
                await client.get(f"/api/images/{image['id']}/annotations", headers=auth)
            ).json()
            xs.append(round(anns[0]["x"]))
        assert xs == [10, 20], fmt
