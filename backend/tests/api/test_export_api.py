import io
import json
import zipfile

import httpx

from tests.api.test_images_api import setup_project, upload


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
