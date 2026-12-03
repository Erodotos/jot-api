"""Test harness: throwaway Postgres databases, so a dev database is never touched.

The server comes from DATABASE_URL (env or `.env`). Its database is used only to create and
drop `jot_test_<random>` databases: one per test session, migrated to head, for most tests,
and one per migration test, left empty for the test to migrate itself.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from jot_api.auth.deps import utc_now
from jot_api.config import Settings, get_settings
from jot_api.db import create_engine, create_sessionmaker, get_session
from jot_api.main import create_app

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


# The origin the test app allows; integration tests send it as their Origin header.
APP_ORIGIN = "http://localhost:8080"


class Clock:
    """The time the test app's session checks see: real time until a test sets `now`."""

    def __init__(self) -> None:
        self.now: datetime | None = None

    def __call__(self) -> datetime:
        return self.now if self.now is not None else datetime.now(UTC)


@pytest.fixture
def clock() -> Clock:
    """The clock of this test's `client` and `secure_client`; set `clock.now` to move time."""
    return Clock()


@asynccontextmanager
async def _app_client(
    database_url: str, cookie_secure: bool, clock: Clock
) -> AsyncIterator[httpx.AsyncClient]:
    """A client for an app on the test database, with COOKIE_SECURE set as given."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=database_url,
        app_origins=[APP_ORIGIN],
        cookie_secure=cookie_secure,
    )
    app = create_app(settings)
    engine = create_engine(database_url)
    make_session = create_sessionmaker(engine)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with make_session() as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    app.dependency_overrides[utc_now] = clock
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        await engine.dispose()


@pytest.fixture
async def client(database_url: str, clock: Clock) -> AsyncIterator[httpx.AsyncClient]:
    """An app client on the migrated test database, with COOKIE_SECURE=false."""
    async with _app_client(database_url, cookie_secure=False, clock=clock) as client:
        yield client


@pytest.fixture
async def secure_client(database_url: str, clock: Clock) -> AsyncIterator[httpx.AsyncClient]:
    """An app client on the migrated test database, with COOKIE_SECURE=true."""
    async with _app_client(database_url, cookie_secure=True, clock=clock) as client:
        yield client
