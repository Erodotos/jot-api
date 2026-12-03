"""Migrations go up and down cleanly and match the models."""

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import IntegrityError

from jot_api.db import create_engine
from jot_api.models import Base

AUTH_TABLES = {"users", "sessions", "notes"}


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


def _notes_schema(connection: Connection) -> dict[str, Any]:
    inspector = inspect(connection)
    return {
        "columns": {
            column["name"]: (str(column["type"]), column["nullable"])
            for column in inspector.get_columns("notes")
        },
        "foreign_keys": [
            (fk["constrained_columns"], fk["referred_table"], fk["referred_columns"])
            for fk in inspector.get_foreign_keys("notes")
        ],
        "indexes": inspector.get_indexes("notes"),
        "version_default": next(
            column["default"]
            for column in inspector.get_columns("notes")
            if column["name"] == "version"
        ),
    }


def test_notes_table_follows_the_data_model(unmigrated_alembic_config: Config) -> None:
    """data-model.md `notes`: columns, owner foreign key, version 1, (owner_id, updated_at desc)."""
    command.upgrade(unmigrated_alembic_config, "head")

    schema = _inspect(unmigrated_alembic_config, _notes_schema)

    assert schema["columns"] == {
        "id": ("UUID", False),
        "owner_id": ("UUID", False),
        "title": ("TEXT", False),
        "body": ("TEXT", False),
        "version": ("INTEGER", False),
        "created_at": ("TIMESTAMP", False),
        "updated_at": ("TIMESTAMP", False),
    }
    assert schema["foreign_keys"] == [(["owner_id"], "users", ["id"])]
    assert schema["version_default"] == "1"
    [index] = schema["indexes"]
    assert index["column_names"] == ["owner_id", "updated_at"]
    assert index["dialect_options"].get("postgresql_using", "btree") == "btree"
    assert index.get("column_sorting") == {"updated_at": ("desc",)}


def _insert_note(connection: Connection, title: str, body: str, version: int = 1) -> None:
    user_id = uuid.uuid4()
    connection.execute(
        text("INSERT INTO users (id, email, password_hash) VALUES (:id, :email, 'x')"),
        {"id": user_id, "email": f"{user_id.hex}@example.com"},
    )
    connection.execute(
        text(
            "INSERT INTO notes (id, owner_id, title, body, version)"
            " VALUES (:id, :owner, :title, :body, :version)"
        ),
        {"id": uuid.uuid4(), "owner": user_id, "title": title, "body": body, "version": version},
    )


@pytest.mark.parametrize(
    ("title", "body", "version"),
    [("a" * 201, "", 1), ("t", "a" * 100_001, 1), ("t", "b", 0)],
    ids=["title-201", "body-100001", "version-0"],
)
def test_database_refuses_notes_outside_the_data_model(
    unmigrated_alembic_config: Config, title: str, body: str, version: int
) -> None:
    command.upgrade(unmigrated_alembic_config, "head")

    with pytest.raises(IntegrityError):
        _inspect(
            unmigrated_alembic_config,
            lambda connection: _insert_note(connection, title, body, version),
        )
