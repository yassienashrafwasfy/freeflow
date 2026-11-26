"""Manual train/val/test assignment: single, bulk, counts, privacy, import seeding."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from tests.api.test_images_api import setup_project, upload
from tests.api.test_import_api import import_zip, new_project
from tests.conftest import QueryCounter
from tests.fixtures.datasets import LAYOUTS, Layout

Headers = dict[str, str]


async def _splits(client: httpx.AsyncClient, auth: Headers, pid: int) -> list[object]:
    r = await client.get(f"/api/projects/{pid}/images", headers=auth)
    return [i["split"] for i in r.json()]


async def test_new_images_are_unassigned(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 2)
    assert await _splits(client, auth, pid) == [None, None]
    r = await client.get(f"/api/projects/{pid}/splits", headers=auth)
    assert r.json() == {"train": 0, "val": 0, "test": 0, "unassigned": 2, "total": 2}


async def test_set_and_clear_one_image(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    pid, _ = await setup_project(client, auth)
    image = (await upload(client, auth, pid))[0]
    url = f"/api/images/{image['id']}/split"
    r = await client.put(url, json={"split": "val"}, headers=auth)
    assert (r.status_code, r.json()) == (200, {"id": image["id"], "split": "val"})
    assert await _splits(client, auth, pid) == ["val"]
    r = await client.put(url, json={"split": None}, headers=auth)
    assert r.json()["split"] is None
    assert await _splits(client, auth, pid) == [None]


async def test_unknown_split_name_is_422(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    pid, _ = await setup_project(client, auth)
    image = (await upload(client, auth, pid))[0]
    for body in ({"split": "valid"}, {"split": "dev"}, {}, {"split": "test", "x": 1}):
        r = await client.put(
            f"/api/images/{image['id']}/split", json=body, headers=auth
        )
        assert r.status_code == 422, body


async def test_bulk_assign_and_clear(client: httpx.AsyncClient, auth: Headers) -> None:
    pid, _ = await setup_project(client, auth)
    ids = [i["id"] for i in await upload(client, auth, pid, 6)]
    body = {"train": ids[:3], "val": ids[3:5], "test": ids[5:]}
    r = await client.put(f"/api/projects/{pid}/splits", json=body, headers=auth)
    assert r.status_code == 200
    assert r.json() == {"train": 3, "val": 2, "test": 1, "unassigned": 0, "total": 6}
    assert await _splits(client, auth, pid) == ["train"] * 3 + ["val"] * 2 + ["test"]
    r = await client.put(
        f"/api/projects/{pid}/splits",
        json={"unassigned": ids[:2], "val": [ids[2]]},
        headers=auth,
    )
    assert r.json() == {"train": 0, "val": 3, "test": 1, "unassigned": 2, "total": 6}


async def test_bulk_assign_with_no_ids_is_a_no_op(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    pid, _ = await setup_project(client, auth)
    await upload(client, auth, pid, 2)
    r = await client.put(f"/api/projects/{pid}/splits", json={}, headers=auth)
    assert r.json()["unassigned"] == 2


async def test_bulk_assign_rejects_an_id_listed_twice(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    pid, _ = await setup_project(client, auth)
    ids = [i["id"] for i in await upload(client, auth, pid, 2)]
    for body in (
        {"train": [ids[0]], "val": [ids[0]]},
        {"train": [ids[0], ids[0]]},
    ):
        r = await client.put(f"/api/projects/{pid}/splits", json=body, headers=auth)
        assert r.status_code == 422
    assert await _splits(client, auth, pid) == [None, None]


async def test_bulk_assign_is_all_or_nothing_for_foreign_or_missing_ids(
    client: httpx.AsyncClient, auth: Headers, other_auth: Headers
) -> None:
    pid, _ = await setup_project(client, auth)
    mine = [i["id"] for i in await upload(client, auth, pid, 2)]
    other_pid, _ = await setup_project(client, other_auth)
    theirs = (await upload(client, other_auth, other_pid))[0]["id"]
    for stranger in (theirs, 99999):
        r = await client.put(
            f"/api/projects/{pid}/splits",
            json={"train": [*mine, stranger]},
            headers=auth,
        )
        assert r.status_code == 404
    assert await _splits(client, auth, pid) == [None, None]
    assert await _splits(client, other_auth, other_pid) == [None]


async def test_split_routes_are_private(
    client: httpx.AsyncClient, auth: Headers, other_auth: Headers
) -> None:
    pid, _ = await setup_project(client, auth)
    image = (await upload(client, auth, pid))[0]
    calls: list[tuple[str, str, dict[str, Any]]] = [
        ("PUT", f"/api/images/{image['id']}/split", {"json": {"split": "test"}}),
        ("PUT", f"/api/projects/{pid}/splits", {"json": {"test": [image["id"]]}}),
        ("GET", f"/api/projects/{pid}/splits", {}),
    ]
    for method, url, kw in calls:
        r = await client.request(method, url, headers=other_auth, **kw)
        assert r.status_code == 404, url
        r = await client.request(method, url, **kw)
        assert r.status_code == 401, url
    assert await _splits(client, auth, pid) == [None]


async def test_bulk_assign_uses_a_constant_number_of_queries(
    app: FastAPI, client: httpx.AsyncClient, auth: Headers
) -> None:
    counts = []
    for n in (2, 40):
        pid, _ = await setup_project(client, auth)
        ids = [i["id"] for i in await upload(client, auth, pid, n)]
        with QueryCounter(app.state.db.engine.sync_engine) as q:
            r = await client.put(
                f"/api/projects/{pid}/splits",
                json={"train": ids[::2], "test": ids[1::2]},
                headers=auth,
            )
        assert r.status_code == 200
        counts.append(q.count)
    assert counts[0] == counts[1], counts


@pytest.mark.parametrize("layout", LAYOUTS, ids=[x.id for x in LAYOUTS])
async def test_import_keeps_the_split_folder_each_image_was_in(
    client: httpx.AsyncClient, auth: Headers, layout: Layout
) -> None:
    """Folders train/valid/test seed ``split``; layouts without folders stay NULL."""
    pid = await new_project(client, auth)
    r = await import_zip(client, auth, pid, layout.fmt, layout.zip)
    assert r.status_code == 201, r.text
    images = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    assert {i["filename"]: i["split"] for i in images} == layout.splits


def test_some_layouts_carry_splits_and_some_do_not() -> None:
    carried = [bool(any(x.splits.values())) for x in LAYOUTS]
    assert any(carried) and not all(carried)
