"""The users and sessions tables follow specs/001-walking-skeleton/data-model.md."""

import hashlib
import secrets
import uuid

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth.models import Session, User

pytestmark = pytest.mark.anyio

STUB_HASH = "$argon2id$v=19$m=65536,t=3,p=4$stub$stub"


def _user(email: str = "ada@example.com") -> User:
    return User(email=email, password_hash=STUB_HASH)


def _token_hash() -> bytes:
    return hashlib.sha256(secrets.token_bytes(32)).digest()


async def _columns(db_session: AsyncSession, table: str) -> dict[str, tuple[str, str]]:
    rows = await db_session.execute(
        text(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = :table"
        ),
        {"table": table},
    )
    return {name: (data_type, nullable) for name, data_type, nullable in rows}


async def test_users_columns_match_the_data_model(db_session: AsyncSession) -> None:
    assert await _columns(db_session, "users") == {
        "id": ("uuid", "NO"),
        "email": ("text", "NO"),
        "password_hash": ("text", "NO"),
        "created_at": ("timestamp with time zone", "NO"),
    }


async def test_sessions_columns_match_the_data_model(db_session: AsyncSession) -> None:
    assert await _columns(db_session, "sessions") == {
        "id": ("uuid", "NO"),
        "token_hash": ("bytea", "NO"),
        "user_id": ("uuid", "NO"),
        "created_at": ("timestamp with time zone", "NO"),
        "last_used_at": ("timestamp with time zone", "NO"),
        "revoked_at": ("timestamp with time zone", "YES"),
    }


async def test_user_and_session_round_trip(db_session: AsyncSession) -> None:
    user = _user()
    db_session.add(user)
    await db_session.flush()
    token_hash = _token_hash()
    session = Session(token_hash=token_hash, user_id=user.id)
    db_session.add(session)
    await db_session.flush()
    await db_session.refresh(user)
    await db_session.refresh(session)

    assert isinstance(user.id, uuid.UUID) and user.id.version == 4
    assert user.created_at.tzinfo is not None
    assert isinstance(session.id, uuid.UUID)
    assert session.token_hash == token_hash
    assert session.created_at.tzinfo is not None
    assert session.last_used_at.tzinfo is not None
    assert session.revoked_at is None


async def test_email_is_unique(db_session: AsyncSession) -> None:
    db_session.add(_user())
    await db_session.flush()
    db_session.add(_user())

    with pytest.raises(IntegrityError):
        await db_session.flush()


@pytest.mark.parametrize("email", ["Ada@example.com", " ada@example.com", "ada@example.com "])
async def test_email_must_be_stored_trimmed_and_lower_cased(
    db_session: AsyncSession, email: str
) -> None:
    db_session.add(_user(email))

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_token_hash_is_unique(db_session: AsyncSession) -> None:
    user = _user()
    db_session.add(user)
    await db_session.flush()
    token_hash = _token_hash()
    db_session.add(Session(token_hash=token_hash, user_id=user.id))
    await db_session.flush()
    db_session.add(Session(token_hash=token_hash, user_id=user.id))

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_token_hash_must_be_a_sha256_digest(db_session: AsyncSession) -> None:
    user = _user()
    db_session.add(user)
    await db_session.flush()
    db_session.add(Session(token_hash=b"raw-token", user_id=user.id))

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_session_needs_an_existing_user(db_session: AsyncSession) -> None:
    db_session.add(Session(token_hash=_token_hash(), user_id=uuid.uuid4()))

    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_deleting_a_user_deletes_their_sessions(db_session: AsyncSession) -> None:
    user = _user()
    db_session.add(user)
    await db_session.flush()
    db_session.add(Session(token_hash=_token_hash(), user_id=user.id))
    await db_session.flush()

    await db_session.execute(delete(User).where(User.id == user.id))

    remaining = await db_session.scalars(select(Session).where(Session.user_id == user.id))
    assert remaining.all() == []


async def test_sessions_user_id_is_indexed(db_session: AsyncSession) -> None:
    indexed_columns = await db_session.scalars(
        text(
            "SELECT a.attname FROM pg_index i "
            "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = i.indkey[0] "
            "WHERE i.indrelid = 'sessions'::regclass AND i.indnatts = 1"
        )
    )

    assert "user_id" in indexed_columns.all()
