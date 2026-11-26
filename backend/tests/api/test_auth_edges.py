"""Edge cases for token handling, ownership errors and wiring.

These pin exact status codes / messages so behavior-changing mutations die.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import boto3
import httpx
import jwt
import pytest
from fastapi import FastAPI
from moto import mock_aws
from sqlalchemy import delete

from freeflow.config import Settings
from freeflow.db import User
from freeflow.domain.export import stem
from freeflow.main import create_app
from freeflow.security import make_token, read_token
from freeflow.storage import MemoryStorage, S3Storage
from tests.api.test_images_api import setup_project, upload
from tests.conftest import TEST_DB, TEST_SECRET, QueryCounter

INVALID = "invalid or missing token"


async def uid_of(client: httpx.AsyncClient, headers: dict[str, str]) -> int:
    return int((await client.get("/api/auth/me", headers=headers)).json()["id"])


# --- current_user ---------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    [
        "",
        "Bearer",
        "Bearer ",
        "bearer {t}",
        "Bearer{t}",
        "Token {t}",
        "{t}",
        "Bearer  {t}",
    ],
)
async def test_malformed_authorization_headers(
    client: httpx.AsyncClient, auth: dict[str, str], header: str
) -> None:
    token = auth["Authorization"].removeprefix("Bearer ")
    r = await client.get(
        "/api/auth/me", headers={"Authorization": header.format(t=token)}
    )
    assert r.status_code == 401
    assert r.json() == {"detail": INVALID}


async def test_valid_token_accepted(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    assert (await client.get("/api/auth/me", headers=auth)).status_code == 200


async def test_missing_header_detail(client: httpx.AsyncClient) -> None:
    r = await client.get("/api/auth/me")
    assert (r.status_code, r.json()) == (401, {"detail": INVALID})


async def test_expired_token_rejected(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    uid = await uid_of(client, auth)
    expired = make_token(uid, TEST_SECRET, -1)
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert (r.status_code, r.json()) == (401, {"detail": INVALID})


async def test_token_signed_with_other_secret_rejected(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    uid = await uid_of(client, auth)
    forged = make_token(uid, "x" * 40, 10)
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {forged}"})
    assert r.status_code == 401


async def test_token_for_deleted_user_rejected(
    client: httpx.AsyncClient, app: FastAPI, auth: dict[str, str]
) -> None:
    async with app.state.db.sessions() as s:
        await s.execute(delete(User))
        await s.commit()
    r = await client.get("/api/auth/me", headers=auth)
    assert (r.status_code, r.json()) == (401, {"detail": INVALID})


async def test_token_for_unknown_user_id_rejected(client: httpx.AsyncClient) -> None:
    ghost = make_token(987654, TEST_SECRET, 10)
    r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {ghost}"})
    assert (r.status_code, r.json()) == (401, {"detail": INVALID})


async def test_login_error_detail(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/auth/login", json={"email": "no@one.co", "password": "pw-12345678"}
    )
    assert (r.status_code, r.json()) == (401, {"detail": "invalid credentials"})


async def test_register_conflict_detail_and_email_normalised(
    client: httpx.AsyncClient,
) -> None:
    body = {"email": "Mix@Case.co", "password": "pw-12345678"}
    first = await client.post("/api/auth/register", json=body)
    assert first.json()["email"] == "mix@case.co"
    r = await client.post("/api/auth/register", json=body)
    assert (r.status_code, r.json()) == (409, {"detail": "email already registered"})


async def test_login_token_lifetime_comes_from_settings(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    token = auth["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(token, TEST_SECRET, algorithms=["HS256"])
    remaining = claims["exp"] - time.time()
    assert Settings().jwt_expire_minutes == 1440
    assert 1440 * 60 - 60 < remaining <= 1440 * 60
    r = await client.post(
        "/api/auth/login", json={"email": "a@b.co", "password": "pw-12345678"}
    )
    assert r.json()["token_type"] == "bearer"


# --- security.py ----------------------------------------------------------


def test_make_token_claims_and_expiry() -> None:
    now = datetime.now(UTC).timestamp()
    token = make_token(42, "s" * 40, 5)
    assert jwt.get_unverified_header(token)["alg"] == "HS256"
    claims = jwt.decode(token, "s" * 40, algorithms=["HS256"])
    assert claims["sub"] == "42"
    assert 5 * 60 - 5 <= claims["exp"] - now <= 5 * 60 + 5
    assert read_token(token, "s" * 40) == 42


def test_read_token_rejections() -> None:
    secret = "s" * 40
    assert read_token("", secret) is None
    assert read_token(make_token(1, secret, 5), "t" * 40) is None
    assert read_token(make_token(1, secret, -1), secret) is None
    no_sub = jwt.encode({"exp": time.time() + 99}, secret, algorithm="HS256")
    assert read_token(no_sub, secret) is None
    bad_sub = jwt.encode({"sub": "abc", "exp": time.time() + 99}, secret, "HS256")
    assert read_token(bad_sub, secret) is None
    no_exp_none_alg = jwt.encode({"sub": "1"}, "", algorithm="none")
    assert read_token(no_exp_none_alg, secret) is None


# --- ownership errors -------------------------------------------------------


async def test_unknown_resources_404_with_detail(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, _ = await setup_project(client, auth)
    for url in (
        f"/api/projects/{pid + 99}/classes",
        f"/api/projects/{pid + 99}/export?format=coco",
    ):
        r = await client.get(url, headers=auth)
        assert (r.status_code, r.json()) == (404, {"detail": "project not found"})
    for url in ("/api/images/99999/content", "/api/images/99999/annotations"):
        r = await client.get(url, headers=auth)
        assert (r.status_code, r.json()) == (404, {"detail": "image not found"})
    r = await client.delete(f"/api/projects/{pid}/classes/99999", headers=auth)
    assert (r.status_code, r.json()) == (404, {"detail": "class not found"})


async def test_foreign_resources_404_with_detail(
    client: httpx.AsyncClient, auth: dict[str, str], other_auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    # the other user also owns a project, so only the owner filter can reject
    await client.post("/api/projects", json={"name": "mine"}, headers=other_auth)
    checks = [
        ("get", f"/api/projects/{pid}/classes", "project not found"),
        ("get", f"/api/projects/{pid}/images", "project not found"),
        ("get", f"/api/projects/{pid}/export?format=yolo", "project not found"),
        ("get", f"/api/images/{img['id']}/content", "image not found"),
        ("get", f"/api/images/{img['id']}/annotations", "image not found"),
    ]
    for method, url, detail in checks:
        r = await client.request(method, url, headers=other_auth)
        assert (r.status_code, r.json()) == (404, {"detail": detail}), url
    r = await client.post(
        f"/api/projects/{pid}/images",
        files=[("files", ("a.png", b"x", "image/png"))],
        headers=other_auth,
    )
    assert r.status_code == 404
    r = await client.delete(f"/api/projects/{pid}/classes/{cid}", headers=other_auth)
    assert (r.status_code, r.json()) == (404, {"detail": "project not found"})
    # the owner's class survived
    assert (
        len((await client.get(f"/api/projects/{pid}/classes", headers=auth)).json())
        == 1
    )


async def test_class_of_other_project_cannot_be_deleted(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    p1, c1 = await setup_project(client, auth)
    p2, _ = await setup_project(client, auth)
    r = await client.delete(f"/api/projects/{p2}/classes/{c1}", headers=auth)
    assert (r.status_code, r.json()) == (404, {"detail": "class not found"})
    assert (
        len((await client.get(f"/api/projects/{p1}/classes", headers=auth)).json()) == 1
    )


# --- stem / export names ----------------------------------------------------


def test_stem() -> None:
    assert stem("a.png") == "a"
    assert stem("my.cat.png") == "my.cat"
    assert stem("noext") == "noext"


# --- app wiring ---------------------------------------------------------------


async def test_healthz_exact(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.json() == {"status": "ok"}
    assert (await client.post("/healthz")).status_code == 405
    assert (await client.get("/openapi.json")).status_code == 200
    assert "/healthz" in (await client.get("/openapi.json")).json()["paths"]
    assert "/api/auth/me" in (await client.get("/openapi.json")).json()["paths"]
    assert (await client.get("/docs")).status_code == 200
    assert (await client.get("/openapi.json")).json()["info"]["title"] == "freeflow"


async def test_static_mount_serves_files_and_index(tmp_path: Path, db_url: str) -> None:
    (tmp_path / "index.html").write_text("<h1>spa</h1>")
    (tmp_path / "app.js").write_text("console.log(1)")
    settings = Settings(
        database_url=db_url, jwt_secret=TEST_SECRET, static_dir=str(tmp_path)
    )
    app = create_app(settings, MemoryStorage())
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            assert (await c.get("/app.js")).text == "console.log(1)"
            assert (await c.get("/missing.js")).status_code == 404
            assert (await c.get("/healthz")).json() == {"status": "ok"}
            assert (await c.get("/api/projects")).status_code == 401


async def test_lifespan_wires_settings_and_storage(app: FastAPI) -> None:
    assert isinstance(app.state.storage, MemoryStorage)
    assert app.state.settings.jwt_secret == TEST_SECRET
    pool = app.state.db.engine.pool
    assert (pool.size(), pool._max_overflow) == (10, 10)


async def test_create_app_builds_s3_storage_from_settings(db_url: str) -> None:
    with mock_aws():
        settings = Settings(
            database_url=db_url,
            s3_endpoint="https://s3.amazonaws.com",
            s3_access_key="AK",
            s3_secret_key="SK",
            s3_bucket="wired-bucket",
        )
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            st = app.state.storage
            assert isinstance(st, S3Storage)
            names = [
                b["Name"]
                for b in boto3.client("s3", region_name="us-east-1").list_buckets()[
                    "Buckets"
                ]
            ]
            assert names == ["wired-bucket"]


def test_s3_storage_client_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []

    class FakeS3:
        def head_bucket(self, **kw: object) -> None:
            calls.append(("head", kw))

    def fake_client(service: str, **kw: object) -> FakeS3:
        calls.append(("client", service, kw))
        return FakeS3()

    monkeypatch.setattr("freeflow.storage.boto3.client", fake_client)
    S3Storage(
        "http://minio:9000",
        "AKEY",
        "SKEY",
        "cfg-bucket",
        public_endpoint="http://127.0.0.1:9000",
        region="eu-west-1",
    )
    clients: list[dict[str, Any]] = [
        {"service": c[1], **c[2]}  # type: ignore[dict-item]
        for c in calls
        if c[0] == "client"
    ]
    # one client talks to the bucket, the other only signs for the browser's address
    assert [c["endpoint_url"] for c in clients] == [
        "http://minio:9000",
        "http://127.0.0.1:9000",
    ]
    for kw in clients:
        assert kw["service"] == "s3"
        assert (kw["aws_access_key_id"], kw["aws_secret_access_key"]) == (
            "AKEY",
            "SKEY",
        )
        assert kw["region_name"] == "eu-west-1"
        config = kw["config"]
        assert config.signature_version == "s3v4"
        assert config.s3 == {"addressing_style": "path"}
    assert calls[-1] == ("head", {"Bucket": "cfg-bucket"})


# --- ownership lookup precision / query shape ----------------------------------


async def test_image_lookup_selects_the_requested_image(
    client: httpx.AsyncClient, auth: dict[str, str]
) -> None:
    pid, cid = await setup_project(client, auth)
    first, second = await upload(client, auth, pid, 2)
    box = {"class_id": cid, "x": 1, "y": 1, "w": 5, "h": 5}
    await client.put(
        f"/api/images/{second['id']}/annotations", json=[box], headers=auth
    )
    for img, n in ((first, 0), (second, 1)):
        r = await client.get(f"/api/images/{img['id']}/annotations", headers=auth)
        assert len(r.json()) == n
    r = await client.put(
        f"/api/images/{first['id']}/annotations", json=[], headers=auth
    )
    assert r.json() == []
    r = await client.get(f"/api/images/{second['id']}/annotations", headers=auth)
    assert len(r.json()) == 1


async def test_plain_image_lookup_does_not_load_annotations(
    client: httpx.AsyncClient,
    auth: dict[str, str],
    count_sql: Callable[[], QueryCounter],
) -> None:
    pid, _ = await setup_project(client, auth)
    img = (await upload(client, auth, pid))[0]
    with count_sql() as q:
        await client.get(f"/api/images/{img['id']}/content", headers=auth)
    assert q.count == 2  # user + image, no selectinload of annotations
    with count_sql() as q:
        await client.put(f"/api/images/{img['id']}/annotations", json=[], headers=auth)
    assert not any("FROM annotations" in s and "SELECT" in s for s in q.statements)


# --- Database defaults -----------------------------------------------------------


async def test_database_defaults() -> None:
    from freeflow.db import Database

    db = Database(TEST_DB)
    try:
        pool: Any = db.engine.pool
        assert (pool.size(), pool._max_overflow, pool._recycle) == (10, 10, 1800)
        assert db.sessions.kw["expire_on_commit"] is False
    finally:
        await db.dispose()
    db = Database(TEST_DB, pool_size=3, max_overflow=4, pool_recycle=99)
    try:
        pool = db.engine.pool
        assert (pool.size(), pool._max_overflow, pool._recycle) == (3, 4, 99)
    finally:
        await db.dispose()


async def test_password_hashing_does_not_block_event_loop(
    client: httpx.AsyncClient,
) -> None:
    import asyncio
    import time

    lags: list[float] = []
    stop = False

    async def ticker() -> None:
        while not stop:
            t = time.perf_counter()
            await asyncio.sleep(0.005)
            lags.append(time.perf_counter() - t - 0.005)

    task = asyncio.create_task(ticker())
    creds = {"email": "loop@b.co", "password": "pw-12345678"}
    await client.post("/api/auth/register", json=creds)
    await client.post("/api/auth/login", json=creds)
    stop = True
    await task
    assert max(lags) < 0.05  # argon2 takes ~100 ms; loop must stay responsive
