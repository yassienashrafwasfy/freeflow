"""Dataset versions through the API: create, build (worker), freeze, delete, limits."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from tests.api.versions_support import (
    Headers,
    build_all,
    create_version,
    get_version,
    make_dataset,
    stored_keys,
    version_images,
)
from tests.conftest import QueryCounter

pytestmark = pytest.mark.versions

AUG = {
    "copies_per_image": 2,
    "steps": [
        {"type": "horizontal_flip", "probability": 1},
        {"type": "brightness", "limit": 0.4, "probability": 1},
    ],
}


async def test_create_returns_202_with_the_frozen_config(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    ds = await make_dataset(client, auth, 6)
    v = await create_version(client, auth, ds["id"], splits={"seed": 5})
    assert (v["number"], v["status"], v["progress_total"]) == (1, "pending", 6)
    assert v["config"]["splits"] == {"train": 0.7, "val": 0.2, "test": 0.1, "seed": 5}
    assert v["config"]["preprocessing"]["auto_orient"] is False
    assert v["stats"] is None and v["error"] is None
    assert (await create_version(client, auth, ds["id"]))["number"] == 2


async def test_server_picks_and_records_a_seed_when_omitted(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    ds = await make_dataset(client, auth, 4)
    seeds = {
        (await create_version(client, auth, ds["id"]))["config"]["splits"]["seed"]
        for _ in range(3)
    }
    assert all(isinstance(s, int) and 0 <= s < 2**31 for s in seeds)
    assert len(seeds) > 1


async def test_list_is_newest_first_and_get_matches(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    ds = await make_dataset(client, auth, 4)
    a = await create_version(client, auth, ds["id"], name="a")
    b = await create_version(client, auth, ds["id"], name="b")
    r = await client.get(f"/api/projects/{ds['id']}/versions", headers=auth)
    assert [v["number"] for v in r.json()] == [2, 1]
    assert await get_version(client, auth, a["id"]) == r.json()[1]
    assert b["name"] == "b"


async def test_build_produces_ready_version_with_stats_and_images(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 8)
    v = await create_version(
        client, auth, ds["id"], splits={"seed": 1}, augmentation=AUG
    )
    assert await build_all(app) == ["done"]
    v = await get_version(client, auth, v["id"])
    assert v["status"] == "ready" and v["progress_done"] == v["progress_total"] == 8
    stats = v["stats"]
    train = stats["sources"]["train"]
    assert stats["sources"] == {"train": 6, "val": 1, "test": 1}
    assert stats["by_split"]["train"] == train * 3  # original + 2 copies each
    assert stats["by_split"]["val"] == stats["by_split"]["test"] == 1
    assert stats["by_origin"] == {"original": 8, "augmented": train * 2, "mosaic": 0}
    assert stats["images"] == len(await version_images(client, auth, v["id"]))
    assert [c["name"] for c in stats["by_class"]] == ["cat", "dog"]
    assert stats["annotations"] == sum(c["annotations"] for c in stats["by_class"])
    assert len(stored_keys(app, f"versions/{v['id']}/")) == stats["images"]


async def test_image_listing_pages_filters_and_links_back_to_sources(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 8)
    v = await create_version(client, auth, ds["id"], augmentation=AUG)
    await build_all(app)
    page = (
        await client.get(
            f"/api/versions/{v['id']}/images",
            params={"limit": 5, "offset": 2},
            headers=auth,
        )
    ).json()
    assert (page["limit"], page["offset"], len(page["items"])) == (5, 2, 5)
    allimgs = await version_images(client, auth, v["id"])
    assert page["total"] == len(allimgs) and page["items"] == allimgs[2:7]
    live = {i["id"] for i in ds["images"]}
    assert {i["source_image_id"] for i in allimgs} == live
    only = (
        await client.get(
            f"/api/versions/{v['id']}/images", params={"split": "val"}, headers=auth
        )
    ).json()
    assert only["total"] == 1 and only["items"][0]["split"] == "val"
    assert all(i["origin"] == "original" for i in allimgs if i["split"] != "train")
    assert {i["origin"] for i in allimgs} == {"original", "augmented"}


async def test_images_and_export_are_409_until_ready(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"])
    r = await client.get(f"/api/versions/{v['id']}/images", headers=auth)
    assert r.status_code == 409 and "pending" in r.json()["detail"]
    r = await client.get(f"/api/versions/{v['id']}/export?format=yolo", headers=auth)
    assert r.status_code == 409 and "pending" in r.json()["detail"]


async def test_paging_parameters_are_validated(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"])
    for params in ({"limit": 0}, {"limit": 1001}, {"offset": -1}, {"split": "dev"}):
        r = await client.get(
            f"/api/versions/{v['id']}/images", params=params, headers=auth
        )
        assert r.status_code == 422, params


async def test_a_version_is_immutable_once_built(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 8)
    v = await create_version(client, auth, ds["id"], augmentation=AUG)
    await build_all(app)
    before = await version_images(client, auth, v["id"]), await get_version(
        client, auth, v["id"]
    )
    keys = stored_keys(app, "versions/")
    # edit the live project every way we can
    for image in ds["images"][:4]:
        await client.put(
            f"/api/images/{image['id']}/annotations", json=[], headers=auth
        )
    await client.delete(f"/api/classes/{ds['class_ids'][0]}", headers=auth)
    await client.put(
        f"/api/projects/{ds['id']}/splits",
        json={"test": [i["id"] for i in ds["images"]]},
        headers=auth,
    )
    assert (
        await version_images(client, auth, v["id"]),
        await get_version(client, auth, v["id"]),
    ) == before
    assert stored_keys(app, "versions/") == keys


async def test_edits_between_create_and_build_do_not_leak_in(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"], splits={"seed": 3})
    for image in ds["images"]:  # wipe every live box, then add a new image
        await client.put(
            f"/api/images/{image['id']}/annotations", json=[], headers=auth
        )
    await client.delete(f"/api/classes/{ds['class_ids'][1]}", headers=auth)
    await build_all(app)
    v = await get_version(client, auth, v["id"])
    assert v["stats"]["images"] == 4
    assert [c["name"] for c in v["stats"]["by_class"]] == ["cat", "dog"]
    assert v["stats"]["annotations"] == 4  # img0 has 2 boxes, img1 1, img2 1, img3 0


async def test_manual_splits_are_kept_and_the_assignment_is_frozen(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 10)
    ids = [i["id"] for i in ds["images"]]
    await client.put(
        f"/api/projects/{ds['id']}/splits",
        json={"test": ids[:2], "val": ids[2:3]},
        headers=auth,
    )
    v = await create_version(
        client, auth, ds["id"], splits={"train": 0.5, "val": 0.25, "test": 0.25}
    )
    await build_all(app)
    by_source = {
        i["source_image_id"]: i["split"]
        for i in await version_images(client, auth, v["id"])
    }
    assert [by_source[i] for i in ids[:2]] == ["test"] * 2
    assert by_source[ids[2]] == "val"
    stats = (await get_version(client, auth, v["id"]))["stats"]
    assert stats["sources"] == {"train": 5, "val": 3, "test": 2}  # 10 * .5/.25/.25


async def test_same_seed_gives_identical_versions(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 12)
    config: dict[str, Any] = {
        "splits": {"seed": 77},
        "preprocessing": {"resize": {"mode": "fit_pad", "width": 40, "height": 40}},
        "augmentation": {
            "copies_per_image": 3,
            "steps": [
                {"type": "horizontal_flip", "probability": 0.5},
                {"type": "rotation", "max_degrees": 20, "probability": 0.9},
                {"type": "brightness", "limit": 0.3, "probability": 0.9},
                {"type": "mosaic", "probability": 0.5},
            ],
        },
    }
    a = await create_version(client, auth, ds["id"], **config)
    await build_all(app)
    b = await create_version(client, auth, ds["id"], **config)
    await build_all(app)

    async def fingerprint(vid: int) -> list[tuple[Any, ...]]:
        async with app.state.db.engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT vs.source_image_id, vi.split, vi.origin, vi.filename,"
                    " vi.width, vi.height, vi.content_hash,"
                    " (SELECT coalesce(json_agg(json_build_array(vc.position, a.x, a.y,"
                    "  a.w, a.h) ORDER BY a.id), '[]') FROM version_annotations a"
                    "  JOIN version_classes vc ON vc.id = a.class_id"
                    "  WHERE a.version_image_id = vi.id)::text"
                    " FROM version_images vi JOIN version_sources vs"
                    " ON vs.id = vi.source_id WHERE vi.version_id = :v ORDER BY vi.id"
                ),
                {"v": vid},
            )
            return [tuple(r) for r in rows]

    fa, fb = await fingerprint(a["id"]), await fingerprint(b["id"])
    assert fa == fb and len(fa) > 12
    assert {r[2] for r in fa} >= {"original", "augmented"}
    other = await create_version(
        client, auth, ds["id"], **{**config, "splits": {"seed": 78}}
    )
    await build_all(app)
    assert await fingerprint(other["id"]) != fa


async def test_preprocessing_applies_to_every_split_and_scales_boxes(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 8)
    v = await create_version(
        client,
        auth,
        ds["id"],
        preprocessing={
            "resize": {"mode": "stretch", "width": 32, "height": 24},
            "grayscale": True,
        },
    )
    await build_all(app)
    imgs = await version_images(client, auth, v["id"])
    assert {(i["width"], i["height"]) for i in imgs} == {(32, 24)}
    assert {i["split"] for i in imgs} == {"train", "val", "test"}
    async with app.state.db.engine.connect() as conn:
        w = (
            await conn.execute(
                text(
                    "SELECT max(x + w), max(y + h) FROM version_annotations a"
                    " JOIN version_images i ON i.id = a.version_image_id"
                    " WHERE i.version_id = :v"
                ),
                {"v": v["id"]},
            )
        ).one()
    assert w[0] <= 32 and w[1] <= 24


async def test_augmented_boxes_stay_inside_the_image(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 12)
    v = await create_version(
        client,
        auth,
        ds["id"],
        splits={"seed": 2},
        augmentation={
            "copies_per_image": 4,
            "steps": [
                {"type": "rotation", "max_degrees": 45, "probability": 1},
                {"type": "mosaic", "probability": 0.5},
            ],
        },
    )
    await build_all(app)
    async with app.state.db.engine.connect() as conn:
        bad = await conn.scalar(
            text(
                "SELECT count(*) FROM version_annotations a JOIN version_images i"
                " ON i.id = a.version_image_id WHERE i.version_id = :v AND"
                " (a.x < 0 OR a.y < 0 OR a.w <= 0 OR a.h <= 0"
                "  OR a.x + a.w > i.width + 0.01 OR a.y + a.h > i.height + 0.01)"
            ),
            {"v": v["id"]},
        )
        origins = (
            await conn.execute(
                text(
                    "SELECT origin, count(*) FROM version_images WHERE version_id = :v"
                    " GROUP BY origin"
                ),
                {"v": v["id"]},
            )
        ).all()
    assert bad == 0
    assert dict(origins).get("mosaic", 0) > 0


# --- limits and validation -------------------------------------------------------


async def test_project_without_images_is_422(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    pid = (await client.post("/api/projects", json={"name": "p"}, headers=auth)).json()[
        "id"
    ]
    await create_version(client, auth, pid, expect=422)
    # no number was burned
    ds = await make_dataset(client, auth, 2)
    assert (await create_version(client, auth, ds["id"]))["number"] == 1


async def test_output_limit_is_422(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 8)
    app.state.settings.version_max_output_images = 10
    r = await client.post(
        f"/api/projects/{ds['id']}/versions",
        json={"name": "v", "augmentation": AUG, "splits": {"seed": 1}},
        headers=auth,
    )
    assert r.status_code == 422 and "limit is 10" in r.json()["detail"]
    await create_version(client, auth, ds["id"])  # without copies: 8 images fit


async def test_pixel_and_resize_limits_are_422(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 2)
    big = {"resize": {"mode": "stretch", "width": 5000, "height": 10}}
    await create_version(client, auth, ds["id"], preprocessing=big, expect=422)
    app.state.settings.version_max_source_pixels = 64 * 48 - 1
    r = await client.post(
        f"/api/projects/{ds['id']}/versions", json={"name": "v"}, headers=auth
    )
    assert r.status_code == 422 and "pixels" in r.json()["detail"]


async def test_active_version_cap_is_409(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 2)
    app.state.settings.version_max_active_per_project = 2
    await create_version(client, auth, ds["id"])
    await create_version(client, auth, ds["id"])
    await create_version(client, auth, ds["id"], expect=409)
    await build_all(app)
    await create_version(client, auth, ds["id"])  # finished ones do not count


@pytest.mark.parametrize(
    "bad",
    [
        {"splits": {"train": 0.5, "val": 0.2, "test": 0.2}},
        {"name": ""},
        {"unknown": 1},
        {"augmentation": {"copies_per_image": 11, "steps": [{"type": "mosaic"}]}},
        {"preprocessing": {"resize": {"mode": "zoom", "width": 1, "height": 1}}},
    ],
)
async def test_invalid_config_is_422(
    client: httpx.AsyncClient, auth: Headers, bad: dict[str, Any]
) -> None:
    ds = await make_dataset(client, auth, 2)
    r = await client.post(
        f"/api/projects/{ds['id']}/versions", json={"name": "v", **bad}, headers=auth
    )
    assert r.status_code == 422


async def test_concurrent_creates_get_distinct_numbers(
    client: httpx.AsyncClient, auth: Headers
) -> None:
    ds = await make_dataset(client, auth, 6)
    rs = await asyncio.gather(
        *(
            client.post(
                f"/api/projects/{ds['id']}/versions", json={"name": "v"}, headers=auth
            )
            for _ in range(4)
        )
    )
    assert [r.status_code for r in rs] == [202] * 4
    assert sorted(r.json()["number"] for r in rs) == [1, 2, 3, 4]


async def test_create_uses_a_constant_number_of_queries(
    client: httpx.AsyncClient,
    auth: Headers,
    count_sql: Callable[[], QueryCounter],
) -> None:
    small = await make_dataset(client, auth, 3, "small")
    large = await make_dataset(client, auth, 30, "large")
    counts = []
    for ds in (small, large):
        with count_sql() as q:
            await create_version(client, auth, ds["id"], augmentation=AUG)
        counts.append(q.count)
    assert counts[0] == counts[1] <= 16, counts


# --- delete ------------------------------------------------------------------------


async def test_delete_removes_rows_and_stored_objects_of_that_version_only(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 6)
    a = await create_version(client, auth, ds["id"])
    b = await create_version(client, auth, ds["id"])
    await build_all(app)
    assert stored_keys(app, f"versions/{a['id']}/")
    r = await client.delete(f"/api/versions/{a['id']}", headers=auth)
    assert r.status_code == 204
    assert stored_keys(app, f"versions/{a['id']}/") == []
    assert stored_keys(app, f"versions/{b['id']}/")
    assert (
        await client.get(f"/api/versions/{a['id']}", headers=auth)
    ).status_code == 404
    assert len(await version_images(client, auth, b["id"])) == 6
    async with app.state.db.engine.connect() as conn:
        left = await conn.scalar(
            text("SELECT count(*) FROM version_images WHERE version_id = :v"),
            {"v": a["id"]},
        )
        jobs_left = await conn.scalar(
            text("SELECT count(*) FROM jobs WHERE version_id = :v"), {"v": a["id"]}
        )
    assert (left, jobs_left) == (0, 0)


async def test_delete_a_pending_version_and_a_stale_running_one(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 2)
    pending = await create_version(client, auth, ds["id"])
    assert (
        await client.delete(f"/api/versions/{pending['id']}", headers=auth)
    ).status_code == 204
    running = await create_version(client, auth, ds["id"])
    async with app.state.db.engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE jobs SET status = 'running', heartbeat_at = now()"
                " WHERE version_id = :v"
            ),
            {"v": running["id"]},
        )
    r = await client.delete(f"/api/versions/{running['id']}", headers=auth)
    assert r.status_code == 409
    async with app.state.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE jobs SET heartbeat_at = now() - interval '1 hour'")
        )
    r = await client.delete(f"/api/versions/{running['id']}", headers=auth)
    assert r.status_code == 204


async def test_deleting_the_project_removes_its_versions(
    client: httpx.AsyncClient, auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 3)
    v = await create_version(client, auth, ds["id"])
    await build_all(app)
    async with app.state.db.engine.begin() as conn:
        await conn.execute(text("DELETE FROM projects WHERE id = :p"), {"p": ds["id"]})
    r = await client.get(f"/api/versions/{v['id']}", headers=auth)
    assert r.status_code == 404


# --- privacy ---------------------------------------------------------------------


async def test_other_users_get_404_everywhere(
    client: httpx.AsyncClient, auth: Headers, other_auth: Headers, app: FastAPI
) -> None:
    ds = await make_dataset(client, auth, 4)
    v = await create_version(client, auth, ds["id"])
    await build_all(app)
    vid, pid = v["id"], ds["id"]
    calls = [
        client.post(
            f"/api/projects/{pid}/versions", json={"name": "x"}, headers=other_auth
        ),
        client.get(f"/api/projects/{pid}/versions", headers=other_auth),
        client.get(f"/api/versions/{vid}", headers=other_auth),
        client.get(f"/api/versions/{vid}/images", headers=other_auth),
        client.get(f"/api/versions/{vid}/export?format=coco", headers=other_auth),
        client.delete(f"/api/versions/{vid}", headers=other_auth),
    ]
    assert [r.status_code for r in await asyncio.gather(*calls)] == [404] * 6
    assert (await client.get(f"/api/versions/{vid}", headers=auth)).status_code == 200


async def test_versions_require_a_token(client: httpx.AsyncClient) -> None:
    for method, url in (
        ("GET", "/api/versions/1"),
        ("DELETE", "/api/versions/1"),
        ("GET", "/api/versions/1/images"),
        ("GET", "/api/versions/1/export?format=coco"),
        ("POST", "/api/projects/1/versions"),
        ("GET", "/api/projects/1/versions"),
    ):
        r = await client.request(method, url, json={} if method == "POST" else None)
        assert r.status_code == 401, (method, url)
