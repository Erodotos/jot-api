"""Issuing and revoking server-side sessions and the `jot_session` cookie (ADR 0005, FR-006).

The cookie carries a random token; the database stores only its SHA-256, so a database leak
does not hand out working sessions.
"""

import hashlib
import secrets
import uuid
from datetime import datetime

from fastapi import Response
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth.models import Session

COOKIE_NAME = "jot_session"
TOKEN_BYTES = 32
# The absolute session lifetime (data-model.md). The server decides validity; this only keeps
# the browser from holding the cookie longer than it could ever be accepted.
COOKIE_MAX_AGE = 30 * 24 * 60 * 60


def hash_token(token: str) -> bytes:
    """The SHA-256 of a cookie token, as stored in `sessions.token_hash`."""
    return hashlib.sha256(token.encode()).digest()


def create_session(db: AsyncSession, user_id: uuid.UUID) -> str:
    """Add a new session for `user_id` to `db` (caller commits) and return its cookie token."""
    token = secrets.token_urlsafe(TOKEN_BYTES)  # 32 bytes from the OS CSPRNG, base64url
    db.add(Session(user_id=user_id, token_hash=hash_token(token)))
    return token


def set_session_cookie(response: Response, token: str, *, secure: bool) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=COOKIE_MAX_AGE,
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )


def clear_session_cookie(response: Response, *, secure: bool) -> None:
    """Expire the cookie, with the attributes it was set with so the browser drops that one."""
    response.delete_cookie(COOKIE_NAME, path="/", secure=secure, httponly=True, samesite="lax")


async def revoke_session(db: AsyncSession, session_id: uuid.UUID, now: datetime) -> None:
    """Mark one session revoked (caller commits). Other sessions of the user are untouched."""
    await db.execute(
        update(Session)
        .where(Session.id == session_id, Session.revoked_at.is_(None))
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
