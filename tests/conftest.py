"""Test harness: one fresh Postgres database per test session, migrated to head.

The server comes from DATABASE_URL (env or `.env`). Its database is used only to create and
drop a throwaway `jot_test_<random>` database, so a dev database is never touched.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from jot_api.config import get_settings
from jot_api.db import create_engine, create_sessionmaker

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    config = Config(ALEMBIC_INI)
    config.attributes["configure_logger"] = False
    return config


async def _admin(server_url: str, statement: str) -> None:
    engine = create_async_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


@contextmanager
def empty_database() -> Iterator[str]:
    """URL of a new, empty `jot_test_*` database on the DATABASE_URL server; dropped on exit."""
    server_url = make_url(get_settings().database_url)
    name = f"jot_test_{uuid.uuid4().hex[:12]}"
    test_url = server_url.set(database=name).render_as_string(hide_password=False)
    admin_url = server_url.render_as_string(hide_password=False)

    asyncio.run(_admin(admin_url, f'CREATE DATABASE "{name}"'))
    try:
        yield test_url
    finally:
        asyncio.run(_admin(admin_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


@pytest.fixture
def unmigrated_database_url() -> Iterator[str]:
    """URL of a fresh database with no migrations applied, for migration tests."""
    with empty_database() as test_url:
        yield test_url


@pytest.fixture(scope="session")
def database_url(alembic_config: Config) -> Iterator[str]:
    """URL of a fresh database with all migrations applied; dropped after the session."""
    with empty_database() as test_url:
        alembic_config.set_main_option("sqlalchemy.url", test_url.replace("%", "%%"))
        command.upgrade(alembic_config, "head")
        yield test_url


@pytest.fixture
async def db_session(database_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_engine(database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            yield session
    finally:
        await engine.dispose()
