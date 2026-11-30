"""Migrations go up and down cleanly and match the models."""

import asyncio
from collections.abc import Callable
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, inspect
from sqlalchemy.ext.asyncio import create_async_engine

import jot_api.auth.models  # noqa: F401  (registers the auth tables on Base.metadata)
from jot_api.db import Base

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"
AUTH_TABLES = {"users", "sessions"}


def _alembic_config(url: str) -> Config:
    config = Config(ALEMBIC_INI)
    config.attributes["configure_logger"] = False
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def _inspect[T](url: str, work: Callable[[Connection], T]) -> T:
    async def run() -> T:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(work)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _tables(connection: Connection) -> set[str]:
    return set(inspect(connection).get_table_names())


def _schema_diff(connection: Connection) -> list[object]:
    return list(compare_metadata(MigrationContext.configure(connection), Base.metadata))


def test_upgrade_downgrade_upgrade_succeeds(unmigrated_database_url: str) -> None:
    url = unmigrated_database_url
    config = _alembic_config(url)

    command.upgrade(config, "head")
    assert AUTH_TABLES <= _inspect(url, _tables)

    command.downgrade(config, "base")
    assert AUTH_TABLES.isdisjoint(_inspect(url, _tables))

    command.upgrade(config, "head")
    assert AUTH_TABLES <= _inspect(url, _tables)


def test_migrations_match_the_models(unmigrated_database_url: str) -> None:
    command.upgrade(_alembic_config(unmigrated_database_url), "head")

    assert _inspect(unmigrated_database_url, _schema_diff) == []
