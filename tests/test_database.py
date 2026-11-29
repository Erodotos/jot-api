"""The test harness gives every test session a fresh Postgres database with migrations applied."""

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.anyio


async def test_session_talks_to_postgres_16(db_session: AsyncSession) -> None:
    version = (await db_session.execute(text("SHOW server_version_num"))).scalar_one()

    assert int(version) // 10000 == 16


async def test_session_uses_a_fresh_test_database(db_session: AsyncSession) -> None:
    name = (await db_session.execute(text("SELECT current_database()"))).scalar_one()

    assert name.startswith("jot_test_")


async def test_migrations_are_applied_up_to_head(
    db_session: AsyncSession, alembic_config: Config
) -> None:
    head = ScriptDirectory.from_config(alembic_config).get_current_head()
    applied = (await db_session.execute(text("SELECT version_num FROM alembic_version"))).scalar()

    assert head is not None
    assert applied == head
