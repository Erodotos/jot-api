"""The session check every protected route depends on (FR-007, FR-009, data-model.md).

A session is valid when its token's SHA-256 matches a row with `revoked_at is null`,
`now < last_used_at + 7 days` and `now < created_at + 30 days`. Using it sets `last_used_at`.
Anything else is `401 unauthenticated`, with one body whatever the reason.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends
from fastapi.security import APIKeyCookie
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth.models import Session, User
from jot_api.auth.sessions import ABSOLUTE_LIMIT, COOKIE_NAME, IDLE_LIMIT, hash_token
from jot_api.db import get_session
from jot_api.errors import ApiError

# Reads the cookie without failing on its own (auto_error=False), so a missing cookie gets the
# same 401 as a bad one. Named after the contract's `session` security scheme.
_session_cookie = APIKeyCookie(name=COOKIE_NAME, scheme_name="session", auto_error=False)


def utc_now() -> datetime:
    """The time session validity is judged at. A dependency, so tests can move the clock.

    `created_at` and the first `last_used_at` come from the database clock (server defaults), so
    app and database clocks are assumed to agree; skew moves the 7- and 30-day edges by as much.
    """
    return datetime.now(UTC)


def unauthenticated() -> ApiError:
    return ApiError(401, "unauthenticated", "Not signed in.")


@dataclass(frozen=True)
class CurrentSession:
    id: uuid.UUID
    user: User


async def current_session(
    db: Annotated[AsyncSession, Depends(get_session)],
    token: Annotated[str | None, Depends(_session_cookie)],
    now: Annotated[datetime, Depends(utc_now)],
) -> CurrentSession:
    """The caller's valid session and user, after marking the session used; else 401."""
    if not token:
        raise unauthenticated()
    # Check and touch in one statement, so a session revoked or expiring concurrently is never
    # both refused elsewhere and accepted here.
    touched = await db.execute(
        update(Session)
        .where(
            Session.token_hash == hash_token(token),
            Session.revoked_at.is_(None),
            Session.last_used_at > now - IDLE_LIMIT,
            Session.created_at > now - ABSOLUTE_LIMIT,
        )
        # Never move last use backwards (e.g. two app instances with slightly different clocks).
        .values(last_used_at=func.greatest(Session.last_used_at, now))
        .returning(Session.id, Session.user_id)
        .execution_options(synchronize_session=False)
    )
    row = touched.one_or_none()
    user = await db.get(User, row.user_id) if row is not None else None
    if row is None or user is None:
        await db.rollback()
        raise unauthenticated()
    await db.commit()
    return CurrentSession(id=row.id, user=user)


CallerSession = Annotated[CurrentSession, Depends(current_session)]
