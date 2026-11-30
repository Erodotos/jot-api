"""`/api/auth/*` routes (openapi.yaml in the planning repo)."""

import uuid
from typing import Annotated

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, Response
from pydantic import AfterValidator, BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from jot_api.auth.models import User
from jot_api.auth.passwords import hash_password
from jot_api.auth.sessions import create_session, set_session_cookie
from jot_api.config import Settings, get_settings
from jot_api.db import get_session
from jot_api.errors import ApiError

router = APIRouter(prefix="/api/auth", tags=["auth"])

_UNIQUE_VIOLATION = "23505"


def normalize_email(value: str) -> str:
    """Trim and lower-case (data-model.md `users.email`), then require a valid address."""
    email = value.strip().lower()
    try:
        validate_email(email, check_deliverability=False)
    except EmailNotValidError:
        raise ValueError("Enter a valid email address.") from None
    return email


class Credentials(BaseModel):
    email: Annotated[str, AfterValidator(normalize_email)]
    password: str = Field(min_length=8, max_length=256)


class UserOut(BaseModel):
    id: uuid.UUID
    email: str


DbSession = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_settings)]


@router.post("/signup", status_code=201, response_model=UserOut)
async def signup(
    credentials: Credentials, response: Response, db: DbSession, settings: AppSettings
) -> UserOut:
    """Create an account and sign it in (FR-001-FR-004)."""
    password_hash = await run_in_threadpool(hash_password, credentials.password)
    user = User(id=uuid.uuid4(), email=credentials.email, password_hash=password_hash)
    db.add(user)
    try:
        # Flush the user first: the session row references it. A taken email fails here, on
        # the unique constraint, which also settles concurrent sign-ups with the same email.
        await db.flush()
        token = create_session(db, user.id)
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if getattr(exc.orig, "sqlstate", None) == _UNIQUE_VIOLATION:
            raise ApiError(
                409, "email_taken", "An account with this email already exists."
            ) from None
        raise
    set_session_cookie(response, token, secure=settings.cookie_secure)
    return UserOut(id=user.id, email=user.email)
