"""Bring the database schema to the latest revision.

``python -m freeflow.migrate`` runs before the app in the container. A database
created by an older ``create_all`` has the tables but no ``alembic_version``: it
is stamped as the baseline (0001) first, then upgraded like any other.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import create_async_engine

from freeflow.config import Settings

BASELINE = "0001"
_SCRIPTS = Path(__file__).parent / "migrations"


def alembic_config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_SCRIPTS))
    cfg.attributes["url"] = url  # not an ini option: passwords may contain "%"
    return cfg


async def _is_unversioned_legacy(url: str) -> bool:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            tables = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    finally:
        await engine.dispose()
    return "users" in tables and "alembic_version" not in tables


def upgrade(url: str) -> None:
    """Stamp a pre-Alembic database as the baseline, then upgrade to head."""
    cfg = alembic_config(url)
    if asyncio.run(_is_unversioned_legacy(url)):
        command.stamp(cfg, BASELINE)
    command.upgrade(cfg, "head")


def main() -> None:  # pragma: no cover - container entrypoint
    upgrade(Settings().database_url)


if __name__ == "__main__":  # pragma: no cover
    main()
