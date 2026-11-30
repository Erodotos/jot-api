"""POST /api/auth/signup (T009): US1 scenarios 1-2, FR-001-FR-004, FR-006."""

import hashlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from typing import Any

import httpx
import pytest
from argon2 import PasswordHasher
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth.models import Session, User
from jot_api.config import Settings
from jot_api.db import create_engine, create_sessionmaker, get_session
from jot_api.main import create_app

pytestmark = pytest.mark.anyio

ORIGIN = "http://localhost:8080"
HEADERS = {"Origin": ORIGIN}
PASSWORD = "correct horse battery"  # noqa: S105 - test fixture value
THIRTY_DAYS = 30 * 24 * 60 * 60


def _email(prefix: str = "ana") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}@example.com"


@asynccontextmanager
async def _app_client(database_url: str, cookie_secure: bool) -> AsyncIterator[httpx.AsyncClient]:
    """A client for an app on the test database, with COOKIE_SECURE set as given."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        database_url=database_url,
        app_origins=[ORIGIN],
        cookie_secure=cookie_secure,
    )
    app = create_app(settings)
    engine = create_engine(database_url)
    make_session = create_sessionmaker(engine)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with make_session() as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        await engine.dispose()


@pytest.fixture
async def client(database_url: str) -> AsyncIterator[httpx.AsyncClient]:
    async with _app_client(database_url, cookie_secure=False) as client:
        yield client


@pytest.fixture
async def secure_client(database_url: str) -> AsyncIterator[httpx.AsyncClient]:
    async with _app_client(database_url, cookie_secure=True) as client:
        yield client


async def _signup(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> Any:
    return await client.post(
        "/api/auth/signup", headers=HEADERS, json={"email": email, "password": password}
    )


def _session_cookie(response: httpx.Response) -> Any:
    headers = response.headers.get_list("set-cookie")
    assert len(headers) == 1
    cookie = SimpleCookie()
    cookie.load(headers[0])
    assert "jot_session" in cookie
    return cookie["jot_session"], headers[0]


async def _user_by_email(db_session: AsyncSession, email: str) -> User | None:
    result = await db_session.execute(select(User).where(User.email == email))
    return result.scalar_one_or_none()


async def _count_users(db_session: AsyncSession, email: str) -> int:
    result = await db_session.execute(
        select(func.count()).select_from(User).where(User.email == email)
    )
    return result.scalar_one()


# --- Scenario 1: sign up and be signed in -------------------------------------------------


async def test_signup_returns_201_user(client: httpx.AsyncClient, db_session: AsyncSession) -> None:
    email = _email()

    response = await _signup(client, email)

    assert response.status_code == 201
    body = response.json()
    assert set(body) == {"id", "email"}
    assert body["email"] == email
    user = await _user_by_email(db_session, email)
    assert user is not None
    assert str(user.id) == body["id"]


async def test_signup_signs_the_user_in(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    response = await _signup(client, _email())

    morsel, _ = _session_cookie(response)
    token_hash = hashlib.sha256(morsel.value.encode()).digest()
    result = await db_session.execute(select(Session).where(Session.token_hash == token_hash))
    session = result.scalar_one()
    assert str(session.user_id) == response.json()["id"]
    assert session.revoked_at is None


async def test_session_token_has_256_bits_and_differs_per_signup(
    client: httpx.AsyncClient,
) -> None:
    first, _ = _session_cookie(await _signup(client, _email()))
    second, _ = _session_cookie(await _signup(client, _email()))

    assert first.value != second.value
    # base64url without padding of 32 random bytes is 43 characters.
    assert len(first.value) == 43


# --- FR-006: cookie attributes ------------------------------------------------------------


async def test_cookie_is_httponly_samesite_lax_path_root(client: httpx.AsyncClient) -> None:
    morsel, raw = _session_cookie(await _signup(client, _email()))

    assert morsel["httponly"] is True
    assert morsel["samesite"].lower() == "lax"
    assert morsel["path"] == "/"
    assert int(morsel["max-age"]) == THIRTY_DAYS
    assert "secure" not in raw.lower()  # COOKIE_SECURE=false for this client


async def test_cookie_is_secure_when_cookie_secure_is_true(
    secure_client: httpx.AsyncClient,
) -> None:
    morsel, _ = _session_cookie(await _signup(secure_client, _email()))

    assert morsel["secure"] is True
    assert morsel["httponly"] is True


# --- FR-003: nothing secret reaches the database ------------------------------------------


async def test_stored_password_is_an_argon2id_hash_not_the_password(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    email = _email()
    await _signup(client, email)

    user = await _user_by_email(db_session, email)
    assert user is not None
    assert user.password_hash != PASSWORD
    assert user.password_hash.startswith("$argon2id$")
    assert PasswordHasher().verify(user.password_hash, PASSWORD)


async def test_no_plaintext_password_or_token_in_the_database(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    password = f"plaintext-{uuid.uuid4().hex}"
    response = await _signup(client, _email(), password)
    morsel, _ = _session_cookie(response)
    token = morsel.value

    for table in ("users", "sessions"):
        rows = await db_session.execute(text(f"SELECT * FROM {table}"))  # noqa: S608
        for row in rows:
            for value in row:
                as_text = value.hex() if isinstance(value, bytes) else str(value)
                assert password not in as_text
                assert token not in as_text
                if isinstance(value, bytes):
                    assert token.encode() not in value

    result = await db_session.execute(
        select(Session.token_hash).where(Session.user_id == uuid.UUID(response.json()["id"]))
    )
    stored = result.scalar_one()
    assert len(stored) == 32
    assert stored == hashlib.sha256(token.encode()).digest()


async def test_password_is_not_echoed_in_the_response(client: httpx.AsyncClient) -> None:
    response = await _signup(client, _email())

    assert PASSWORD not in response.text


# --- Scenario 2 / FR-002: email normalised and unique -------------------------------------


async def test_email_is_trimmed_and_lower_cased(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    email = _email()

    response = await _signup(client, f"  {email.upper()}\t")

    assert response.status_code == 201
    assert response.json()["email"] == email
    assert await _user_by_email(db_session, email) is not None


@pytest.mark.parametrize(
    "variant",
    [
        lambda e: e,
        lambda e: e.upper(),
        lambda e: e.capitalize(),
        lambda e: f"  {e}  ",
        lambda e: f"\t{e.upper()} ",
    ],
    ids=["same", "upper", "capitalised", "spaces", "tab-and-upper"],
)
async def test_duplicate_email_in_any_case_or_spacing_is_409_email_taken(
    client: httpx.AsyncClient, db_session: AsyncSession, variant: Any
) -> None:
    email = _email()
    assert (await _signup(client, email)).status_code == 201

    response = await _signup(client, variant(email), "another password")

    assert response.status_code == 409
    assert response.json() == {
        "error": {
            "code": "email_taken",
            "message": "An account with this email already exists.",
        }
    }
    assert "set-cookie" not in response.headers
    assert await _count_users(db_session, email) == 1


# --- Validation: 422 with field messages --------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"email": "ana@example.com", "password": "x" * 7}, "password"),
        ({"email": "ana@example.com", "password": "x" * 257}, "password"),
        ({"email": "ana@example.com", "password": ""}, "password"),
        ({"email": "ana@example.com", "password": 12345678}, "password"),
        ({"email": "not-an-email", "password": PASSWORD}, "email"),
        ({"email": "ana@localhost", "password": PASSWORD}, "email"),
        ({"email": "   ", "password": PASSWORD}, "email"),
        ({"password": PASSWORD}, "email"),
        ({"email": "ana@example.com"}, "password"),
    ],
    ids=[
        "password-7",
        "password-257",
        "password-empty",
        "password-not-string",
        "email-no-at",
        "email-no-dot",
        "email-blank",
        "email-missing",
        "password-missing",
    ],
)
async def test_invalid_input_is_422_with_field_message(
    client: httpx.AsyncClient, payload: dict[str, Any], field: str
) -> None:
    response = await client.post("/api/auth/signup", headers=HEADERS, json=payload)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert set(error["fields"]) == {field}
    assert error["fields"][field]
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("length", [8, 256])
async def test_password_length_bounds_are_inclusive(client: httpx.AsyncClient, length: int) -> None:
    response = await _signup(client, _email(), "p" * length)

    assert response.status_code == 201


async def test_password_length_counts_characters_not_bytes(client: httpx.AsyncClient) -> None:
    # 256 characters, 768 UTF-8 bytes.
    response = await _signup(client, _email(), "€" * 256)

    assert response.status_code == 201


async def test_invalid_email_message_does_not_echo_the_password(
    client: httpx.AsyncClient,
) -> None:
    response = await _signup(client, "nope", PASSWORD)

    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {"email": "Enter a valid email address."}
    assert PASSWORD not in response.text


# --- ADR 0005: the Origin/JSON guard covers signup ----------------------------------------


async def test_signup_from_another_origin_is_403(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    email = _email()

    response = await client.post(
        "/api/auth/signup",
        headers={"Origin": "https://evil.example.com"},
        json={"email": email, "password": PASSWORD},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"
    assert await _count_users(db_session, email) == 0


async def test_signup_without_json_content_type_is_403(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/auth/signup",
        headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
        content=b"email=a%40example.com&password=correcthorse",
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"
