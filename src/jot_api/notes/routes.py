"""`/api/notes` routes (openapi.yaml in the planning repo).

Every route depends on the caller's session, and every query is scoped to
`owner_id = <the session's user>`: a note is never loaded by id alone.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Self

from fastapi import APIRouter, Depends
from pydantic import AfterValidator, BaseModel, Field, model_validator
from pydantic_core import PydanticCustomError
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from jot_api.auth.deps import CallerSession
from jot_api.db import get_session
from jot_api.notes.models import BODY_MAX, TITLE_MAX, Note

router = APIRouter(prefix="/api/notes", tags=["notes"])

DbSession = Annotated[AsyncSession, Depends(get_session)]

EMPTY_NOTE = "A note needs a title or a body."
NUL_CHARACTER = "Text cannot contain the NUL character."


def _no_nul(value: str) -> str:
    # Postgres text cannot store U+0000; refuse it here rather than fail on insert.
    if "\x00" in value:
        raise PydanticCustomError("value_error", NUL_CHARACTER)
    return value


class NoteCreate(BaseModel):
    """`NoteCreate`. Unknown fields (owner_id, version, id, ...) are ignored."""

    title: Annotated[str, Field(max_length=TITLE_MAX), AfterValidator(_no_nul)]
    body: Annotated[str, Field(max_length=BODY_MAX), AfterValidator(_no_nul)]

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        # data-model.md: a note with both title and body empty (after trimming the title) is
        # refused. The title is stored as sent; trimming only decides emptiness. A whole-model
        # error has no field of its own, so the error handler reports it under `body` (the
        # request body).
        if not self.title.strip() and not self.body:
            raise PydanticCustomError("value_error", EMPTY_NOTE)
        return self


class NoteSummaryOut(BaseModel):
    id: uuid.UUID
    title: str
    version: int
    updated_at: datetime


class NoteOut(NoteSummaryOut):
    body: str
    created_at: datetime


class NoteListOut(BaseModel):
    items: list[NoteSummaryOut]


_UNAUTHENTICATED: dict[int | str, dict[str, Any]] = {401: {"description": "unauthenticated."}}


@router.get("", response_model=NoteListOut, responses=_UNAUTHENTICATED)
async def list_notes(caller: CallerSession, db: DbSession) -> NoteListOut:
    """The caller's own notes, newest edit first, then id desc (FR-013). No paging in slice 1."""
    result = await db.execute(
        select(Note.id, Note.title, Note.version, Note.updated_at)
        .where(Note.owner_id == caller.user.id)
        .order_by(Note.updated_at.desc(), Note.id.desc())
    )
    return NoteListOut(
        items=[
            NoteSummaryOut(
                id=row.id, title=row.title, version=row.version, updated_at=row.updated_at
            )
            for row in result
        ]
    )


@router.post("", status_code=201, response_model=NoteOut, responses=_UNAUTHENTICATED)
async def create_note(note: NoteCreate, caller: CallerSession, db: DbSession) -> NoteOut:
    """Create a note owned by the caller, at version 1 (FR-011, FR-012, US2 scenario 1)."""
    inserted = await db.execute(
        insert(Note)
        .values(owner_id=caller.user.id, title=note.title, body=note.body)
        .returning(Note)
    )
    created = inserted.scalar_one()
    await db.commit()
    return NoteOut(
        id=created.id,
        title=created.title,
        body=created.body,
        version=created.version,
        created_at=created.created_at,
        updated_at=created.updated_at,
    )
