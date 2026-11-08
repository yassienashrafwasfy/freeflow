import httpx


async def make_project(
    client: httpx.AsyncClient, auth: dict[str, str], name: str = "p1"
) -> int:
    r = await client.post("/api/projects", json={"name": name}, headers=auth)
    assert r.status_code == 201
    return int(r.json()["id"])


async def test_create_and_list_projects(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await make_project(client, auth)
    r = await client.get("/api/projects", headers=auth)
    assert [p["id"] for p in r.json()] == [pid]
    assert r.json()[0]["name"] == "p1"


async def test_projects_are_private_per_user(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await make_project(client, auth)
    await client.post(
        "/api/auth/register", json={"email": "o@t.co", "password": "pw-12345678"}
    )
    tok = (
        await client.post(
            "/api/auth/login", json={"email": "o@t.co", "password": "pw-12345678"}
        )
    ).json()["access_token"]
    other = {"Authorization": f"Bearer {tok}"}
    assert (await client.get("/api/projects", headers=other)).json() == []
    assert (
        await client.get(f"/api/projects/{pid}/classes", headers=other)
    ).status_code == 404


async def test_classes_crud_and_hotkey_order(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await make_project(client, auth)
    for name in ("cat", "dog"):
        r = await client.post(
            f"/api/projects/{pid}/classes", json={"name": name}, headers=auth
        )
        assert r.status_code == 201
    r = await client.get(f"/api/projects/{pid}/classes", headers=auth)
    classes = r.json()
    assert [c["name"] for c in classes] == ["cat", "dog"]
    assert [c["position"] for c in classes] == [0, 1]
    assert all(c["color"].startswith("#") for c in classes)


async def test_duplicate_class_name_conflicts(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await make_project(client, auth)
    url = f"/api/projects/{pid}/classes"
    await client.post(url, json={"name": "cat"}, headers=auth)
    r = await client.post(url, json={"name": "cat"}, headers=auth)
    assert r.status_code == 409


async def test_delete_class_removes_its_annotations(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    from tests.conftest import png_bytes

    pid = await make_project(client, auth)
    cid = (
        await client.post(
            f"/api/projects/{pid}/classes", json={"name": "cat"}, headers=auth
        )
    ).json()["id"]
    img = (
        await client.post(
            f"/api/projects/{pid}/images",
            files=[("files", ("a.png", png_bytes(), "image/png"))],
            headers=auth,
        )
    ).json()[0]
    await client.put(
        f"/api/images/{img['id']}/annotations",
        json=[{"class_id": cid, "x": 1, "y": 1, "w": 10, "h": 10}],
        headers=auth,
    )
    r = await client.delete(f"/api/projects/{pid}/classes/{cid}", headers=auth)
    assert r.status_code == 204
    anns = await client.get(f"/api/images/{img['id']}/annotations", headers=auth)
    assert anns.json() == []


async def test_delete_unknown_class_404_and_positions_compact(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid = await make_project(client, auth)
    ids = []
    for name in ("a", "b", "c"):
        r = await client.post(
            f"/api/projects/{pid}/classes", json={"name": name}, headers=auth
        )
        ids.append(r.json()["id"])
    missing = await client.delete(f"/api/projects/{pid}/classes/99999", headers=auth)
    assert missing.status_code == 404
    await client.delete(f"/api/projects/{pid}/classes/{ids[0]}", headers=auth)
    left = (await client.get(f"/api/projects/{pid}/classes", headers=auth)).json()
    assert [(c["name"], c["position"]) for c in left] == [("b", 0), ("c", 1)]
