"""Presigned direct uploads: validation, complete, duplicates, retries, privacy."""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from freeflow.maintenance import cleanup_uploads
from tests.api.test_images_api import setup_project, upload
from tests.conftest import (
    FakeS3,
    QueryCounter,
    image_bytes,
    png_bytes,
    presigned_upload,
)

Auth = dict[str, str]
Counter = Callable[[], QueryCounter]


async def presign(
    client: httpx.AsyncClient, auth: Auth, pid: int, files: list[dict[str, Any]]
) -> httpx.Response:
    return await client.post(
        f"/api/projects/{pid}/uploads", json={"files": files}, headers=auth
    )


def spec(
    name: str = "a.png", size: int = 10, ctype: str = "image/png"
) -> dict[str, Any]:
    return {"filename": name, "content_type": ctype, "size": size}


async def complete(
    client: httpx.AsyncClient, auth: Auth, pid: int, ids: list[int]
) -> httpx.Response:
    return await client.post(
        f"/api/projects/{pid}/uploads/complete", json={"upload_ids": ids}, headers=auth
    )


async def image_count(app: FastAPI) -> int:
    async with app.state.db.sessions() as s:
        return int((await s.execute(text("SELECT count(*) FROM images"))).scalar_one())


# --- presign: parameters and validation ---------------------------------------------


async def test_presign_returns_one_signed_put_per_file(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presign(
        client, auth, pid, [spec("a.png", 5), spec("b.jpg", 7, "image/jpeg")]
    )
    assert r.status_code == 201
    first, second = r.json()["uploads"]
    assert first["method"] == second["method"] == "PUT"
    assert (first["filename"], second["filename"]) == ("a.png", "b.jpg")
    assert first["upload_id"] != second["upload_id"]
    assert first["headers"] == {"Content-Type": "image/png"}
    assert second["headers"] == {"Content-Type": "image/jpeg"}
    assert first["expires_in"] == app.state.settings.presign_put_ttl == 900
    assert first["url"].startswith("http://fake-s3.test/projects/")
    assert f"projects/{pid}/images/" in first["url"]
    assert first["url"] != second["url"]


async def test_presigned_put_url_expires_after_the_ttl(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes()
    u = (await presign(client, auth, pid, [spec(size=len(data))])).json()["uploads"][0]
    now = app.state.storage.clock()
    app.state.storage.clock = lambda: now + u["expires_in"] + 1
    assert await fake_s3.put(u["url"], data, u["headers"]) == 403
    app.state.storage.clock = lambda: now + u["expires_in"] - 1
    assert await fake_s3.put(u["url"], data, u["headers"]) == 200


async def test_put_must_match_the_declared_size_and_type(
    client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes()
    u = (await presign(client, auth, pid, [spec(size=len(data))])).json()["uploads"][0]
    assert await fake_s3.put(u["url"], data + b"x", u["headers"]) == 403
    assert await fake_s3.put(u["url"], data, {"Content-Type": "text/html"}) == 403
    assert await fake_s3.put(u["url"], data, u["headers"]) == 200


@pytest.mark.parametrize(
    "files",
    [
        [],
        [spec(name="")],
        [spec(name="a" * 256)],
        [spec(name="dir/a.png")],
        [spec(name="..\\a.png")],
        [spec(name="..")],
        [spec(name=".")],
        [spec(name="a\x00.png")],
        [spec(name="a\n.png")],
        [spec(ctype="text/html")],
        [spec(ctype="image/svg+xml")],
        [spec(ctype="image/png; charset=x")],
        [spec(size=0)],
        [spec(size=-1)],
        [spec(size=2**41)],
        [{"filename": "a.png", "content_type": "image/png"}],
        [{**spec(), "extra": 1}],
        [spec()] * 101,
    ],
    ids=lambda f: f"{len(f)} files: {str(f[0])[:50] if f else ''}",
)
async def test_presign_rejects_bad_requests_with_422(
    client: httpx.AsyncClient, auth: Auth, files: list[dict[str, Any]]
) -> None:
    pid, _ = await setup_project(client, auth)
    assert (await presign(client, auth, pid, files)).status_code == 422


async def test_presign_accepts_exactly_the_maximum_batch(
    client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presign(client, auth, pid, [spec(f"{i}.png") for i in range(100)])
    assert r.status_code == 201 and len(r.json()["uploads"]) == 100


async def test_presign_accepts_unicode_and_spaced_names(
    client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presign(client, auth, pid, [spec("chat 猫 (1).png")])
    assert r.status_code == 201
    assert r.json()["uploads"][0]["filename"] == "chat 猫 (1).png"


async def test_oversized_files_are_413_and_nothing_is_created(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    limit = app.state.settings.upload_max_bytes
    r = await presign(
        client, auth, pid, [spec("ok.png", limit), spec("big.png", limit + 1)]
    )
    assert r.status_code == 413
    assert r.json()["detail"] == f"big.png is larger than {limit} bytes"
    async with app.state.db.sessions() as s:
        count = (
            await s.execute(text("SELECT count(*) FROM image_uploads"))
        ).scalar_one()
    assert count == 0
    assert (
        await presign(client, auth, pid, [spec("ok.png", limit)])
    ).status_code == 201


async def test_unfinished_uploads_per_project_are_capped(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    app.state.settings.upload_max_pending = 3
    pid, _ = await setup_project(client, auth)
    other, _ = await setup_project(client, auth)
    assert (await presign(client, auth, pid, [spec(), spec()])).status_code == 201
    over = await presign(client, auth, pid, [spec(), spec()])
    assert over.status_code == 409
    assert "unfinished uploads" in over.json()["detail"]
    assert (await presign(client, auth, other, [spec()] * 3)).status_code == 201
    assert (await presign(client, auth, pid, [spec()])).status_code == 201


async def test_finished_uploads_do_not_count_against_the_cap(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    app.state.settings.upload_max_pending = 2
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(
        client,
        fake_s3,
        auth,
        pid,
        [("a.png", png_bytes(10, 10)), ("b.png", png_bytes(11, 10))],
    )
    assert [x["status"] for x in r.json()["results"]] == ["ready", "ready"]
    assert (await presign(client, auth, pid, [spec(), spec()])).status_code == 201


# --- complete: the happy path --------------------------------------------------------


async def test_complete_creates_images_with_dimensions_hash_and_pending_thumbnail(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes(64, 32)
    r = await presigned_upload(client, fake_s3, auth, pid, [("cat.png", data)])
    assert r.status_code == 200
    (res,) = r.json()["results"]
    assert (res["status"], res["filename"], res["error"], res["duplicate_of"]) == (
        "ready",
        "cat.png",
        None,
        None,
    )
    image = res["image"]
    assert (image["filename"], image["width"], image["height"]) == ("cat.png", 64, 32)
    assert (image["annotation_count"], image["thumbnail_status"]) == (0, "pending")
    assert image["thumbnail_url"] is None
    listed = (await client.get(f"/api/projects/{pid}/images", headers=auth)).json()
    assert [i["id"] for i in listed] == [image["id"]]
    async with app.state.db.sessions() as s:
        row = (
            await s.execute(
                text("SELECT content_hash, content_type, storage_key FROM images")
            )
        ).one()
    assert row.content_hash == sha256(data).hexdigest()
    assert row.content_type == "image/png"
    # the uploaded object itself is the image: no copy, same key
    assert app.state.storage.get(row.storage_key) == data
    # the bytes are also reachable through the fallback endpoint
    content = await client.get(f"/api/images/{image['id']}/content", headers=auth)
    assert content.content == data


async def test_complete_trusts_the_decoded_format_not_the_declared_type(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(
        client, fake_s3, auth, pid, [("p.png", image_bytes("JPEG"))], "image/png"
    )
    assert r.json()["results"][0]["status"] == "ready"
    async with app.state.db.sessions() as s:
        ctype = (await s.execute(text("SELECT content_type FROM images"))).scalar_one()
    assert ctype == "image/jpeg"


async def test_complete_reports_every_file_and_keeps_request_order(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    good, other = png_bytes(20, 20), png_bytes(21, 20)
    broken = png_bytes(30, 30)[:-25]  # header intact, data truncated
    files = [
        ("a.png", good),
        ("b.png", b"not an image at all"),
        ("c.png", broken),
        ("d.png", other),
    ]
    r = await presigned_upload(client, fake_s3, auth, pid, files)
    results = r.json()["results"]
    assert [x["filename"] for x in results] == ["a.png", "b.png", "c.png", "d.png"]
    assert [x["status"] for x in results] == ["ready", "failed", "failed", "ready"]
    assert results[1]["error"].startswith("not a valid image")
    assert results[2]["error"].startswith("not a valid image")
    assert results[1]["image"] is None
    assert await image_count(app) == 2
    # rejected objects are removed from the bucket
    assert len(app.state.storage.keys()) == 2


async def test_complete_accepts_all_supported_formats(
    client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    files = [
        (f"i{n}.{fmt.lower()}", image_bytes(fmt, (10 + n, 10)))
        for n, fmt in enumerate(["PNG", "JPEG", "WEBP", "GIF", "BMP", "TIFF"])
    ]
    r = await presigned_upload(client, fake_s3, auth, pid, files)
    assert [x["status"] for x in r.json()["results"]] == ["ready"] * 6


async def test_formats_outside_the_whitelist_are_rejected(
    client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(
        client, fake_s3, auth, pid, [("a.ico", image_bytes("ICO", (16, 16)))]
    )
    (res,) = r.json()["results"]
    assert res["status"] == "failed"
    assert res["error"] == "unsupported image format ico"


async def test_images_over_the_pixel_limit_are_rejected(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    app.state.settings.image_max_pixels = 1000
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(
        client, fake_s3, auth, pid, [("big.png", png_bytes(100, 100))]
    )
    (res,) = r.json()["results"]
    assert res["status"] == "failed" and "exceeds 1000 pixels" in res["error"]


# --- complete: bad objects -----------------------------------------------------------


async def test_complete_before_the_upload_is_pending_and_can_be_retried(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes()
    u = (await presign(client, auth, pid, [spec(size=len(data))])).json()["uploads"][0]
    early = (await complete(client, auth, pid, [u["upload_id"]])).json()["results"][0]
    assert (early["status"], early["error"]) == ("pending", "object not uploaded yet")
    assert await image_count(app) == 0
    assert await fake_s3.put(u["url"], data, u["headers"]) == 200
    late = (await complete(client, auth, pid, [u["upload_id"]])).json()["results"][0]
    assert late["status"] == "ready"
    assert await image_count(app) == 1


async def test_object_with_another_size_than_declared_fails_and_is_deleted(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes()
    u = (await presign(client, auth, pid, [spec(size=len(data) + 5)])).json()[
        "uploads"
    ][0]
    key = u["url"].split("/", 3)[3].split("?")[0]
    app.state.storage.put(key, data, "image/png")  # S3 itself would have refused this
    res = (await complete(client, auth, pid, [u["upload_id"]])).json()["results"][0]
    assert res["status"] == "failed"
    assert (
        res["error"]
        == f"size mismatch: declared {len(data) + 5} bytes, stored {len(data)}"
    )
    assert app.state.storage.head(key) is None
    assert await image_count(app) == 0


async def test_object_larger_than_the_current_limit_fails(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes()
    u = (await presign(client, auth, pid, [spec(size=len(data))])).json()["uploads"][0]
    assert await fake_s3.put(u["url"], data, u["headers"]) == 200
    app.state.settings.upload_max_bytes = len(data) - 1  # limit lowered meanwhile
    res = (await complete(client, auth, pid, [u["upload_id"]])).json()["results"][0]
    assert res["status"] == "failed"
    assert res["error"] == f"larger than {len(data) - 1} bytes"


async def test_storage_errors_leave_the_upload_pending_not_failed(
    app: FastAPI,
    client: httpx.AsyncClient,
    auth: Auth,
    fake_s3: FakeS3,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(client, fake_s3, auth, pid, [("a.png", png_bytes())])
    uid = r.json()["results"][0]["upload_id"]
    assert r.json()["results"][0]["status"] == "ready"
    data = png_bytes(12, 12)
    u = (await presign(client, auth, pid, [spec(size=len(data))])).json()["uploads"][0]
    assert await fake_s3.put(u["url"], data, u["headers"]) == 200

    def boom(key: str) -> None:
        raise ConnectionError("minio is down")

    monkeypatch.setattr(app.state.storage, "head", boom)
    res = (await complete(client, auth, pid, [u["upload_id"]])).json()["results"][0]
    assert res["status"] == "pending"
    assert res["error"] == "storage unavailable (ConnectionError); retry"
    monkeypatch.undo()
    assert (await complete(client, auth, pid, [u["upload_id"]])).json()["results"][0][
        "status"
    ] == "ready"
    assert uid != u["upload_id"]


# --- complete: duplicates ------------------------------------------------------------


async def test_a_file_already_in_the_project_is_skipped_and_reported(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes(40, 40)
    first = (
        await presigned_upload(client, fake_s3, auth, pid, [("one.png", data)])
    ).json()
    first_id = first["results"][0]["image"]["id"]
    again = (
        await presigned_upload(client, fake_s3, auth, pid, [("two.png", data)])
    ).json()
    (res,) = again["results"]
    assert (res["status"], res["duplicate_of"], res["image"]) == (
        "duplicate",
        first_id,
        None,
    )
    assert await image_count(app) == 1
    assert len(app.state.storage.keys()) == 1  # the redundant object was discarded


async def test_duplicates_against_multipart_uploads_and_within_one_batch(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    old = (await upload(client, auth, pid, 1))[0]  # png_bytes(200, 100) via multipart
    r = await presigned_upload(
        client,
        fake_s3,
        auth,
        pid,
        [
            ("old-again.png", png_bytes(200, 100)),
            ("new.png", png_bytes(30, 30)),
            ("new-copy.png", png_bytes(30, 30)),
        ],
    )
    a, b, c = r.json()["results"]
    assert (a["status"], a["duplicate_of"]) == ("duplicate", old["id"])
    assert b["status"] == "ready"
    assert (c["status"], c["duplicate_of"]) == ("duplicate", b["image"]["id"])
    assert await image_count(app) == 2


async def test_the_same_bytes_in_another_project_are_not_duplicates(
    client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    one, _ = await setup_project(client, auth)
    two, _ = await setup_project(client, auth)
    data = png_bytes(33, 33)
    for pid in (one, two):
        r = await presigned_upload(client, fake_s3, auth, pid, [("a.png", data)])
        assert r.json()["results"][0]["status"] == "ready"


# --- complete: retries are idempotent ------------------------------------------------


async def test_completing_twice_returns_the_same_result_and_creates_nothing_new(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, cid = await setup_project(client, auth)
    data = png_bytes()
    r = await presigned_upload(
        client,
        fake_s3,
        auth,
        pid,
        [("a.png", data), ("b.png", b"junk"), ("c.png", data)],
    )
    ids = [x["upload_id"] for x in r.json()["results"]]
    assert [x["status"] for x in r.json()["results"]] == [
        "ready",
        "failed",
        "duplicate",
    ]
    image_id = r.json()["results"][0]["image"]["id"]
    await client.put(
        f"/api/images/{image_id}/annotations",
        json=[{"class_id": cid, "x": 1, "y": 1, "w": 5, "h": 5}],
        headers=auth,
    )
    again = await complete(client, auth, pid, ids)
    assert again.status_code == 200
    replay = again.json()["results"]
    assert [x["status"] for x in replay] == ["ready", "failed", "duplicate"]
    assert replay[0]["image"]["id"] == image_id
    assert replay[0]["image"]["annotation_count"] == 1  # live data, not a stale copy
    assert replay[1]["error"] == r.json()["results"][1]["error"]
    assert replay[2]["duplicate_of"] == image_id
    assert await image_count(app) == 1


async def test_duplicate_ids_in_one_call_are_handled_once(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes()
    u = (await presign(client, auth, pid, [spec(size=len(data))])).json()["uploads"][0]
    await fake_s3.put(u["url"], data, u["headers"])
    r = await complete(client, auth, pid, [u["upload_id"]] * 3)
    assert [x["status"] for x in r.json()["results"]] == ["ready"]
    assert await image_count(app) == 1


async def test_concurrent_completes_create_one_image(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    import asyncio

    pid, _ = await setup_project(client, auth)
    data = png_bytes(25, 25)
    u = (await presign(client, auth, pid, [spec(size=len(data))])).json()["uploads"][0]
    await fake_s3.put(u["url"], data, u["headers"])
    rs = await asyncio.gather(
        *(complete(client, auth, pid, [u["upload_id"]]) for _ in range(4))
    )
    assert {r.json()["results"][0]["status"] for r in rs} == {"ready"}
    assert len({r.json()["results"][0]["image"]["id"] for r in rs}) == 1
    assert await image_count(app) == 1


async def test_unknown_and_foreign_project_upload_ids_are_reported_not_5xx(
    client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    mine, _ = await setup_project(client, auth)
    other, _ = await setup_project(client, auth)
    data = png_bytes()
    u = (await presign(client, auth, other, [spec(size=len(data))])).json()["uploads"][
        0
    ]
    await fake_s3.put(u["url"], data, u["headers"])
    r = await complete(client, auth, mine, [u["upload_id"], 99999])
    assert r.status_code == 200
    assert r.json()["results"] == [
        {
            "upload_id": u["upload_id"],
            "filename": None,
            "status": "failed",
            "image": None,
            "duplicate_of": None,
            "error": "unknown upload",
        },
        {
            "upload_id": 99999,
            "filename": None,
            "status": "failed",
            "image": None,
            "duplicate_of": None,
            "error": "unknown upload",
        },
    ]


@pytest.mark.parametrize("ids", [[], [0], [-1], [2**31], ["x"], list(range(1, 102))])
async def test_complete_validates_ids(
    client: httpx.AsyncClient, auth: Auth, ids: list[Any]
) -> None:
    pid, _ = await setup_project(client, auth)
    assert (await complete(client, auth, pid, ids)).status_code == 422


# --- privacy -------------------------------------------------------------------------


async def test_other_users_get_404_for_presign_complete_and_urls(
    client: httpx.AsyncClient, auth: Auth, other_auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    r = await presigned_upload(client, fake_s3, auth, pid, [("a.png", png_bytes())])
    res = r.json()["results"][0]
    assert (await presign(client, other_auth, pid, [spec()])).status_code == 404
    assert (
        await complete(client, other_auth, pid, [res["upload_id"]])
    ).status_code == 404
    assert (
        await client.get(f"/api/images/{res['image']['id']}/url", headers=other_auth)
    ).status_code == 404
    assert (
        await client.get(f"/api/projects/{pid}/images", headers=other_auth)
    ).status_code == 404


async def test_uploads_need_a_token(client: httpx.AsyncClient) -> None:
    assert (
        await client.post("/api/projects/1/uploads", json={"files": [spec()]})
    ).status_code == 401
    assert (
        await client.post("/api/projects/1/uploads/complete", json={"upload_ids": [1]})
    ).status_code == 401
    assert (await client.get("/api/images/1/url")).status_code == 401


# --- abandoned uploads ---------------------------------------------------------------


async def _backdate(app: FastAPI, upload_ids: list[int], seconds: int) -> None:
    async with app.state.db.sessions() as s:
        await s.execute(
            text(
                "UPDATE image_uploads"
                " SET created_at = now() - make_interval(secs => :s)"
                " WHERE id = ANY(:ids)"
            ),
            {"s": seconds, "ids": upload_ids},
        )
        await s.commit()


async def _upload_rows(app: FastAPI) -> dict[int, str]:
    async with app.state.db.sessions() as s:
        rows = await s.execute(text("SELECT id, state FROM image_uploads"))
        return dict(rows.all())


async def test_cleanup_removes_abandoned_uploads_and_their_objects(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    data = png_bytes(50, 50)
    ready = (
        await presigned_upload(client, fake_s3, auth, pid, [("keep.png", data)])
    ).json()
    ready_id = ready["results"][0]["upload_id"]
    ready_key = None
    async with app.state.db.sessions() as s:
        ready_key = (
            await s.execute(text("SELECT storage_key FROM images"))
        ).scalar_one()
    # one upload whose bytes arrived but was never completed, one that never
    # arrived, and a fresh one
    ups = (
        await presign(client, auth, pid, [spec(size=5), spec(size=5), spec(size=5)])
    ).json()["uploads"]
    arrived, never, fresh = ups
    app.state.storage.put(
        arrived["url"].split("/", 3)[3].split("?")[0], b"12345", "image/png"
    )
    await _backdate(
        app, [ready_id, arrived["upload_id"], never["upload_id"]], 2 * 24 * 3600
    )

    report = await cleanup_uploads(
        app.state.db, app.state.storage, app.state.settings.upload_ttl
    )

    assert (report.sessions, report.objects) == (3, 2)
    assert await _upload_rows(app) == {fresh["upload_id"]: "pending"}
    assert app.state.storage.keys() == [ready_key]  # the image's object survived
    assert await image_count(app) == 1
    # a late complete of a collected upload is reported, never an error
    late = (await complete(client, auth, pid, [arrived["upload_id"]])).json()[
        "results"
    ][0]
    assert (late["status"], late["error"]) == ("failed", "unknown upload")


async def test_cleanup_works_through_batches_and_is_repeatable(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    ups = (await presign(client, auth, pid, [spec() for _ in range(5)])).json()[
        "uploads"
    ]
    await _backdate(app, [u["upload_id"] for u in ups], 10)
    first = await cleanup_uploads(app.state.db, app.state.storage, 5, batch=2)
    assert first.sessions == 5
    again = await cleanup_uploads(app.state.db, app.state.storage, 5, batch=2)
    assert (again.sessions, again.objects) == (0, 0)


async def test_cleanup_with_zero_age_takes_everything_not_ready(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth
) -> None:
    pid, _ = await setup_project(client, auth)
    await presign(client, auth, pid, [spec(), spec()])
    report = await cleanup_uploads(app.state.db, app.state.storage, 0)
    assert report.sessions == 2
    assert await _upload_rows(app) == {}


async def test_deleting_the_project_cascades_to_uploads(
    app: FastAPI, client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3
) -> None:
    pid, _ = await setup_project(client, auth)
    await presigned_upload(client, fake_s3, auth, pid, [("a.png", png_bytes())])
    async with app.state.db.sessions() as s:
        await s.execute(text("DELETE FROM projects"))
        await s.commit()
    assert await _upload_rows(app) == {}


# --- query counts --------------------------------------------------------------------


async def test_presign_and_complete_use_a_constant_number_of_queries(
    client: httpx.AsyncClient, auth: Auth, fake_s3: FakeS3, count_sql: Counter
) -> None:
    presign_counts, complete_counts = [], []
    for n in (1, 12):
        pid, _ = await setup_project(client, auth)
        files = [(f"{n}-{i}.png", png_bytes(10 + i, 10 + n)) for i in range(n)]
        # one duplicate pair and one broken file in the big batch, still constant
        if n > 1:
            files += [("dup.png", files[0][1]), ("junk.png", b"junk")]
        with count_sql() as q:
            r = await presign(
                client,
                auth,
                pid,
                [spec(name, len(d)) for name, d in files],
            )
        presign_counts.append(q.count)
        ups = r.json()["uploads"]
        for u, (_, d) in zip(ups, files, strict=True):
            assert await fake_s3.put(u["url"], d, u["headers"]) == 200
        with count_sql() as q:
            r = await complete(client, auth, pid, [u["upload_id"] for u in ups])
        assert r.status_code == 200
        complete_counts.append(q.count)
    assert presign_counts[0] == presign_counts[1], presign_counts
    assert complete_counts[0] == complete_counts[1], complete_counts


async def test_image_urls_and_list_are_constant_in_queries(
    app: FastAPI,
    client: httpx.AsyncClient,
    auth: Auth,
    fake_s3: FakeS3,
    count_sql: Counter,
) -> None:
    from freeflow.thumbnails import generate_batch

    counts = []
    for n in (1, 15):
        pid, _ = await setup_project(client, auth)
        files = [(f"{n}-{i}.png", png_bytes(10 + i, 10 + n)) for i in range(n)]
        r = await presigned_upload(client, fake_s3, auth, pid, files)
        while await generate_batch(app.state.db, app.state.storage, app.state.settings):
            pass
        with count_sql() as q:
            listed = await client.get(f"/api/projects/{pid}/images", headers=auth)
        assert all(i["thumbnail_url"] for i in listed.json())
        iid = r.json()["results"][0]["image"]["id"]
        with count_sql() as q2:
            await client.get(f"/api/images/{iid}/url", headers=auth)
        counts.append((q.count, q2.count))
    assert counts[0] == counts[1], counts
