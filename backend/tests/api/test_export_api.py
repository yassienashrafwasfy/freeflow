import io
import json
import zipfile

import httpx

from tests.api.test_images_api import setup_project, upload
from tests.conftest import png_bytes


async def labelled(client: httpx.AsyncClient, auth: dict[str, str]) -> int:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid, 2))[0]
    await client.put(
        f"/api/images/{img['id']}/annotations",
        json=[{"class_id": cid, "x": 20, "y": 10, "w": 100, "h": 50}],
        headers=auth,
    )
    return pid


def unzip(content: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(content))


async def test_export_coco(client: httpx.AsyncClient, auth: dict[str, str]) -> None:
    pid = await labelled(client, auth)
    r = await client.get(f"/api/projects/{pid}/export?format=coco", headers=auth)
    assert r.status_code == 200
    z = unzip(r.content)
    coco = json.loads(z.read("annotations.json"))
    assert len(coco["images"]) == 2
    assert coco["annotations"][0]["bbox"] == [20, 10, 100, 50]
    assert coco["categories"][0]["name"] == "cat"
    assert {"images/i0.png", "images/i1.png"} <= set(z.namelist())


async def test_export_yolo(client: httpx.AsyncClient, auth: dict[str, str]) -> None:
    pid = await labelled(client, auth)
    z = unzip(
        (
            await client.get(f"/api/projects/{pid}/export?format=yolo", headers=auth)
        ).content
    )
    assert z.read("labels/i0.txt").decode() == "0 0.350000 0.350000 0.500000 0.500000"
    assert z.read("labels/i1.txt").decode() == ""
    assert z.read("classes.txt").decode() == "cat\n"


async def test_export_voc(client: httpx.AsyncClient, auth: dict[str, str]) -> None:
    pid = await labelled(client, auth)
    z = unzip(
        (
            await client.get(f"/api/projects/{pid}/export?format=voc", headers=auth)
        ).content
    )
    assert "<xmin>20</xmin>" in z.read("annotations/i0.xml").decode()
    assert "annotations/i1.xml" in z.namelist()


async def test_export_unknown_format(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await labelled(client, auth)
    r = await client.get(f"/api/projects/{pid}/export?format=bogus", headers=auth)
    assert r.status_code == 422


async def test_export_stores_images_and_deflates_text(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await labelled(client, auth)
    r = await client.get(f"/api/projects/{pid}/export?format=coco", headers=auth)
    z = unzip(r.content)
    assert z.getinfo("images/i0.png").compress_type == zipfile.ZIP_STORED
    assert z.getinfo("annotations.json").compress_type == zipfile.ZIP_DEFLATED
    assert z.testzip() is None


async def test_annotation_order_and_ids_are_stable(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid, 1))[0]
    boxes = [{"class_id": cid, "x": i, "y": i, "w": 10, "h": 10} for i in range(30)]
    put = await client.put(
        f"/api/images/{img['id']}/annotations", json=boxes, headers=auth
    )
    got = await client.get(f"/api/images/{img['id']}/annotations", headers=auth)
    assert put.json() == got.json()
    assert [a["x"] for a in got.json()] == [float(i) for i in range(30)]
    ids = [a["id"] for a in got.json()]
    assert ids == sorted(ids)


async def test_export_keeps_images_that_share_a_filename(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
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

    coco = unzip(
        (
            await client.get(f"/api/projects/{pid}/export?format=coco", headers=auth)
        ).content
    )
    assert sorted(n for n in coco.namelist() if n.startswith("images/")) == [
        "images/a-2.png",
        "images/a.png",
    ]
    meta = json.loads(coco.read("annotations.json"))
    assert [i["file_name"] for i in meta["images"]] == ["a.png", "a-2.png"]
    assert [a["bbox"][0] for a in meta["annotations"]] == [10, 20]
    assert coco.read("images/a.png") == png_bytes(200, 100, "red")
    assert coco.read("images/a-2.png") == png_bytes(200, 100, "blue")

    yolo = unzip(
        (
            await client.get(f"/api/projects/{pid}/export?format=yolo", headers=auth)
        ).content
    )
    assert yolo.read("labels/a.txt") != yolo.read("labels/a-2.txt")
    assert {"labels/a.txt", "labels/a-2.txt"} <= set(yolo.namelist())

    voc = unzip(
        (
            await client.get(f"/api/projects/{pid}/export?format=voc", headers=auth)
        ).content
    )
    assert "<filename>a-2.png</filename>" in voc.read("annotations/a-2.xml").decode()
