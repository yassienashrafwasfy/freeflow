import httpx

from tests.conftest import png_bytes


async def setup_project(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> tuple[int, int]:
    pid = (await client.post("/api/projects", json={"name": "p"}, headers=auth)).json()[
        "id"
    ]
    cid = (
        await client.post(
            f"/api/projects/{pid}/classes", json={"name": "cat"}, headers=auth
        )
    ).json()["id"]
    return pid, cid


async def upload(
    client: httpx.AsyncClient, auth: dict[str, str], pid: int, n: int = 1
) -> list[dict[str, object]]:
    files = [
        ("files", (f"i{k}.png", png_bytes(200, 100), "image/png")) for k in range(n)
    ]
    r = await client.post(f"/api/projects/{pid}/images", files=files, headers=auth)
    assert r.status_code == 201
    return list(r.json())


async def test_upload_reads_dimensions_and_lists_in_order(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, _ = await setup_project(client, auth)
    imgs = await upload(client, auth, pid, 3)
    assert [(i["width"], i["height"]) for i in imgs] == [(200, 100)] * 3
    listed = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    assert [i["filename"] for i in listed] == ["i0.png", "i1.png", "i2.png"]
    assert all(i["annotation_count"] == 0 for i in listed)


async def test_image_bytes_roundtrip(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, _ = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    r = await client.get(f"/api/images/{img['id']}/content", headers=auth)
    assert r.status_code == 200
    assert r.content == png_bytes(200, 100)
    assert r.headers["content-type"] == "image/png"


async def test_non_image_upload_rejected(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await client.post(
        f"/api/projects/{pid}/images",
        files=[("files", ("a.txt", b"not an image", "text/plain"))],
        headers=auth,
    )
    assert r.status_code == 400


async def test_annotations_replace_roundtrip_and_count(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    url = f"/api/images/{img['id']}/annotations"
    boxes = [
        {"class_id": cid, "x": 10, "y": 10, "w": 50, "h": 40},
        {"class_id": cid, "x": 100, "y": 20, "w": 30, "h": 30},
    ]
    r = await client.put(url, json=boxes, headers=auth)
    assert r.status_code == 200
    got = (await client.get(url, headers=auth)).json()
    assert [(a["x"], a["w"]) for a in got] == [(10, 50), (100, 30)]
    listed = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    assert listed[0]["annotation_count"] == 2
    # replacing with fewer boxes deletes the rest
    await client.put(url, json=boxes[:1], headers=auth)
    assert len((await client.get(url, headers=auth)).json()) == 1
    await client.put(url, json=[], headers=auth)
    assert (await client.get(url, headers=auth)).json() == []


async def test_annotations_are_clamped_to_image(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    url = f"/api/images/{img['id']}/annotations"
    r = await client.put(
        url,
        json=[{"class_id": cid, "x": 150, "y": -10, "w": 100, "h": 50}],
        headers=auth,
    )
    assert r.status_code == 200
    a = r.json()[0]
    assert (a["x"], a["y"], a["w"], a["h"]) == (150, 0, 50, 40)


async def test_invalid_annotations_rejected(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    url = f"/api/images/{img['id']}/annotations"
    outside = {"class_id": cid, "x": 500, "y": 500, "w": 10, "h": 10}
    assert (await client.put(url, json=[outside], headers=auth)).status_code == 422
    zero = {"class_id": cid, "x": 1, "y": 1, "w": 0, "h": 10}
    assert (await client.put(url, json=[zero], headers=auth)).status_code == 422
    unknown = {"class_id": 99999, "x": 1, "y": 1, "w": 5, "h": 5}
    assert (await client.put(url, json=[unknown], headers=auth)).status_code == 422


async def test_images_private_per_user(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, _ = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    await client.post(
        "/api/auth/register", json={"email": "o@t.co", "password": "pw-12345678"}
    )
    tok = (
        await client.post(
            "/api/auth/login", json={"email": "o@t.co", "password": "pw-12345678"}
        )
    ).json()["access_token"]
    other = {"Authorization": f"Bearer {tok}"}
    assert (
        await client.get(f"/api/images/{img['id']}/content", headers=other)
    ).status_code == 404
    assert (
        await client.get(f"/api/images/{img['id']}/annotations", headers=other)
    ).status_code == 404
    assert (
        await client.put(f"/api/images/{img['id']}/annotations", json=[], headers=other)
    ).status_code == 404
    assert (
        await client.get(f"/api/projects/{pid}/images", headers=other)
    ).status_code == 404
