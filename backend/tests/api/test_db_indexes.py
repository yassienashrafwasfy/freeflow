"""Schema indexes exist and the hot queries use them (no Seq Scan on big tables)."""

import json
from collections.abc import Iterator
from typing import Any

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, text

from tests.conftest import PASSWORD

EXPECTED_INDEXES = {
    "ix_projects_owner_id": ("projects", ["owner_id"]),
    "ix_label_classes_project_id_position": (
        "label_classes",
        ["project_id", "position"],
    ),
    "ix_images_project_id_id": ("images", ["project_id", "id"]),
    "ix_images_project_id_content_hash": ("images", ["project_id", "content_hash"]),
    "ix_images_thumbnail_pending": ("images", ["id"]),
    "ix_image_uploads_project_id_state": ("image_uploads", ["project_id", "state"]),
    "ix_image_uploads_created_at_id": ("image_uploads", ["created_at", "id"]),
    "ix_image_uploads_image_id": ("image_uploads", ["image_id"]),
    "ix_annotations_image_id_id": ("annotations", ["image_id", "id"]),
    "ix_annotations_class_id": ("annotations", ["class_id"]),
    "ix_version_sources_version_id_id": ("version_sources", ["version_id", "id"]),
    "ix_version_images_version_id_id": ("version_images", ["version_id", "id"]),
    "ix_version_images_source_id": ("version_images", ["source_id"]),
    "uq_version_images_version_id_storage_key": (
        "version_images",
        ["version_id", "storage_key"],
    ),
    "ix_version_annotations_image_id_id": (
        "version_annotations",
        ["version_image_id", "id"],
    ),
    "ix_version_annotations_class_id": ("version_annotations", ["class_id"]),
    "ix_jobs_version_id": ("jobs", ["version_id"]),
    "ix_jobs_status_run_after": ("jobs", ["status", "run_after"]),
}
BIG_TABLES = {"images", "annotations"}


async def test_expected_indexes_exist(app: FastAPI) -> None:
    async with app.state.db.engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT indexname, tablename, indexdef FROM pg_indexes"
                " WHERE schemaname = 'public'"
            )
        )
        found = {r.indexname: (r.tablename, r.indexdef) for r in rows}
    for name, (table, cols) in EXPECTED_INDEXES.items():
        assert name in found, name
        assert found[name][0] == table
        assert f"({', '.join(cols)})" in found[name][1].replace('"', "")


def _seq_scans(node: dict[str, Any]) -> Iterator[str]:
    if node["Node Type"] == "Seq Scan":
        yield node["Relation Name"]
    for child in node.get("Plans", []):
        yield from _seq_scans(child)


async def _seed(app: FastAPI, uid: int) -> None:
    # 50 projects x 20 images x 20 annotations (20k rows), then ANALYZE.
    async with app.state.db.engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO projects (id, owner_id, name)"
                " SELECT g, :u, 'p' FROM generate_series(1, 50) g"
            ),
            {"u": uid},
        )
        await conn.execute(
            text(
                "INSERT INTO label_classes (id, project_id, name, color, position)"
                " SELECT g, g, 'c', '#000000', 0 FROM generate_series(1, 50) g"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO images (id, project_id, filename, storage_key,"
                " content_type, width, height)"
                " SELECT g, (g - 1) / 20 + 1, 'f', 'k' || g, 'image/png', 10, 10"
                " FROM generate_series(1, 1000) g"
            )
        )
        await conn.execute(
            text(
                "INSERT INTO annotations (image_id, class_id, x, y, w, h)"
                " SELECT (g - 1) / 20 + 1, ((g - 1) / 400) + 1, 1, 1, 1, 1"
                " FROM generate_series(1, 20000) g"
            )
        )
    raw = await asyncpg.connect(app.state.settings.database_url.replace("+asyncpg", ""))
    try:
        await raw.execute("ANALYZE")
    finally:
        await raw.close()


async def test_hot_queries_avoid_seq_scans(
    app: FastAPI, client: httpx.AsyncClient
) -> None:
    r = await client.post(
        "/api/auth/register", json={"email": "u@b.co", "password": PASSWORD}
    )
    assert r.status_code == 201
    await _seed(app, r.json()["id"])
    login = await client.post(
        "/api/auth/login", json={"email": "u@b.co", "password": PASSWORD}
    )
    h = {"Authorization": f"Bearer {login.json()['access_token']}"}

    for g in range(41, 61):  # project 3's images (export reads their blobs)
        app.state.storage.put(f"k{g}", b"x", "image/png")

    captured: list[tuple[str, tuple[Any, ...]]] = []

    def _on(conn: Any, cur: Any, stmt: str, params: Any, *a: Any) -> None:
        captured.append((stmt, tuple(params)))

    engine = app.state.db.engine.sync_engine
    event.listen(engine, "before_cursor_execute", _on)
    try:
        assert (
            await client.get("/api/projects/3/images", headers=h)
        ).status_code == 200
        assert (
            await client.get("/api/images/45/annotations", headers=h)
        ).status_code == 200
        assert (
            await client.get("/api/projects/3/export?format=coco", headers=h)
        ).status_code == 200
        assert (
            await client.get("/api/projects/3/classes", headers=h)
        ).status_code == 200
    finally:
        event.remove(engine, "before_cursor_execute", _on)

    touched = [
        (s, p) for s, p in captured if "FROM annotations" in s or "FROM images" in s
    ]
    assert len(touched) >= 4
    raw = await asyncpg.connect(app.state.settings.database_url.replace("+asyncpg", ""))
    try:
        # Tiny tables legitimately favour Seq Scan; forbidding it proves that a
        # usable index exists for every access path (else it would be forced).
        await raw.execute("SET enable_seqscan = off")
        for stmt, params in touched:
            rows = await raw.fetch(f"EXPLAIN (FORMAT JSON) {stmt}", *params)
            plan = json.loads(rows[0][0])[0]["Plan"]
            assert not (set(_seq_scans(plan)) & BIG_TABLES), (stmt, plan)
    finally:
        await raw.close()


@pytest.mark.parametrize("table", sorted(BIG_TABLES))
def test_big_tables_listed(table: str) -> None:
    assert table in {t for t, _ in EXPECTED_INDEXES.values()}
