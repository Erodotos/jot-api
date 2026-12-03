"""Session checks, GET /api/me and POST /api/auth/logout (T011).

US1 scenarios 5-6, FR-007 (idle and absolute expiry), FR-008 (logout ends this session only),
FR-009 (a valid session is required), FR-010 (who am I).
"""

import hashlib
import logging
import uuid
from datetime import datetime, timedelta
from http.cookies import Morsel, SimpleCookie

import httpx
import pytest
from conftest import Clock
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth.models import Session

pytestmark = pytest.mark.anyio

# `client` and `secure_client` come from tests/conftest.py, whose app allows this origin.
ORIGIN = "http://localhost:8080"
HEADERS = {"Origin": ORIGIN}
PASSWORD = "correct horse battery"  # noqa: S105 - test fixture value
SEVEN_DAYS = timedelta(days=7)
THIRTY_DAYS = timedelta(days=30)
TICK = timedelta(microseconds=1)  # Postgres timestamptz resolution
UNAUTHENTICATED = {"error": {"code": "unauthenticated", "message": "Not signed in."}}


def _email() -> str:
    return f"ana-{uuid.uuid4().hex[:8]}@example.com"


def _set_cookie(response: httpx.Response) -> tuple["Morsel[str]", str]:
    """The response's one `jot_session` Set-Cookie, parsed and raw."""
    headers = response.headers.get_list("set-cookie")
    assert len(headers) == 1
    cookie = SimpleCookie()
    cookie.load(headers[0])
    assert "jot_session" in cookie
    return cookie["jot_session"], headers[0]


def _token(response: httpx.Response) -> str:
    return _set_cookie(response)[0].value


async def _signup(
    client: httpx.AsyncClient, email: str | None = None
) -> tuple[dict[str, str], str]:
    """Sign up a new user; return the user body and the session token."""
    response = await client.post(
        "/api/auth/signup",
        headers=HEADERS,
        json={"email": email or _email(), "password": PASSWORD},
    )
    assert response.status_code == 201
    return response.json(), _token(response)


async def _login(client: httpx.AsyncClient, email: str) -> str:
    """A second session for an existing user; returns its token."""
    client.cookies.clear()
    response = await client.post(
        "/api/auth/login", headers=HEADERS, json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200
    return _token(response)


def _cookie_header(token: str | None) -> dict[str, str]:
    return {"Cookie": f"jot_session={token}"} if token is not None else {}


async def _me(client: httpx.AsyncClient, token: str | None) -> httpx.Response:
    # Send exactly this cookie: drop whatever earlier responses left in the client's jar.
    client.cookies.clear()
    return await client.get("/api/me", headers=_cookie_header(token))


async def _logout(client: httpx.AsyncClient, token: str | None) -> httpx.Response:
    client.cookies.clear()
    # The Origin guard wants a JSON content type on every POST, so send `{}`.
    return await client.post(
        "/api/auth/logout", headers={**HEADERS, **_cookie_header(token)}, json={}
    )


def _hash(token: str) -> bytes:
    # Hashed here, not with sessions.hash_token, so the test checks the stored format itself.
    return hashlib.sha256(token.encode()).digest()


async def _session_row(db_session: AsyncSession, token: str) -> Session:
    token_hash = _hash(token)
    db_session.expire_all()  # read what the app committed, not a cached copy
    result = await db_session.execute(select(Session).where(Session.token_hash == token_hash))
    return result.scalar_one()


async def _set_session_times(
    db_session: AsyncSession,
    token: str,
    *,
    created_at: datetime | None = None,
    last_used_at: datetime | None = None,
) -> None:
    values: dict[str, datetime] = {}
    if created_at is not None:
        values["created_at"] = created_at
    if last_used_at is not None:
        values["last_used_at"] = last_used_at
    await db_session.execute(
        update(Session).where(Session.token_hash == _hash(token)).values(values)
    )
    await db_session.commit()


# --- FR-010: GET /me --------------------------------------------------------------------


async def test_me_returns_the_signed_in_user(client: httpx.AsyncClient) -> None:
    user, token = await _signup(client)

    response = await _me(client, token)

    assert response.status_code == 200
    assert response.json() == {"id": user["id"], "email": user["email"]}
    assert "set-cookie" not in response.headers


async def test_me_works_with_a_login_session(client: httpx.AsyncClient) -> None:
    user, _ = await _signup(client)
    token = await _login(client, user["email"])

    response = await _me(client, token)

    assert response.status_code == 200
    assert response.json()["id"] == user["id"]


# --- FR-009 / US1 scenario 6: no valid session is 401, always the same answer ----------------


@pytest.mark.parametrize(
    "token",
    [None, "", "not-a-real-token", "x" * 43, "a" * 4000],
    ids=["no-cookie", "empty", "garbage", "unknown-43-chars", "very-long"],
)
async def test_me_without_a_valid_session_is_401(
    client: httpx.AsyncClient, token: str | None
) -> None:
    response = await _me(client, token)

    assert response.status_code == 401
    assert response.json() == UNAUTHENTICATED
    assert "set-cookie" not in response.headers


async def test_every_reason_for_401_gets_the_same_response(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    """Never reveal why a session is refused: unknown, revoked and expired look alike."""
    _, revoked = await _signup(client)
    assert (await _logout(client, revoked)).status_code == 204
    _, idle = await _signup(client)
    _, old = await _signup(client)
    now = (await _session_row(db_session, old)).created_at
    await _set_session_times(db_session, idle, last_used_at=now - SEVEN_DAYS)
    await _set_session_times(db_session, old, created_at=now - THIRTY_DAYS, last_used_at=now)
    clock.now = now

    responses = [
        await _me(client, None),
        await _me(client, "not-a-real-token"),
        await _me(client, revoked),
        await _me(client, idle),
        await _me(client, old),
    ]

    ignored = {"date"}
    first = responses[0]
    for response in responses:
        assert response.status_code == 401
        assert response.content == first.content
        assert {k: v for k, v in response.headers.items() if k not in ignored} == {
            k: v for k, v in first.headers.items() if k not in ignored
        }
    assert first.json() == UNAUTHENTICATED


# --- FR-007: last_used_at, idle and absolute expiry ----------------------------------------


async def test_each_authenticated_request_updates_last_used_at(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    _, token = await _signup(client)
    created = await _session_row(db_session, token)
    later = created.last_used_at + timedelta(days=2, hours=3)
    clock.now = later

    assert (await _me(client, token)).status_code == 200

    session = await _session_row(db_session, token)
    assert session.last_used_at == later
    assert session.created_at == created.created_at


async def test_last_used_at_never_moves_backwards(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    """A request judged at an earlier time (e.g. another app instance) keeps the later use."""
    _, token = await _signup(client)
    last_used = (await _session_row(db_session, token)).last_used_at
    clock.now = last_used + timedelta(days=3)
    assert (await _me(client, token)).status_code == 200

    clock.now = last_used + timedelta(days=1)
    assert (await _me(client, token)).status_code == 200

    assert (await _session_row(db_session, token)).last_used_at == last_used + timedelta(days=3)


async def test_session_idle_for_seven_days_is_refused(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    _, token = await _signup(client)
    last_used = (await _session_row(db_session, token)).last_used_at

    clock.now = last_used + SEVEN_DAYS
    expired = await _me(client, token)

    assert expired.status_code == 401
    assert expired.json() == UNAUTHENTICATED
    # A refused request does not count as use.
    assert (await _session_row(db_session, token)).last_used_at == last_used


async def test_session_used_just_inside_seven_days_is_accepted(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    _, token = await _signup(client)
    last_used = (await _session_row(db_session, token)).last_used_at

    clock.now = last_used + SEVEN_DAYS - TICK

    assert (await _me(client, token)).status_code == 200


async def test_use_keeps_a_session_alive_past_seven_days(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    _, token = await _signup(client)
    start = (await _session_row(db_session, token)).last_used_at

    for day in (6, 12, 18):
        clock.now = start + timedelta(days=day)
        assert (await _me(client, token)).status_code == 200


async def test_session_is_refused_thirty_days_after_sign_in_despite_use(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    _, token = await _signup(client)
    created_at = (await _session_row(db_session, token)).created_at

    # Used every 6 days, so never idle for 7.
    for day in (6, 12, 18, 24, 29):
        clock.now = created_at + timedelta(days=day)
        assert (await _me(client, token)).status_code == 200

    clock.now = created_at + THIRTY_DAYS - TICK
    assert (await _me(client, token)).status_code == 200

    clock.now = created_at + THIRTY_DAYS
    expired = await _me(client, token)
    assert expired.status_code == 401
    assert expired.json() == UNAUTHENTICATED


# --- FR-008 / US1 scenario 5: logout ------------------------------------------------------


async def test_logout_returns_204_and_clears_the_cookie(client: httpx.AsyncClient) -> None:
    _, token = await _signup(client)

    response = await _logout(client, token)

    assert response.status_code == 204
    assert response.content == b""
    morsel, raw = _set_cookie(response)
    assert morsel.value == ""
    assert int(morsel["max-age"]) == 0
    # The same attributes the cookie was set with, so the browser replaces that cookie.
    assert morsel["path"] == "/"
    assert morsel["httponly"] is True
    assert morsel["samesite"].lower() == "lax"
    assert "secure" not in raw.lower()  # COOKIE_SECURE=false for this client


async def test_logout_clears_a_secure_cookie_with_secure(secure_client: httpx.AsyncClient) -> None:
    _, token = await _signup(secure_client)

    response = await _logout(secure_client, token)

    assert response.status_code == 204
    morsel, _ = _set_cookie(response)
    assert morsel["secure"] is True
    assert morsel["httponly"] is True
    assert int(morsel["max-age"]) == 0


async def test_logout_sets_revoked_at(
    client: httpx.AsyncClient, db_session: AsyncSession, clock: Clock
) -> None:
    _, token = await _signup(client)
    now = (await _session_row(db_session, token)).last_used_at + timedelta(minutes=5)
    clock.now = now

    assert (await _logout(client, token)).status_code == 204

    assert (await _session_row(db_session, token)).revoked_at == now


@pytest.mark.parametrize("path", ["/api/me", "/api/auth/logout"])
async def test_the_old_cookie_gets_401_after_logout(client: httpx.AsyncClient, path: str) -> None:
    _, token = await _signup(client)
    assert (await _logout(client, token)).status_code == 204

    response = await (_me(client, token) if path == "/api/me" else _logout(client, token))

    assert response.status_code == 401
    assert response.json() == UNAUTHENTICATED


async def test_a_second_session_still_works_after_the_first_logs_out(
    client: httpx.AsyncClient,
) -> None:
    user, first = await _signup(client)
    second = await _login(client, user["email"])

    assert (await _logout(client, first)).status_code == 204

    assert (await _me(client, first)).status_code == 401
    me = await _me(client, second)
    assert me.status_code == 200
    assert me.json()["id"] == user["id"]


@pytest.mark.parametrize("token", [None, "not-a-real-token"], ids=["no-cookie", "unknown"])
async def test_logout_without_a_valid_session_is_401(
    client: httpx.AsyncClient, token: str | None
) -> None:
    response = await _logout(client, token)

    assert response.status_code == 401
    assert response.json() == UNAUTHENTICATED
    assert "set-cookie" not in response.headers


async def test_logout_from_another_origin_is_403_and_keeps_the_session(
    client: httpx.AsyncClient,
) -> None:
    _, token = await _signup(client)
    client.cookies.clear()

    response = await client.post(
        "/api/auth/logout",
        headers={"Origin": "https://evil.example.com", **_cookie_header(token)},
        json={},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_origin"
    assert (await _me(client, token)).status_code == 200


# --- Tokens stay out of logs --------------------------------------------------------------


async def test_session_token_is_not_logged(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    _, token = await _signup(client)
    caplog.clear()

    with caplog.at_level(logging.DEBUG):
        await _me(client, token)
        await _logout(client, token)
        await _me(client, token)

    assert token not in caplog.text
    assert _hash(token).hex() not in caplog.text
