"""`/api/auth/*` and `/api/me` routes (openapi.yaml in the planning repo)."""

import uuid
from datetime import datetime
from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, Response
from pydantic import AfterValidator, BaseModel, Field, SecretStr
from pydantic_core import PydanticCustomError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from jot_api.auth.deps import CallerSession, utc_now
from jot_api.auth.models import User
from jot_api.auth.passwords import DUMMY_HASH, hash_password, verify_password
from jot_api.auth.sessions import (
    clear_session_cookie,
    create_session,
    revoke_session,
    set_session_cookie,
)
from jot_api.config import Settings, get_settings
from jot_api.db import get_session
from jot_api.errors import ApiError

router = APIRouter(prefix="/api/auth", tags=["auth"])

INVALID_EMAIL = "Enter a valid email address."
# The one message for every failed login: unknown email and wrong password alike (FR-005).
INVALID_CREDENTIALS = "Email or password is incorrect."
# Constraint names from the naming convention in db.py.
_EMAIL_UNIQUE = "uq_users_email"
_EMAIL_NORMALIZED = "ck_users_email_normalized"


def normalize_email(value: str) -> str:
    """Trim and lower-case (data-model.md `users.email`), then require a valid address."""
    email = value.strip().lower()
    try:
        validate_email(email, check_deliverability=False)
    except EmailNotValidError:
        raise PydanticCustomError("value_error", INVALID_EMAIL) from None
    return email


class Credentials(BaseModel):
    email: Annotated[str, AfterValidator(normalize_email)]
    # SecretStr keeps the password out of reprs and logs of this model.
    password: SecretStr = Field(min_length=8, max_length=256)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str


DbSession = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]


def _violated_constraint(exc: IntegrityError) -> str | None:
    # SQLAlchemy wraps the asyncpg error, which carries the constraint name.
    return getattr(exc.orig.__cause__, "constraint_name", None) if exc.orig else None


@router.post(
    "/signup",
    status_code=201,
    response_model=UserOut,
    responses={409: {"description": "email_taken."}},
)
async def signup(
    credentials: Credentials, response: Response, db: DbSession, settings: AppSettings
) -> UserOut:
    """Create an account and sign it in (FR-001-FR-004)."""
    password_hash = await run_in_threadpool(hash_password, credentials.password.get_secret_value())
    user = User(email=credentials.email, password_hash=password_hash)
    db.add(user)
    try:
        # Flush the user first: the session row references it. A taken email fails here, on
        # the unique constraint, which also settles concurrent sign-ups with the same email.
        await db.flush()
        token = create_session(db, user.id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        constraint = _violated_constraint(exc)
        if constraint == _EMAIL_UNIQUE:
            raise ApiError(
                409, "email_taken", "An account with this email already exists."
            ) from None
        if constraint == _EMAIL_NORMALIZED:
            # Python's and Postgres' lower() disagree on this address; refuse it as invalid.
            raise ApiError(
                422, "validation_failed", "Request validation failed.", {"email": INVALID_EMAIL}
            ) from None
        raise
    set_session_cookie(response, token, secure=settings.cookie_secure)
    return UserOut(id=user.id, email=user.email)


@router.post(
    "/login",
    response_model=UserOut,
    responses={401: {"description": "invalid_credentials."}},
)
async def login(
    credentials: Credentials, response: Response, db: DbSession, settings: AppSettings
) -> UserOut:
    """Sign in with email and password, as a new session (FR-005, US1 scenarios 3-4)."""
    result = await db.execute(select(User).where(User.email == credentials.email))
    user = result.scalar_one_or_none()
    # Always run one argon2 verify, against a dummy hash for an unknown email, so a wrong
    # password and an unknown email take the same time and get the same answer.
    password_hash = user.password_hash if user is not None else DUMMY_HASH
    password_ok = await run_in_threadpool(
        verify_password, password_hash, credentials.password.get_secret_value()
    )
    if user is None or not password_ok:
        raise ApiError(401, "invalid_credentials", INVALID_CREDENTIALS)
    token = create_session(db, user.id)
    await db.commit()
    set_session_cookie(response, token, secure=settings.cookie_secure)
    return UserOut(id=user.id, email=user.email)


@router.post(
    "/logout",
    status_code=204,
    response_class=Response,
    responses={401: {"description": "unauthenticated."}},
)
async def logout(
    caller: CallerSession,
    response: Response,
    db: DbSession,
    settings: AppSettings,
    now: Annotated[datetime, Depends(utc_now)],
) -> None:
    """End the current session only, and clear its cookie (FR-008, US1 scenario 5)."""
    await revoke_session(db, caller.id, now)
    await db.commit()
    clear_session_cookie(response, secure=settings.cookie_secure)


me_router = APIRouter(prefix="/api", tags=["account"])


@me_router.get("/me", response_model=UserOut, responses={401: {"description": "unauthenticated."}})
async def me(caller: CallerSession) -> UserOut:
    """The signed-in user (FR-010)."""
    return UserOut(id=caller.user.id, email=caller.user.email)
