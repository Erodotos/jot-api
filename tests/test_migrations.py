"""Migrations go up and down cleanly and match the models."""

import asyncio
from collections.abc import Callable

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, inspect

from jot_api.db import create_engine
from jot_api.models import Base

AUTH_TABLES = {"users", "sessions"}


def _inspect[T](config: Config, work: Callable[[Connection], T]) -> T:
    """Run `work` on a sync connection to the database `config` migrates."""

    async def run() -> T:
        engine = create_engine(config.get_main_option("sqlalchemy.url") or "")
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


def test_upgrade_downgrade_upgrade_succeeds(unmigrated_alembic_config: Config) -> None:
    config = unmigrated_alembic_config

    command.upgrade(config, "head")
    assert AUTH_TABLES <= _inspect(config, _tables)

    command.downgrade(config, "base")
    assert AUTH_TABLES.isdisjoint(_inspect(config, _tables))

    command.upgrade(config, "head")
    assert AUTH_TABLES <= _inspect(config, _tables)


def test_migrations_match_the_models(unmigrated_alembic_config: Config) -> None:
    command.upgrade(unmigrated_alembic_config, "head")

    assert _inspect(unmigrated_alembic_config, _schema_diff) == []
