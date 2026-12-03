"""POST /api/auth/login (T010): US1 scenarios 3-4, FR-005, FR-006."""

import hashlib
import logging
import uuid
from http.cookies import Morsel, SimpleCookie
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth import passwords, routes
from jot_api.auth.models import Session

pytestmark = pytest.mark.anyio

# `client` and `secure_client` come from tests/conftest.py, whose app allows this origin.
HEADERS = {"Origin": "http://localhost:8080"}
PASSWORD = "correct horse battery"  # noqa: S105 - test fixture value
THIRTY_DAYS = 30 * 24 * 60 * 60
INVALID_CREDENTIALS = {
    "error": {"code": "invalid_credentials", "message": "Email or password is incorrect."}
}


def _email(prefix: str = "ana") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}@example.com"


async def _signup(
    client: httpx.AsyncClient, email: str, password: str = PASSWORD
) -> httpx.Response:
    response = await client.post(
        "/api/auth/signup", headers=HEADERS, json={"email": email, "password": password}
    )
    assert response.status_code == 201
    return response


async def _login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    # A fresh request each time: drop any cookie a previous response set on the client.
    client.cookies.clear()
    return await client.post(
        "/api/auth/login", headers=HEADERS, json={"email": email, "password": password}
    )


def _session_cookie(response: httpx.Response) -> tuple["Morsel[str]", str]:
    headers = response.headers.get_list("set-cookie")
    assert len(headers) == 1
    cookie = SimpleCookie()
    cookie.load(headers[0])
    assert "jot_session" in cookie
    return cookie["jot_session"], headers[0]


async def _session_for(db_session: AsyncSession, token: str) -> Session | None:
    # Hashed here, not with sessions.hash_token, so the test checks the stored format itself.
    token_hash = hashlib.sha256(token.encode()).digest()
    result = await db_session.execute(select(Session).where(Session.token_hash == token_hash))
    return result.scalar_one_or_none()


# --- Scenario 3: log in with the right credentials ----------------------------------------


async def test_login_returns_200_user(client: httpx.AsyncClient) -> None:
    email = _email()
    signup = await _signup(client, email)

    response = await _login(client, email)

    assert response.status_code == 200
    assert response.json() == {"id": signup.json()["id"], "email": email}


async def test_login_issues_a_new_session(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    email = _email()
    signup_cookie, _ = _session_cookie(await _signup(client, email))

    response = await _login(client, email)

    morsel, _ = _session_cookie(response)
    assert morsel.value != signup_cookie.value
    assert len(morsel.value) == 43  # 32 random bytes, base64url without padding
    session = await _session_for(db_session, morsel.value)
    assert session is not None
    assert str(session.user_id) == response.json()["id"]
    assert session.revoked_at is None
    # Logging in does not end other sessions (many sessions allowed per user).
    assert await _session_for(db_session, signup_cookie.value) is not None


async def test_each_login_gets_its_own_session(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    email = _email()
    signup = await _signup(client, email)

    first, _ = _session_cookie(await _login(client, email))
    second, _ = _session_cookie(await _login(client, email))

    assert first.value != second.value
    result = await db_session.execute(
        select(func.count())
        .select_from(Session)
        .where(Session.user_id == uuid.UUID(signup.json()["id"]))
    )
    assert result.scalar_one() == 3  # signup + two logins


async def test_only_the_token_hash_is_stored(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    email = _email()
    await _signup(client, email)

    morsel, _ = _session_cookie(await _login(client, email))

    session = await _session_for(db_session, morsel.value)
    assert session is not None
    assert session.token_hash == hashlib.sha256(morsel.value.encode()).digest()
    assert morsel.value.encode() not in session.token_hash


@pytest.mark.parametrize(
    "variant",
    [lambda e: e.upper(), lambda e: f"  {e}\t", lambda e: f" {e.capitalize()} "],
    ids=["upper", "spaces-and-tab", "capitalised-and-spaces"],
)
async def test_email_is_matched_after_trimming_and_lower_casing(
    client: httpx.AsyncClient, variant: Any
) -> None:
    email = _email()
    await _signup(client, email)

    response = await _login(client, variant(email))

    assert response.status_code == 200
    assert response.json()["email"] == email


# --- FR-006: the same cookie attributes as signup -----------------------------------------


async def test_cookie_is_httponly_samesite_lax_path_root(client: httpx.AsyncClient) -> None:
    email = _email()
    await _signup(client, email)

    morsel, raw = _session_cookie(await _login(client, email))

    assert morsel["httponly"] is True
    assert morsel["samesite"].lower() == "lax"
    assert morsel["path"] == "/"
    assert int(morsel["max-age"]) == THIRTY_DAYS
    assert "secure" not in raw.lower()  # COOKIE_SECURE=false for this client


async def test_cookie_is_secure_when_cookie_secure_is_true(
    secure_client: httpx.AsyncClient,
) -> None:
    email = _email()
    await _signup(secure_client, email)

    morsel, _ = _session_cookie(await _login(secure_client, email))

    assert morsel["secure"] is True
    assert morsel["httponly"] is True


# --- Scenario 4 / FR-005: one answer for every failed login -------------------------------


async def test_wrong_password_is_401_invalid_credentials(client: httpx.AsyncClient) -> None:
    email = _email()
    await _signup(client, email)

    response = await _login(client, email, "not the password")

    assert response.status_code == 401
    assert response.json() == INVALID_CREDENTIALS
    assert "set-cookie" not in response.headers


async def test_unknown_email_is_401_invalid_credentials(client: httpx.AsyncClient) -> None:
    response = await _login(client, _email("nobody"))

    assert response.status_code == 401
    assert response.json() == INVALID_CREDENTIALS
    assert "set-cookie" not in response.headers


async def test_wrong_password_and_unknown_email_are_indistinguishable(
    client: httpx.AsyncClient,
) -> None:
    email = _email()
    await _signup(client, email)

    wrong_password = await _login(client, email, "not the password")
    unknown_email = await _login(client, _email("nobody"))

    assert wrong_password.status_code == unknown_email.status_code == 401
    assert wrong_password.content == unknown_email.content
    ignored = {"date", "content-length"}
    assert {k: v for k, v in wrong_password.headers.items() if k not in ignored} == {
        k: v for k, v in unknown_email.headers.items() if k not in ignored
    }


async def test_failed_login_creates_no_session(
    client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    email = _email()
    signup = await _signup(client, email)
    user_id = uuid.UUID(signup.json()["id"])

    await _login(client, email, "not the password")

    result = await db_session.execute(
        select(func.count()).select_from(Session).where(Session.user_id == user_id)
    )
    assert result.scalar_one() == 1  # only the signup session


async def test_unknown_email_still_verifies_a_password_hash(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unknown emails pay for an argon2 verify too, so timing does not reveal which exist."""
    calls: list[str] = []

    def spy(password_hash: str, password: str) -> bool:
        calls.append(password_hash)
        return passwords.verify_password(password_hash, password)

    monkeypatch.setattr(routes, "verify_password", spy)

    response = await _login(client, _email("nobody"))

    assert response.status_code == 401
    assert calls == [passwords.DUMMY_HASH]
    assert passwords.DUMMY_HASH.startswith("$argon2id$")


async def test_dummy_hash_costs_the_same_as_a_real_one() -> None:
    real = passwords.hash_password(PASSWORD)

    # Same algorithm and parameters ($argon2id$v=19$m=...,t=...,p=...$), so the same work.
    assert passwords.DUMMY_HASH.split("$")[1:4] == real.split("$")[1:4]
    assert not passwords.verify_password(passwords.DUMMY_HASH, PASSWORD)


# --- Validation and the Origin guard ------------------------------------------------------


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"email": "ana@example.com", "password": "x" * 7}, "password"),
        ({"email": "ana@example.com", "password": "x" * 257}, "password"),
        ({"email": "not-an-email", "password": PASSWORD}, "email"),
        ({"password": PASSWORD}, "email"),
        ({"email": "ana@example.com"}, "password"),
    ],
    ids=["password-7", "password-257", "email-invalid", "email-missing", "password-missing"],
)
async def test_invalid_input_is_422_with_field_message(
    client: httpx.AsyncClient, payload: dict[str, Any], field: str
) -> None:
    response = await client.post("/api/auth/login", headers=HEADERS, json=payload)

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_failed"
    assert set(error["fields"]) == {field}
    assert "set-cookie" not in response.headers


async def test_login_from_another_origin_is_403(client: httpx.AsyncClient) -> None:
    email = _email()
    await _signup(client, email)
    client.cookies.clear()

    response = await client.post(
        "/api/auth/login",
        headers={"Origin": "https://evil.example.com"},
        json={"email": email, "password": PASSWORD},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"
    assert "set-cookie" not in response.headers


# --- FR-003: secrets stay out of responses and logs ---------------------------------------


async def test_password_and_token_are_not_logged(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    email = _email()
    password = f"secret-{uuid.uuid4().hex}"
    await _signup(client, email, password)
    caplog.clear()

    with caplog.at_level(logging.DEBUG):
        ok = await _login(client, email, password)
        failed = await _login(client, email, f"wrong-{password}")

    morsel, _ = _session_cookie(ok)
    assert failed.status_code == 401
    assert password not in caplog.text
    assert morsel.value not in caplog.text
    assert password not in ok.text
    assert password not in failed.text
