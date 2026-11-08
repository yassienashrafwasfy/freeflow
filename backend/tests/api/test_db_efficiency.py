"""Pool reuse and constant-query-count (no N+1) guarantees."""

from collections.abc import Awaitable, Callable

import httpx
from fastapi import FastAPI

from freeflow.config import Settings
from tests.api.test_images_api import setup_project, upload
from tests.conftest import QueryCounter

Counter = Callable[[], QueryCounter]


async def test_pool_settings_come_from_settings(app: FastAPI) -> None:
    pool = app.state.db.engine.pool
    s: Settings = app.state.settings
    assert pool.size() == s.db_pool_size
    assert pool._max_overflow == s.db_max_overflow
    assert pool._pre_ping is True
    assert pool._recycle == s.db_pool_recycle


async def test_pool_env_override(monkeypatch: object) -> None:
    import pytest

    mp: pytest.MonkeyPatch = monkeypatch  # type: ignore[assignment]
    mp.setenv("FREEFLOW_DB_POOL_SIZE", "7")
    assert Settings().db_pool_size == 7


async def test_engine_and_pool_reused_across_requests(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    engine, pool = app.state.db.engine, app.state.db.engine.pool
    for _ in range(5):
        assert (await client.get("/api/projects", headers=auth)).status_code == 200
        assert pool.checkedout() == 0
    assert app.state.db.engine is engine
    assert app.state.db.engine.pool is pool
    assert pool.checkedin() >= 1


async def test_failed_request_returns_connection(
    app: FastAPI, client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    r = await client.get("/api/projects/999/classes", headers=auth)
    assert r.status_code == 404
    assert app.state.db.engine.pool.checkedout() == 0


async def measure(
    count_sql: Counter, call: Awaitable[httpx.Response]
) -> tuple[int, httpx.Response]:
    with count_sql() as q:
        r = await call
    return q.count, r


async def test_list_images_constant(
    client: httpx.AsyncClient, auth: dict[str, str], count_sql: Counter
) -> None:
    counts = []
    for n in (1, 20):
        pid, _ = await setup_project(client, auth)
        await upload(client, auth, pid, n)
        c, r = await measure(
            count_sql, client.get(f"/api/projects/{pid}/images", headers=auth)
        )
        assert len(r.json()) == n
        counts.append(c)
    assert counts[0] == counts[1], counts


async def test_upload_constant(
    client: httpx.AsyncClient, auth: dict[str, str], count_sql: Counter
) -> None:
    from tests.conftest import png_bytes

    counts = []
    for n in (1, 10):
        pid, _ = await setup_project(client, auth)
        files = [("files", (f"i{k}.png", png_bytes(), "image/png")) for k in range(n)]
        c, r = await measure(
            count_sql,
            client.post(f"/api/projects/{pid}/images", files=files, headers=auth),
        )
        assert r.status_code == 201 and len(r.json()) == n
        counts.append(c)
    assert counts[0] == counts[1], counts


async def test_export_constant(
    client: httpx.AsyncClient, auth: dict[str, str], count_sql: Counter
) -> None:
    counts = []
    for n in (1, 20):
        pid, cid = await setup_project(client, auth)
        imgs = await upload(client, auth, pid, n)
        for img in imgs:
            await client.put(
                f"/api/images/{img['id']}/annotations",
                json=[{"class_id": cid, "x": 1, "y": 1, "w": 10, "h": 10}] * 3,
                headers=auth,
            )
        c, r = await measure(
            count_sql,
            client.get(f"/api/projects/{pid}/export?format=coco", headers=auth),
        )
        assert r.status_code == 200
        counts.append(c)
    assert counts[0] == counts[1], counts


async def test_replace_annotations_constant(
    client: httpx.AsyncClient, auth: dict[str, str], count_sql: Counter
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid, 1))[0]
    counts = []
    for n in (1, 50):
        body = [{"class_id": cid, "x": 1, "y": 1, "w": 10, "h": 10}] * n
        c, r = await measure(
            count_sql,
            client.put(f"/api/images/{img['id']}/annotations", json=body, headers=auth),
        )
        assert r.status_code == 200 and len(r.json()) == n
        counts.append(c)
    assert counts[0] == counts[1], counts


async def test_get_annotations_constant(
    client: httpx.AsyncClient, auth: dict[str, str], count_sql: Counter
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid, 1))[0]
    counts = []
    for n in (1, 50):
        body = [{"class_id": cid, "x": 1, "y": 1, "w": 10, "h": 10}] * n
        await client.put(
            f"/api/images/{img['id']}/annotations", json=body, headers=auth
        )
        c, r = await measure(
            count_sql,
            client.get(f"/api/images/{img['id']}/annotations", headers=auth),
        )
        assert len(r.json()) == n
        counts.append(c)
    assert counts[0] == counts[1], counts


async def test_class_endpoints_constant(
    client: httpx.AsyncClient, auth: dict[str, str], count_sql: Counter
) -> None:
    pid, _ = await setup_project(client, auth)
    create, listing, delete = [], [], []
    for n in (1, 25):
        for k in range(n):
            await client.post(
                f"/api/projects/{pid}/classes", json={"name": f"c{n}-{k}"}, headers=auth
            )
        c, r = await measure(
            count_sql,
            client.post(
                f"/api/projects/{pid}/classes", json={"name": f"x{n}"}, headers=auth
            ),
        )
        assert r.status_code == 201
        create.append(c)
        c, r = await measure(
            count_sql,
            client.get(f"/api/projects/{pid}/classes", headers=auth),
        )
        listing.append(c)
        c, r = await measure(
            count_sql,
            client.delete(
                f"/api/projects/{pid}/classes/{r.json()[-1]['id']}", headers=auth
            ),
        )
        assert r.status_code == 204
        delete.append(c)
    assert create[0] == create[1], create
    assert listing[0] == listing[1], listing
    assert delete[0] == delete[1], delete


async def test_class_positions_stay_contiguous(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, _ = await setup_project(client, auth)
    ids = []
    for name in "abcd":
        r = await client.post(
            f"/api/projects/{pid}/classes", json={"name": name}, headers=auth
        )
        ids.append(r.json()["id"])
    await client.delete(f"/api/projects/{pid}/classes/{ids[1]}", headers=auth)
    listed = (await client.get(f"/api/projects/{pid}/classes", headers=auth)).json()
    assert [c["position"] for c in listed] == list(range(len(listed)))
    r = await client.post(
        f"/api/projects/{pid}/classes", json={"name": "z"}, headers=auth
    )
    assert r.json()["position"] == len(listed)
