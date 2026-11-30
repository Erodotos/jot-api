"""Test harness: throwaway Postgres databases, so a dev database is never touched.

The server comes from DATABASE_URL (env or `.env`). Its database is used only to create and
drop `jot_test_<random>` databases: one per test session, migrated to head, for most tests,
and one per migration test, left empty for the test to migrate itself.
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


def _alembic_config(url: str | None = None) -> Config:
    """Alembic config for the database at `url` (settings' DATABASE_URL when None)."""
    config = Config(ALEMBIC_INI)
    config.attributes["configure_logger"] = False
    if url is not None:
        config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


@pytest.fixture(scope="session")
def alembic_config() -> Config:
    return _alembic_config()


async def _admin(server_url: str, statement: str) -> None:
    engine = create_async_engine(server_url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(statement))
    finally:
        await engine.dispose()


@contextmanager
def _empty_database() -> Iterator[str]:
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
def unmigrated_alembic_config() -> Iterator[Config]:
    """Alembic config for a fresh database with no migrations applied, for migration tests."""
    with _empty_database() as test_url:
        yield _alembic_config(test_url)


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """URL of a fresh database with all migrations applied; dropped after the session."""
    with _empty_database() as test_url:
        command.upgrade(_alembic_config(test_url), "head")
        yield test_url


@pytest.fixture
async def db_session(database_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_engine(database_url)
    try:
        async with create_sessionmaker(engine)() as session:
            yield session
    finally:
        await engine.dispose()
