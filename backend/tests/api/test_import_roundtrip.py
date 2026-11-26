"""export -> import into a fresh project -> export: the files must be identical."""

from __future__ import annotations

import io
import zipfile

import httpx
import pytest

from tests.api.test_import_api import import_zip, new_project
from tests.conftest import png_bytes

BOXES = [  # (image index, class index, x, y, w, h): fractional on purpose
    (0, 0, 12.5, 7.25, 30.75, 20.5),
    (0, 1, 100.125, 40, 60, 33.333),
    (1, 1, 0, 0, 80, 40),
    (2, 0, 150.5, 70.5, 49.5, 29.5),
]


async def build_project(client: httpx.AsyncClient, auth: dict[str, str]) -> int:
    pid = await new_project(client, auth, "source")
    class_ids = []
    for name in ("cat", "dog", "unused"):  # "unused" never gets a box
        r = await client.post(
            f"/api/projects/{pid}/classes", json={"name": name}, headers=auth
        )
        class_ids.append(r.json()["id"])
    files = [
        ("files", ("a.png", png_bytes(200, 100, "red"), "image/png")),
        # 128x64 keeps every YOLO value exact in its 6 decimals (80/128 = 0.625)
        ("files", ("b.png", png_bytes(128, 64, "green"), "image/png")),
        ("files", ("c.png", png_bytes(200, 100, "blue"), "image/png")),
        ("files", ("bare.png", png_bytes(50, 50, "gray"), "image/png")),
    ]
    images = (
        await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    ).json()
    for index, image in enumerate(images[:3]):
        body = [
            {"class_id": class_ids[c], "x": x, "y": y, "w": w, "h": h}
            for i, c, x, y, w, h in BOXES
            if i == index
        ]
        await client.put(
            f"/api/images/{image['id']}/annotations", json=body, headers=auth
        )
    return pid


def files_of(data: bytes) -> dict[str, bytes]:
    z = zipfile.ZipFile(io.BytesIO(data))
    return {n: z.read(n) for n in z.namelist()}


@pytest.mark.parametrize("fmt", ["coco", "yolo", "voc"])
async def test_export_import_export_is_identical(
    client: httpx.AsyncClient, auth: dict[str, str], fmt: str
) -> None:
    source = await build_project(client, auth)
    url = "/api/projects/{}/export?format=" + fmt
    first = (await client.get(url.format(source), headers=auth)).content

    copy = await new_project(client, auth, "copy")
    r = await import_zip(client, auth, copy, fmt, first)
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["images_imported"], body["annotations_imported"]) == (4, 4)
    assert body["boxes_clamped"] == 0
    # classes come back in order; COCO and YOLO declare them, so a class without
    # boxes survives too (VOC only names classes on boxes, so it cannot)
    classes = (await client.get(f"/api/projects/{copy}/classes", headers=auth)).json()
    expected = ["cat", "dog"] if fmt == "voc" else ["cat", "dog", "unused"]
    assert [c["name"] for c in classes] == expected

    second = (await client.get(url.format(copy), headers=auth)).content
    a, b = files_of(first), files_of(second)
    assert a.keys() == b.keys()
    assert {k: (a[k], b[k]) for k in a if a[k] != b[k]} == {}


async def test_yolo_text_precision_drifts_by_at_most_a_millionth_then_converges(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    """YOLO text has 6 decimals: 80/120 is not exact, so a box on the left/top edge
    can come back one unit in the last place off, but the next cycle is stable."""
    pid = await new_project(client, auth, "src")
    cid = (
        await client.post(
            f"/api/projects/{pid}/classes", json={"name": "cat"}, headers=auth
        )
    ).json()["id"]
    files = [("files", ("b.png", png_bytes(120, 80, "green"), "image/png"))]
    image = (
        await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    ).json()[0]
    await client.put(
        f"/api/images/{image['id']}/annotations",
        json=[{"class_id": cid, "x": 0, "y": 0, "w": 80, "h": 40}],
        headers=auth,
    )

    async def cycle(source: int) -> tuple[int, str]:
        data = (
            await client.get(f"/api/projects/{source}/export?format=yolo", headers=auth)
        ).content
        label = files_of(data)["labels/b.txt"].decode()
        copy = await new_project(client, auth, "copy")
        r = await import_zip(client, auth, copy, "yolo", data)
        assert r.status_code == 201, r.text
        return copy, label

    second_project, first = await cycle(pid)
    third_project, second = await cycle(second_project)
    _, third = await cycle(third_project)
    drift = max(
        abs(float(a) - float(b))
        for a, b in zip(first.split(), second.split(), strict=True)
    )
    assert drift <= 1.5e-6, (first, second)  # one last digit
    assert second == third  # converged
