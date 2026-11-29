"""Alembic: head equals the models, legacy create_all databases are adopted."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator

import asyncpg
import pytest
from alembic import command
from fastapi import FastAPI
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

from freeflow.config import Settings
from freeflow.main import create_app
from freeflow.migrate import BASELINE, alembic_config, upgrade
from freeflow.storage import MemoryStorage
from tests.conftest import ADMIN_DB, PG_HOST, TEST_SECRET

HEAD = "0004"


@pytest.fixture
async def scratch_url() -> AsyncIterator[str]:
    """An empty database private to this test (and xdist worker)."""
    worker = os.environ.get("PYTEST_XDIST_WORKER", "master")
    name = f"freeflow_alembic_{worker}"
    admin = await asyncpg.connect(
        f"postgresql://freeflow:freeflow@{PG_HOST}/{ADMIN_DB}"
    )
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.execute(f'CREATE DATABASE "{name}"')
        yield f"postgresql+asyncpg://freeflow:freeflow@{PG_HOST}/{name}"
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
    finally:
        await admin.close()


async def _scalar(url: str, sql: str) -> object:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            return (await conn.execute(text(sql))).scalar()
    finally:
        await engine.dispose()


async def _columns(url: str, table: str) -> set[str]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            cols = await conn.run_sync(
                lambda c: {col["name"] for col in inspect(c).get_columns(table)}
            )
    finally:
        await engine.dispose()
    return cols


async def test_upgrade_head_on_empty_db_matches_the_models(scratch_url: str) -> None:
    await asyncio.to_thread(upgrade, scratch_url)
    assert await _scalar(scratch_url, "SELECT version_num FROM alembic_version") == HEAD
    assert "content_hash" in await _columns(scratch_url, "images")
    # ``alembic check`` raises when the models and the migrated schema differ.
    await asyncio.to_thread(command.check, alembic_config(scratch_url))


async def test_upgrade_is_repeatable(scratch_url: str) -> None:
    await asyncio.to_thread(upgrade, scratch_url)
    await asyncio.to_thread(upgrade, scratch_url)
    assert await _scalar(scratch_url, "SELECT count(*) FROM alembic_version") == 1


async def test_legacy_database_is_stamped_then_upgraded(scratch_url: str) -> None:
    """A create_all-era database (tables, no alembic_version, no content_hash)."""
    cfg = alembic_config(scratch_url)
    await asyncio.to_thread(command.upgrade, cfg, BASELINE)
    engine = create_async_engine(scratch_url)
    async with engine.begin() as conn:
        await conn.execute(text("DROP TABLE alembic_version"))
        await conn.execute(
            text("INSERT INTO users (email, password_hash) VALUES ('a@b.co', 'x')")
        )
        await conn.execute(
            text("INSERT INTO projects (owner_id, name) VALUES (1, 'kept')")
        )
    await engine.dispose()
    assert "content_hash" not in await _columns(scratch_url, "images")

    await asyncio.to_thread(upgrade, scratch_url)

    assert await _scalar(scratch_url, "SELECT version_num FROM alembic_version") == HEAD
    assert "content_hash" in await _columns(scratch_url, "images")
    assert await _scalar(scratch_url, "SELECT name FROM projects") == "kept"


async def test_database_from_a_newer_create_all_is_adopted(scratch_url: str) -> None:
    """create_all with the current models already has content_hash: no clash."""
    engine = create_async_engine(scratch_url)
    from freeflow.db import Base

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
    await asyncio.to_thread(upgrade, scratch_url)
    assert await _scalar(scratch_url, "SELECT version_num FROM alembic_version") == HEAD
    await asyncio.to_thread(command.check, alembic_config(scratch_url))


async def test_downgrade_removes_the_column_and_index(scratch_url: str) -> None:
    await asyncio.to_thread(upgrade, scratch_url)
    await asyncio.to_thread(command.downgrade, alembic_config(scratch_url), BASELINE)
    assert "content_hash" not in await _columns(scratch_url, "images")
    assert (
        await _scalar(
            scratch_url,
            "SELECT count(*) FROM pg_indexes"
            " WHERE indexname = 'ix_images_project_id_content_hash'",
        )
        == 0
    )


async def test_create_schema_false_leaves_the_database_alone(scratch_url: str) -> None:
    settings = Settings(
        database_url=scratch_url, jwt_secret=TEST_SECRET, create_schema=False
    )
    app: FastAPI = create_app(settings, MemoryStorage())
    async with app.router.lifespan_context(app):
        pass
    assert (
        await _scalar(
            scratch_url, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
        )
        == 0
    )


async def test_0004_adds_splits_and_version_tables_and_keeps_data(
    scratch_url: str,
) -> None:
    cfg = alembic_config(scratch_url)
    await asyncio.to_thread(command.upgrade, cfg, "0003")
    engine = create_async_engine(scratch_url)
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (email, password_hash) VALUES ('a@b.co', 'x')")
        )
        await conn.execute(
            text("INSERT INTO projects (owner_id, name) VALUES (1, 'kept')")
        )
        await conn.execute(
            text(
                "INSERT INTO images (project_id, filename, storage_key, content_type,"
                " width, height) VALUES (1, 'a.png', 'k', 'image/png', 4, 4)"
            )
        )
    await engine.dispose()
    assert "split" not in await _columns(scratch_url, "images")

    await asyncio.to_thread(command.upgrade, cfg, "head")

    assert "split" in await _columns(scratch_url, "images")
    assert await _scalar(scratch_url, "SELECT split FROM images") is None
    assert await _scalar(scratch_url, "SELECT version_seq FROM projects") == 0
    for table in ("dataset_versions", "version_images", "version_annotations", "jobs"):
        assert await _columns(scratch_url, table)
    await asyncio.to_thread(command.check, cfg)


async def test_0004_downgrade_drops_the_version_schema(scratch_url: str) -> None:
    await asyncio.to_thread(upgrade, scratch_url)
    await asyncio.to_thread(command.downgrade, alembic_config(scratch_url), "0003")
    assert "split" not in await _columns(scratch_url, "images")
    assert "version_seq" not in await _columns(scratch_url, "projects")
    assert (
        await _scalar(
            scratch_url,
            "SELECT count(*) FROM pg_tables WHERE tablename IN"
            " ('dataset_versions', 'jobs', 'version_images')",
        )
        == 0
    )
    # and the upgrade is repeatable after a downgrade
    await asyncio.to_thread(upgrade, scratch_url)
    assert await _scalar(scratch_url, "SELECT version_num FROM alembic_version") == HEAD


async def test_split_check_constraint_rejects_unknown_values(scratch_url: str) -> None:
    await asyncio.to_thread(upgrade, scratch_url)
    engine = create_async_engine(scratch_url)
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (email, password_hash) VALUES ('a@b.co', 'x')")
        )
        await conn.execute(
            text("INSERT INTO projects (owner_id, name) VALUES (1, 'p')")
        )
    with pytest.raises(Exception, match="ck_images_split"):
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO images (project_id, filename, storage_key,"
                    " content_type, width, height, split) VALUES"
                    " (1, 'a', 'k', 'image/png', 1, 1, 'dev')"
                )
            )
    await engine.dispose()


async def test_0002_upgrades_straight_to_head_through_0003_and_0004(
    scratch_url: str,
) -> None:
    """Both feature migrations are one linear chain: 0002 -> 0003 -> 0004."""
    cfg = alembic_config(scratch_url)
    await asyncio.to_thread(command.upgrade, cfg, "0002")
    engine = create_async_engine(scratch_url)
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (email, password_hash) VALUES ('a@b.co', 'x')")
        )
        await conn.execute(
            text("INSERT INTO projects (owner_id, name) VALUES (1, 'kept')")
        )
        await conn.execute(
            text(
                "INSERT INTO images (project_id, filename, storage_key, content_type,"
                " width, height) VALUES (1, 'a.png', 'k', 'image/png', 4, 4)"
            )
        )
    await engine.dispose()

    await asyncio.to_thread(command.upgrade, cfg, "head")

    assert await _scalar(scratch_url, "SELECT version_num FROM alembic_version") == HEAD
    assert (
        await _scalar(scratch_url, "SELECT thumbnail_status FROM images") == "pending"
    )  # from 0003
    assert await _scalar(scratch_url, "SELECT split FROM images") is None  # from 0004
    assert await _columns(scratch_url, "image_uploads")
    assert await _columns(scratch_url, "dataset_versions")
    await asyncio.to_thread(command.check, cfg)
